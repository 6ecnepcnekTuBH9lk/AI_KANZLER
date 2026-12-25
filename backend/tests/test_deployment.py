"""Docker is simulated. Actual file copies, WAL and application migrations run on temporary storage."""

import copy
import hashlib
import json
import sys
import tarfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from app.core.config import Settings
from app.main import create_app
from app.modules.catalog_automation.service import CatalogScheduler
from app.shared.models import WB_DIAGNOSTIC_MODULE
from fastapi.testclient import TestClient
from test_marketplace_analytics import END, ROOT, TODAY, build, export

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import deploy
import storage_probe as probe


def test_copy_includes_wal_settings_history_and_analytics(tmp_path, monkeypatch):
    monkeypatch.setattr(CatalogScheduler, "watch", lambda self: None)
    monkeypatch.setattr("app.modules.marketplace_analytics.service.report_day", lambda at=None: TODAY)

    def app_at(root):
        return create_app(
            Settings(
                root,
                f"sqlite:///{(root / probe.MAIN).as_posix()}",
                master_auto=False,
                wb_diagnostics=True,
                master_exchange_dir=root / "offline-1c",
            )
        )

    source = tmp_path / "source"
    previous = app_at(source)
    archive = tmp_path / "data.tar"
    with TestClient(previous) as client:
        state = previous.state
        assert not probe.populated(probe.read_state(source))
        state.connections.update({"wb_token": "only-in-fixture"})
        start = "2026-12-10"
        entry = {
            "product": {"nmId": 7},
            "statistic": {"selected": {"period": {"start": start, "end": END}, "openCount": 50}},
        }
        raw = export(
            state,
            WB_DIAGNOSTIC_MODULE,
            "sales_funnel",
            [{"response": {"data": {"products": [entry]}}}],
            start=start,
            end=END,
            **state.connections.wb_job_options({}),
        )
        assert build(client)["status"] == "completed"
        data = client.get(ROOT + "/snapshot/extended").json()
        assert data["wb_funnel"]["opens"] == 50
        assert (source / (probe.MAIN + "-wal")).stat().st_size
        with archive.open("xb") as stream:
            probe.write_tar(source, stream)
        original = probe.verify_tar(archive)
        assert "only-in-fixture" not in json.dumps(original)
    target = tmp_path / "recovered"
    target.mkdir()
    with archive.open("rb") as stream:
        probe.restore_tar(target, stream)
    assert (target / raw.relative_to(source)).read_bytes() == raw.read_bytes()
    assert len(list((target / "marketplace_analytics/views-v1").glob("*.cache"))) == 5
    with archive.open("rb") as stream, pytest.raises(ValueError):
        probe.restore_tar(target, stream)
    restored = app_at(target)
    with TestClient(restored) as client:
        assert restored.state.connections.wb_token() == "only-in-fixture"
        assert client.get(ROOT + "/snapshot/extended").json() == data
        probe.check_previous(target, original)
        restored.state.connections.update({"wb_token": "changed"})
        with pytest.raises(ValueError, match="настройки"):
            probe.check_previous(target, original)


@pytest.fixture
def item():
    return {
        "Id": "previous",
        "Image": "sha256:old",
        "Name": "/demo",
        "State": {"Running": True},
        "Config": {
            "Env": ["KANZLER_DATA_DIR=/data", "TOKEN=secret"],
            "Labels": {deploy.PROJECT: "other"},
            "WorkingDir": "/app",
            "Cmd": ["python", "app.main:app"],
        },
        "HostConfig": {
            "Binds": ["custom-volume:/data:rw"],
            "RestartPolicy": {"Name": "unless-stopped"},
            "PortBindings": {"8000/tcp": [{"HostPort": "8888", "HostIp": "127.0.0.1"}]},
        },
        "NetworkSettings": {"Networks": {"private": {"Aliases": ["app", "demo"]}}},
        "Mounts": [
            {
                "Type": "volume",
                "Source": "/vol/custom",
                "Name": "custom-volume",
                "RW": True,
                "Destination": "/data",
            }
        ],
    }


def test_no_guessing_or_empty_update(item, monkeypatch):
    assert deploy.discover([item]) == item
    with pytest.raises(ValueError):
        deploy.discover([item, dict(item, Name="/other")])
    assert deploy.discover([item, dict(item, Name="/other")], "demo") == item
    with pytest.raises(ValueError):
        deploy.storage(dict(item, Mounts=[]))
    monkeypatch.setattr(deploy, "probe", lambda *_: {})
    with pytest.raises(ValueError, match="рабочих данных"):
        deploy.check_source(item)
    item["Config"]["Env"].append("KANZLER_DATABASE_URL=postgresql://external")
    with pytest.raises(deploy.Failure, match="Внешняя"):
        deploy.check_source(item)


@pytest.mark.parametrize("name", ["kanzler-data", "custom-volume", "/opt/old data"])
def test_preserve_deployment(item, name):
    if name.startswith("/"):
        item["Mounts"][0].update(Type="bind", Source=name)
    else:
        item["Mounts"][0]["Name"] = name
    item["HostConfig"]["Binds"] = [name + ":/data:rw", "/etc/exchange:/exchange:ro"]
    item["Mounts"].append(
        {"Type": "bind", "Source": "/etc/exchange", "Destination": "/exchange", "RW": False}
    )
    result = deploy.config_for(item, "sha256:new")
    assert result["HostConfig"]["Binds"] == item["HostConfig"]["Binds"]
    assert result["Env"] == item["Config"]["Env"] and result["Labels"][deploy.PROJECT] == "other"
    assert result["HostConfig"]["PortBindings"] == item["HostConfig"]["PortBindings"]
    assert result["NetworkingConfig"]["EndpointsConfig"]["private"]["Aliases"] == ["app", "demo"]
    assert deploy.config_for(item, item["Image"], "recovery")["HostConfig"]["Binds"][0] == "recovery:/data:rw"


def test_transfer_corruption_tamper_and_capacity(tmp_path, monkeypatch):
    stream = tmp_path / "data.tar"
    payload = b"test-only"
    stream.write_bytes(payload + hashlib.sha256(payload).digest())
    deploy.check_transfer(stream)
    assert stream.read_bytes() == payload
    stream.write_bytes(b"changed" + hashlib.sha256(payload).digest())
    with pytest.raises(ValueError):
        deploy.check_transfer(stream)
    key = tmp_path / "key"
    key.write_bytes(b"fixture")
    for name in deploy.BACKUP_FILES:
        (tmp_path / name).write_bytes(b"ok")
    (tmp_path / "READY").write_bytes(deploy.seal(tmp_path, key))
    stream.write_bytes(b"bad")
    with pytest.raises(ValueError, match="Поврежден"):
        deploy.validated(tmp_path, key)
    monkeypatch.setattr(deploy.shutil, "disk_usage", lambda path: SimpleNamespace(free=0))
    with pytest.raises(ValueError, match="места"):
        deploy.check_space(tmp_path, 10, 2**30, 10)
    with pytest.raises(ValueError):
        probe.validate_member(tarfile.TarInfo("../escape"))


@pytest.mark.parametrize("failure", ["build", "backup", "mount", "migration", "health", "data", None])
def test_update_order_and_fail_closed(tmp_path, monkeypatch, item, failure):
    monkeypatch.setattr(deploy, "ROOT", tmp_path / "release")
    calls = []
    folder = tmp_path / "copy"
    folder.mkdir()
    new = dict(copy.deepcopy(item), Image="sha256:new", Id="new")

    def run(*args, **kwargs):
        calls.append(args)
        if args[:2] == ("image", "inspect"):
            return b'[{"Size":100}]'
        if args[0] == "run" and "--volumes-from" in args and failure == "mount":
            raise deploy.Failure("mount")
        if args[:2] == ("start", "new") and failure == "migration":
            raise deploy.Failure("migration")
        return b""

    def step(name, value=None):
        def perform(*args, **kwargs):
            calls.append((name,))
            if failure == name:
                raise deploy.Failure(name)
            return value

        return perform

    for name, func in {
        "docker": run,
        "check_mounts": lambda *_: item["Mounts"][0],
        "containers": lambda: [] if ("container", "rm", "previous") in calls else [item],
        "inspect": lambda uid: item if uid == "previous" else new,
        "check_space": step("space"),
        "check_source": step("state", {"jobs": 1, "files": 2, "bytes": 10, "free": 100}),
        "prepare_backup": step("prepare"),
        "archive": step("backup", {}),
        "wait_idle": step("idle"),
        "stop": lambda uid: item["State"].update(Running=False),
        "create": step("create", "new"),
        "probe": step("data"),
        "build": step("build", "sha256:new"),
        "wait_healthy": step("health", new),
    }.items():
        monkeypatch.setattr(deploy, name, func)

    def update():
        deploy.update(item, [item], folder, tmp_path / "key", 10)

    if failure:
        with pytest.raises(deploy.Failure, match=failure):
            update()
    else:
        update()
        assert (
            calls.index(("backup",))
            < calls.index(("create",))
            < calls.index(("health",))
            < calls.index(("data",))
        )
        assert calls[-1] == ("update", "--restart", "unless-stopped", "new")
    assert not any(call[:2] == ("volume", "create") for call in calls)
    if failure == "build":
        assert item["State"]["Running"]
    if failure == "mount":
        assert ("start", "previous") in calls and ("container", "rm", "previous") not in calls
    if failure == "backup":
        assert ("start", "previous") in calls and ("create",) not in calls
    if failure in ("migration", "health", "data"):
        assert calls[-1] == ("stop", "--time", "-1", "new")
        assert ("start", "previous") not in calls
    assert (
        "secret" not in (folder / "status.log").read_text("utf8")
        if (folder / "status.log").exists()
        else True
    )


def test_install_refuses_existing_and_uses_separate_path(item, monkeypatch):
    log = []

    def docker(*args, **kwargs):
        log.append(args)
        return b"container" if args[0] == "create" else b""

    monkeypatch.setattr(deploy, "docker", docker)
    monkeypatch.setattr(deploy, "build", lambda: "sha256:new")
    monkeypatch.setattr(deploy, "new_volume", lambda name: log.append(("new", name)))
    monkeypatch.setattr(deploy, "wait_healthy", lambda *_: item)
    monkeypatch.setattr(deploy, "probe", lambda *_: None)
    with pytest.raises(ValueError):
        deploy.install([item], "initial", 8000, 10)
    assert not log
    deploy.install([], "initial", 8000, 10)
    assert ("new", "initial") in log and ("start", "container") in log


@pytest.mark.parametrize("bind", [True, False])
def test_restore_separates_old_image_from_changed_data(item, tmp_path, monkeypatch, bind):
    item["State"]["Running"] = False
    if bind:
        source = str(tmp_path / "original")
        item["Mounts"][0].update(Type="bind", Source=source)
        item["HostConfig"]["Binds"] = [source + ":/data:rw"]
    current = dict(item, Image="sha256:new")
    (tmp_path / "data.tar").write_bytes(b"fixture")
    calls = []
    monkeypatch.setattr(deploy, "validated", lambda *_: item)
    monkeypatch.setattr(deploy, "verify_tar", lambda *_: {"jobs": 20})
    monkeypatch.setattr(deploy, "new_volume", lambda name: name)

    def docker(*args, **kwargs):
        calls.append(args)
        if args[0] == "run":
            assert kwargs["stdin"].read() == b"fixture"
        return b""

    monkeypatch.setattr(deploy, "docker", docker)

    def switch(saved, active, image, previous, timeout, folder, replacement):
        assert image == item["Image"] and active["Image"] != image
        assert previous["jobs"] == 20
        assert replacement != deploy.location(deploy.storage(item))
        assert "kanzler-restored-" in replacement
        assert any(
            c[0] == "run" and "src=" + replacement + ",dst=/data" in c[c.index("--mount") + 1] for c in calls
        )
        calls.append(("switch",))

    monkeypatch.setattr(deploy, "replace", switch)
    deploy.restore(tmp_path, tmp_path / "key", [current], 5)
    assert calls[-1] == ("switch",)


def test_volume_identity_and_shared_reader_guard(item, monkeypatch):
    monkeypatch.setattr(
        deploy, "docker", lambda *_args, **_kwargs: b'[{"Driver":"local","Mountpoint":"/vol/custom"}]'
    )
    assert deploy.check_mounts(item, [item])["Name"] == "custom-volume"
    with pytest.raises(deploy.Failure, match="нескольким"):
        deploy.check_mounts(item, [item, dict(item, Id="other")])
    item["Mounts"][0]["Source"] = "/vol/missing"
    with pytest.raises(ValueError, match="источник"):
        deploy.check_mounts(item, [item])


def test_sanitized_errors_and_archive_members():
    assert "token" not in deploy.public_error(ValueError("token"))
    assert "token" not in deploy.public_error(OSError("token"))
    entry = tarfile.TarInfo("link")
    entry.type = tarfile.SYMTYPE
    with pytest.raises(ValueError):
        probe.validate_member(entry)
