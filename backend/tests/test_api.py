import logging
import time
from datetime import date
from pathlib import Path
from threading import Event
from zipfile import ZipFile

import pytest
from app.core.config import Settings
from app.main import create_app
from app.modules.merchandise import references
from app.shared.models import FileRecord, Job, RunRow, Setting, WeeklyValue
from fastapi.testclient import TestClient
from sqlalchemy import event, select


def test_merchandise_references_uploaded_individually_and_preserved(tmp_path, updated_merchandise_files):
    commercial, wb, archive = updated_merchandise_files
    data = tmp_path / "data"
    settings = Settings(data, f"sqlite:///{(data / 'database/test.db').as_posix()}")
    endpoint = "/api/merchandise/references"
    with ZipFile(archive) as bundled:
        with TestClient(create_app(settings)) as client:
            assert client.get(endpoint).json() == {"version": None, "files": {}}
            first = client.put(
                f"{endpoint}/report", files={"file": ("report.xlsx", bundled.read("report.xlsx"))}
            )
            assert first.status_code == 200
            partial = first.json()
            assert set(partial["files"]) == {"report"}
            blocked = client.post(
                "/api/merchandise/runs",
                files=[("files", (f.original_name, f.path.read_bytes())) for f in commercial]
                + [("files", (wb.name, wb.read_bytes()))],
            )
            assert blocked.status_code == 422
            assert "пяти справочников" in blocked.json()["message"]
        with TestClient(create_app(settings)) as client:
            assert client.get(endpoint).json() == partial
            for role in references.EXT:
                if role == "report":
                    continue
                name = references.filename(role)
                saved = client.put(f"{endpoint}/{role}", files={"file": (name, bundled.read(name))})
                assert saved.status_code == 200, saved.json()
            complete = saved.json()
            assert set(complete["files"]) == set(references.EXT)
            assert complete["files"]["report"] == partial["files"]["report"]
            assert client.get(endpoint).json() == complete
            root = data / "reference" / "merchandise"
            assert references.get_version(root, complete["version"]) == complete


def test_clean_database_upload_background_history_and_download(tmp_path, updated_merchandise_files):
    commercial_files, wb, archive = updated_merchandise_files
    data = tmp_path / "data"
    settings = Settings(data, f"sqlite:///{(data / 'database/test.db').as_posix()}", workers=1)
    app = create_app(settings)
    with TestClient(app) as client:
        assert client.get("/api/health").status_code == 200
        assert client.get("/api/history").json()["total"] == 0
        assert (
            client.post("/api/tnved/runs", files={"file": ("broken.xlsx", b"not a zip")}).status_code == 422
        )
        uploaded = client.post(
            "/api/merchandise/references", files={"file": (archive.name, archive.read_bytes())}
        )
        assert uploaded.status_code == 200, uploaded.json()
        active_revision = uploaded.json()["version"]
        started, release = Event(), Event()

        def hold_worker():
            started.set()
            assert release.wait(15)

        blocker = app.state.jobs.pool.submit(hold_worker)
        try:
            assert started.wait(5)
            response = client.post(
                "/api/merchandise/runs",
                files=[("files", (f.original_name, f.path.read_bytes())) for f in commercial_files]
                + [("files", (wb.name, wb.read_bytes()))],
            )
            assert response.status_code == 202
            identifier = response.json()["id"]
            assert client.get(f"/api/jobs/{identifier}").json()["status"] == "queued"
            report = tmp_path / "history/report.xlsx"
            replacement = client.put(
                "/api/merchandise/references/report", files={"file": ("updated.xlsx", report.read_bytes())}
            )
            assert replacement.status_code == 200, replacement.json()
            next_revision = replacement.json()["version"]
            assert next_revision != active_revision
        finally:
            release.set()
            blocker.result(timeout=5)
        for _ in range(150):
            job = client.get(f"/api/jobs/{identifier}").json()
            if job["status"] in ("completed", "failed"):
                break
            time.sleep(0.1)
        assert job["status"] == "completed", job
        assert job["result"]["reference_set"]["version"] == active_revision
        assert job["result"]["fact_cutoff"] == "2026-10-04"
        assert job["result"]["control_date"] == "2026-09-27"
        assert job["progress"] == 100
        assert job["created_at"].endswith("+00:00")
        assert client.get("/api/history").json()["total"] == 1
        assert client.get(f"/api/merchandise/runs/{identifier}/articles").json()["total"] == 1
        assert client.get(f"/api/merchandise/runs/{identifier}/articles?q=NOTFOUND").json()["total"] == 0
        assert client.get(f"/api/merchandise/runs/{identifier}/export").content[:2] == b"PK"
        assert client.get(f"/api/tnved/runs/{identifier}").status_code == 404
    # Results survive process/app restart, and the same migration runs idempotently.
    with TestClient(create_app(settings)) as client:
        assert client.get("/api/merchandise/references").json()["version"] == next_revision
        assert client.get("/api/history").json()["items"][0]["id"] == identifier
        assert client.get(f"/api/merchandise/runs/{identifier}/articles/6A-TEST").json()["base"] == 1000


def test_history_batches_file_queries_and_missing_export_returns_404(tmp_path):
    settings = Settings(tmp_path, f"sqlite:///{(tmp_path / 'test.sqlite3').as_posix()}")
    app = create_app(settings)
    with TestClient(app) as client:
        with app.state.sessions.begin() as db:
            bind = db.get_bind()
            for index in range(4):
                db.add(
                    FileRecord(
                        id=f"file-{index}",
                        original_name=f"{index}.xlsx",
                        sha256="0" * 64,
                        size=1,
                        module="tnved",
                        path=str(tmp_path / f"{index}.xlsx"),
                    )
                )
                db.add(
                    Job(
                        id=f"job-{index}",
                        module="tnved",
                        title="Тест",
                        status="completed",
                        file_ids=[f"file-{index}", "missing"],
                        options={},
                        output_path=str(tmp_path / "missing.xlsx"),
                    )
                )

        files_queries = []

        def record(_connection, _cursor, statement, *_):
            if "FROM files" in statement:
                files_queries.append(statement)

        event.listen(bind, "before_cursor_execute", record)
        try:
            jobs = client.get("/api/history").json()["items"]
        finally:
            event.remove(bind, "before_cursor_execute", record)
        assert len(files_queries) == 1
        assert {job["files"][0]["name"] for job in jobs} == {f"{index}.xlsx" for index in range(4)}
        assert all(len(job["files"]) == 1 for job in jobs)
        assert client.get("/api/tnved/runs/job-0/export").status_code == 404


def test_migration_failure_removes_log_handler(tmp_path, monkeypatch):
    settings = Settings(tmp_path, f"sqlite:///{(tmp_path / 'test.sqlite3').as_posix()}")
    before = list(logging.getLogger().handlers)

    def fail(*_):
        raise RuntimeError("migration test failure")

    monkeypatch.setattr("app.main.command.upgrade", fail)
    with pytest.raises(RuntimeError, match="migration test failure"), TestClient(create_app(settings)):
        pass
    assert logging.getLogger().handlers == before


def test_clear_history_preserves_running_and_queued_jobs_and_persists_after_restart(tmp_path):
    data = tmp_path / "data"
    settings = Settings(data, f"sqlite:///{(data / 'database/test.db').as_posix()}", workers=1)
    source = tmp_path / "origin.xlsx"
    source.write_bytes(b"original")
    started, release = Event(), Event()

    def run(files, options, output_dir, progress, sessions):
        started.set()
        assert release.wait(15)
        assert Path(files[0].path).read_bytes() == b"original"
        progress(50, "Проверка")
        return {}, {"items": [{"article": "TEST"}]}, None, None, []

    app = create_app(settings)
    with TestClient(app) as client:
        app.state.jobs.services["merchandise"] = run
        with app.state.sessions.begin() as db:
            db.add(Setting(key="sentinel", value={"keep": True}))
            db.add(
                FileRecord(
                    id="source",
                    path=str(source),
                    original_name=source.name,
                    size=8,
                    sha256="test",
                    module="merchandise",
                )
            )
            for status in ("completed", "failed", "awaiting_review"):
                db.add(Job(id=status, title=status, status=status, module="shipment_schedule", file_ids=[]))
            db.flush()
            db.add(RunRow(job_id="completed", section="items", item_key="old", data={}))
            db.add(
                WeeklyValue(job_id="completed", article="old", week_start=date(2026, 11, 16), kind="actual")
            )
        running = app.state.jobs.submit("merchandise", ["source"], {})
        try:
            assert started.wait(5)
            queued = app.state.jobs.submit("merchandise", ["source"], {})
            response = client.delete("/api/history")
            assert response.status_code == 200
            deletion = response.json()
            assert deletion["deleted"] == 3 and deletion["active"] == 2
            assert set(deletion["deleted_ids"]) == {"completed", "failed", "awaiting_review"}
            assert client.get(f"/api/jobs/{running}").json()["status"] == "running"
            assert client.get(f"/api/jobs/{queued}").json()["status"] == "queued"
            assert client.get("/api/jobs/awaiting_review").status_code == 404
            assert client.delete("/api/history").json() == {"deleted": 0, "deleted_ids": [], "active": 2}
            with app.state.sessions() as db:
                assert db.scalars(select(RunRow)).all() == []
                assert db.scalars(select(WeeklyValue)).all() == []
        finally:
            release.set()

    with TestClient(create_app(settings)) as client:
        history = client.get("/api/history").json()
        assert {job["id"] for job in history["items"]} == {running, queued}
        assert all(job["status"] == "completed" for job in history["items"])
        assert source.read_bytes() == b"original"
        with client.app.state.sessions() as db:
            assert db.get(Setting, "sentinel").value == {"keep": True}
            assert db.get(FileRecord, "source").path == str(source)
        assert client.delete("/api/history").json()["deleted"] == 2
    with TestClient(create_app(settings)) as client:
        assert client.get("/api/history").json() == {"items": [], "total": 0}
