import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from threading import Barrier, Event
from uuid import uuid4

import pytest
from app.core.config import Settings
from app.integrations.onec.client import BridgeClient
from app.integrations.onec.config import OneCSettings
from app.integrations.onec.errors import OneCError
from app.integrations.onec.service import OneCService, ReadDataset
from app.main import create_app
from fastapi.testclient import TestClient
from mcp import StdioServerParameters

FIXTURE = Path(__file__).parent / "fixtures" / "onec_fake_bridge.py"
DATASET = ReadDataset("Справочник.ТестовыеТовары", ("Количество", "Наименование", "Активен"))


class FakeBridge(BridgeClient):
    def parameters(self, connection):
        return StdioServerParameters(
            command=sys.executable, args=["-X", "utf8", str(FIXTURE), str(connection.config)]
        )


@pytest.fixture
def synthetic_settings(tmp_path):
    def create(mode="success", timeout=5, concurrency=1):
        config = tmp_path / "private.bridge.json"
        secret = uuid4().hex
        config.write_text(
            json.dumps(
                {
                    "kind": "server",
                    "server": "example.invalid",
                    "ref": "SyntheticDB",
                    "user": "fixture-user",
                    "password": secret,
                    "test_mode": mode,
                }
            ),
            encoding="utf-8",
        )
        return OneCSettings(
            True, sys.executable, str(config), timeout, concurrency, data_reads_verified=True
        ), secret

    return create


def test_sdk_stdio_success_and_scoped_reads(synthetic_settings, caplog):
    settings, secret = synthetic_settings("stderr")
    service = OneCService(
        settings, client=FakeBridge(), registered_queries={"fixture": "ВЫБРАТЬ &Количество"}
    )
    assert service.status().status == "not_checked"
    connected = service.check()
    assert (connected.status, connected.database) == ("connected", "SyntheticDB")
    assert connected.last_successful_check is not None
    assert service.status() == connected
    assert service.configuration()["Конфигурация"]["Имя"] == "Тест"
    assert service.metadata(find="товар")["Категории"] == ["Справочники"]
    assert service.structure(DATASET.table)["Таблицы"][0]["Имя"] == DATASET.table
    rows = service.query(DATASET, limit=1)["Строки"]
    assert rows == [{"Количество": 17.25, "Наименование": "Тестовая позиция", "Активен": True}]
    assert (
        service.execute_registered("fixture", parameters={"Количество": 17.25})["Строки"][0]["Итого"] == 17.25
    )
    assert secret not in caplog.text


@pytest.mark.parametrize(
    ("mode", "expected"),
    [
        ("offline", "unavailable"),
        ("auth", "authentication"),
        ("auth_tool", "authentication"),
        ("timeout", "timeout"),
        ("crash", "process"),
        ("malformed", "protocol"),
        ("changed_schema", "tool"),
    ],
)
def test_sanitized_bridge_failures(synthetic_settings, caplog, capfd, mode, expected):
    settings, secret = synthetic_settings(mode, timeout=1.5 if mode == "timeout" else 4)
    service = OneCService(settings, client=FakeBridge())
    started = time.monotonic()
    status = service.check()
    assert time.monotonic() - started < 12
    assert status.status == "unavailable" and status.error_code == expected
    assert status == service.status()
    captured = capfd.readouterr()
    for output in (status.model_dump_json(), caplog.text, captured.out, captured.err):
        for private in (secret, "fixture-user", "example.invalid", settings.bridge_config):
            assert private not in output


def test_retry_launches_fresh_session_after_failure(synthetic_settings):
    settings, _ = synthetic_settings("recover")
    service = OneCService(settings, client=FakeBridge())
    assert service.check().error_code == "process"
    assert service.check().status == "connected"


def test_requires_verified_read_only_profile_before_fetching_rows(synthetic_settings):
    settings, _ = synthetic_settings()
    service = OneCService(
        replace(settings, data_reads_verified=False),
        registered_queries={"fixture": "ВЫБРАТЬ &Количество"},
    )
    for run in (lambda: service.query(DATASET), lambda: service.execute_registered("fixture")):
        with pytest.raises(OneCError) as caught:
            run()
        assert caught.value.code == "read_not_verified"


def test_read_approval_does_not_carry_over_to_changed_profile(synthetic_settings):
    settings, _ = synthetic_settings()
    service = OneCService(settings)
    config = Path(settings.bridge_config)
    options = json.loads(config.read_text(encoding="utf-8"))
    options["server"] = "another.example.invalid"
    config.write_text(json.dumps(options), encoding="utf-8")
    with pytest.raises(OneCError) as caught:
        service.query(DATASET)
    assert caught.value.code == "read_not_verified"


def test_missing_and_invalid_configuration(tmp_path, synthetic_settings, monkeypatch):
    assert OneCService(OneCSettings()).check().error_code == "not_configured"
    settings, _ = synthetic_settings()
    assert (
        OneCService(replace(settings, bridge_exe=str(tmp_path / "missing.exe"))).check().error_code
        == "bridge"
    )
    assert OneCService(replace(settings, bridge_config="relative.json")).check().error_code == "config"
    assert (
        OneCService(replace(settings, bridge_config=str(tmp_path / "missing.json"))).check().error_code
        == "config"
    )
    assert (
        OneCService(replace(settings, bridge_config=str(Path.cwd() / "private.json"))).check().error_code
        == "config_location"
    )
    Path(settings.bridge_config).write_text("{broken", encoding="utf-8")
    assert OneCService(settings).check().error_code == "config"
    monkeypatch.setenv("KANZLER_1C_ENABLED", "1")
    monkeypatch.setenv("KANZLER_1C_CONCURRENCY", "10")
    assert OneCService(OneCSettings.from_env()).status().error_code == "settings"


def test_forbidden_operations_do_not_start_bridge(synthetic_settings):
    settings, _ = synthetic_settings()
    client = FakeBridge()
    service = OneCService(settings, client=client)
    for operation in (
        lambda: client.call(settings.connection(), 1, (("reveal", {"text": "token"}),)),
        lambda: service.execute_registered("ВЫБРАТЬ"),
        lambda: OneCService(settings, registered_queries={"write": "УДАЛИТЬ"}),
        lambda: OneCService(settings, registered_queries={"batch": "ВЫБРАТЬ 1; ВЫБРАТЬ 2"}),
        lambda: service.query(DATASET, limit=1000),
        lambda: service.query(DATASET, filters=({"field": "НеРазрешено"},)),
        lambda: ReadDataset("Справочник.Позиции; Команда", ("Код",)),
    ):
        with pytest.raises(OneCError) as captured:
            operation()
        assert captured.value.code == "denied"


def test_connection_budget_is_independent_and_releases_after_error(synthetic_settings):
    settings, _ = synthetic_settings(concurrency=2)
    ready = Barrier(3, timeout=5)
    release = Event()

    class BlockingBridge(BridgeClient):
        def call(self, *args):
            ready.wait()
            assert release.wait(5)
            raise OneCError("timeout")

    service = OneCService(settings, client=BlockingBridge())
    with ThreadPoolExecutor(max_workers=3) as pool:
        first_two = [pool.submit(service.check) for _ in range(2)]
        ready.wait()
        try:
            assert pool.submit(service.check).result(timeout=1).error_code == "busy"
        finally:
            release.set()
        assert [future.result().error_code for future in first_two] == ["timeout", "timeout"]
    service.close()
    assert service.check().error_code == "unavailable"


def test_api_exposes_only_safe_diagnostics(tmp_path, synthetic_settings, caplog):
    settings, secret = synthetic_settings("auth")
    app = create_app(Settings(tmp_path / "app", "sqlite:///" + (tmp_path / "app" / "app.db").as_posix()))
    with TestClient(app) as web:
        app.state.onec = OneCService(settings, client=FakeBridge())
        status = web.get("/api/integrations/1c/status")
        assert status.json()["status"] == "not_checked"
        response = web.post("/api/integrations/1c/check", json={"tool": "execute_query", "query": secret})
        assert response.status_code == 200
        assert response.json()["error_code"] == "authentication"
        assert set(response.json()) == {
            "status",
            "database",
            "method",
            "last_successful_check",
            "error_code",
            "error",
        }
        assert web.post("/api/integrations/1c/query", json={}).status_code in {404, 405}
        assert web.get("/api/health").json()["status"] == "ok"
    assert secret not in response.text and secret not in caplog.text
