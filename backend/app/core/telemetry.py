from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime, timedelta
from threading import Lock

CURRENT = ContextVar("job_telemetry", default=None)


def attempted():
    if (stats := CURRENT.get()) is not None:
        stats["http_attempts"] += 1


def responded(status):
    if (stats := CURRENT.get()) is not None:
        key = str(status)
        stats["http_statuses"][key] = stats["http_statuses"].get(key, 0) + 1


def waited(seconds, *, quota):
    if (stats := CURRENT.get()) is not None:
        key = "quota_wait_seconds" if quota else "retry_wait_seconds"
        stats[key] += max(0, seconds)


def attach(result, options):
    if options.get("trigger") in {"automatic", "control"} and (stats := execution_snapshot()) is not None:
        result.setdefault("_execution", stats)


def execution_snapshot():
    stats = CURRENT.get()
    if stats is None:
        return None
    live = snapshot(LIVE_JOB.get())
    return {**stats, "http_statuses": dict(stats["http_statuses"]), **{
        name: live[name] for name in ("records", "pages") if live.get(name) is not None
    }}


# Live progress is scoped to a JobExecutor operation, never to an API account.
LIVE_JOB = ContextVar("live_job", default=None)
_live = {}
_lock = Lock()


@contextmanager
def track(identifier):
    token = LIVE_JOB.set(identifier)
    with _lock:
        _live[identifier] = {"started_at": datetime.now(UTC).isoformat()}
    try:
        yield
    finally:
        with _lock:
            _live.pop(identifier, None)
        LIVE_JOB.reset(token)


def snapshot(identifier):
    with _lock:
        return dict(_live.get(identifier, {}))


def counters(*, records, pages=None):
    with _lock:
        if (live := _live.get(LIVE_JOB.get())) is not None:
            live.update(records=records, pages=pages)


@contextmanager
def waiting(seconds):
    identifier = LIVE_JOB.get()
    with _lock:
        if (live := _live.get(identifier)) is not None:
            live["wait_until"] = (datetime.now(UTC) + timedelta(seconds=max(0, seconds))).isoformat()
    try:
        yield
    finally:
        with _lock:
            if (live := _live.get(identifier)) is not None:
                live.pop("wait_until", None)
