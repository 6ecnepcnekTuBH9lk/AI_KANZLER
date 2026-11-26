import json

import pytest
from app.core.config import Settings


def test_windows_reads_local_exchange_config_and_honors_override(tmp_path, monkeypatch):
    local = tmp_path / "onec-exchange.local.json"
    root = tmp_path / "exchange"
    local.write_text(json.dumps({"exchange_dir": str(root)}), encoding="utf-8-sig")
    monkeypatch.setattr("app.core.config.WINDOWS_EXCHANGE_CONFIG", local)
    monkeypatch.setattr("app.core.config.platform", "win32")
    monkeypatch.setenv("KANZLER_1C_EXCHANGE_DIR", " ")
    assert Settings.from_env().exchange_dir == root
    monkeypatch.setenv("KANZLER_1C_EXCHANGE_DIR", str(tmp_path))
    assert Settings.from_env().exchange_dir == tmp_path


def test_linux_uses_deployment_override(tmp_path, monkeypatch):
    local = tmp_path / "onec-exchange.local.json"
    local.write_text(json.dumps({"exchange_dir": str(tmp_path)}), encoding="utf-8")
    monkeypatch.setattr("app.core.config.WINDOWS_EXCHANGE_CONFIG", local)
    monkeypatch.setattr("app.core.config.platform", "linux")
    monkeypatch.delenv("KANZLER_1C_EXCHANGE_DIR", raising=False)
    assert Settings.from_env().exchange_dir is None
    monkeypatch.setenv("KANZLER_1C_EXCHANGE_DIR", str(tmp_path))
    assert Settings.from_env().exchange_dir == tmp_path


@pytest.mark.parametrize(
    "content", [None, "{broken", "[]", '{"exchange_dir": 42}', '{"exchange_dir":"relative"}']
)
def test_invalid_or_absent_local_exchange_config(tmp_path, monkeypatch, content):
    local = tmp_path / "onec-exchange.local.json"
    if content is not None:
        local.write_text(content, encoding="utf-8")
    monkeypatch.setattr("app.core.config.WINDOWS_EXCHANGE_CONFIG", local)
    monkeypatch.setattr("app.core.config.platform", "win32")
    monkeypatch.delenv("KANZLER_1C_EXCHANGE_DIR", raising=False)
    assert Settings.from_env().exchange_dir is None
