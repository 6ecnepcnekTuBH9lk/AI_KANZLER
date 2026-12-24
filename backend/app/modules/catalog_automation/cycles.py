"""Compact audit history for scheduled daily cycles."""

from datetime import date, datetime, time, timedelta

from app.shared.models import MASTER_DATA_MODULE, PRODUCT_MATCHING_MODULE, Job, Setting
from sqlalchemy import select

from .service import ZONE, instant, slot_day


def cycle_key(day):
    return f"marketplace_cycle:{day}"


def record_cycle(db, build):
    options = build.options
    if options.get("trigger") != "automatic":
        return
    day = date.fromisoformat(options["today"])
    since = instant(datetime.combine(day, time.min, ZONE))
    until = since + timedelta(days=1)
    jobs = list(
        db.scalars(
            select(Job)
            .where(
                Job.options["_slot"].as_string() >= since.isoformat(),
                Job.options["_slot"].as_string() < until.isoformat(),
            )
            .order_by(Job.created_at, Job.id)
        )
    )
    attempts = []
    for job in jobs:
        if slot_day(job.options.get("_slot")) != day:
            continue
        result = job.result or {}
        source = next(iter(result.get("sources", ())), {})
        attempts.append(
            {
                "job": job.id,
                "source": job.options.get("_schedule"),
                "created": instant(job.created_at).isoformat(),
                "slot": job.options["_slot"],
                "slot_to_submission_seconds": max(
                    0, (instant(job.created_at) - instant(job.options["_slot"])).total_seconds()
                ),
                "finished": instant(job.finished_at).isoformat() if job.finished_at else None,
                "status": job.status,
                "outcome": result.get("outcome"),
                "completeness": source.get("completeness"),
                "diagnostic": (source.get("diagnostic") or {}).get("code"),
                "bytes": source.get("bytes", 0),
                "period": source.get("period"),
                "execution": result.get("_execution") or (job.error or {}).get("execution"),
            }
        )
    states = options.get("cycle_state", {})
    for key, state in states.items():
        source_attempts = [row for row in attempts if row["source"] == key]
        count = len(source_attempts)
        state = dict(
            state,
            attempts=count,
            retries=max(0, count - 1),
            first_slot_delay_seconds=source_attempts[0]["slot_to_submission_seconds"]
            if source_attempts
            else None,
            reused=state.get("state") == "completed"
            and not any(row["job"] == state.get("last_success_job") for row in source_attempts),
        )
        states = {**states, key: state}
    auxiliary = []
    for job in db.scalars(
        select(Job)
        .where(
            Job.module.in_((MASTER_DATA_MODULE, PRODUCT_MATCHING_MODULE)),
            Job.created_at >= since,
            Job.created_at < until,
        )
        .order_by(Job.created_at)
    ):
        result = job.result or {}
        auxiliary.append(
            {
                "job": job.id,
                "module": job.module,
                "status": job.status,
                "outcome": result.get("outcome"),
                "version": result.get("version"),
                "variants": result.get("variants"),
                "finished": instant(job.finished_at).isoformat() if job.finished_at else None,
                "execution": result.get("_execution"),
            }
        )
    report = {
        "cycle": str(day),
        "batch": options.get("batch"),
        "started": attempts[0]["created"] if attempts else None,
        "finished": instant(build.finished_at).isoformat(),
        "sources": states,
        "attempts": attempts,
        "expected": len(states),
        "completed": sum(s.get("state") == "completed" for s in states.values()),
        "failed_or_unavailable": sum(s.get("state") in {"failed", "unavailable"} for s in states.values()),
        "skipped": sum(s["attempts"] == 0 and not s["reused"] for s in states.values()),
        "reused": sum(s.get("reused", False) for s in states.values()),
        "attempts_without_telemetry": sum(not s["execution"] for s in attempts),
        "http_attempts": sum((s["execution"] or {}).get("http_attempts", 0) for s in attempts),
        "queue_wait_seconds": sum((s["execution"] or {}).get("queue_wait_seconds", 0) for s in attempts),
        "quota_wait_seconds": sum((s["execution"] or {}).get("quota_wait_seconds", 0) for s in attempts),
        "bytes": sum(s["bytes"] or 0 for s in attempts),
        "master_matching": auxiliary,
        "publication": {
            "job": build.id,
            "status": build.status,
            "error": build.error,
            **(build.result or {}),
        },
    }
    key = cycle_key(day)
    saved = db.get(Setting, key)
    if saved:
        history = saved.value.get("publication_attempts", [])
        report["publication_attempts"] = [*history, report["publication"]]
        saved.value = report
    else:
        report["publication_attempts"] = [report["publication"]]
        db.add(Setting(key=key, value=report))
