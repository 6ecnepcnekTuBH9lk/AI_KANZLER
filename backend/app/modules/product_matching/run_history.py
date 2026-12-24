"""Read old and current runs without replaying matching or deriving past totals from today's register."""

import json
from datetime import UTC

from app.shared.journals import hidden, started_at
from app.shared.models import PRODUCT_MATCHING_MODULE, Job
from sqlalchemy import select


def records(request, db):
    matching = request.app.state.matching
    runs = {row["id"]: row for row in matching.registry.runs()} if matching else {}
    removed = set(db.scalars(hidden("matching")))
    for job in db.scalars(select(Job).where(Job.module == PRODUCT_MATCHING_MODULE)):
        runs.pop(job.id, None)
        if job.id in removed:
            continue
        result = job.result or (job.error or {}).get("details") or {}
        yield {
            "id": job.id,
            "started_at": started_at(job),
            "created_at": job.created_at.replace(tzinfo=job.created_at.tzinfo or UTC).isoformat(),
            "finished_at": job.finished_at.replace(tzinfo=job.finished_at.tzinfo or UTC).isoformat()
            if job.finished_at
            else None,
            "trigger": job.options.get("trigger"),
            "status": job.status,
            "outcome": result.get("outcome"),
            "message": job.message,
            "variants": result.get("variants"),
            "breakdown": result.get("breakdown"),
            "unavailable": result.get("unavailable", []),
        }
    # Legacy inline execution had only a register entry with a publication time.
    for key, run in runs.items():
        if key in removed:
            continue
        summary = json.loads(run["summary"])
        failed = summary.get("unavailable", [])
        yield {
            "id": key,
            "finished_at": run["created"],
            "status": "completed",
            "outcome": "partial" if failed else "complete",
            "unavailable": failed,
            "breakdown": summary.get("breakdown"),
        }
