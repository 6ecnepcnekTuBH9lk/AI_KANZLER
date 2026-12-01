import json
from hashlib import sha256
from pathlib import Path
from zipfile import BadZipFile, ZipFile
from zlib import error as ZipDataError

from app.shared.models import Job, uid
from sqlalchemy import select, text

REQUIRED_ENTRIES = {"xlsx": "xl/workbook.xml", "docx": "word/document.xml"}


def reports_available(job, required_files):
    if not job.output_path or not REQUIRED_ENTRIES.keys() <= (job.result or {}).get("reports", {}).keys():
        return False
    folder = Path(job.output_path).parent
    try:
        if any(
            not (folder / name).is_file() or not (folder / name).stat().st_size for name in required_files
        ):
            return False
        for format, entry in REQUIRED_ENTRIES.items():
            with ZipFile(folder / f"report.{format}") as document:
                if not document.getinfo(entry).file_size or document.testzip() is not None:
                    return False
    except (OSError, BadZipFile, KeyError, RuntimeError, ZipDataError):
        return False
    return True


def request_report_bundle(executor, module, title, identity, snapshots, extra, *, result_files=()):
    identity = {"module": module, **identity}
    key = sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
    directory = None
    written = []
    required_files = (*snapshots, *result_files)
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
                raise RuntimeError("Report locking requires SQLite or PostgreSQL")

            existing = db.scalars(
                select(Job)
                .where(
                    Job.module == module,
                    Job.options["report_key"].as_string() == key,
                    Job.status.in_(("queued", "running", "completed")),
                )
                .order_by(Job.created_at.desc())
            )
            for job in existing:
                if job.status != "completed" or reports_available(job, required_files):
                    return job.id

            identifier = uid()
            proposed = executor.settings.data_dir / "results" / identifier
            proposed.mkdir()
            directory = proposed
            for name, raw in snapshots.items():
                snapshot = directory / name
                with snapshot.open("xb") as stream:
                    written.append(snapshot)
                    stream.write(raw)
            db.add(
                Job(
                    id=identifier,
                    module=module,
                    title=title,
                    file_ids=[],
                    options={**identity, **extra, "format": "both", "report_key": key},
                )
            )
    except Exception:
        if directory is not None:
            for snapshot in written:
                snapshot.unlink(missing_ok=True)
            directory.rmdir()
        raise
    executor.enqueue(identifier)
    return identifier
