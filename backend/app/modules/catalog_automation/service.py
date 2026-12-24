"""Daily catalog scheduling on the platform's job queue."""

import json
import logging
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from hashlib import file_digest
from math import isfinite
from threading import Event, Thread
from uuid import NAMESPACE_URL, uuid5
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.core.exceptions import BusinessError
from app.core.jobs import CatalogBusy, lock_history
from app.modules.lamoda_diagnostics import router as lamoda
from app.modules.ozon_diagnostics import router as ozon
from app.modules.product_matching.sources import MODULES, catalog_sources
from app.modules.wildberries_diagnostics import router as wb
from app.modules.yandex_market_diagnostics import router as yandex
from app.shared.export_names import MOSCOW
from app.shared.marketplaces.yandex_market.sources import REPORTS as YANDEX_REPORTS
from app.shared.models import (
    LAMODA_DIAGNOSTIC_MODULE,
    MARKETPLACE_DIAGNOSTICS,
    OZON_DIAGNOSTIC_MODULE,
    WB_DIAGNOSTIC_MODULE,
    YANDEX_MARKET_DIAGNOSTIC_MODULE,
    Job,
    Setting,
    now,
)
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

TIMEZONE = "Europe/Moscow"
try:
    ZONE = ZoneInfo(TIMEZONE)
except ZoneInfoNotFoundError:
    # Windows may have no IANA database. Use the platform's current Moscow rule.
    ZONE = MOSCOW

WINDOW = time(3, 30)
DAY = timedelta(days=1)
POLL_SECONDS = 30
RETRIES = (1800, 3600)
SETTINGS_KEY = "marketplace_catalog_schedules"
START_TIMES_KEY = "marketplace_catalog_start_times"
ACTIVE = ("queued", "running")
log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Schedule:
    key: str
    module: str
    flag: str
    model: str = ""
    source: str = "products"
    start_at: time = WINDOW
    retry_delays: tuple[int, ...] = RETRIES
    parent: str = ""
    label: str = ""
    dated: bool = False

    @property
    def connector(self):
        return self.parent or self.key

    @property
    def marketplace(self):
        return "lamoda" if self.model else self.connector


SCHEDULES = {
    row.key: row
    for row in (
        Schedule("wb", WB_DIAGNOSTIC_MODULE, "wb_diagnostics"),
        Schedule("ozon", OZON_DIAGNOSTIC_MODULE, "ozon_diagnostics"),
        Schedule("yandex", YANDEX_MARKET_DIAGNOSTIC_MODULE, "yandex_market_diagnostics"),
        Schedule("lamoda-fbo", LAMODA_DIAGNOSTIC_MODULE, "lamoda_diagnostics", "fbo"),
        Schedule("lamoda-fbs", LAMODA_DIAGNOSTIC_MODULE, "lamoda_diagnostics", "fbs"),
    )
}
ANALYTICS_SOURCES = {
    "wb": (
        wb.LABELS,
        wb.DATED,
        ("orders", "sales", "prices", "stocks_wb", "stocks_seller", "finance", "settlement", "sales_funnel"),
    ),
    "ozon": (
        ozon.LABELS,
        ozon.DATED,
        (
            "fbo",
            "fbs",
            "returns",
            "prices",
            "stocks",
            "stocks_seller",
            "finance",
            "realization_daily",
        ),
    ),
    "yandex": (
        yandex.LABELS,
        yandex.DATED,
        (
            "orders",
            "returns",
            "prices",
            "stocks_market",
            "stocks_seller",
            "services",
            "payments",
            "realization",
            "analytics",
            "boost",
            "orders_report",
            "promos",
            "movement",
            "turnover",
        ),
    ),
    "lamoda-fbo": (
        lamoda.LABELS,
        lamoda.DATED,
        (
            "orders",
            "order_statuses",
            "prices",
            "minimum_prices",
            "stocks_market",
            "stock_summary",
            "blocked_stocks",
            "fbo_shipments",
        ),
    ),
    "lamoda-fbs": (
        lamoda.LABELS,
        lamoda.DATED,
        (
            "orders",
            "order_statuses",
            "returns",
            "prices",
            "minimum_prices",
            "stocks_seller",
            "fbs_warehouses",
            "fbs_transport",
            "fbs_pickups",
        ),
    ),
}
ANALYTICS_SCHEDULES = {
    f"{key}-{source}": Schedule(
        f"{key}-{source}",
        SCHEDULES[key].module,
        SCHEDULES[key].flag,
        SCHEDULES[key].model,
        source=source,
        parent=key,
        label=labels[source],
        dated=source in dated,
    )
    for key, (labels, dated, sources) in ANALYTICS_SOURCES.items()
    for source in sources
}


def priority(spec):
    if spec.source in {"orders", "sales", "fbo", "fbs", "returns", "order_statuses", "orders_report"}:
        return 1
    if spec.source in {"finance", "settlement", "payments", "services", "realization", "realization_daily"}:
        return 2
    if spec.source.startswith("stocks") or spec.source in {
        "prices",
        "minimum_prices",
        "stock_summary",
        "blocked_stocks",
    }:
        return 3
    return 4


ALL_SCHEDULES = {
    **SCHEDULES,
    **{spec.key: spec for spec in sorted(ANALYTICS_SCHEDULES.values(), key=priority)},
}
# Immutable old control cycles and historical result labels still refer to these keys.
RETIRED_SCHEDULES = {
    f"{parent}-{source}": Schedule(
        f"{parent}-{source}",
        SCHEDULES[parent].module,
        SCHEDULES[parent].flag,
        SCHEDULES[parent].model,
        source=source,
        parent=parent,
        label=labels[source],
        dated=source == "analytics",
    )
    for parent, source, labels in (
        ("ozon", "stocks_ozon", ozon.HISTORY_LABELS),
        ("ozon", "analytics", ozon.HISTORY_LABELS),
        ("lamoda-fbo", "promos", lamoda.HISTORY_LABELS),
        ("lamoda-fbs", "promos", lamoda.HISTORY_LABELS),
    )
}
HISTORY_SCHEDULES = {**ALL_SCHEDULES, **RETIRED_SCHEDULES}
BLOCKED_CONFIG = "Проверьте реквизиты и доступность источника в настройках подключения."
FAILED = "Полный ответ источника не получен. Подробности доступны в истории операций."
TEMPORARY_CODES = {
    "rate_limit",
    "rate_limited",
    "quota",
    "quota_exhausted",
    "network",
    "timeout",
    "server_error",
    "deadline",
    "time_budget",
    "time_limit",
    "transport",
    "pagination",
    "schema",
    "server",
    "analytics_rate_limit",
}
ACCESS_CODES = {"authentication", "permission", "subscription", "access_denied", "unauthorized", "forbidden"}


def instant(value):
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def windows(at, start_at=WINDOW):
    local = at.astimezone(ZONE)
    today = datetime.combine(local.date(), start_at, ZONE)
    upcoming = today if local < today else datetime.combine(local.date() + DAY, start_at, ZONE)
    current = datetime.combine(upcoming.date() - DAY, start_at, ZONE)
    return instant(current), instant(upcoming)


def slot_day(value):
    return instant(value).astimezone(ZONE).date() if value else None


def start_times(db):
    setting = db.get(Setting, START_TIMES_KEY)
    return setting.value if setting else {}


def start_time(spec, times):
    value = times.get(spec.marketplace)
    return time.fromisoformat(value) if value else spec.start_at


def pending_retry(row, current, at):
    value = row.get("retry_at")
    if value and row.get("slot"):
        slot = instant(row["slot"])
        if slot_day(slot) >= slot_day(current) and at < slot + DAY:
            return slot, instant(value)
    return None


def diagnostics_for(job, source_key):
    result = job.result or {}
    diagnostics = [result.get("diagnostic") or {}]
    for source in result.get("sources", ()):
        if source.get("source") == source_key:
            diagnostics.extend([source.get("diagnostic") or {}, *source.get("failed_scopes", ())])
    return [item for item in diagnostics if item]


def access_block(job, source_key):
    return any(
        row.get("http_status") in (401, 403) or row.get("code") in ACCESS_CODES
        for row in diagnostics_for(job, source_key)
    )


def retry_delay(job, default, source_key="products"):
    diagnostics = diagnostics_for(job, source_key)
    if not diagnostics:
        # A job interrupted by restart has no upstream response. A complete-looking
        # export rejected by the catalog validator needs inspection, not retries.
        return default if job.status == "failed" and not job.result else None
    delays = []
    for item in diagnostics:
        status = item.get("http_status")
        code = item.get("code")
        if code == "analytics_daily_quota" and job.finished_at:
            advertised = item.get("retry_after_seconds")
            delays.append(
                advertised
                if type(advertised) in (int, float) and isfinite(advertised) and advertised > 0
                else 86400
            )
            continue
        transient = status in (408, 420, 429) or (type(status) is int and status >= 500)
        transient = transient or (code in {"pagination", "schema"} and status in (None, 200))
        if not transient and (status is not None or code not in TEMPORARY_CODES):
            return None
        limits = item.get("rate_limit") or item.get("limits") or {}
        delays.append(
            max(
                (
                    v
                    for v in (item.get("retry_after_seconds"), limits.get("retry_after_seconds"))
                    if (type(v) is int or (type(v) is float and isfinite(v))) and v >= 0
                ),
                default=0,
            )
        )
    return max(default, *(min(delay, 86_400 * 365) for delay in delays))


def context_for(state, spec, *, create=True):
    connections = state.connections
    if not getattr(state.settings, spec.flag):
        return None
    if spec.connector == "wb":
        return (
            (connections.wb_job_options({}).get("_wb_revision") or "legacy")
            if connections.wb_token()
            else None
        )
    if spec.connector == "ozon":
        cred = connections.ozon_credentials(create=create)
        return cred.revision if cred else None
    if spec.connector == "yandex":
        cred = connections.yandex_market_credentials(create=create)
        return cred[1] if cred else None
    cred = connections.lamoda_credentials(create=create).get(spec.model)
    return cred.revision if cred else None


def same_context(spec, job, context):
    options = job.options
    if spec.connector == "wb":
        return (options.get("_wb_revision") or "legacy") == context
    if spec.model:
        return options.get("_revisions", {}).get(spec.model) == context
    return options.get("_key_revision") == context


def full_success(spec, job, context):
    if (
        job.status != "completed"
        or spec.source not in job.options.get("sources", ())
        or job.options.get("mode") != "full"
        or not same_context(spec, job, context)
        or (spec.connector == "yandex" and job.options.get("requested_campaign_ids"))
    ):
        return False
    result = job.result or {}
    if spec.parent:
        if spec.key == "ozon-analytics" and not job.options.get("analytics_daily"):
            return False
        if spec.key == "wb-finance" and job.options.get("finance_period") != "daily":
            return False
        return any(
            row.get("source") == spec.source
            and row.get("completeness") == "complete"
            and row.get("status") in {"ok", "empty"}
            and row.get("download")
            and (not spec.model or spec.model.upper() in row.get("models", ()))
            for row in result.get("sources", ())
        )
    versions = result.get("_catalog_versions", {})
    return (
        result.get("outcome") == "complete"
        and bool(versions)
        and (not spec.model or any(json.loads(scope)["model"] == spec.model.upper() for scope in versions))
    )


def period(spec, window, last_success=None):
    today = window.astimezone(ZONE).date()
    if spec.key == "yandex-realization":
        return {"report_month": yandex.last_month(today)}
    if spec.key in {"yandex-stocks_market", "yandex-turnover"}:
        return {
            "stocks_date" if spec.source == "stocks_market" else "turnover_date": (today - DAY).isoformat()
        }
    if not spec.dated:
        return {}
    # Re-read the complete agreed window so late status changes and corrections are included.
    days = 7 if spec.key == "wb-sales_funnel" else 14
    return {"start": (today - timedelta(days=days)).isoformat(), "end": (today - DAY).isoformat()}


def saved_analytical_result(spec, job, directory):
    from app.modules.marketplace_analytics.inputs import artifact_size, report_index

    if directory.resolve() != directory or not (directory / "manifest.json").is_file():
        return False
    source = next(row for row in job.result["sources"] if row["source"] == spec.source)
    name = f"{spec.source}.json"
    if spec.connector == "yandex" and spec.source in YANDEX_REPORTS:
        return bool(report_index(directory, spec.source, source))
    file = next((row for row in source.get("files", ()) if row.get("filename") == name), source)
    path = directory / name
    if not file.get("sha256") or not artifact_size(path, file.get("bytes")):
        return False
    try:
        with path.open("rb") as stream:
            return file_digest(stream, "sha256").hexdigest() == file["sha256"]
    except OSError:
        return False


def job_context(spec, options):
    if spec.connector == "wb":
        return options.get("_wb_revision") or "legacy"
    if spec.model:
        return options.get("_revisions", {}).get(spec.model)
    return options.get("_key_revision")


def enqueue(state, spec, origin, dates=None, **admission):
    options = {"kind": "download", "sources": [spec.source], "mode": "full", **origin}
    options.update(dates or {})
    if spec.connector == "wb":
        if spec.source in {"finance", "settlement"}:
            options["finance_period"] = "daily"
        return wb.submit_download(state, options, **admission)
    if spec.connector == "ozon":
        return ozon.submit(state, options, **admission)
    if spec.connector == "yandex":
        return yandex.submit(state, options, **admission)
    body = lamoda.DownloadRequest(sources=[spec.source], models=[spec.model], mode="full", **(dates or {}))
    return lamoda.submit(state, body, origin=origin, **admission)


class CatalogScheduler:
    def __init__(self, state, clock=now):
        self.state = state
        self.clock = clock
        self.stop = Event()
        self.wake = Event()
        self.thread = Thread(target=self.watch, name="catalog-automation", daemon=True)

    def startup(self):
        self.thread.start()

    def close(self):
        self.stop.set()
        self.wake.set()
        self.thread.join()

    def watch(self):
        while not self.stop.is_set():
            self.wake.clear()
            try:
                self.tick()
            except (SQLAlchemyError, sqlite3.Error, OSError, RuntimeError, BusinessError) as error:
                log.warning("Catalog automation check failed (%s)", type(error).__name__)
            self.wake.wait(POLL_SECONDS)

    def store_row(self, db, spec, row, setting=None):
        setting = setting if setting is not None else db.get(Setting, SETTINGS_KEY, with_for_update=True)
        if setting is None:
            db.add(Setting(key=SETTINGS_KEY, value={spec.key: row}))
        else:
            setting.value = {**setting.value, spec.key: row}

    def toggle(self, spec, enabled):
        self.toggle_many((spec,), enabled)
        return self.status(spec)

    def toggle_many(self, specs, enabled):
        checked = self.clock()
        with self.state.sessions.begin() as db:
            lock_history(db)
            setting = db.get(Setting, SETTINGS_KEY, with_for_update=True)
            saved = dict(setting.value) if setting else {}
            times = start_times(db)
            changed = False
            for spec in specs:
                row = saved.get(spec.key, {}).copy()
                if bool(row.get("enabled")) == enabled:
                    continue
                if row.get("state") == "completed" and row.get("slot"):
                    row.setdefault("completed_slot", row["slot"])
                row.update(enabled=enabled, updated_at=checked.isoformat(), retry_at=None, error=None)
                row.setdefault("created_at", checked.isoformat())
                if enabled:
                    row.update(
                        first_at=windows(checked, start_time(spec, times))[1].isoformat(),
                        blocked_context=None,
                    )
                    if not row.get("job"):
                        row.update(state="waiting", slot=None, attempts=0)
                else:
                    job = db.get(Job, row["job"]) if row.get("job") else None
                    if job and job.status == "queued":
                        job.status = "failed"
                        job.message = "Автоматический запуск отменен до начала получения."
                        job.finished_at = checked
                        row["job"] = None
                    if not row.get("job"):
                        row["state"] = "disabled"
                saved[spec.key] = row
                changed = True
            if changed and setting is None:
                db.add(Setting(key=SETTINGS_KEY, value=saved))
            elif changed:
                setting.value = saved
        self.wake.set()

    def change_time(self, marketplace, value):
        checked = self.clock()
        daily = time.fromisoformat(value)
        with self.state.sessions.begin() as db:
            lock_history(db)
            preferences = db.get(Setting, START_TIMES_KEY, with_for_update=True)
            times = preferences.value if preferences else {}
            if value == times.get(marketplace, WINDOW.strftime("%H:%M")):
                return
            updated = {**times, marketplace: value}
            if preferences:
                preferences.value = updated
            else:
                db.add(Setting(key=START_TIMES_KEY, value=updated))
            setting = db.get(Setting, SETTINGS_KEY, with_for_update=True)
            if setting:
                upcoming = windows(checked, daily)[1].isoformat()
                setting.value = {
                    key: {**row, "first_at": upcoming, "updated_at": checked.isoformat()}
                    if key in ALL_SCHEDULES
                    and ALL_SCHEDULES[key].marketplace == marketplace
                    and row.get("enabled")
                    else row
                    for key, row in setting.value.items()
                }
        self.wake.set()

    def status(self, spec):
        with self.state.sessions() as db:
            setting = db.get(Setting, SETTINGS_KEY)
            return self.status_payload(db, spec, setting.value if setting else {})

    def status_payload(self, db, spec, schedules, times=None):
        row = schedules.get(spec.key, {})
        job = db.get(Job, row["job"]) if row.get("job") else None
        operation = (
            {
                "id": job.id,
                "status": job.status,
                "progress": job.progress,
                "message": job.message,
                "created_at": instant(job.created_at).isoformat(),
                "finished_at": None,
            }
            if job and job.status in ACTIVE
            else None
        )
        at = self.clock()
        daily = start_time(spec, start_times(db) if times is None else times)
        current, upcoming = windows(at, daily)
        enabled = row.get("enabled", False)
        state = "running" if operation else row.get("state", "waiting") if enabled else "disabled"
        if enabled and not getattr(self.state.settings, spec.flag) and not operation:
            state = "unavailable"
        next_at = None
        if enabled and not (row.get("blocked_context") and row.get("blocked_access")):
            earliest = instant(row["first_at"]) if row.get("first_at") else current
            retry = pending_retry(row, current, at)
            if retry:
                next_at = retry[1].isoformat()
            else:
                last_day = slot_day(row.get("slot") or row.get("completed_slot"))
                due = (
                    upcoming
                    if (last_day and last_day >= slot_day(current)) or state == "unavailable"
                    else current
                )
                if last_day and slot_day(due) <= last_day:
                    due = instant(datetime.combine(last_day + DAY, daily, ZONE))
                next_at = max(due, earliest).isoformat()
            if row.get("deferred_until"):
                next_at = max(next_at, row["deferred_until"])
        return {
            "key": spec.key,
            "label": spec.label,
            "model": spec.model,
            "enabled": enabled,
            "state": state,
            "time_zone": TIMEZONE,
            "window": daily.strftime("%H:%M"),
            "last_check_at": row.get("last_check_at"),
            "last_attempt_at": row.get("last_attempt_at"),
            "last_success_at": row.get("last_success_at"),
            "last_success_job": row.get("last_success_job"),
            "next_at": next_at,
            "operation": operation,
            "error": row.get("error"),
        }

    def finish(self, db, spec, job, row=None):
        setting = db.get(Setting, SETTINGS_KEY, with_for_update=True)
        if not setting:
            return
        row = dict(row or setting.value.get(spec.key, {}))
        if row.get("job") != job.id:
            return
        ended = instant(job.finished_at)
        slot = instant(row["slot"])
        row.update(job=None, retry_at=None, deferred_until=None)
        if full_success(spec, job, row["context"]):
            row.update(
                state="completed",
                error=None,
                blocked_context=None,
                blocked_access=False,
                last_success_job=job.id,
                last_success_at=ended.isoformat(),
                completed_slot=row["slot"],
            )
        else:
            attempt = row["attempts"]
            delay = retry_delay(job, spec.retry_delays[min(attempt, len(spec.retry_delays)) - 1], spec.source)
            # Only a confirmed access restriction is persistent across daily slots.
            blocked = access_block(job, spec.source)
            row.update(blocked_context=row["context"] if blocked else None, blocked_access=blocked)
            retry_at = max(self.clock(), ended) + timedelta(seconds=delay) if delay else None
            if retry_at is not None and retry_at >= slot + DAY:
                row["deferred_until"] = retry_at.isoformat()
            if (
                row["enabled"]
                and attempt <= len(spec.retry_delays)
                and retry_at is not None
                and retry_at < slot + DAY
            ):
                row.update(state="retry", retry_at=retry_at.isoformat(), error=FAILED)
            else:
                row.update(state="failed", error=FAILED)
        self.store_row(db, spec, row, setting)
        from .control import current, cycle_type, sync_planned

        if (saved := current(db)) and cycle_type(saved.value) == "planned" and saved.value["state"] == "running":
            sync_planned(db, saved, self.clock())
        self.wake.set()

    def due(self, spec, at, *, planned_slot=None):
        with self.state.sessions.begin() as db:
            lock_history(db)
            setting = db.get(Setting, SETTINGS_KEY, with_for_update=True)
            row = setting.value.get(spec.key, {}).copy() if setting else {}
            if row.get("job"):
                job = db.get(Job, row["job"])
                if job and job.status not in ACTIVE and job.finished_at:
                    self.finish(db, spec, job, row)
                    return None
                if job:
                    return None
                row.update(job=None, state="failed", error=FAILED)
            if not row.get("enabled"):
                return None
            row["last_check_at"] = at.isoformat()
            self.store_row(db, spec, row, setting)
            if row.get("deferred_until") and instant(row["deferred_until"]) > at:
                return None
            current = planned_slot or windows(at, start_time(spec, start_times(db)))[0]
            if current > at or (planned_slot is not None and at >= current + DAY):
                return None
            if retry := pending_retry(row, current, at):
                return (row, retry[0]) if retry[1] <= at else None
            if planned_slot is None and instant(row["first_at"]) > at:
                return None
            # Old versions recorded a day evaluation for a blocked technical source.
            # Respect that already evaluated daily slot when upgrading during the same day.
            if (
                row.get("blocked_context")
                and not row.get("blocked_access")
                and row.get("state") == "failed"
                and slot_day(row.get("evaluated_slot")) == slot_day(current)
            ):
                return None
            completed_day = slot_day(row.get("completed_slot"))
            if completed_day and completed_day >= slot_day(current):
                return None
            previous_day = slot_day(row.get("slot"))
            if previous_day is None or previous_day < slot_day(current):
                return row, current
            if previous_day > slot_day(current):
                return None
            if (
                row.get("state") == "completed"
                or (row.get("state") == "failed" and not row.get("blocked_context"))
                or row.get("retry_at")
            ):
                return None
            return row, instant(row["slot"])

    def manual_success(self, db, spec, context, slot, dates=None):
        dates = dates or {}
        query = select(Job).where(
            Job.module == spec.module,
            Job.status == "completed",
            Job.options["kind"].as_string() == "download",
            Job.options["mode"].as_string() == "full",
        )
        fixed_dates = {"report_month", "stocks_date", "turnover_date"} & dates.keys()
        if fixed_dates:
            for name in fixed_dates:
                query = query.where(Job.options[name].as_string() == dates[name])
        else:
            boundary = instant(slot.astimezone(ZONE).replace(hour=0, minute=0)) if "start" in dates else slot
            query = query.where(Job.finished_at >= boundary)
        for job in db.scalars(query.order_by(Job.finished_at.desc())):
            if not full_success(spec, job, context):
                continue
            if spec.parent:
                if "start" in dates and (
                    job.options.get("start", "9999") > dates["start"]
                    or job.options.get("end", "") < dates["end"]
                ):
                    continue
                if any(
                    job.options.get(key) != value
                    for key, value in dates.items()
                    if key not in {"start", "end"}
                ):
                    continue
                raw = self.state.settings.data_dir.resolve() / "results" / job.id
                if saved_analytical_result(spec, job, raw):
                    return job
                continue
            if any(
                not spec.model or source.scope.model == spec.model.upper()
                for source in catalog_sources(
                    MODULES[spec.module],
                    job.result,
                    job.options,
                    (self.state.settings.data_dir / "results").resolve() / job.id,
                )
            ):
                return job
        return None

    def update_current(self, spec, previous, **changes):
        with self.state.sessions.begin() as db:
            lock_history(db)
            setting = db.get(Setting, SETTINGS_KEY, with_for_update=True)
            row = setting.value.get(spec.key, {}) if setting else {}
            if row != previous:
                raise CatalogBusy("Расписание уже изменилось.")
            self.store_row(db, spec, {**row, **changes}, setting)

    def tick(self):
        from .control import (
            TERMINAL,
            claim_planned,
            current,
            planned_cycle,
            publish_ready,
            sync_planned,
        )
        from .control import (
            tick as control_tick,
        )

        if control_tick(self):
            return
        at = self.clock()
        plan = planned_cycle(self, at)
        if not plan:
            from .control import cycle_type, enabled_rows
            from .retention import rotate_after_publication

            with self.state.sessions() as db:
                saved = current(db)
                rotate = saved and cycle_type(saved.value) == "planned" and saved.value.get("publication_outcome") == "complete" and enabled_rows(db)
            if rotate and getattr(self.state, "marketplace_analytics", None):
                rotate_after_publication(self.state)
            return
        with self.state.sessions() as db:
            occupied = set(db.scalars(select(Job.module).where(Job.module.in_(MARKETPLACE_DIAGNOSTICS), Job.status.in_(ACTIVE))))
        for key, spec in ALL_SCHEDULES.items():
            source = plan["sources"].get(key)
            if not source or source["state"] in TERMINAL:
                continue
            due = self.due(spec, at, planned_slot=instant(source["slot"]))
            if due is None or spec.module in occupied:
                continue
            row, window = due
            slot = window.isoformat()
            dates = source["period"]
            try:
                context = context_for(self.state, spec)
                if not context:
                    self.update_current(
                        spec, row, evaluated_slot=slot, state="unavailable", error=BLOCKED_CONFIG
                    )
                    continue
                with self.state.sessions() as db:
                    manual = self.manual_success(db, spec, context, window, dates)
                if manual:
                    self.update_current(
                        spec,
                        row,
                        slot=slot,
                        state="completed",
                        retry_at=None,
                        error=None,
                        blocked_context=None,
                        last_success_at=instant(manual.finished_at).isoformat(),
                        last_success_job=manual.id,
                        completed_slot=slot,
                    )
                    continue
                if row.get("blocked_context") == context and row.get("blocked_access"):
                    self.update_current(spec, row, evaluated_slot=slot, state="failed")
                    continue
                attempt = (
                    row.get("attempts", 0) + 1
                    if (slot_day(row.get("slot")) == slot_day(slot) and row.get("context") == context)
                    else 1
                )
                identifier = uuid5(
                    NAMESPACE_URL, f"kanzler/catalog/{spec.key}/{context}/{slot}/{attempt}"
                ).hex

                def claim(
                    db,
                    job_id,
                    spec=spec,
                    previous=row,
                    attempt=attempt,
                    context=context,
                    slot=slot,
                    window=window,
                    dates=dates,
                ):
                    setting = db.get(Setting, SETTINGS_KEY, with_for_update=True)
                    current = setting.value.get(spec.key, {}) if setting else {}
                    if (
                        not current.get("enabled")
                        or current.get("updated_at") != previous.get("updated_at")
                        or current.get("first_at") != previous.get("first_at")
                        or current.get("job")
                    ):
                        raise CatalogBusy("Расписание уже изменилось.")
                    if slot_day(current.get("slot")) == slot_day(slot) and (
                        current.get("state") == "completed"
                        or (current.get("context") == context and current.get("attempts", 0) >= attempt)
                    ):
                        raise CatalogBusy("Попытка уже учтена.")
                    if self.manual_success(db, spec, context, window, dates):
                        raise CatalogBusy("Полный ответ уже получен.")
                    self.store_row(
                        db,
                        spec,
                        {
                            **current,
                            "slot": slot,
                            "context": context,
                            "attempts": attempt,
                            "job": job_id,
                            "last_attempt_at": at.isoformat(),
                            "state": "running",
                            "blocked_context": None,
                            "retry_at": None,
                            "error": None,
                        },
                        setting,
                    )
                    claim_planned(db, plan["id"], spec.key, job_id, context)

                enqueue(
                    self.state,
                    spec,
                    {"trigger": "automatic", "_schedule": spec.key, "_slot": slot, "control_cycle": plan["id"]},
                    dates=dates,
                    identifier=identifier,
                    claim=claim,
                    on_terminal=lambda db, job, spec=spec: self.finish(db, spec, job),
                )
                occupied.add(spec.module)
            except BusinessError:
                continue
            except HTTPException:
                try:
                    self.update_current(
                        spec, row, evaluated_slot=slot, state="unavailable", error=BLOCKED_CONFIG
                    )
                except CatalogBusy:
                    continue
        with self.state.sessions.begin() as db:
            lock_history(db)
            saved = current(db)
            if not saved or saved.value["id"] != plan["id"] or saved.value["state"] != "running":
                return
            sync_planned(db, saved, at)
            plan = saved.value
        if all(source["state"] in TERMINAL for source in plan["sources"].values()):
            publish_ready(self, plan, at)
