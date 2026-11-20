import time
from datetime import date
from pathlib import Path
from threading import Event

from app.core.config import Settings
from app.main import create_app
from app.shared.models import FileRecord, Job, RunRow, Setting, WeeklyValue
from fastapi.testclient import TestClient
from sqlalchemy import select


def test_clean_database_upload_background_history_and_download(tmp_path, commercial_files):
    data = tmp_path / "data"
    settings = Settings(data, f"sqlite:///{(data / 'database/test.db').as_posix()}")
    with TestClient(create_app(settings)) as client:
        assert client.get("/api/health").status_code == 200
        assert client.get("/api/history").json()["total"] == 0
        assert (
            client.post("/api/tnved/runs", files={"file": ("broken.xlsx", b"not a zip")}).status_code == 422
        )
        response = client.post(
            "/api/merchandise/runs",
            files=[
                (
                    "files",
                    (
                        f.original_name,
                        Path(f.path).read_bytes(),
                        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    ),
                )
                for f in commercial_files
            ],
        )
        assert response.status_code == 202
        identifier = response.json()["id"]
        for _ in range(150):
            job = client.get(f"/api/jobs/{identifier}").json()
            if job["status"] in ("completed", "failed"):
                break
            time.sleep(0.1)
        assert job["status"] == "completed", job
        assert job["progress"] == 100
        assert job["created_at"].endswith("+00:00")
        assert client.get("/api/history").json()["total"] == 1
        assert client.get(f"/api/merchandise/runs/{identifier}/articles").json()["total"] == 1
        assert client.get(f"/api/merchandise/runs/{identifier}/articles?q=NOTFOUND").json()["total"] == 0
        assert client.get(f"/api/merchandise/runs/{identifier}/export").content[:2] == b"PK"
        assert client.get(f"/api/tnved/runs/{identifier}").status_code == 404
    # Results survive process/app restart, and the same migration runs idempotently.
    with TestClient(create_app(settings)) as client:
        assert client.get("/api/history").json()["items"][0]["id"] == identifier
        assert client.get(f"/api/merchandise/runs/{identifier}/articles/6A-TEST").json()["base"] == 1000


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
