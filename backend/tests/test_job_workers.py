from pathlib import Path
from threading import Barrier, Event

import pytest
from app.core.config import Settings
from app.main import create_app
from app.shared.models import FileRecord, Job, RunRow
from fastapi.testclient import TestClient
from sqlalchemy import select


@pytest.fixture
def job_environment(monkeypatch, tmp_path):
    monkeypatch.setenv("KANZLER_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("KANZLER_DATABASE_URL", raising=False)
    monkeypatch.delenv("KANZLER_JOB_WORKERS", raising=False)


@pytest.mark.usefixtures("job_environment")
@pytest.mark.parametrize(("configured", "expected"), [(None, 10), ("1", 1), ("4", 4), ("10", 10)])
def test_job_workers_configuration(monkeypatch, configured, expected):
    if configured is not None:
        monkeypatch.setenv("KANZLER_JOB_WORKERS", configured)
    with TestClient(create_app()) as client:
        assert client.get("/api/settings").json()["workers"] == expected


@pytest.mark.usefixtures("job_environment")
@pytest.mark.parametrize("configured", ["0", "-1", "11", "", "2.5", "abc"])
def test_job_workers_reject_invalid_environment(monkeypatch, configured):
    monkeypatch.setenv("KANZLER_JOB_WORKERS", configured)
    with pytest.raises(ValueError, match="KANZLER_JOB_WORKERS.*1 до 10"):
        Settings.from_env()


def test_ten_workers_share_queue_and_persist_results_in_sqlite(tmp_path):
    settings = Settings(tmp_path, f"sqlite:///{(tmp_path / 'database/test.db').as_posix()}")
    modules = (
        "merchandise",
        "tnved",
        "certificates",
        "shipment_schedule",
        "shipment_documents",
        "order_invoice_reconciliation",
    )
    source = tmp_path / "original.xlsx"
    source.write_bytes(b"immutable input")
    first_ten = Barrier(11, timeout=20)
    first_ten_progress = Barrier(11, timeout=20)
    release_one, release_rest, queued_started = Event(), Event(), Event()

    def run(files, options, output_dir, progress, _sessions):
        number = options["number"]
        assert Path(files[0].path).read_bytes() == b"immutable input"
        if number < 10:
            first_ten.wait()
        progress(40 + number, f"job {number}")
        if number < 10:
            first_ten_progress.wait()
        else:
            queued_started.set()
        assert (release_one if number == 0 else release_rest).wait(30)
        output_dir.mkdir()
        output = output_dir / "result.txt"
        output.write_text(str(number), encoding="utf-8")
        return {"number": number}, {"rows": [{"number": number}]}, output, output.name, []

    app = create_app(settings, services=dict.fromkeys(modules, run))
    with TestClient(app) as client:
        executor = app.state.jobs
        with app.state.sessions.begin() as db:
            assert db.connection().exec_driver_sql("PRAGMA journal_mode").scalar_one() == "wal"
            db.add(
                FileRecord(
                    id="shared-source",
                    original_name=source.name,
                    path=str(source),
                    size=source.stat().st_size,
                    sha256="test",
                    module=modules[0],
                )
            )
        try:
            identifiers = [
                executor.submit(modules[number % len(modules)], ["shared-source"], {"number": number})
                for number in range(11)
            ]
            first_ten.wait()
            first_ten_progress.wait()
            history = {job["id"]: job for job in client.get("/api/history").json()["items"]}
            for number, identifier in enumerate(identifiers[:10]):
                job = history[identifier]
                assert (job["status"], job["progress"], job["message"]) == (
                    "running",
                    40 + number,
                    f"job {number}",
                )
            queued = history[identifiers[10]]
            assert (queued["status"], queued["progress"]) == ("queued", 0)
            assert not queued_started.is_set()
            release_one.set()
            assert queued_started.wait(20)
            job = client.get(f"/api/jobs/{identifiers[10]}").json()
            assert (job["status"], job["progress"], job["message"]) == ("running", 50, "job 10")
        except BaseException:
            first_ten.abort()
            first_ten_progress.abort()
            raise
        finally:
            release_one.set()
            release_rest.set()

    with TestClient(create_app(settings)) as client:
        history = {job["id"]: job for job in client.get("/api/history").json()["items"]}
        assert set(history) == set(identifiers)
        with client.app.state.sessions() as db:
            rows = db.scalars(select(RunRow)).all()
            assert len(rows) == 11
            results = {row.job_id: row.data for row in rows}
            for number, identifier in enumerate(identifiers):
                job = history[identifier]
                assert (job["status"], job["progress"], job["error"]) == ("completed", 100, None)
                assert job["result"] == results[identifier] == {"number": number}
                output = settings.data_dir / "results" / identifier / "result.txt"
                assert db.get(Job, identifier).output_path == str(output)
                assert output.read_text(encoding="utf-8") == str(number)
    assert source.read_bytes() == b"immutable input"
