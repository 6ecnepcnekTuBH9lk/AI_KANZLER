import json
import os
import socket
import subprocess
from hashlib import sha256
from pathlib import PureWindowsPath
from types import SimpleNamespace

import pytest
from app.core.config import Settings, load_local_env
from app.main import create_app
from app.shared import exchange
from app.shared.exchange import KPI_SOURCES, Exchange, ExchangeError, probe_root
from fastapi.testclient import TestClient
from smbprotocol.exceptions import SMBAuthenticationError, SMBOSError
from smbprotocol.header import NtStatus


@pytest.fixture(autouse=True)
def no_external_exchange_config(monkeypatch):
    for key in (
        "KANZLER_1C_EXCHANGE_CONFIG",
        "KANZLER_MASTER_EXCHANGE_DIR",
        "KANZLER_SMB_USERNAME",
        "KANZLER_SMB_USERNAME_FILE",
        "KANZLER_SMB_PASSWORD",
        "KANZLER_SMB_PASSWORD_FILE",
    ):
        monkeypatch.delenv(key, raising=False)


def test_exchange_root_requires_configuration_and_ignores_legacy_config(tmp_path, monkeypatch):
    monkeypatch.setenv("KANZLER_1C_EXCHANGE_DIR", " ")
    old = tmp_path / "legacy.json"
    old.write_text('{"exchange_dir": "obsolete"}', encoding="utf-8")
    monkeypatch.setenv("KANZLER_1C_EXCHANGE_CONFIG", str(old))
    settings = Settings.from_env()
    assert settings.exchange_dir is None and settings.master_exchange_dir is None
    monkeypatch.setenv("KANZLER_1C_EXCHANGE_DIR", r"\\test-host\test-share")
    settings = Settings.from_env()
    assert settings.exchange_dir == settings.master_exchange_dir == r"\\test-host\test-share"
    monkeypatch.setenv("KANZLER_1C_EXCHANGE_DIR", str(tmp_path))
    settings = Settings.from_env()
    assert settings.exchange_dir == settings.master_exchange_dir == tmp_path
    monkeypatch.setenv("KANZLER_MASTER_EXCHANGE_DIR", str(tmp_path / "master"))
    settings = Settings.from_env()
    assert settings.exchange_dir == tmp_path
    assert settings.master_exchange_dir == str(tmp_path / "master")
    monkeypatch.setenv("KANZLER_MASTER_EXCHANGE_DIR", "")
    assert Settings.from_env().master_exchange_dir is None


def test_dotenv_special_characters_absence_and_precedence(tmp_path, monkeypatch):
    monkeypatch.setattr(os, "environ", os.environ.copy())
    env = tmp_path / ".env"
    password = "строка # $= " + chr(36) + '{LITERAL} с "кавычками"'
    env.write_text(
        f"# комментарий\n\nKANZLER_SMB_USERNAME=DEMO\\учётная-запись\nKANZLER_SMB_PASSWORD='{password}'\n",
        encoding="utf-8-sig",
    )
    monkeypatch.setenv("LITERAL", "must-not-be-expanded")
    assert not load_local_env(tmp_path / "absent.env")
    assert load_local_env(env)
    assert os.environ["KANZLER_SMB_USERNAME"] == r"DEMO\учётная-запись"
    assert os.environ["KANZLER_SMB_PASSWORD"] == password
    monkeypatch.setenv("KANZLER_SMB_PASSWORD", "inherited")
    load_local_env(env)
    assert os.environ["KANZLER_SMB_PASSWORD"] == "inherited"


def complete_root(root):
    for folder, expected in KPI_SOURCES.items():
        path = root / folder
        path.mkdir(parents=True)
        (path / (expected or "sample.json")).write_text("{}", encoding="utf-8")
    return root


def test_probe_reports_missing_folder_and_missing_json(tmp_path):
    root = complete_root(tmp_path / "exchange")
    (root / "TIM" / "TIM.json").unlink()
    (root / "Aged_Stock" / "Aged_Stock.json").unlink()
    (root / "Aged_Stock").rmdir()
    report = probe_root(str(root))
    assert report["status"] == "incomplete"
    assert report["modules"]["TIM"]["status"] == "no_json"
    assert report["modules"]["Aged_Stock"]["status"] == "missing_subdirectory"


@pytest.mark.parametrize(
    "status", ["authentication_failed", "dns_failure", "permission_denied", "network_unavailable"]
)
def test_unavailable_unc_preserves_source_status_without_reauthentication(tmp_path, monkeypatch, status):
    root = r"\\test-host\test-share"
    monkeypatch.setenv("KANZLER_1C_EXCHANGE_DIR", root)
    monkeypatch.setenv("KANZLER_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("KANZLER_SMB_USERNAME", "synthetic-user")
    monkeypatch.setenv("KANZLER_SMB_PASSWORD", "synthetic-password")
    probes = []

    def probe(path):
        probes.append(path)
        return {"status": status, "mechanism": "direct_smb", "smb_auth": "service_credentials"}

    monkeypatch.setattr("app.core.config.probe_root", probe)
    endpoints = (
        "delivery-gmroi/seasons",
        "seasonal-gmroi/collections",
        "corporate-gmroi/source",
        "inventory-months/source",
        "aged-stock/source",
    )
    with TestClient(create_app(Settings.from_env())) as client:
        assert client.get("/api/health").status_code == 200
        for endpoint in endpoints:
            result = client.get("/api/stock-kpi/" + endpoint).json()
            assert result.get("code", result.get("status")) == status
            assert result["message"] == exchange.source_error(status).message
    assert probes == [root]
    logs = (tmp_path / "platform.log").read_text(encoding="utf-8")
    assert status in logs and "synthetic-user" not in logs and "synthetic-password" not in logs


def test_linux_unc_invokes_bounded_smb_probe(monkeypatch):
    monkeypatch.setattr(exchange.sys, "platform", "linux")
    monkeypatch.setenv("KANZLER_1C_EXCHANGE_DIR", r"\\test-host\test-share")

    def timeout(*args, **kwargs):
        assert kwargs["timeout"] == exchange.REMOTE_PROBE_TIMEOUT
        raise subprocess.TimeoutExpired(args[0], kwargs["timeout"])

    monkeypatch.setattr(exchange.subprocess, "run", timeout)
    _, report = Settings.from_env().resolve_exchange()
    assert report["status"] == "timeout"
    assert report["mechanism"] == "direct_smb"


def test_windows_requires_complete_explicit_credentials_without_native_fallback(monkeypatch):
    monkeypatch.setattr(exchange.sys, "platform", "win32")
    root = r"\\test-host\test-share"
    assert not Exchange(root).direct_smb
    monkeypatch.setenv("KANZLER_SMB_USERNAME", "synthetic-user")
    assert Exchange(root).direct_smb
    report = exchange._probe_root(root)
    assert report["status"] == "credentials_incomplete"
    assert report["explicit_smb_credentials"] is True


@pytest.mark.parametrize("platform", ["win32", "linux"])
def test_corporate_credentials_enable_direct_smb_without_overrides(monkeypatch, platform):
    monkeypatch.setattr(exchange.sys, "platform", platform)
    pair = (r"DEMO\service", "literal #$= ' \"")
    monkeypatch.setattr(exchange, "EMBEDDED_SMB_CREDENTIALS", pair)
    source = Exchange(r"\\test-host\test-share")
    assert source.direct_smb
    assert exchange._smb_auth_mode() == "embedded_service_credentials"
    options = exchange._smb_options()
    assert (options["username"], options["password"]) == pair
    assert not exchange.credentials_configured()


def test_explicit_smb_override_does_not_mix_with_embedded_values(monkeypatch, tmp_path):
    monkeypatch.setattr(exchange, "EMBEDDED_SMB_CREDENTIALS", ("embedded-user", "embedded-password"))
    monkeypatch.setenv("KANZLER_SMB_USERNAME", "override-user")
    with pytest.raises(ExchangeError) as error:
        exchange._smb_options()
    assert error.value.code == "credentials_incomplete"
    secret_file = tmp_path / "secret"
    secret_file.write_text("override-file\n", encoding="utf-8")
    monkeypatch.setenv("KANZLER_SMB_PASSWORD", "override-env")
    monkeypatch.setenv("KANZLER_SMB_PASSWORD_FILE", str(secret_file))
    assert exchange._smb_auth_mode() == "service_credentials"
    assert exchange._smb_options()["password"] == "override-file"


@pytest.fixture
def smb_tree(tmp_path, monkeypatch):
    base = complete_root(tmp_path / "share")
    root = PureWindowsPath(r"\\test-host\test-share")

    def local(path):
        return base.joinpath(*PureWindowsPath(path).relative_to(root).parts)

    def metadata(path, *, follow_symlinks, **_):
        assert not follow_symlinks
        item = local(path).stat()
        attrs = {
            name: getattr(item, name)
            for name in (
                "st_mode",
                "st_size",
                "st_dev",
                "st_ino",
                "st_mtime_ns",
                "st_ctime_ns",
            )
        }
        return SimpleNamespace(**attrs, st_reparse_tag=0)

    def opened(path, *, mode, share_access, connection_timeout, **_):
        assert (mode, share_access, connection_timeout) == ("rb", "r", 4)
        return local(path).open(mode)

    monkeypatch.setattr(exchange.sys, "platform", "linux")
    monkeypatch.setattr(exchange.smbclient, "scandir", lambda path, **_: local(path).iterdir())
    monkeypatch.setattr(exchange.smbclient, "stat", metadata)
    monkeypatch.setattr(exchange.smbclient, "open_file", opened)
    return str(root), base


def test_smb_reads_snapshots_for_all_five_folders_and_checks_limits(smb_tree):
    root, _ = smb_tree
    report = exchange._probe_root(root)
    assert report["status"] == "readable" and report["mechanism"] == "direct_smb"
    assert report["smb_auth"] == "ambient"
    source = Exchange(root, max_bytes=2)
    for folder, expected in KPI_SOURCES.items():
        name = expected or "sample.json"
        assert report["modules"][folder]["opened"] == 1
        assert source._files(folder, ".json") == [name]
        snapshot = source._read(folder, name)
        assert snapshot.raw == b"{}" and snapshot.digest == sha256(b"{}").hexdigest()
    with pytest.raises(ExchangeError, match="Размер"):
        Exchange(root, max_bytes=1)._read("TIM", "TIM.json")
    with pytest.raises(ExchangeError, match="имя"):
        source._read("TIM", "../TIM.json")


def test_smb_fails_if_metadata_changes_during_read(smb_tree, monkeypatch):
    root, _ = smb_tree
    original = exchange.smbclient.stat
    count = 0

    def changing(path, **kwargs):
        nonlocal count
        count += 1
        result = original(path, **kwargs)
        result.st_mtime_ns += count
        return result

    monkeypatch.setattr(exchange.smbclient, "stat", changing)
    monkeypatch.setattr(exchange, "sleep", lambda _: None)
    with pytest.raises(ExchangeError) as error:
        Exchange(root)._read("TIM", "TIM.json")
    assert error.value.code == "unstable_file"


@pytest.mark.parametrize(
    ("error", "status"),
    [
        (SMBAuthenticationError("sensitive detail"), "authentication_failed"),
        (socket.gaierror("sensitive detail"), "dns_failure"),
        (PermissionError("sensitive detail"), "permission_denied"),
    ],
)
def test_smb_diagnostics_classify_failure_without_reporting_raw_error(smb_tree, monkeypatch, error, status):
    root, _ = smb_tree

    def fail(*args, **kwargs):
        raise error

    monkeypatch.setattr(exchange.smbclient, "scandir", fail)
    report = exchange._probe_root(root)
    assert report == {
        "mechanism": "direct_smb",
        "explicit_smb_credentials": False,
        "smb_auth": "ambient",
        "status": status,
    }


def test_metadata_worker_preserves_smb_dns_error_without_exception_text(smb_tree, monkeypatch, capfd):
    root, _ = smb_tree

    def fail(*args, **kwargs):
        raise ValueError("sensitive detail") from socket.gaierror(11001, "sensitive detail")

    monkeypatch.setattr(exchange.smbclient, "stat", fail)
    exchange._worker("metadata", root, "Номенклатура", "Номенклатура.json")
    output = capfd.readouterr().out
    result = json.loads(output)
    assert result["error"] == "dns_failure"
    assert result["message"] == exchange.SOURCE_MESSAGES["dns_failure"]
    assert result["mechanism"] == "direct_smb"
    assert result["details"][-1] == {"type": "gaierror", "errno": 11001}
    assert "sensitive detail" not in output


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (FileNotFoundError("sensitive detail"), "not_found"),
        (SMBOSError(NtStatus.STATUS_OBJECT_NAME_NOT_FOUND, "sensitive detail"), "not_found"),
        (SMBOSError(NtStatus.STATUS_BAD_NETWORK_NAME, "sensitive detail"), "network_unavailable"),
        (SMBOSError(NtStatus.STATUS_SHARING_VIOLATION, "sensitive detail"), "sharing_violation"),
        (PermissionError("sensitive detail"), "permission_denied"),
        (TimeoutError("sensitive detail"), "timeout"),
        (ConnectionError("sensitive detail"), "network_unavailable"),
        (OSError("sensitive detail"), "metadata_failed"),
    ],
)
def test_master_metadata_failure_is_classified_and_logged(tmp_path, monkeypatch, caplog, error, code):
    def fail(*args):
        raise error

    monkeypatch.setattr(Exchange, "_stat", fail)
    with pytest.raises(ExchangeError) as raised:
        Exchange(tmp_path).file_metadata("Номенклатура", "Номенклатура.json")
    assert raised.value.code == code
    assert raised.value.message == exchange.SOURCE_MESSAGES[code]
    assert type(error).__name__ in caplog.text and code in caplog.text
    assert "sensitive detail" not in caplog.text


def test_master_copy_failure_has_specific_message(tmp_path, monkeypatch, caplog):
    folder = tmp_path / "Номенклатура"
    folder.mkdir()
    name = "Номенклатура.json"
    (folder / name).write_text("{}", encoding="utf-8")
    source = Exchange(tmp_path)
    identity = source.file_metadata(folder.name, name)

    def fail(*args):
        raise OSError("sensitive detail")

    monkeypatch.setattr(Exchange, "_open", fail)
    with pytest.raises(ExchangeError) as raised:
        source.copy_file(folder.name, name, tmp_path / "copied.json", identity)
    assert raised.value.code == "copy_failed"
    assert "operation=copy_file" in caplog.text and "OSError" in caplog.text
    assert "sensitive detail" not in caplog.text


def test_smb_credentials_files_are_passed_but_never_reported(smb_tree, tmp_path, monkeypatch):
    root, _ = smb_tree
    monkeypatch.setattr(exchange.sys, "platform", "win32")
    secret = tmp_path / "password"
    secret.write_text("test-password\n", encoding="utf-8")
    monkeypatch.setenv("KANZLER_SMB_USERNAME", "test-account")
    monkeypatch.setenv("KANZLER_SMB_PASSWORD", "lower-priority")
    monkeypatch.setenv("KANZLER_SMB_PASSWORD_FILE", str(secret))
    original = exchange.smbclient.scandir

    def scandir(path, **kwargs):
        assert kwargs["username"] == "test-account"
        assert kwargs["password"] == "test-password"
        return original(path, **kwargs)

    monkeypatch.setattr(exchange.smbclient, "scandir", scandir)
    report = exchange._probe_root(root)
    assert report["smb_auth"] == "service_credentials"
    assert "test-password" not in str(report) and "test-account" not in str(report)
