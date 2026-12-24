import json
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from types import SimpleNamespace
from uuid import uuid4

from app.modules.catalog_automation.retention import apply_plan, plan


def artifact(root, day, key="wb-orders", source="orders", *, complete=True, revision="legacy"):
    identifier = uuid4().hex
    folder = root / "results" / identifier
    folder.mkdir(parents=True)
    raw = b"[]"
    (folder / f"{source}.json").write_bytes(raw)
    meta = {
        "source": source,
        "status": "ok" if complete else "partial",
        "completeness": "complete" if complete else "incomplete",
        "download": True,
        "bytes": len(raw),
        "sha256": sha256(raw).hexdigest(),
        "received_at": day.isoformat(),
    }
    (folder / "manifest.json").write_text(json.dumps({"sources": [meta]}), encoding="utf-8")
    return SimpleNamespace(
        id=identifier,
        status="completed",
        finished_at=day,
        options={
            "sources": [source],
            "_schedule": key,
            "_wb_revision": revision,
            "trigger": "automatic",
            "mode": "full",
        },
        result={"sources": [meta]},
    )


def test_retention_protects_latest_two_and_pinned_manifest(tmp_path):
    start = datetime(2026, 12, 1, tzinfo=UTC)
    jobs = [artifact(tmp_path, start + timedelta(days=i)) for i in range(5)]
    result = plan(tmp_path, jobs, pinned=[jobs[0].id])
    assert {row["job"] for row in result["proposed"]} == {jobs[1].id, jobs[2].id}
    assert result["bytes"] == 4
    assert {row["job"] for row in result["protected"] if row["reason"] == "manifest"} == {
        job.id for job in jobs
    }
    assert all((tmp_path / "results" / job.id / "orders.json").exists() for job in jobs)
    apply_plan(tmp_path, result)
    assert not (tmp_path / "results" / jobs[1].id / "orders.json").exists()
    assert (tmp_path / "results" / jobs[0].id / "orders.json").exists()
    assert all((tmp_path / "results" / job.id / "manifest.json").exists() for job in jobs)
    apply_plan(tmp_path, result)  # retry after interrupted cleanup is harmless


def test_retention_requires_verified_replacements_and_fourteen_snapshots(tmp_path):
    start = datetime(2026, 12, 1, tzinfo=UTC)
    jobs = [artifact(tmp_path, start + timedelta(days=i), "wb-prices", "prices") for i in range(15)]
    assert not plan(tmp_path, jobs[:13])["proposed"]
    proposed = plan(tmp_path, jobs)["proposed"]
    assert len(proposed) == 1 and proposed[0]["job"] == jobs[0].id
    (tmp_path / "results" / jobs[-1].id / "prices.json").write_bytes(b"{}")
    assert not plan(tmp_path, jobs)["proposed"]  # corrupt newest must be retained for inspection


def test_latest_failed_attempt_and_previous_complete_exports_are_protected(tmp_path):
    day = datetime(2026, 12, 1, tzinfo=UTC)
    jobs = [artifact(tmp_path, day + timedelta(days=i)) for i in range(3)]
    failed = artifact(tmp_path, day + timedelta(days=3), complete=False)
    result = plan(tmp_path, [*jobs, failed])
    assert {row["job"] for row in result["proposed"]} == {jobs[0].id}
    assert any(row["job"] == failed.id and row["reason"] == "no_newer_success" for row in result["protected"])
