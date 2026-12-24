"""Safe retention of automatic exports; job records and manifests are never removed."""

import json
import sqlite3
from collections import defaultdict
from contextlib import closing
from datetime import UTC
from hashlib import file_digest
from pathlib import Path
from uuid import UUID

from app.core.jobs import lock_history
from app.modules.marketplace_analytics.storage import published
from app.shared.models import (
    MARKETPLACE_ANALYTICS_MODULE,
    MARKETPLACE_DIAGNOSTICS,
    PRODUCT_MATCHING_MODULE,
    Job,
)
from sqlalchemy import select

from .service import ALL_SCHEDULES, slot_day


def safe_directory(root, identifier):
    try:
        directory = root / identifier
        if UUID(identifier).hex == identifier and directory.resolve() == directory and directory.is_dir():
            return directory
    except (ValueError, OSError):
        pass
    return None


def files_for(directory):
    return [path for path in sorted(directory.iterdir()) if path.is_file() and path.resolve() == path]


def verified(directory, source):
    if not source.get("sha256") and not source.get("files"):
        return False
    entries = source.get("files") or [{"filename": f"{source['source']}.json", **source}]
    manifest = directory / "manifest.json"
    if not manifest.is_file() or manifest.resolve() != manifest:
        return False
    try:
        with manifest.open("r", encoding="utf-8-sig") as stream:
            saved = next(
                (
                    row
                    for row in json.load(stream).get("sources", ())
                    if row.get("source") == source["source"]
                ),
                {},
            )
        if any(
            saved.get(key) != source.get(key)
            for key in ("completeness", "status", "download", "sha256", "bytes", "files", "period")
        ):
            return False
        for entry in entries:
            name = entry["filename"]
            path = directory / name
            if path.parent != directory or path.resolve() != path or path.stat().st_size != entry["bytes"]:
                return False
            with path.open("rb") as stream:
                if file_digest(stream, "sha256").hexdigest() != entry.get("sha256"):
                    return False
        return True
    except (OSError, KeyError, TypeError, ValueError, AttributeError):
        return False


def plan(root, jobs, pinned=()):
    root = root.resolve() / "results"
    protected = set(pinned)
    groups = defaultdict(list)
    directories = {}
    reasons = {}
    for job in jobs:
        directory = safe_directory(root, job.id)
        if not directory:
            continue
        directories[job.id] = directory
        options = job.options or {}
        key = options.get("_schedule")
        spec = ALL_SCHEDULES.get(key)
        if job.id in protected:
            reasons[job.id] = "active_or_published_input"
        if (
            not spec
            or options.get("trigger") != "automatic"
            or options.get("mode") != "full"
            or options.get("sources") != [spec.source]
        ):
            reasons.setdefault(job.id, "manual_or_multiple_sources")
            continue
        if job.status in ("queued", "running") or not job.finished_at:
            reasons[job.id] = "active"
            continue
        if key == "wb-finance":
            # An older original can still be needed for an unmatched return outside the rolling window.
            reasons.setdefault(job.id, "historical_sale_basis")
            continue
        source = next(
            (row for row in (job.result or {}).get("sources", ()) if row.get("source") == spec.source), {}
        )
        revision = (
            options.get("_revisions", {}).get(spec.model)
            if spec.model
            else options.get("_key_revision", options.get("_wb_revision"))
        )
        if not revision:
            reasons.setdefault(job.id, "unknown_scope")
            continue
        scope = (
            key,
            revision,
            options.get("_account_ref"),
            options.get("finance_period"),
            options.get("analytics_daily"),
        )
        complete = (
            job.status == "completed"
            and source.get("completeness") == "complete"
            and source.get("status") in ("ok", "empty")
            and source.get("download")
        )
        snapshot = "stock" in spec.source or "price" in spec.source
        received = (
            source.get("received_at")
            or job.finished_at.replace(tzinfo=job.finished_at.tzinfo or UTC).isoformat()
        )
        day = slot_day(received) if snapshot else None
        groups[scope].append((job, source, complete, day))
    for items in groups.values():
        items.sort(key=lambda item: (item[0].finished_at, item[0].id), reverse=True)
        snapshot = any(item[3] is not None for item in items)
        target = 14 if snapshot else 2
        retained = set()
        verified_ids = set()
        for job, source, complete, day in items:
            if not complete or len(retained) >= target or (snapshot and day in retained):
                continue
            if verified(directories[job.id], source):
                retained.add(day if snapshot else job.id)
                verified_ids.add(job.id)
                reasons.setdefault(
                    job.id, "latest_complete_snapshot" if snapshot else "latest_complete_version"
                )
        if len(retained) < target:
            for job, *_ in items:
                reasons.setdefault(job.id, "insufficient_verified_replacements")
        else:
            # A failed latest attempt is retained until a newer successful replacement exists.
            found_success = False
            for job, source, complete, day in items:
                if job.id in verified_ids:
                    found_success = True
                if not found_success:
                    reasons.setdefault(job.id, "no_newer_success")
    proposed, kept = [], []
    for identifier, directory in directories.items():
        for path in files_for(directory):
            reason = "manifest" if path.name == "manifest.json" else reasons.get(identifier)
            item = {
                "job": identifier,
                "file": str(path),
                "bytes": path.stat().st_size,
                "reason": reason or "superseded_by_verified_versions",
            }
            (kept if reason else proposed).append(item)
    return {"proposed": proposed, "protected": kept, "bytes": sum(item["bytes"] for item in proposed)}


def collect_plan(state, db, publication):
    from .control import active_cycle_jobs

    pinned = set((publication or {}).get("input_jobs", ()))
    pinned.update(active_cycle_jobs(db))
    # The previous implementation stored input IDs in the build job instead of the publication metadata.
    if publication:
        build = db.get(Job, publication["id"])
        if build:
            pinned.update(build.options.get("_input_jobs", ()))
    for options in db.scalars(
        select(Job.options).where(
            Job.module == MARKETPLACE_ANALYTICS_MODULE, Job.status.in_(("queued", "running"))
        )
    ):
        pinned.update(options.get("_input_jobs", ()))
    # Keep current and immediately preceding usable publication, even if the latter is no longer active.
    days = set()
    for job in db.scalars(
        select(Job)
        .where(Job.module == MARKETPLACE_ANALYTICS_MODULE, Job.status == "completed")
        .order_by(Job.finished_at.desc())
    ):
        if (job.result or {}).get("outcome") != "complete" or job.options.get("today") in days:
            continue
        days.add(job.options.get("today"))
        pinned.update(job.options.get("_input_jobs", ()))
        if len(days) == 2:
            break
    matcher = getattr(state, "matching", None)
    if matcher and matcher.registry.path.is_file():
        path = matcher.registry.path.resolve()
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=10)) as matching:
            matching.execute("PRAGMA query_only=ON")
            pinned.update(
                row[0]
                for row in matching.execute(
                    "SELECT DISTINCT c.source_job FROM matching_catalogs c JOIN matching_products p ON p.catalog=c.id WHERE p.available=1"
                )
            )
    jobs = db.scalars(select(Job).where(Job.module.in_(MARKETPLACE_DIAGNOSTICS))).all()
    return plan(state.settings.data_dir, jobs, pinned)


def apply_plan(root, result):
    protected = {item["file"] for item in result["protected"]}
    for item in result["proposed"]:
        path = Path(item["file"])
        directory = safe_directory(root.resolve() / "results", item["job"])
        if (
            str(path) not in protected
            and directory
            and path.parent == directory
            and path.resolve() == path
            and path.name != "manifest.json"
            and path.is_file()
            and path.stat().st_size == item["bytes"]
        ):
            path.unlink()


def rotate_after_publication(state):
    if not state.settings.marketplace_retention_enabled:
        return
    with state.marketplace_analytics.storage.snapshot() as analytics_db:
        publication = published(analytics_db)
    if not publication or not publication.get("input_jobs"):
        return
    with state.sessions.begin() as db:
        lock_history(db)
        if db.scalar(
            select(Job.id)
            .where(
                Job.module.in_(
                    (*MARKETPLACE_DIAGNOSTICS, PRODUCT_MATCHING_MODULE, MARKETPLACE_ANALYTICS_MODULE)
                ),
                Job.status.in_(("queued", "running")),
            )
            .limit(1)
        ):
            return
        build = db.get(Job, publication["id"])
        if (
            not build
            or build.status != "completed"
            or (build.result or {}).get("outcome") != "complete"
            or build.options.get("trigger") != "automatic"
        ):
            return
        if getattr(state, "_last_retention_publication", None) == publication["id"]:
            return
        result = collect_plan(state, db, publication)
        apply_plan(state.settings.data_dir, result)
        state._last_retention_publication = publication["id"]
