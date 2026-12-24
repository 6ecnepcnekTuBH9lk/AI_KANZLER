"""Durable daily and extraordinary marketplace cycles with a shared history."""

from calendar import monthrange
from datetime import date, datetime, time, timedelta
from uuid import NAMESPACE_URL, uuid4, uuid5

from app.core.exceptions import BusinessError
from app.core.jobs import CatalogBusy, lock_history
from app.shared.journals import hidden
from app.shared.models import MARKETPLACE_DIAGNOSTICS, Job, Setting
from fastapi import HTTPException
from sqlalchemy import and_, case, func, or_, select

from .control_progress import dashboard, source_info
from .service import (
    ACTIVE,
    ALL_SCHEDULES,
    ANALYTICS_SCHEDULES,
    HISTORY_SCHEDULES,
    RETIRED_SCHEDULES,
    SETTINGS_KEY,
    ZONE,
    context_for,
    enqueue,
    full_success,
    instant,
    job_context,
    period,
    retry_delay,
    slot_day,
    start_time,
    start_times,
    windows,
)

CURRENT = "marketplace_control_current"
RUNNING = {"running", "publishing"}
TERMINAL = {"complete", "reused", "failed", "unavailable", "expired", "excluded"}
SUCCESS = {"complete", "reused"}


def cycle_type(record):
    return record.get("type", "extraordinary")


def record_key(identifier):
    return f"marketplace_control:{identifier}"


def current(db):
    pointer = db.get(Setting, CURRENT)
    return db.get(Setting, record_key(pointer.value["id"])) if pointer else None


def active_cycle_jobs(db):
    saved = current(db)
    if not saved or saved.value["state"] not in RUNNING:
        return set()
    return {identifier for source in saved.value["sources"].values()
            for identifier in (source.get("success_job"), source.get("job")) if identifier}


def public_record(saved):
    if saved is None:
        return None
    return {
        **saved.value,
        "type": cycle_type(saved.value),
        "sources": {
            key: {name: value for name, value in row.items() if name != "context"}
            for key, row in saved.value["sources"].items()
        },
    }


def cycle_id():
    return case((Setting.key.like("marketplace_cycle:%"), Setting.key), else_=Setting.value["id"].as_string())


def completed_cycles(*, include_hidden=False):
    terminal = and_(
        Setting.key.like("marketplace_control:%"),
        Setting.value["state"].as_string().in_(("complete", "partial")),
    )
    represented = select(Setting.value["id"].as_string()).where(Setting.key.like("marketplace_control:%"))
    legacy = and_(
        Setting.key.like("marketplace_cycle:%"),
        Setting.value["started"].as_string().is_not(None),
        Setting.value["finished"].as_string().is_not(None),
        or_(Setting.value["batch"].as_string().is_(None), Setting.value["batch"].as_string().not_in(represented)),
    )
    return or_(terminal, legacy) if include_hidden else and_(or_(terminal, legacy), cycle_id().not_in(hidden("cycles")))


def history(db, offset, limit):
    """Paginate completed cycles from their original, persisted records."""
    condition = completed_cycles()
    total = db.scalar(select(func.count()).select_from(Setting).where(condition))
    records = db.scalars(select(Setting).where(condition).order_by(
        func.coalesce(Setting.value["started_at"].as_string(), Setting.value["started"].as_string()).desc(),
        Setting.key.desc(),
    ).offset(offset).limit(limit))
    items = []
    for saved in records:
        cycle = saved.value
        sources = cycle["sources"]
        if saved.key.startswith("marketplace_cycle:"):
            successful = sum(row.get("state") == "completed" for row in sources.values())
            items.append({
                "id": saved.key, "type": "planned", "started_at": cycle["started"], "finished_at": cycle["finished"],
                "state": "complete" if successful == len(sources) and cycle.get("publication", {}).get("outcome") == "complete" else "partial",
                "total_sources": len(sources), "processed": sum(row.get("state") in {"completed", "failed", "unavailable"} for row in sources.values()),
                "successful": successful, "problematic_sources": [{"key": key, "info": source_info(key)} for key, row in sources.items() if row.get("state") != "completed"],
            })
            continue
        items.append(
            {
                "id": cycle["id"],
                "type": cycle_type(cycle),
                "started_at": cycle["started_at"],
                "finished_at": cycle.get("finished_at"),
                "state": cycle["state"],
                "total_sources": len(sources),
                "processed": sum(row["state"] in TERMINAL for row in sources.values()),
                "successful": sum(row["state"] in SUCCESS for row in sources.values()),
                "problematic_sources": [
                    {"key": key, "info": source_info(key)}
                    for key, row in sources.items()
                    if row["state"] not in SUCCESS
                ],
            }
        )
    return {"items": items, "total": total, "offset": offset}


def enabled_rows(db):
    setting = db.get(Setting, SETTINGS_KEY)
    saved = setting.value if setting else {}
    return {key: saved[key] for key in ALL_SCHEDULES if saved.get(key, {}).get("enabled")}


def ordinary_pending(db, at):
    times = start_times(db)
    pending = []
    for key, row in enabled_rows(db).items():
        slot, _ = windows(at, start_time(ALL_SCHEDULES[key], times))
        if row.get("job") or (not row.get("first_at") or instant(row["first_at"]) <= slot) and not schedule_terminal(row, slot):
            pending.append(key)
    return pending


def control_limits(db, at, keys):
    day = at.astimezone(ZONE).date()
    tomorrow = day + timedelta(days=1)
    next_regular = next_regular_at(db, at, keys)
    # Do not collect snapshots during tomorrow or admit work close to the next ordinary window.
    end = min(instant(datetime.combine(tomorrow, time.min, ZONE)), next_regular - timedelta(minutes=60))
    return end, next_regular


def next_regular_at(db, at, keys):
    times = start_times(db)
    rows = enabled_rows(db)
    dates = []
    for key in keys:
        _, upcoming = windows(at, start_time(ALL_SCHEDULES[key], times))
        row = rows[key]
        if row.get("first_at"):
            upcoming = max(upcoming, instant(row["first_at"]))
        completed = slot_day(row.get("completed_slot"))
        if completed and slot_day(upcoming) <= completed:
            upcoming = instant(datetime.combine(completed + timedelta(days=1), start_time(ALL_SCHEDULES[key], times), ZONE))
        dates.append(upcoming)
    return min(dates, default=None)


def status(scheduler):
    at = scheduler.clock()
    with scheduler.state.sessions() as db:
        keys = list(enabled_rows(db))
        saved = current(db)
        jobs = db.scalars(select(Job.id).where(Job.status.in_(ACTIVE))).all()
        marketplace_jobs = db.scalar(select(func.count()).select_from(Job).where(
            Job.module.in_(MARKETPLACE_DIAGNOSTICS), Job.status == "running"
        ))
        pending = ordinary_pending(db, at)
        end, _ = control_limits(db, at, keys) if keys else (at, at)
        cycle = public_record(saved)
        return {
            "cycle": cycle,
            **dashboard(scheduler, db, cycle, at),
            "enabled_sources": len(keys),
            "ordinary_pending": pending,
            "active_jobs": marketplace_jobs,
            "can_start": bool(
                keys
                and not jobs
                and not pending
                and at < end - timedelta(minutes=15)
                and not (cycle and cycle["state"] in RUNNING)
            ),
            "deadline": end.isoformat(),
            "next_regular": regular.isoformat() if (regular := next_regular_at(db, at, keys)) else None,
            "quota_status": "unknown",
            "ozon_cooldown_seconds": {},
            "can_rebuild": bool(
                cycle and cycle["state"] not in RUNNING and not jobs and retained_success(cycle)
            ),
        }


def start(scheduler):
    at = scheduler.clock()
    with scheduler.state.sessions.begin() as db:
        lock_history(db)
        saved = current(db)
        if saved and saved.value["state"] in RUNNING:
            raise BusinessError("Контрольный цикл уже выполняется.")
        if db.scalar(select(Job.id).where(Job.status.in_(ACTIVE)).limit(1)) or ordinary_pending(db, at):
            raise BusinessError("Сначала дождитесь завершения обычных операций и регламентного цикла.")
        scheduled = enabled_rows(db)
        keys = list(scheduled)
        if not keys:
            raise BusinessError("Нет включенных регламентных заданий.")
        deadline, next_regular = control_limits(db, at, keys)
        if at >= deadline - timedelta(minutes=15):
            raise BusinessError("Недостаточно времени до следующего ежедневного цикла.")
        identifier = uuid4().hex
        record = {
            "id": identifier,
            "type": "extraordinary",
            "day": at.astimezone(ZONE).date().isoformat(),
            "started_at": at.isoformat(),
            "deadline": deadline.isoformat(),
            "next_regular": next_regular.isoformat(),
            "state": "running",
            "sources": {
                key: {
                    "state": "waiting",
                    "attempts": [],
                    "job": None,
                    "not_before": scheduled[key].get("deferred_until"),
                    "period": period(ALL_SCHEDULES[key], at),
                }
                for key in keys
            },
            "analytics_job": None,
        }
        store_cycle(db, record)
    scheduler.wake.set()
    return record


def store_cycle(db, record):
    db.add(Setting(key=record_key(record["id"]), value=record))
    pointer = db.get(Setting, CURRENT)
    if pointer:
        pointer.value = {"id": record["id"]}
    else:
        db.add(Setting(key=CURRENT, value={"id": record["id"]}))


def replace_source(saved, key, row):
    saved.value = {**saved.value, "sources": {**saved.value["sources"], key: row}}


def attempt_details(spec, job):
    result = job.result or {}
    source = next((value for value in result.get("sources", ()) if value.get("source") == spec.source), {})
    execution = result.get("_execution") or (job.error or {}).get("execution") or {}
    return {
        "id": job.id, "status": job.status, "outcome": result.get("outcome"),
        "completeness": source.get("completeness"), "created_at": instant(job.created_at).isoformat(),
        "finished_at": instant(job.finished_at).isoformat(), "period": source.get("period"),
        "diagnostic": (source.get("diagnostic") or {}).get("code"),
        "bytes": source.get("bytes", 0), "pages": source.get("pages", execution.get("pages")), "records": source.get("records", execution.get("records")),
        "execution": execution or None,
    }


def final_record(record, at, outcome):
    queues = {}
    for key, source in record["sources"].items():
        spec = HISTORY_SCHEDULES.get(key)
        if spec is None:
            continue
        queue = queues.setdefault(spec.marketplace, {"started_at": None, "finished_at": None, "attempts": 0})
        for attempt in source.get("attempts", ()):
            start = (attempt.get("execution") or {}).get("started_at") or attempt.get("created_at")
            end = attempt.get("finished_at")
            if start:
                queue["started_at"] = min(filter(None, (queue["started_at"], start)))
            if end:
                queue["finished_at"] = max(filter(None, (queue["finished_at"], end)))
            queue["attempts"] += 1
    for queue in queues.values():
        queue["seconds"] = max(0, (instant(queue["finished_at"]) - instant(queue["started_at"])).total_seconds()) if queue["started_at"] and queue["finished_at"] else None
    return {
        **record, "state": "complete" if outcome in {"complete", "not_required"} and all(
            source["state"] in SUCCESS for source in record["sources"].values()
        ) else "partial", "finished_at": at.isoformat(), "publication_outcome": outcome, "queues": queues,
    }


def planned_id(day):
    return uuid5(NAMESPACE_URL, f"kanzler/marketplace/planned/{day}").hex


def schedule_terminal(row, slot):
    day = slot_day(slot)
    if slot_day(row.get("completed_slot")) == day or (
        slot_day(row.get("slot")) == day and row.get("state") == "completed"
    ):
        return "complete"
    if row.get("state") in {"failed", "unavailable"} and not row.get("job") and not row.get("retry_at") and (
        slot_day(row.get("evaluated_slot")) == day
        or (slot_day(row.get("slot")) == day and (not row.get("blocked_context") or row.get("blocked_access")))
    ):
        return row["state"]
    return None


def sync_planned(db, saved, at):
    """Project the persisted schedule's attempts onto the immutable daily source list."""
    setting = db.get(Setting, SETTINGS_KEY)
    schedules = setting.value if setting else {}
    for key, source in saved.value["sources"].items():
        if source["state"] in TERMINAL or key not in ALL_SCHEDULES:
            continue
        plan = schedules.get(key, {})
        changed = dict(source)
        if identifier := source.get("job"):
            job = db.get(Job, identifier)
            if job and job.status in ACTIVE:
                continue
            if job and job.finished_at and not any(a["id"] == identifier for a in source["attempts"]):
                changed["attempts"] = [*source["attempts"], attempt_details(ALL_SCHEDULES[key], job)]
            changed["job"] = None
            # A recovered failed job is first reconciled by CatalogScheduler.due.
            if plan.get("job") == identifier:
                continue
        if terminal := schedule_terminal(plan, source["slot"]):
            changed.update(state=terminal, retry_at=None)
            if terminal == "complete":
                changed["success_job"] = plan.get("last_success_job")
                if not changed["attempts"] or all(a["id"] != changed["success_job"] for a in changed["attempts"]):
                    changed["state"] = "reused"
        elif not plan.get("enabled"):
            changed.update(state="excluded", retry_at=None)
        elif at >= instant(source["slot"]) + timedelta(days=1):
            changed.update(state="expired", retry_at=None)
        elif plan.get("retry_at") and slot_day(plan.get("slot")) == slot_day(source["slot"]):
            changed.update(state="retry", retry_at=plan["retry_at"])
        else:
            changed.update(state="waiting", retry_at=None)
        if changed != source:
            replace_source(saved, key, changed)
    exclude_retired(saved, at)


def planned_cycle(scheduler, at):
    """Freeze the due day's enabled sources, including later configured slots."""
    with scheduler.state.sessions.begin() as db:
        lock_history(db)
        saved = current(db)
        if saved and saved.value["state"] in RUNNING:
            if cycle_type(saved.value) != "planned":
                return None
            sync_planned(db, saved, at)
            terminal = all(row["state"] in TERMINAL for row in saved.value["sources"].values())
            if terminal and not set(saved.value["sources"]) & ANALYTICS_SCHEDULES.keys():
                saved.value = final_record(saved.value, at, "not_required")
            elif terminal and at >= instant(saved.value["next_regular"]):
                saved.value = final_record(saved.value, at, "expired")
            else:
                return saved.value
        scheduled = enabled_rows(db)
        times = start_times(db)
        days = set()
        for key, row in scheduled.items():
            slot, _ = windows(at, start_time(ALL_SCHEDULES[key], times))
            if row.get("job") and row.get("slot"):
                slot = instant(row["slot"])
            if (not row.get("first_at") or instant(row["first_at"]) <= slot) and not schedule_terminal(row, slot):
                day = slot_day(slot)
                if not db.get(Setting, record_key(planned_id(day))):
                    days.add(day)
        if not days:
            return None
        day = max(days)
        sources = {}
        for key, row in scheduled.items():
            spec = ALL_SCHEDULES[key]
            slot = instant(datetime.combine(day, start_time(spec, times), ZONE))
            if row.get("first_at") and instant(row["first_at"]) > slot:
                continue
            sources[key] = {
                "state": "waiting", "attempts": [], "job": row.get("job") if slot_day(row.get("slot")) == day else None,
                "slot": slot.isoformat(), "period": period(spec, slot),
                "not_before": max(slot.isoformat(), row.get("deferred_until") or slot.isoformat()),
            }
        identifier = planned_id(day)
        record = {
            "id": identifier, "type": "planned", "day": day.isoformat(), "state": "running",
            "scheduled_at": min(row["slot"] for row in sources.values()), "started_at": at.isoformat(),
            "sources": sources, "analytics_job": None,
            "next_regular": min((instant(row["slot"]) + timedelta(days=1)).isoformat() for row in sources.values()),
        }
        store_cycle(db, record)
        db.flush()
        saved = db.get(Setting, record_key(identifier))
        sync_planned(db, saved, at)
        return saved.value


def claim_planned(db, identifier, key, job_id, context):
    saved = db.get(Setting, record_key(identifier), with_for_update=True)
    if not saved or saved.value["state"] != "running":
        raise CatalogBusy("Цикл получения данных уже изменился.")
    row = saved.value["sources"][key]
    if row.get("job") or row["state"] in TERMINAL:
        raise CatalogBusy("Источник цикла уже обработан.")
    replace_source(saved, key, {**row, "state": "running", "job": job_id, "context": context, "retry_at": None})


def retained_sources(record):
    return {key: row for key, row in record["sources"].items() if key in ALL_SCHEDULES}


def retained_success(record):
    retained = retained_sources(record)
    return bool(retained) and all(
        row["state"] in {"complete", "reused"} and row.get("success_job") for row in retained.values()
    )


def verify_control_archives(state, control_jobs, today, *, allow_covering=False):
    """Validate the exact saved source, its complete manifest and request period."""
    from .retention import safe_directory, verified

    root = state.settings.data_dir.resolve() / "results"
    window = datetime.combine(today, time.min, ZONE)
    invalid = set()
    contexts = {}
    with state.sessions() as db:
        for key, identifier in control_jobs.items():
            spec = ALL_SCHEDULES.get(key)
            if not spec or not identifier:
                continue
            job = db.get(Job, identifier)
            if not job or job.module != spec.module:
                invalid.add(key)
                continue
            source = next(
                (row for row in (job.result or {}).get("sources", ()) if row.get("source") == spec.source), {}
            )
            dates = period(spec, window)
            directory = safe_directory(root, identifier)
            context = job_context(spec, job.options)
            if context:
                contexts.setdefault(spec.connector, {}).setdefault(context, []).append(key)
            if not (
                context
                and full_success(spec, job, context)
                and period_matches(job.options, source, dates, allow_covering=allow_covering)
                and directory
                and verified(directory, source)
            ):
                invalid.add(key)
    for revisions in contexts.values():
        if len(revisions) > 1:
            invalid.update(key for keys in revisions.values() for key in keys)
    return invalid


def period_matches(options, source, dates, *, allow_covering=False):
    if any(options.get(field) != value for field, value in dates.items() if not allow_covering or field not in {"start", "end"}):
        return False
    actual = source.get("period") or {}
    if "start" in dates:
        if allow_covering:
            return (options.get("start", "9999") <= dates["start"] <= dates["end"] <= options.get("end", "")
                    and actual.get("start", "9999") <= dates["start"] <= dates["end"] <= actual.get("end", ""))
        return all(actual.get(field) == dates[field] for field in ("start", "end"))
    if month := dates.get("report_month"):
        first = date.fromisoformat(month + "-01")
        last = first.replace(day=monthrange(first.year, first.month)[1])
        return actual.get("start") == first.isoformat() and actual.get("end") == last.isoformat()
    return True


def exclude_retired(saved, at):
    """Preserve the frozen source list and real attempts; close only pending retired work."""
    for key, row in saved.value["sources"].items():
        if key not in RETIRED_SCHEDULES or row.get("retired_at") or row.get("job"):
            continue
        changed = {
            **row,
            "retired_at": at.isoformat(),
            "state_before_retirement": row["state"],
            "retry_before_retirement": row.get("retry_at"),
        }
        if row["state"] not in TERMINAL:
            changed.update(state="excluded", retry_at=None)
        replace_source(saved, key, changed)


def rebuild(scheduler, identifier):
    """Build from the saved successful sources of a terminal control, without a new download."""
    state = scheduler.state
    with state.sessions() as db:
        saved = db.get(Setting, record_key(identifier))
        if not saved or saved.value["state"] in RUNNING or not retained_success(saved.value):
            raise BusinessError(
                "Для сборки нужна завершенная проверка со всеми сохраненными действующими источниками."
            )
        record = saved.value
        active = current(db)
        if active and active.value["state"] in RUNNING:
            raise BusinessError("Дождитесь завершения текущего контроля.")
        if db.scalar(select(Job.id).where(Job.status.in_(ACTIVE)).limit(1)):
            raise BusinessError("Дождитесь завершения активных операций.")
        retained = retained_sources(record)
    return state.marketplace_analytics.submit(
        today=instant(record["started_at"]).astimezone(ZONE).date(),
        trigger="control_rebuild",
        batch=identifier,
        cycle_sources=sorted(retained),
        control_jobs={key: row["success_job"] for key, row in retained.items()},
    )


def finish_source(saved, key, job, at):
    row = saved.value["sources"][key]
    if row.get("job") != job.id:
        return
    spec = HISTORY_SCHEDULES[key]
    completed = full_success(spec, job, row["context"])
    attempt = attempt_details(spec, job)
    attempts = [*row["attempts"], attempt]
    delay = (
        retry_delay(job, spec.retry_delays[min(len(attempts), len(spec.retry_delays)) - 1], spec.source)
        if not completed and key not in RETIRED_SCHEDULES
        else None
    )
    retry_at = max(at, instant(job.finished_at)) + timedelta(seconds=delay) if delay else None
    retry = (
        not completed
        and len(attempts) <= len(spec.retry_delays)
        and retry_at
        and retry_at < instant(saved.value["deadline"]) - timedelta(minutes=15)
    )
    replace_source(
        saved,
        key,
        {
            **row,
            "job": None,
            "attempts": attempts,
            "state": "complete" if completed else "retry" if retry else "failed",
            "success_job": job.id if completed else None,
            "retry_at": retry_at.isoformat() if retry else None,
        },
    )


def tick(scheduler):
    """Advance an extraordinary cycle, or finalize the common publication state."""
    state, at = scheduler.state, scheduler.clock()
    with state.sessions.begin() as db:
        lock_history(db)
        saved = current(db)
        if not saved or saved.value["state"] not in RUNNING:
            return False
        record = saved.value
        if record["state"] == "publishing":
            job = db.get(Job, record["analytics_job"]) if record["analytics_job"] else None
            if job and job.status in ACTIVE:
                return True
            if job and job.finished_at:
                outcome = (job.result or {}).get("outcome", "failed")
                result = job.result or {}
                retries = record.get("publication_retries", [])
                if job.status == "failed" and outcome != "blocked" and len(retries) < 2:
                    delay = 0 if (job.error or {}).get("interrupted") else 60 * (len(retries) + 1)
                    if at < instant(job.finished_at) + timedelta(seconds=delay):
                        return True
                    saved.value = {**record, "state": "running", "analytics_job": None,
                                   "publication_retries": [*retries, job.id], "matching_check": None}
                    return True
                saved.value = final_record({**record, "publication_diagnostics": {
                    "job": job.id, "status": job.status, "outcome": outcome,
                    "failed_sources": job.options.get("failed_sources", ()),
                    "missing_sources": result.get("missing_sources"),
                    "error": job.error, "execution": result.get("_execution") or (job.error or {}).get("execution"),
                }}, instant(job.finished_at), outcome)
                return False
            # A failed admission leaves the state running so it can be retried safely.
            saved.value = {**record, "state": "running"}
            record = saved.value
        if cycle_type(record) == "planned":
            return False
        occupied = set(db.scalars(select(Job.module).where(Job.module.in_(MARKETPLACE_DIAGNOSTICS), Job.status.in_(ACTIVE))))
        for key, row in record["sources"].items():
            if not row.get("job"):
                continue
            job = db.get(Job, row["job"])
            if job and job.status in ACTIVE:
                continue
            if job and job.finished_at:
                finish_source(saved, key, job, at)
            else:
                replace_source(saved, key, {**row, "state": "failed", "job": None})
            record = saved.value
        exclude_retired(saved, at)
        record = saved.value
        expired = at >= instant(record["deadline"]) - timedelta(minutes=15)
        if expired:
            for key, row in record["sources"].items():
                if row["state"] not in TERMINAL and not row.get("job"):
                    replace_source(saved, key, {**row, "state": "expired", "retry_at": None})
            record = saved.value
        # The original window is immutable, including after a process restart.
        window = instant(record["started_at"])
        chosen = []
        for key, row in record["sources"].items():
            if key in RETIRED_SCHEDULES or row.get("job"):
                continue
            if row["state"] in TERMINAL or any(
                row.get(name) and instant(row[name]) > at for name in ("not_before", "retry_at")
            ):
                continue
            spec = ALL_SCHEDULES[key]
            if spec.module in occupied:
                continue
            dates = row.get("period", period(spec, window))
            chosen.append((spec, row, dates))
            occupied.add(spec.module)
        record = saved.value
        if not chosen and not all(row["state"] in TERMINAL for row in record["sources"].values()):
            return True
        identifier = record["id"]
    for spec, row, dates in chosen:
        # Credential revisions may need initialization; never do it while holding the cycle write lock.
        context = context_for(state, spec)
        if not context:
            with state.sessions.begin() as db:
                lock_history(db)
                saved = db.get(Setting, record_key(identifier))
                if saved.value["sources"][spec.key] == row:
                    replace_source(saved, spec.key, {**row, "state": "unavailable"})
            continue
        # A closed month is immutable; verify its complete archive before reuse.
        if spec.key == "yandex-realization":
            with state.sessions() as db:
                reused = scheduler.manual_success(db, spec, context, window, dates)
            if reused:
                with state.sessions.begin() as db:
                    lock_history(db)
                    saved = db.get(Setting, record_key(identifier))
                    if saved.value["sources"][spec.key] == row:
                        replace_source(saved, spec.key, {**row, "state": "reused", "success_job": reused.id, "context": context})
                continue
        attempt_number = len(row["attempts"]) + 1
        job_id = uuid5(NAMESPACE_URL, f"kanzler/control/{identifier}/{spec.key}/{attempt_number}").hex

        def claim(db, job_id, spec=spec, row=row, context=context):
            saved = db.get(Setting, record_key(identifier), with_for_update=True)
            live = saved.value["sources"][spec.key]
            if saved.value["state"] != "running" or live != row:
                raise CatalogBusy("Контрольная операция уже изменена.")
            replace_source(
                saved,
                spec.key,
                {**live, "state": "running", "context": context, "job": job_id, "retry_at": None},
            )

        def terminal(db, job, spec=spec):
            saved = db.get(Setting, record_key(identifier), with_for_update=True)
            finish_source(saved, spec.key, job, scheduler.clock())
            scheduler.wake.set()

        try:
            enqueue(
                state,
                spec,
                {
                    "trigger": "control",
                    "_schedule": spec.key,
                    "control_cycle": identifier,
                    "control_deadline": record["deadline"],
                },
                dates,
                identifier=job_id,
                claim=claim,
                on_terminal=terminal,
            )
        except CatalogBusy:
            continue
        except (BusinessError, HTTPException):
            with state.sessions.begin() as db:
                lock_history(db)
                saved = db.get(Setting, record_key(identifier), with_for_update=True)
                if saved.value["sources"][spec.key] == row:
                    replace_source(saved, spec.key, {**row, "state": "unavailable"})
    if chosen:
        return True
    return publish_ready(scheduler, record, at)


def publish_ready(scheduler, record, at):
    """A single durable claim for publication, after every frozen source terminates."""
    state, identifier = scheduler.state, record["id"]
    planned = cycle_type(record) == "planned"
    if not all(row["state"] in TERMINAL for row in record["sources"].values()):
        return True
    if (not planned and at.astimezone(ZONE).date().isoformat() != record["day"]) or (
        planned and at.astimezone(ZONE).date() > date.fromisoformat(record["day"]) + timedelta(days=1)
    ):
        with state.sessions.begin() as db:
            lock_history(db)
            saved = db.get(Setting, record_key(identifier), with_for_update=True)
            saved.value = final_record(saved.value, at, "expired")
        return False
    if not set(record["sources"]) & ANALYTICS_SCHEDULES.keys():
        with state.sessions.begin() as db:
            lock_history(db)
            saved = db.get(Setting, record_key(identifier))
            saved.value = final_record(saved.value, at, "not_required")
        return False
    if getattr(state, "master", None) and state.master.active_job():
        return True
    matching_job = state.matching.latest_job() if state.matching else None
    if matching_job and matching_job.get("status") in ACTIVE:
        return True
    with state.sessions() as db:
        if db.scalar(select(Job.id).where(Job.module.in_(MARKETPLACE_DIAGNOSTICS), Job.status.in_(ACTIVE)).limit(1)):
            return True
    if state.matching and state.settings.master_auto and not record.get("matching_check"):
        checked = state.matching.check("automatic")
        if checked["state"] == "busy":
            return True
        with state.sessions.begin() as db:
            lock_history(db)
            saved = db.get(Setting, record_key(identifier))
            saved.value = {**saved.value, "matching_check": checked}
        if checked["state"] == "queued":
            return True
    retained = retained_sources(record)
    failed = [key for key, row in retained.items() if row["state"] not in {"complete", "reused"}]

    def claim_build(db, job_id):
        saved = db.get(Setting, record_key(identifier), with_for_update=True)
        if saved.value["state"] != "running" or not all(row["state"] in TERMINAL for row in saved.value["sources"].values()):
            raise CatalogBusy("Контрольная публикация уже запущена.")
        if db.scalar(select(Job.id).where(Job.module.in_(MARKETPLACE_DIAGNOSTICS), Job.status.in_(ACTIVE)).limit(1)):
            raise CatalogBusy("Получение данных еще не завершено.")
        build = db.get(Job, job_id)
        for key, retained_job in build.options.get("control_jobs", {}).items():
            source = saved.value["sources"][key]
            if source["state"] in SUCCESS and not retained_job:
                replace_source(saved, key, {**source, "state": "failed", "diagnostic": "invalid_archive"})
        saved.value = {**saved.value, "state": "publishing", "analytics_job": job_id}

    try:
        state.marketplace_analytics.submit(
            today=date.fromisoformat(record["day"]),
            trigger="automatic" if planned else "control",
            batch=identifier,
            cycle_sources=sorted(retained),
            failed_sources=failed,
            control_jobs={key: row.get("success_job") for key, row in retained.items()},
            cycle_state={key: {"state": "completed" if row["state"] in SUCCESS else row["state"],
                               "last_success_job": row.get("success_job")} for key, row in retained.items()} if planned else None,
            identifier=uuid5(NAMESPACE_URL, f"kanzler/control/{identifier}/analytics"
                             + (f"/{len(record['publication_retries'])}" if record.get("publication_retries") else "")).hex,
            control_claim=claim_build,
        )
    except BusinessError:
        return True
    return True
