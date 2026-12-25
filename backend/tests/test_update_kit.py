import hashlib
import io
import json
from zipfile import ZipFile

import pytest
from app.core.config import Settings
from app.main import create_app
from app.shared import administration
from app.shared import update_kit as kit
from fastapi.testclient import TestClient

URL = "/api/settings/update-archive"


@pytest.fixture
def source(tmp_path, monkeypatch):
    root = tmp_path / "application"
    files = dict.fromkeys(kit.REQUIRED, b"test")
    files["frontend/package.json"] = b'{"version":"0.1.0"}'
    files[kit.HISTORY] = b"test resource"
    monkeypatch.setattr(kit, "HISTORY_DIGEST", kit.digest(files[kit.HISTORY]))
    files[kit.LIST] = kit.build_list(files)
    for name, data in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    return root


def test_install_and_repackage_without_git(source, tmp_path):
    target = tmp_path / "upgrade"
    for name in ["data/database/platform.db", ".env", "backup.tar", "deploy.env", "secrets/key", "data/results/api.json"]:
        path = source / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"not-for-release")
    label, data = kit.archive(source, kit.read_list(source))
    with ZipFile(io.BytesIO(data)) as package:
        meta = json.loads(package.read(kit.MANIFEST))
        assert meta["format"] == 2 and meta["deployment"]["backup_format"] == 1
        assert set(kit.COMMANDS + ["scripts/deploy.py", "scripts/storage_probe.py", kit.HISTORY]) <= set(package.namelist())
        assert all(b"not-for-release" not in package.read(name) for name in package.namelist())
        assert meta["git_commit"] is None
        assert meta["version"] == "0.1.0"
        assert package.testzip() is None
        assert {item["path"] for item in meta["files"]} == set(package.namelist()) - {kit.MANIFEST}
        for item in meta["files"]:
            assert kit.digest(package.read(item["path"])) == item["sha256"]
        package.extractall(target)
    (target / label).write_bytes(data)
    assert kit.archive(target, kit.read_list(target))[0] == label
    meta["files"].pop()
    (target / kit.MANIFEST).write_text(json.dumps(meta))
    with pytest.raises(kit.InvalidKit):
        kit.archive(target, kit.read_list(target))


@pytest.mark.parametrize(
    "name",
    [
        "../.env",
        "/tmp/a.py",
        "backend/app/../data/x.py",
        "backend/app/shared/_corporate_smb.py",
        "backend/app/private/x.py",
        "frontend/src/test.spec.ts",
        "frontend/src/data/export.ts",
        "C:/config.py",
        "frontend/src/x.ts:secret",
    ],
)
def test_reject_paths(name):
    assert not kit.allowed(name)


def test_reject_tampering_and_limits(source, monkeypatch):
    expected = kit.read_list(source)
    with monkeypatch.context() as patch:
        patch.setattr(kit, "MAX_BYTES", 20)
        with pytest.raises(kit.InvalidKit):
            kit.archive(source, expected)
    with monkeypatch.context() as patch:
        patch.setattr(kit, "TIMEOUT", 0)
        with pytest.raises(kit.InvalidKit):
            kit.archive(source, expected)
    (source / "backend/app/main.py").write_bytes(b"tampered")
    with pytest.raises(kit.InvalidKit):
        kit.archive(source, expected)


def test_endpoint_permissions_lock_recovery(source, tmp_path, monkeypatch):
    monkeypatch.delenv("KANZLER_ALLOW_UPDATE_EXPORT", raising=False)
    monkeypatch.setattr(administration, "ROOT", source)
    data = tmp_path / "data"
    settings = Settings(data, f"sqlite:///{(data / 'test.db').as_posix()}", master_auto=False)
    with TestClient(create_app(settings)) as client:
        client.app.state.release_list = kit.read_list(source)
        headers = {"Origin": "http://testserver"}
        assert client.post(URL, headers=headers).status_code == 403
        monkeypatch.setenv("KANZLER_ALLOW_UPDATE_EXPORT", "1")
        assert client.post(URL, headers={"Origin": "https://other.invalid"}).status_code == 403
        assert client.post(URL).status_code == 403
        with client.app.state.release_lock:
            assert client.post(URL, headers=headers).status_code == 409
        (source / kit.HISTORY).write_bytes(b"secret-test")
        error = client.post(URL, headers=headers)
        assert error.status_code == 503 and "secret-test" not in error.text
        (source / kit.HISTORY).write_bytes(b"test resource")
        result = client.post(URL, headers=headers)
        assert result.status_code == 200
        assert result.headers["cache-control"] == "no-store"
        assert result.headers["content-type"] == "application/zip"
        assert result.headers["content-disposition"].startswith("attachment;")

def test_commit_only_for_matching_git_blobs_including_windows_checkout(source, monkeypatch):
    (source / ".git").mkdir()
    head = "a" * 40
    name = "backend/app/main.py"
    data = b"line\n"
    oid = hashlib.sha1(b"blob 5\0" + data, usedforsecurity=False).hexdigest()
    tree = f"100644 blob {oid}\t{name}\0".encode()

    def git(command, **kwargs):
        if command[3:] == ["rev-parse", "HEAD"]:
            return (head + "\n").encode()
        assert command[3:] == ["ls-tree", "-rz", head]
        return tree

    monkeypatch.setattr(kit.subprocess, "check_output", git)
    assert kit.installed_commit(source, {name: data}) == head
    assert kit.installed_commit(source, {name: b"line\r\n"}) == head
    assert kit.installed_commit(source, {name: b"changed\n"}) is None
    assert kit.installed_commit(source, {"untracked.py": data}) is None
