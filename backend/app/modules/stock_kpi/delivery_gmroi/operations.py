import json
from hashlib import sha256
from pathlib import Path
from zipfile import BadZipFile, ZipFile
from zlib import error as ZipDataError

from app.shared.models import Job, uid
from sqlalchemy import select, text

from .service import FORMATS, MODULE, REPORT_TITLE

REPORT_VERSION = 1
REQUIRED_ENTRIES = {"xlsx": "xl/workbook.xml", "docx": "word/document.xml"}


def _reports_available(job):
    if not job.output_path or not FORMATS <= (job.result or {}).get("reports", {}).keys():
        return False
    folder = Path(job.output_path).parent
    try:
        for format, entry in REQUIRED_ENTRIES.items():
            with ZipFile(folder / f"report.{format}") as document:
                if not document.getinfo(entry).file_size or document.testzip() is not None:
                    return False
    except (OSError, BadZipFile, KeyError, RuntimeError, ZipDataError):
        return False
    return True


def request_bundle(executor, body, season, source_issues):
    identity = {
        "module": MODULE,
        "season_id": str(body.season_id),
        "version": body.version,
        "kind": body.kind,
        "suppliers": sorted(set(body.suppliers)),
        "report_version": REPORT_VERSION,
    }
    key = sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
    snapshot = None
    try:
        with executor.sessions.begin() as db:
            connection = db.connection()
            if connection.dialect.name == "sqlite":
                connection.exec_driver_sql("BEGIN IMMEDIATE")
            elif connection.dialect.name == "postgresql":
                db.execute(
                    text("SELECT pg_advisory_xact_lock(CAST(:key AS bigint))"),
                    {"key": int.from_bytes(bytes.fromhex(key[:16]), signed=True)},
                )
            else:
                raise RuntimeError("GMROI report locking requires SQLite or PostgreSQL")

            # The lookup and insertion share one transaction across all browser sessions.
            existing = db.scalars(
                select(Job)
                .where(
                    Job.module == MODULE,
                    Job.options["report_key"].as_string() == key,
                    Job.status.in_(("queued", "running", "completed")),
                )
                .order_by(Job.created_at.desc())
            )
            for job in existing:
                if job.status != "completed" or _reports_available(job):
                    return job.id

            identifier = uid()
            directory = executor.settings.data_dir / "results" / identifier
            directory.mkdir()
            snapshot = directory / "source.json"
            with snapshot.open("xb") as stream:
                stream.write(season.source.raw)
            db.add(
                Job(
                    id=identifier,
                    module=MODULE,
                    title=REPORT_TITLE,
                    file_ids=[],
                    options={
                        **identity,
                        "format": "both",
                        "report_key": key,
                        "file": season.source.name,
                        "modified_ns": season.source.modified_ns,
                        "source_issues": source_issues,
                    },
                )
            )
    except Exception:
        if snapshot is not None:
            snapshot.unlink(missing_ok=True)
            snapshot.parent.rmdir()
        raise
    executor.enqueue(identifier)
    return identifier
