"""Read-only progress and history-based estimates for the control dashboard."""

from datetime import date, timedelta
from statistics import median
from time import monotonic

from app.core.telemetry import snapshot
from app.shared.models import MARKETPLACE_ANALYTICS_MODULE, Job, Setting
from sqlalchemy import select

from .service import (
    ACTIVE,
    ALL_SCHEDULES,
    ANALYTICS_SCHEDULES,
    HISTORY_SCHEDULES,
    context_for,
    full_success,
    instant,
    job_context,
    period,
)

TERMINAL = {"complete", "reused", "failed", "unavailable", "expired", "excluded"}


def source_info(key):
    spec = HISTORY_SCHEDULES.get(key)
    if spec is None:
        return None
    return {
        "marketplace": spec.marketplace,
        "label": "Каталог товаров" if spec.source == "products" else spec.label,
        "model": spec.model,
    }


def comparable(options, dates):
    if options.get("mode") != "full" or options.get("requested_campaign_ids"):
        return False
    if "start" in dates:
        try:
            return (date.fromisoformat(options["end"]) - date.fromisoformat(options["start"])) == (
                date.fromisoformat(dates["end"]) - date.fromisoformat(dates["start"])
            )
        except (KeyError, TypeError, ValueError):
            return False
    return all(options.get(key) for key in dates)


def duration(job):
    execution = (job.result or {}).get("_execution", {})
    started = execution.get("started_at")
    # Older diagnostic manifests also record their own actual start.
    started = started or (job.result or {}).get("started_at")
    if not started or not job.finished_at:
        return None
    seconds = (instant(job.finished_at) - instant(started)).total_seconds()
    return seconds if seconds > 0 else None


def history_estimates(scheduler, db, cycle, at):
    # A bounded history read is shared by consecutive status polls.
    cache = getattr(scheduler, "_control_estimates", None)
    if cache and cache[0] == cycle["id"] and monotonic() - cache[1] < 60:
        return cache[2], cache[3], cache[4]
    window = instant(cycle.get("scheduled_at") or cycle["started_at"])
    specs = {key: ALL_SCHEDULES[key] for key in cycle["sources"] if key in ALL_SCHEDULES}
    samples = {key: [] for key in specs}
    contexts = {}
    for spec in specs.values():
        if spec.connector not in contexts:
            contexts[spec.connector] = context_for(scheduler.state, spec, create=False)
    builds = []
    build_starts = {}
    modules = {spec.module for spec in specs.values()} | {MARKETPLACE_ANALYTICS_MODULE}
    query = (
        select(Job)
        .where(
            Job.module.in_(modules),
            Job.status == "completed",
            Job.finished_at >= at - timedelta(days=60),
        )
        .order_by(Job.finished_at.desc())
        .limit(1200)
    )
    for job in db.scalars(query):
        seconds = duration(job)
        if seconds is None:
            continue
        options = job.options
        if job.module == MARKETPLACE_ANALYTICS_MODULE:
            if (
                (job.result or {}).get("outcome") == "complete"
                and options.get("trigger") in {"automatic", "control", "control_rebuild"}
                and set(options.get("cycle_sources", ())) >= specs.keys()
            ):
                builds.append(seconds)
                build_starts[job.id] = instant(job.created_at)
            continue
        if len(options.get("sources", ())) != 1:
            continue
        for key, spec in specs.items():
            if spec.module != job.module or spec.source not in options["sources"] or len(samples[key]) >= 12:
                continue
            if spec.model and [model.lower() for model in options.get("models", ())] != [spec.model]:
                continue
            if spec.key in {"wb-finance", "wb-settlement"} and options.get("finance_period") != "daily":
                continue
            context = job_context(spec, options)
            if (
                context
                and context == contexts[spec.connector]
                and comparable(options, period(spec, window))
                and full_success(spec, job, context)
            ):
                samples[key].append(seconds)
    # Source jobs can be removed independently of the cycle's technical history.
    if any(len(values) < 2 for values in samples.values()):
        for saved in db.scalars(select(Setting).where(Setting.key.like("marketplace_control:%")).order_by(
            Setting.value["started_at"].as_string().desc()
        ).limit(32)):
            previous = saved.value
            for key, spec in specs.items():
                row = previous.get("sources", {}).get(key, {})
                if len(samples[key]) >= 2 or row.get("context") != contexts[spec.connector] or row.get("state") != "complete":
                    continue
                dates = row.get("period") or period(spec, instant(previous["started_at"]))
                if not comparable({"mode": "full", **dates}, period(spec, window)):
                    continue
                for attempt in row.get("attempts", ()):
                    started = (attempt.get("execution") or {}).get("started_at")
                    if attempt.get("status") == "completed" and attempt.get("completeness") == "complete" and started and attempt.get("finished_at"):
                        seconds = (instant(attempt["finished_at"]) - instant(started)).total_seconds()
                        if seconds > 0 and not db.get(Job, attempt["id"]):
                            samples[key].append(seconds)
    estimates = {key: median(values) for key, values in samples.items() if len(values) >= 2}
    # The closed monthly report is explicitly reusable by the existing scheduler.
    # Verify at most once per cycle, rather than re-reading archives on every poll.
    reuse = getattr(scheduler, "_control_reuse_estimate", None)
    if "yandex-realization" in specs and cycle["sources"]["yandex-realization"]["state"] not in TERMINAL:
        if not reuse or reuse[0] != cycle["id"]:
            spec = specs["yandex-realization"]
            context = contexts[spec.connector]
            started = monotonic()
            reused = context and scheduler.manual_success(db, spec, context, window, period(spec, window))
            reuse = (cycle["id"], max(1, monotonic() - started) if reused else None)
            scheduler._control_reuse_estimate = reuse
        if reuse[1] is not None:
            estimates["yandex-realization"] = reuse[1]
    build = median(builds[:12]) if len(builds) >= 2 else None
    preparation_samples = []
    if build_starts:
        records = db.scalars(
            select(Setting)
            .where(Setting.key.like("marketplace_control:%"))
            .order_by(Setting.value["started_at"].as_string().desc())
            .limit(32)
        )
        for record in records:
            previous = record.value
            started = build_starts.get(previous.get("analytics_job"))
            if (
                not started
                or previous.get("publication_outcome") != "complete"
                or set(previous.get("sources", ())) != specs.keys()
            ):
                continue
            if last := last_attempt_finished(previous):
                preparation_samples.append(max(0, (started - last).total_seconds()))
    preparation = median(preparation_samples) if len(preparation_samples) >= 2 else 0
    scheduler._control_estimates = (cycle["id"], monotonic(), estimates, build, preparation)
    return estimates, build, preparation


def last_attempt_finished(cycle):
    return max(
        (
            instant(attempt["finished_at"])
            for row in cycle["sources"].values()
            for attempt in row.get("attempts", ())
            if attempt.get("finished_at")
        ),
        default=None,
    )


def future_wait(row, at):
    dates = [instant(row[name]) for name in ("not_before", "retry_at") if row.get(name)]
    return max(0, (max(dates) - at).total_seconds()) if dates else 0


def remaining_estimate(cycle, at, estimates, build, live, active_key=None, preparation=0):
    if build is None:
        return None
    if cycle["state"] == "publishing":
        elapsed = max(0, (at - instant(live["started_at"])).total_seconds()) if live.get("started_at") else 0
        return build - elapsed if elapsed < build else None
    active = {active_key: live} if active_key else live
    queues = {}
    for key, row in cycle["sources"].items():
        if key not in ALL_SCHEDULES or row["state"] in TERMINAL:
            continue
        estimate = estimates.get(key)
        if estimate is None:
            return None
        lane = queues.setdefault(ALL_SCHEDULES[key].marketplace, {"remaining": 0, "pending": []})
        if key in active:
            progress = active[key]
            elapsed = (
                max(0, (at - instant(progress["started_at"])).total_seconds()) if progress.get("started_at") else 0
            )
            waiting = (
                max(0, (instant(progress["wait_until"]) - at).total_seconds()) if progress.get("wait_until") else 0
            )
            if elapsed >= estimate:
                return None
            lane["remaining"] += max(waiting, estimate - elapsed)
        else:
            lane["pending"].append((future_wait(row, at), estimate))
    # Deferred tasks may be skipped within a lane, but no lane delays another one.
    for lane in queues.values():
        pending = lane["pending"]
        while pending:
            index = next((i for i, (delay, _) in enumerate(pending) if delay <= lane["remaining"]), None)
            if index is None:
                lane["remaining"] = min(delay for delay, _ in pending)
                continue
            _, estimate = pending.pop(index)
            lane["remaining"] += estimate
    total = max((lane["remaining"] for lane in queues.values()), default=0)
    if not active and total == 0 and (last := last_attempt_finished(cycle)):
        preparation = max(0, preparation - max(0, (at - last).total_seconds()))
    return total + preparation + build


def dashboard(scheduler, db, cycle, at):
    if not cycle:
        return {}
    result = {"source_info": {key: source_info(key) for key in cycle["sources"]}}
    if cycle["state"] not in {"running", "publishing"}:
        return result
    active = {}
    for key, row in cycle["sources"].items():
        job = db.get(Job, row["job"]) if row.get("job") else None
        if job and job.status in ACTIVE:
            active[key] = {"key": key, "state": job.status, **snapshot(job.id)}
    result["current_sources"] = list(active.values())
    if active:
        result["current_source"] = next(iter(active.values()))  # compatibility with earlier clients
    waiting = {}
    occupied = {ALL_SCHEDULES[key].marketplace for key in active if key in ALL_SCHEDULES}
    for key, row in cycle["sources"].items():
        if key not in ALL_SCHEDULES or row["state"] in TERMINAL or ALL_SCHEDULES[key].marketplace in occupied:
            continue
        lane = ALL_SCHEDULES[key].marketplace
        delay = future_wait(row, at)
        if lane not in waiting or delay < waiting[lane][0]:
            reason = "waiting"
            if row.get("retry_at"):
                reason = "retry"
            elif delay:
                reason = "schedule" if row.get("slot") == row.get("not_before") else "quota"
            waiting[lane] = (delay, {"key": key, "reason": reason,
                                     "retry_at": (at + timedelta(seconds=delay)).isoformat() if delay else None})
    result["waiting_sources"] = [entry[1] for entry in waiting.values()]
    if waiting and not active:
        delay, row = min(waiting.values(), key=lambda entry: entry[0])
        if delay:
            result["retry_at"] = row["retry_at"]
            result["retry_reason"] = row["reason"]
    estimates, build, preparation = history_estimates(scheduler, db, cycle, at)
    if cycle.get("type") == "planned" and not set(cycle["sources"]) & ANALYTICS_SCHEDULES.keys():
        build, preparation = 0, 0
    live = snapshot(cycle["analytics_job"]) if cycle.get("analytics_job") and cycle["state"] == "publishing" else active
    remaining = remaining_estimate(cycle, at, estimates, build, live, preparation=preparation)
    if (
        remaining is not None
        and remaining > 0
        and at + timedelta(seconds=remaining) < instant(cycle["next_regular"])
    ):
        result["estimated_finish_at"] = (at + timedelta(seconds=remaining)).isoformat()
    return result
