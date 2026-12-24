import json
from dataclasses import replace
from time import monotonic, sleep

import httpx
import pytest
from app.core.config import Settings
from app.main import create_app
from app.shared import exchange
from app.shared.marketplaces.wildberries.client import RateLimiter, WildberriesClient
from app.shared.models import Setting
from fastapi.testclient import TestClient

URL = "/api/settings/connections"
ABSENT = dict.fromkeys(
    ("smb_username", "smb_password", "wb_token", "ozon_client_id", "ozon_api_key", "yandex_market_api_key"),
    False,
)
VALUES = {"smb_username": "fixture-user", "smb_password": " fixture pass ", "wb_token": "fixture-store-token"}
PRESENT = {**ABSENT, **dict.fromkeys(VALUES, True)}
LAMODA_FIELDS = tuple(
    f"lamoda_{model}_{name}"
    for model in ("fbo", "fbs")
    for name in ("client_id", "client_secret", "seller_id")
)
ABSENT.update(dict.fromkeys(LAMODA_FIELDS, False))
PRESENT.update(dict.fromkeys(LAMODA_FIELDS, False))


@pytest.fixture
def settings(tmp_path, monkeypatch):
    for suffix in ("USERNAME", "PASSWORD", "USERNAME_FILE", "PASSWORD_FILE"):
        monkeypatch.delenv(f"KANZLER_SMB_{suffix}", raising=False)
    monkeypatch.setattr(exchange, "EMBEDDED_SMB_CREDENTIALS", (None, None))
    return Settings(tmp_path, f"sqlite:///{(tmp_path / 'test.sqlite').as_posix()}", wb_diagnostics=True)


def test_initial_presence_and_independent_updates(settings, caplog):
    app = create_app(settings)
    with TestClient(app, base_url="http://dev.example") as client:
        assert client.get(URL).json() == ABSENT
        for key, value in VALUES.items():
            response = client.patch(URL, json={key: value})
            assert response.status_code == 200
            assert response.json()[key]
        assert client.patch(URL, json={}).json() == PRESENT
        assert client.get(URL).headers["cache-control"] == "no-store"
        assert client.get(URL).json() == PRESENT
        assert client.get("/api/wildberries/status").json()["configured"]
        assert client.patch(URL, json={"smb_password": ""}).status_code == 422
        assert client.patch(URL, json={"smb_username": "•••"}).status_code == 422
        assert client.patch(URL, json={"wb_token": None}).status_code == 422
        assert (
            client.patch(
                URL, json={"wb_token": "fixture-token"}, headers={"Origin": "http://remote.example"}
            ).status_code
            == 403
        )
        with app.state.sessions() as db:
            assert {key: db.get(Setting, "connections").value[key] for key in VALUES} == VALUES
    with TestClient(create_app(settings)) as client:
        assert client.get(URL).json() == PRESENT
    assert all(value not in caplog.text for value in VALUES.values())


def test_preserves_fallbacks_and_other_settings(settings, monkeypatch, tmp_path):
    monkeypatch.setattr(exchange, "EMBEDDED_SMB_CREDENTIALS", ("embedded-user", "embedded-password"))
    settings = replace(settings, wb_api_token="fallback-token")
    with TestClient(create_app(settings)) as client:
        assert client.get(URL).json() == PRESENT
    configuration = tmp_path / "smb-password"
    configuration.write_text(" password-from-file \n", encoding="utf-8")
    monkeypatch.setenv("KANZLER_SMB_USERNAME", "environment-user")
    monkeypatch.setenv("KANZLER_SMB_PASSWORD", "environment-password")
    monkeypatch.setenv("KANZLER_SMB_PASSWORD_FILE", str(configuration))
    app = create_app(settings)
    with TestClient(app) as client:
        with app.state.sessions.begin() as db:
            db.add(Setting(key="unrelated", value={"configured": True}))
        assert client.get(URL).json() == PRESENT
        assert client.patch(URL, json={"smb_username": "new-user"}).json() == PRESENT
        saved = app.state.connections.smb_overrides()
        assert exchange._smb_value("smb_username", saved) == "new-user"
        assert exchange._smb_value("smb_password", saved) == " password-from-file "
        with app.state.sessions() as db:
            assert db.get(Setting, "unrelated").value == {"configured": True}


def test_rotated_token_used_at_next_request(settings, monkeypatch):
    seen = []
    clock = [0.0]

    def respond(request):
        seen.append(request.headers["Authorization"])
        return httpx.Response(200, json={"Status": "OK"})

    def factory(token):
        return WildberriesClient(
            token,
            transport=httpx.MockTransport(respond),
            limiter=RateLimiter(lambda: clock[0], lambda delay: clock.__setitem__(0, clock[0] + delay)),
        )

    monkeypatch.setattr("app.main.WildberriesClient", factory)
    with TestClient(create_app(replace(settings, wb_api_token="fallback-token"))) as client:
        assert client.get(URL).json() == {**ABSENT, "wb_token": True}
        assert seen == []
        old_id = client.post("/api/wildberries/connection").json()["id"]
        assert wait_for_job(client, old_id)["result"]["outcome"] == "complete"
        assert client.patch(URL, json={"wb_token": VALUES["wb_token"]}).json()["wb_token"]
        assert seen == ["fallback-token"] * 6
        job_id = client.post("/api/wildberries/connection").json()["id"]
        assert wait_for_job(client, job_id)["result"]["outcome"] == "complete"
        assert seen[6:] == [VALUES["wb_token"]] * 6
        history = client.get(f"/api/wildberries/history?limit=1&anchor={old_id}").json()
        assert history["offset"] == 1
        assert history["items"][0]["id"] == old_id
        assert history["items"][0]["kind"] == "connection"
        assert history["items"][0]["outcome"] == "complete"
        assert "result" not in history["items"][0]
        assert VALUES["wb_token"] not in json.dumps(history)
        assert client.get("/api/history").json()["total"] == 0


def test_smb_operations_keep_snapshot_and_send_overrides_through_stdin(settings, monkeypatch):
    observed = []

    def run_subprocess(argv, **kwargs):
        assert all(secret not in " ".join(argv) for secret in VALUES.values())
        observed.append(json.loads(kwargs["input"]))
        kwargs["stdout"].write(b'{"files":["source.json"]}\n')

    app = create_app(settings)
    with TestClient(app) as client:
        transport = exchange.Exchange(
            r"\\fictional-host\share",
            startup_error="authentication_failed",
            override_loader=app.state.connections.smb_overrides,
        )
        monkeypatch.setattr(exchange.subprocess, "run", run_subprocess)
        original = transport.snapshot()
        with pytest.raises(exchange.ExchangeError, match="авторизоваться"):
            original.files("TIM", ".json")
        client.patch(URL, json=VALUES)
        assert observed == []
        updated = transport.snapshot()
        client.patch(URL, json={"smb_password": "second-fixture"})
        assert updated.files("TIM", ".json") == ["source.json"]
        assert transport.snapshot().files("TIM", ".json") == ["source.json"]
        assert observed == [
            {"smb_username": VALUES["smb_username"], "smb_password": VALUES["smb_password"]},
            {"smb_username": VALUES["smb_username"], "smb_password": "second-fixture"},
        ]


def wait_for_job(client, job_id):
    deadline = monotonic() + 5
    while monotonic() < deadline:
        job = client.get(f"/api/wildberries/jobs/{job_id}").json()
        if job["status"] in {"completed", "failed"}:
            return job
        sleep(0.02)
    pytest.fail("Задание не завершилось")


def test_source_paths_migration_and_smb_snapshot(settings, tmp_path, monkeypatch):
    settings = replace(settings, exchange_dir=tmp_path, master_exchange_dir=tmp_path / "separate")
    url = "/api/settings/source-paths"
    with TestClient(create_app(settings)) as client:
        assert client.get(url, headers={"Origin": "http://another.invalid"}).status_code == 403
        paths = client.get(url).json()
        assert paths["root"] == str(tmp_path)
        assert paths["Номенклатура"] == str(tmp_path / "separate" / "Номенклатура" / "Номенклатура.json")
        assert client.patch(URL, json=VALUES).is_success
        custom = r"\\host\share\запас\Показатель.json"
        assert client.patch(URL, json={"paths": {"TIM": custom}}).is_success
        assert (
            client.patch(URL, json={"paths": {"TIM": "https://user:bad@host/path.json"}}).status_code == 422
        )
        assert client.patch(URL, json={"paths": {"secret": "foo.json"}}).status_code == 422
    calls = []

    def remote(operation, root, *args, **kwargs):
        calls.append((operation, root, args, kwargs["overrides"]))
        if operation == "files":
            return {"files": ["Показатель.json"]}, b""
        return {"modified_ns": 100}, b"{}"

    with TestClient(create_app(replace(settings, exchange_dir=None))) as client:
        monkeypatch.setattr(exchange, "_remote", remote)
        assert client.get(url).json() == {**paths, "TIM": custom}
        assert all(value not in client.get(url).text for value in VALUES.values())
        assert client.app.state.connections.source("TIM").read_json("TIM").raw == b"{}"
        assert calls[1][0] == "read"
        assert calls[1][1].rstrip("\\") == r"\\host\share"
        assert calls[1][2][:2] == ("запас", "Показатель.json")
        assert calls[1][3] == {k: v for k, v in VALUES.items() if k.startswith("smb_")}


def test_all_exchange_inputs_resolve_custom_locations(settings, tmp_path):
    from app.shared.source_paths import DEFAULT_FILES

    root = tmp_path / "exchanges"
    root.mkdir()
    paths = {"root": str(root)}
    for key, filename in DEFAULT_FILES.items():
        directory = root / ("new-" + key)
        directory.mkdir()
        name = directory / "different.json"
        name.write_bytes(key.encode())
        paths[key] = str((name if filename else directory).relative_to(root))
    with TestClient(create_app(settings)) as client:
        assert client.patch(URL, json={"paths": paths}).is_success
        assert client.get("/api/settings/source-paths").json().items() >= paths.items()
        for key, filename in DEFAULT_FILES.items():
            source = client.app.state.connections.source(key)
            assert source.files(key, ".json") == ["different.json"]
            file = source.read_json(key) if filename else source.read(key, "different.json")
            assert file.raw == key.encode()
