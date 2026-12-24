import json
from contextlib import closing
from dataclasses import replace
from datetime import date, timedelta
from functools import partial
from hashlib import sha256
from itertools import pairwise
from threading import Event
from time import monotonic, sleep, time

import httpx
import pytest
from app.core.config import Settings
from app.main import create_app
from app.modules.ozon_diagnostics.service import run
from app.modules.wildberries_diagnostics.storage import ExportStorage
from app.shared.connection_settings import OzonCredentials
from app.shared.marketplaces.ozon import client as ozon
from app.shared.marketplaces.ozon.checkpoint import AnalyticsCheckpoint
from app.shared.marketplaces.ozon.realization import POSTING_REQUIRED, download_postings
from app.shared.marketplaces.ozon.sources import ACTIVE_LABELS as LABELS
from app.shared.marketplaces.ozon.sources import utc_interval
from app.shared.marketplaces.wildberries.limits import ExportLimits
from app.shared.models import OZON_DIAGNOSTIC_MODULE, WB_DIAGNOSTIC_MODULE, Job, Setting
from fastapi.testclient import TestClient

BASE = "/api/ozon"
SETTINGS = "/api/settings/connections"
CLIENT_ID = "90012900129"
KEY = "synthetic-Ozon-cabinet-key"
CREDENTIALS = OzonCredentials(CLIENT_ID, KEY, "account", "revision")
LARGE_ID = 9007199254740993


def limited_client(responder):
    clock = [0.0]
    limiter = ozon.Limiter(lambda: clock[0], lambda delay: clock.__setitem__(0, clock[0] + delay))
    return ozon.OzonClient(transport=httpx.MockTransport(responder), limiter=limiter)


@pytest.fixture
def settings(tmp_path, monkeypatch):
    monkeypatch.setattr("app.shared.exchange.EMBEDDED_SMB_CREDENTIALS", (None, None))
    return Settings(
        tmp_path,
        f"sqlite:///{(tmp_path / 'isolated.db').as_posix()}",
        ozon_diagnostics=True,
        wb_diagnostics=True,
        wb_api_token="synthetic-wb-key",
        workers=2,
    )


def job_result(client, identifier):
    deadline = monotonic() + 6
    while monotonic() < deadline:
        job = client.get(f"{BASE}/jobs/{identifier}").json()
        if job["status"] in {"completed", "failed"}:
            return job
        sleep(0.01)
    pytest.fail("Задание Ozon не завершилось")


def test_configuration_rotation_and_no_automatic_requests(settings, monkeypatch, caplog):
    calls = []

    def response(request):
        new_key = request.headers["Api-Key"]
        calls.append((request.url.path, request.headers["Client-Id"], new_key))
        return httpx.Response(
            200,
            json={
                "roles": [{"name": "Read only", "methods": ["/v5/product/info/prices"]}],
                "expires_at": "2026-12-15T00:00:00Z",
            },
        )

    monkeypatch.setattr("app.main.OzonClient", lambda: limited_client(response))
    with TestClient(create_app(settings)) as client:
        assert client.get(SETTINGS).json()["wb_token"]
        assert not client.get(f"{BASE}/status").json()["configured"]
        assert client.post(f"{BASE}/connection").status_code == 409
        assert client.patch(SETTINGS, json={"ozon_api_key": KEY}).json()["ozon_api_key"]
        assert not client.get(f"{BASE}/status").json()["configured"]
        assert client.patch(SETTINGS, json={"ozon_client_id": "0"}).status_code == 422
        assert client.patch(SETTINGS, json={"ozon_client_id": CLIENT_ID}).json()["ozon_client_id"]
        assert client.get(f"{BASE}/status").json()["configured"]
        assert not calls
        first_id = client.post(f"{BASE}/connection").json()["id"]
        first = job_result(client, first_id)
        assert first["result"]["categories"]["prices"]["code"] == "declared"
        assert first["result"]["categories"]["finance"]["code"] == "missing_permission"
        assert first["result"]["expires_at"].startswith("2026-12-15")
        assert calls == [("/v1/roles", CLIENT_ID, KEY)]
        assert client.get(f"{BASE}/status").json()["last_connection"]
        assert client.patch(SETTINGS, json={"ozon_api_key": "rotated-fixture-key"}).status_code == 200
        assert client.get(f"{BASE}/status").json()["last_connection"] is None
        assert client.get(f"{BASE}/history").json()["total"] == 1
        assert (
            client.get(f"{BASE}/status", headers={"Origin": "https://untrusted.example"}).status_code == 403
        )
    fallback = replace(settings, ozon_client_id="981", ozon_api_key="fallback-key")
    with TestClient(create_app(fallback)) as client:
        second = job_result(client, client.post(f"{BASE}/connection").json()["id"])
        assert calls[-1] == ("/v1/roles", CLIENT_ID, "rotated-fixture-key")
        for value in (KEY, CLIENT_ID, "rotated-fixture-key"):
            assert value not in json.dumps(second)
            assert value not in caplog.text
    with TestClient(create_app(replace(settings, ozon_diagnostics=False))) as client:
        assert client.get(f"{BASE}/availability").json() == {"enabled": False}
        assert client.get(f"{BASE}/history").status_code == 404


def test_environment_file_priority_and_client_id_only(settings, tmp_path, monkeypatch):
    path = tmp_path / "client-id"
    path.write_text(CLIENT_ID + "\n", encoding="utf-8")
    monkeypatch.setenv("KANZLER_OZON_CLIENT_ID", "987654")
    monkeypatch.setenv("KANZLER_OZON_CLIENT_ID_FILE", str(path))
    monkeypatch.delenv("KANZLER_OZON_API_KEY", raising=False)
    monkeypatch.delenv("KANZLER_OZON_API_KEY_FILE", raising=False)
    resolved = Settings.from_env()
    assert resolved.ozon_client_id == CLIENT_ID
    monkeypatch.setattr(
        "app.main.OzonClient", lambda: limited_client(lambda _: pytest.fail("external request"))
    )
    with TestClient(create_app(replace(settings, ozon_client_id=resolved.ozon_client_id))) as client:
        state = client.get(f"{BASE}/status").json()
        assert state["client_id_configured"] and not state["api_key_configured"] and not state["configured"]


@pytest.mark.parametrize(
    ("status", "body", "error", "attempts"),
    [
        (400, {}, "bad_parameters", 1),
        (400, {"code": 16, "message": KEY}, "authentication", 1),
        (401, {}, "authentication", 1),
        (403, {}, "permission", 1),
        (403, {"message": "Premium subscription is required"}, "subscription", 1),
        (429, {}, "rate_limit", 3),
        (500, {}, "server", 3),
        (503, {}, "server", 3),
        (204, {}, "unexpected_status", 1),
        (302, {}, "unexpected_status", 1),
        (200, [], "invalid_json", 1),
        (200, {"echo": KEY}, "invalid_json", 1),
    ],
)
def test_http_problems_are_safe(status, body, error, attempts):
    observed = []

    def response(request):
        assert request.url.host == "api-seller.ozon.ru"
        assert request.method == "POST"
        assert request.headers["Client-Id"] == CLIENT_ID and request.headers["Api-Key"] == KEY
        observed.append(request)
        return httpx.Response(status, json=body, headers={"Location": "https://untrusted.example"})

    with pytest.raises(ozon.OzonError) as caught:
        client = limited_client(response)
        try:
            client.read(CREDENTIALS, "roles", {}, 300, lambda: None, lambda _: None)
        finally:
            client.close()
    assert caught.value.code == error
    assert KEY not in str(caught.value.diagnostic())
    assert len(observed) == attempts


@pytest.mark.parametrize(
    ("response", "code"),
    [(b"{", "invalid_json"), (b'{"x": NaN}', "invalid_json"), (b'{"large": "1234567890"}', "response_limit")],
)
def test_invalid_or_large_response(response, code, monkeypatch):
    if code == "response_limit":
        monkeypatch.setattr(ozon, "MAX_PAGE_BYTES", 20)
    client = limited_client(lambda _: httpx.Response(200, content=response))
    with pytest.raises(ozon.OzonError) as error:
        client.read(CREDENTIALS, "roles", {}, 90, lambda: None, lambda _: None)
    assert error.value.code == code
    client.close()


@pytest.mark.parametrize(("exc", "code"), [(httpx.ConnectError, "network"), (httpx.ReadTimeout, "timeout")])
def test_network_and_timeout(exc, code):
    def respond(_):
        raise exc(KEY)

    client = limited_client(respond)
    with pytest.raises(ozon.OzonError) as error:
        client.read(CREDENTIALS, "catalog", {}, 90, lambda: None, lambda _: None)
    assert error.value.code == code and KEY not in str(error.value)
    client.close()


def test_analytics_keeps_the_minimum_interval_after_fifty_attempts():
    observed = []
    client = limited_client(lambda _: httpx.Response(200, json={}))
    for _ in range(55):
        client.read(
            CREDENTIALS,
            "analytics",
            {},
            10000,
            lambda: None,
            lambda _: observed.append(client.limiter.clock()),
        )
    assert observed == [number * 60 for number in range(55)]
    client.close()


def test_analytics_quota_survives_limiter_restart(tmp_path, monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(ozon, "time", lambda: clock[0])

    def limiter():
        result = ozon.Limiter(lambda: clock[0], lambda delay: clock.__setitem__(0, clock[0] + delay))
        result.configure_persistence(tmp_path)
        return result

    limiter().acquire("account", "analytics", 1000, lambda: None)
    limiter().acquire("account", "analytics", 1000, lambda: None)
    assert clock[0] >= 65
    limiter().defer("account", "analytics", 300)
    with pytest.raises(ozon.OzonError) as error:
        limiter().acquire("account", "analytics", 1000, lambda: None)
    assert error.value.details["retry_after_seconds"] == 300


def test_scheduled_analytics_resumes_only_completed_days_after_restart(tmp_path, settings):
    options = {
        "kind": "download",
        "sources": ["analytics"],
        "mode": "full",
        "analytics_daily": True,
        "trigger": "automatic",
        "start": "2026-11-01",
        "end": "2026-11-03",
    }
    calls = []

    def responder(fail):
        def reply(request):
            params = json.loads(request.content)
            day = params["date_from"]
            assert day == params["date_to"]
            calls.append(day)
            if day == "2026-11-02" and fail:
                if params["offset"]:
                    return httpx.Response(429, json={"message": "daily quota"})
                return httpx.Response(
                    200,
                    json={
                        "result": {
                            "data": [
                                {"dimensions": [{"id": str(sku)}, {"id": day}], "metrics": [1, 10]}
                                for sku in range(1, 1001)
                            ]
                        }
                    },
                )
            return httpx.Response(
                200,
                json={"result": {"data": [{"dimensions": [{"id": "31"}, {"id": day}], "metrics": [1, 10]}]}},
            )

        return reply

    def perform(id, fail):
        client = limited_client(responder(fail))
        try:
            result, *_ = run(
                client,
                CREDENTIALS,
                [],
                options,
                tmp_path / "results" / id,
                lambda *_: None,
                None,
                storage=ExportStorage(ExportLimits()),
            )
            return result["sources"][0]
        finally:
            client.close()

    first = perform("first", True)
    assert first["completeness"] == "incomplete" and first["processed_windows"] == [
        {"start": "2026-11-01", "end": "2026-11-01"}
    ]
    calls.clear()
    resumed = perform("second", False)
    assert calls == ["2026-11-02", "2026-11-03"]
    assert resumed["reused_days"] == ["2026-11-01"]
    assert resumed["completeness"] == "complete" and resumed["records"] == 3

    # Two failed attempts share a scope. Only the last removal may discard its saved days.
    options.update(_account_ref=CREDENTIALS.account_ref, _key_revision=CREDENTIALS.revision)
    options["end"] = "2026-11-04"

    def failed_attempt(files, opts, directory, progress, sessions):
        transport = limited_client(responder(True))
        try:
            return run(
                transport, CREDENTIALS, files, opts, directory, progress, sessions,
                storage=ExportStorage(ExportLimits()),
            )
        finally:
            transport.close()

    def pages():
        cache = AnalyticsCheckpoint(tmp_path / "ozon_checkpoints", CREDENTIALS, options)
        with closing(cache.connect()) as db:
            return db.execute("SELECT count(*) FROM pages WHERE scope=?", (cache.scope,)).fetchone()[0]

    with TestClient(create_app(settings)) as client:
        ids = []
        for _ in range(2):
            identifier = client.app.state.jobs.submit(OZON_DIAGNOSTIC_MODULE, [], options, runner=failed_attempt)
            job = job_result(client, identifier)
            assert job["result"]["sources"][0]["completeness"] == "incomplete"
            ids.append(identifier)
        assert pages() > 0
        calls.clear()
        for index, identifier in enumerate(ids):
            result = client.request("DELETE", BASE + "/history/selection", json={"ids": [identifier]}).json()
            assert result["deleted_ids"] == [identifier]
            assert (pages() > 0) == (index == 0)
            assert not (tmp_path / "results" / identifier).exists()
        assert not calls


def all_sources_response(request):
    params = json.loads(request.content)
    path = request.url.path
    if path == ozon.METHODS["catalog"]:
        body = {"result": {"items": [{"product_id": LARGE_ID, "offer_id": "SKU-TEST"}], "last_id": ""}}
    elif path == ozon.METHODS["detail"]:
        assert params == {"product_id": [str(LARGE_ID)]}
        body = {"items": [{"id": LARGE_ID, "sources": [{"sku": 70918273}]}]}
    elif path == ozon.METHODS["attributes"]:
        assert params["filter"]["product_id"] == [str(LARGE_ID)]
        body = {"result": [{"id": LARGE_ID, "attributes": []}], "last_id": ""}
    elif path in [ozon.METHODS["prices"], ozon.METHODS["stocks"]]:
        assert params["filter"] == {"visibility": "ALL"}
        return httpx.Response(
            200, content=b'{"items":[{"product_id":9007199254740993,"price":2.000000000019}],"cursor":""}'
        )
    elif path == ozon.METHODS["stocks_ozon"]:
        assert params == {"skus": ["70918273"]}
        body = {"items": [{"sku": 70918273, "warehouse_id": 2}]}
    elif path == ozon.METHODS["stocks_seller"]:
        assert params["sku"] == ["70918273"]
        body = {"products": [{"sku": 70918273}], "has_next": False}
    elif path in [ozon.METHODS["fbo"], ozon.METHODS["fbs"]]:
        assert params["with"]["legal_info"] is False
        assert params["filter"] == {"since": "2026-01-30T21:00:00Z", "to": "2026-01-31T20:59:59.999999Z"}
        body = {
            "postings": [{"id": 8, "status": "delivered", "customer": {"name": "PRIVATE"}}],
            "has_next": False,
            "cursor": "",
        }
    elif path == ozon.METHODS["returns"]:
        assert params["filter"]["logistic_return_date"] == {
            "time_from": "2026-01-30T21:00:00Z",
            "time_to": "2026-01-31T20:59:59.999999Z",
        }
        body = {"returns": [{"id": 2}], "has_next": False}
    elif path == ozon.METHODS["accruals"]:
        assert params["date"] == "2026-01-31"
        body = {"accruals": [{"accrual_id": 812}], "last_id": ""}
    elif path == ozon.METHODS["accrual_types"]:
        assert params == {}
        body = {"accrual_types": [{"type_id": 10}]}
    elif path == ozon.METHODS["realization_daily"]:
        assert params == {"year": 2026, "month": 1, "day": 31}
        body = {"rows": [{"rowNumber": 1, "item": {"sku": 70918273}, "delivery_commission": {"quantity": 1}}]}
    elif path == ozon.METHODS["realization_numbers"]:
        assert params == {"from": "2026-01-31", "to": "2026-01-31"}
        body = {"reports": []}
    elif path == ozon.METHODS["analytics"]:
        assert params["metrics"] == ["ordered_units", "revenue"] and params["dimension"] == ["sku"]
        body = {"result": {"data": [{"metrics": [1, 540], "dimensions": [{"id": "70918273"}]}]}}
    else:
        pytest.fail(f"unexpected endpoint {path}")
    return httpx.Response(200, json=body)


@pytest.mark.parametrize("mode", ["trial", "full"])
def test_all_sources_raw_manifest_and_preview(tmp_path, mode):
    client = limited_client(all_sources_response)
    output = tmp_path / "result"
    result, _, manifest, _, _ = run(
        client,
        CREDENTIALS,
        [],
        {
            "kind": "download",
            "mode": mode,
            "start": "2026-01-31",
            "end": "2026-01-31",
            "sources": list(LABELS),
        },
        output,
        lambda *_: None,
        None,
        storage=ExportStorage(ExportLimits()),
    )
    client.close()
    assert result["outcome"] == ("trial" if mode == "trial" else "complete")
    assert all(row["records"] == 1 for row in result["sources"] if row["source"] != "realization_postings")
    assert result["sources"][0]["saved_responses"] == 3 and result["sources"][0]["pages"] == 1
    for row in result["sources"]:
        raw = (output / (row["source"] + ".json")).read_bytes()
        if row["source"] == "realization_postings":
            assert row["status"] == "empty" and json.loads(raw)["reports"] == []
            assert sha256(raw).hexdigest() == row["files"][0]["sha256"]
            continue
        assert sha256(raw).hexdigest() == row["sha256"]
        assert len(json.loads(raw)) == row["saved_responses"]
        assert all(secret.encode() not in raw for secret in [CLIENT_ID, KEY])
    assert b"2.000000000019" in (output / "prices.json").read_bytes()
    assert str(LARGE_ID).encode() in (output / "products.json").read_bytes()
    assert "PRIVATE" not in (output / "fbo.preview.json").read_text("utf-8")
    assert json.loads(manifest.read_bytes())["account_ref"] == CREDENTIALS.account_ref


@pytest.mark.parametrize("valid_file", [True, False])
def test_closed_posting_report_uses_report_number_and_downloads_without_credentials(
    tmp_path, monkeypatch, valid_file
):
    download = "https://ir.ozone.ru/s3/report.csv"
    content = (",".join(sorted(POSTING_REQUIRED)) + "\n").encode() if valid_file else b"<html></html>"
    calls = []

    def seller(request):
        calls.append((request.url.path, json.loads(request.content)))
        if request.url.path == ozon.METHODS["realization_numbers"]:
            return httpx.Response(
                200, json={"reports": [{"number": "TEST", "from": "2026-01-1", "to": "2026-01-31"}]}
            )
        if request.url.path == ozon.METHODS["realization_posting"]:
            return httpx.Response(200, json={"code": "CODE"})
        return httpx.Response(
            200,
            json={
                "result": {
                    "code": "CODE",
                    "status": "success",
                    "report_type": "finance_realization_number_posting",
                    "file": download,
                }
            },
        )

    def file(request):
        assert str(request.url) == download and "api-key" not in request.headers
        return httpx.Response(200, content=content)

    monkeypatch.setattr(
        "app.modules.ozon_diagnostics.service.download_postings",
        partial(download_postings, transport=httpx.MockTransport(file)),
    )
    client = limited_client(seller)
    output = tmp_path / "reports"
    result, *_ = run(
        client,
        CREDENTIALS,
        [],
        {
            "kind": "download",
            "mode": "full",
            "start": "2026-01-01",
            "end": "2026-01-31",
            "sources": ["realization_postings"],
        },
        output,
        lambda *_: None,
        None,
        storage=ExportStorage(ExportLimits()),
    )
    client.close()
    assert result["outcome"] == ("complete" if valid_file else "failed")
    assert calls[1:] == [
        (ozon.METHODS["realization_posting"], {"number": "TEST"}),
        (ozon.METHODS["report_info"], {"code": "CODE"}),
    ]
    if valid_file:
        assert (output / "realization_postings.001.csv").read_bytes() == content
    else:
        assert result["sources"][0]["diagnostic"]["code"] == "report_file"
        assert not list(output.glob("*.csv")) and not list(output.glob("*.part"))


def test_finance_month_including_two_months_and_empty_pages(tmp_path):
    received = []

    def answer(request):
        params = json.loads(request.content)
        if request.url.path == ozon.METHODS["accrual_types"]:
            return httpx.Response(200, json={"accrual_types": []})
        received.append(params)
        return httpx.Response(200, json={"last_id": "", "accruals": []})

    client = limited_client(answer)
    result, *_ = run(
        client,
        CREDENTIALS,
        [],
        {
            "kind": "download",
            "mode": "full",
            "start": "2026-01-01",
            "end": "2026-02-02",
            "sources": ["finance"],
        },
        tmp_path / "out",
        lambda *_: None,
        None,
        storage=ExportStorage(ExportLimits()),
    )
    assert result["outcome"] == "complete"
    assert [item["date"] for item in received] == [
        (date(2026, 1, 1) + timedelta(days=i)).isoformat() for i in range(33)
    ]
    assert result["sources"][0]["pages"] == 0 and result["sources"][0]["saved_responses"] == 34
    assert utc_interval(date(2026, 1, 1), date(2026, 1, 31)) == (
        "2025-12-31T21:00:00Z",
        "2026-01-31T20:59:59.999999Z",
    )
    client.close()


def test_resize_reuses_cursor_and_failed_page_preserves_partial(tmp_path, monkeypatch):
    monkeypatch.setattr(ozon, "MAX_PAGE_BYTES", 130)
    seen = []

    def answer(request):
        params = json.loads(request.content)
        seen.append((params["cursor"], params["limit"]))
        if not params["cursor"]:
            return httpx.Response(200, json={"items": [{"product_id": 1}], "cursor": "next"})
        if params["limit"] == 100:
            return httpx.Response(200, json={"items": [{"offer_id": "x" * 200}], "cursor": "another"})
        return httpx.Response(200, json={"items": [{"product_id": 1}], "cursor": "next"})

    client = limited_client(answer)
    output = tmp_path / "out"
    result, *_ = run(
        client,
        CREDENTIALS,
        [],
        {"kind": "download", "mode": "full", "sources": ["stocks"]},
        output,
        lambda *_: None,
        None,
        storage=ExportStorage(ExportLimits()),
    )
    assert seen == [("", 100), ("next", 100), ("next", 50)]
    assert result["outcome"] == "partial"
    assert len(json.loads((output / "stocks.json").read_bytes())) == 1
    assert sum(result["sources"][0]["http_attempts"].values()) == 3
    client.close()


def test_history_isolation_selection_and_active_guard(settings, monkeypatch):
    started, release = Event(), Event()

    def respond(request):
        started.set()
        assert release.wait(5)
        return all_sources_response(request)

    monkeypatch.setattr("app.main.OzonClient", lambda: limited_client(respond))
    settings = replace(settings, ozon_client_id=CLIENT_ID, ozon_api_key=KEY)
    app = create_app(settings)
    with TestClient(app) as client:
        with app.state.sessions.begin() as db:
            wb = Job(
                module=WB_DIAGNOSTIC_MODULE,
                title="WB fixture",
                status="completed",
                file_ids=[],
                options={"kind": "connection"},
            )
            db.add(wb)
            db.flush()
            wb_id = wb.id
        identifier = client.post(f"{BASE}/downloads", json={"sources": ["products"]}).json()["id"]
        assert started.wait(3)
        try:
            assert client.delete(f"{BASE}/history").status_code == 409
            assert client.post(f"{BASE}/history/selection", json={"ids": [identifier, wb_id]}).json() == {
                "ids": []
            }
            assert client.get("/api/history").json()["total"] == 0
            assert client.get(f"/api/jobs/{identifier}").status_code == 404
        finally:
            release.set()
        job = job_result(client, identifier)
        assert job["status"] == "completed"
        row = client.get(f"{BASE}/history?anchor={identifier}").json()["items"][0]
        assert row["summary"]["records"] == 1 and row["summary"]["snapshot"]
        assert row["summary"]["duration_seconds"] >= 0
        preview = client.get(f"{BASE}/jobs/{identifier}/data/products?preview=true")
        assert preview.headers["cache-control"] == "no-store"
        assert (
            "attachment"
            in client.get(f"{BASE}/jobs/{identifier}/data/manifest").headers["content-disposition"]
        )
        assert client.get(f"/api/wildberries/jobs/{identifier}").status_code == 404
        assert (
            client.request("DELETE", "/api/wildberries/history/selection", json={"ids": [identifier]}).json()[
                "deleted_ids"
            ]
            == []
        )
        deleted = client.request(
            "DELETE", f"{BASE}/history/selection", json={"ids": [wb_id, identifier]}
        ).json()
        assert deleted["deleted_ids"] == [identifier] and deleted["skipped_ids"] == [wb_id]
        assert client.get(f"{BASE}/jobs/{identifier}/data/products").status_code == 404
        assert client.get("/api/wildberries/history").json()["total"] == 1
        assert client.delete(f"{BASE}/history").status_code == 200


def export_source(tmp_path, client, source, *, progress=lambda *_: None):
    options = {"kind": "download", "mode": "full", "sources": [source]}
    if source in {"returns", "analytics"}:
        options.update(start="2026-11-01", end="2026-11-30")
    folder = tmp_path / source
    result, *_ = run(
        client, CREDENTIALS, [], options, folder, progress, None, storage=ExportStorage(ExportLimits())
    )
    return result["sources"][0], folder


@pytest.mark.parametrize("behavior", ["transient", "split", "isolated", "permission"])
def test_stocks_ozon_server_retry_and_split(tmp_path, behavior):
    requests = []

    def respond(request):
        params = json.loads(request.content)
        if request.url.path == ozon.METHODS["catalog"]:
            return httpx.Response(200, json={"result": {"items": [{"product_id": 17}], "last_id": ""}})
        if request.url.path == ozon.METHODS["detail"]:
            return httpx.Response(200, json={"items": [{"id": 17, "sources": [{"sku": 31}, {"sku": 32}]}]})
        batch = params["skus"]
        requests.append(batch)
        if behavior == "permission":
            return httpx.Response(403)
        if (
            behavior == "transient"
            and len(requests) == 1
            or behavior in {"split", "isolated"}
            and len(batch) == 2
            or behavior == "isolated"
            and batch == ["32"]
        ):
            return httpx.Response(500, json={"code": 13, "message": "private text"})
        return httpx.Response(200, json={"items": [{"sku": sku, "warehouse_id": 1} for sku in batch]})

    client = limited_client(respond)
    row, folder = export_source(tmp_path, client, "stocks_ozon")
    client.close()
    output = json.loads((folder / "stocks_ozon.json").read_bytes())
    stored = [r["sku"] for page in output if page["primary"] for r in page["response"]["items"]]
    if behavior == "transient":
        assert requests == [["31", "32"]] * 2
        assert row["completeness"] == "complete"
        assert stored == ["31", "32"]
    elif behavior == "split":
        assert requests == [["31", "32"]] * 3 + [["31"], ["32"]]
        assert row["completeness"] == "complete"
        assert stored == ["31", "32"]
    elif behavior == "isolated":
        assert row["diagnostic"]["unprocessed_skus"] == ["32"]
        assert row["diagnostic"]["ozon_code"] == 13
        assert row["diagnostic"]["request"]["identifier_count"] == 1
        assert "private text" not in json.dumps(row)
        assert row["completeness"] == "incomplete"
        assert stored == ["31"]
    else:
        assert len(requests) == 1 and row["diagnostic"]["code"] == "permission"
        assert not stored


def test_stocks_seller_finishes_full_large_catalog_after_old_deadline(tmp_path):
    total = 14766
    observed = []

    def respond(request):
        params = json.loads(request.content)
        client.limiter.pause(9)
        path = request.url.path
        if path == ozon.METHODS["catalog"]:
            assert params["limit"] == 1000
            start = int(params["last_id"] or "0")
            end = min(start + params["limit"], total)
            return httpx.Response(
                200,
                json={
                    "result": {
                        "items": [{"product_id": item} for item in range(start + 1, end + 1)],
                        "last_id": str(end),
                        "total": total,
                    }
                },
            )
        if path == ozon.METHODS["detail"]:
            return httpx.Response(
                200,
                json={
                    "items": [
                        {"id": int(item), "sources": [{"sku": int(item)}]} for item in params["product_id"]
                    ]
                },
            )
        batch = params["sku"]
        limit = params["limit"]
        assert limit == 1000 and len(batch) <= 1000
        start = int(params["cursor"] or 0)
        end = min(start + limit, len(batch) * 12)
        observed.append((len(batch), start))
        records = [
            {"sku": batch[i // 12], "warehouse_id": i % 12 + 1, "free_stock": 0} for i in range(start, end)
        ]
        return httpx.Response(
            200, json={"products": records, "cursor": str(end), "has_next": end < len(batch) * 12}
        )

    client = limited_client(respond)
    row, _ = export_source(tmp_path, client, "stocks_seller")
    assert client.limiter.clock() > 18 * 60
    client.close()
    assert row["status"] == "ok"
    assert row["completed_batches"] == 15 and row["records"] == total * 12
    assert sum(start == 0 for _, start in observed) == 15
    assert row["counts_by_method"][ozon.METHODS["catalog"]] == 15
    assert row["counts_by_method"][ozon.METHODS["detail"]] == 15


@pytest.mark.parametrize("behavior", ["valid", "cycle", "unchanged", "repeated_rows", "empty_pending"])
def test_returns_after_eight_pages(tmp_path, behavior):
    cursors = []

    def respond(request):
        params = json.loads(request.content)
        cursor = params["last_id"]
        cursors.append(cursor)
        step = len(cursors)
        if step <= 8:
            ids, has_next = [100 + step * 2, 101 + step * 2], True
        elif step == 9:
            ids = {
                "valid": [22, 21],
                "cycle": [30, 105],
                "unchanged": [30, 117],
                "repeated_rows": [103, 20],
                "empty_pending": [],
            }[behavior]
            has_next = True
        else:
            ids, has_next = [], False
        return httpx.Response(200, json={"returns": [{"id": i} for i in ids], "has_next": has_next})

    client = limited_client(respond)
    row, _ = export_source(tmp_path, client, "returns")
    client.close()
    assert cursors[:9] == [0, *range(103, 119, 2)]
    if behavior == "valid":
        assert cursors[9] == 21
        assert (row["completeness"], row["records"], row["pages"], row["saved_responses"]) == (
            "complete",
            18,
            9,
            10,
        )
    else:
        assert (row["completeness"], row["records"], row["termination"]) == ("incomplete", 16, "pagination")


def analytics_response(start, length):
    return httpx.Response(
        200,
        json={
            "result": {
                "data": [
                    {"dimensions": [{"id": str(k + 1)}], "metrics": [1, 10]}
                    for k in range(start, start + length)
                ]
            }
        },
    )


def test_analytics_full_month_paginates_beyond_old_quota(tmp_path):
    times = []
    requests = []

    def respond(request):
        params = json.loads(request.content)
        requests.append(params)
        times.append(client.limiter.clock())
        if len(times) <= 2:
            return httpx.Response(503)
        offset = params["offset"]
        return analytics_response(offset, 1000 if offset < 51000 else 1)

    client = limited_client(respond)
    row, folder = export_source(tmp_path, client, "analytics")
    client.close()
    assert row["completeness"] == "complete" and row["records"] == 51001
    assert [p["offset"] for p in requests] == [0, 0, *range(0, 52000, 1000)]
    assert {tuple(p["dimension"]) for p in requests} == {("sku",)}
    assert {(p["date_from"], p["date_to"]) for p in requests} == {("2026-11-01", "2026-11-30")}
    assert {tuple(p["metrics"]) for p in requests} == {("ordered_units", "revenue")}
    manifest = json.loads((folder / "manifest.json").read_bytes())
    assert manifest["sources"][0]["metrics"]["dimensions"] == ["sku"]
    assert manifest["sources"][0]["processed_windows"] == [{"start": "2026-11-01", "end": "2026-11-30"}]
    assert all(second - first >= 60 for first, second in pairwise(times))


@pytest.mark.parametrize(
    ("behavior", "termination", "expected_calls"),
    [
        ("upstream_quota", "analytics_daily_quota", [0, 1000]),
        ("frequency", "analytics_rate_limit", [0, 1000, 1000, 1000]),
        ("unknown_quota", "rate_limit", [0, 1000, 1000, 1000]),
        ("duplicate_key", "pagination", [0, 1000]),
        ("duplicate_page", "pagination", [0, 1000]),
    ],
)
def test_analytics_reports_precise_partial_reason(tmp_path, behavior, termination, expected_calls):
    calls = []

    def respond(request):
        params = json.loads(request.content)
        offset = params["offset"]
        calls.append(offset)
        if not offset:
            return analytics_response(0, 1000)
        if behavior == "upstream_quota":
            return httpx.Response(
                429,
                json={"code": 8, "message": "You have reached request rate limit per day"},
                headers={"Retry-After": "7200"},
            )
        if behavior == "frequency":
            return httpx.Response(
                429,
                json={"code": 8, "message": "You have reached request rate limit per second"},
                headers={"Retry-After": "75"},
            )
        if behavior == "unknown_quota":
            return httpx.Response(429, json={"code": 8})
        if behavior == "duplicate_page":
            return analytics_response(0, 1000)
        return analytics_response(999, 2)

    client = limited_client(respond)
    row, folder = export_source(tmp_path, client, "analytics")
    if behavior == "frequency":
        assert client.limiter.clock() == 60 + 2 * 75
    client.close()
    assert row["records"] == 1000 and row["completeness"] == "incomplete"
    assert row["diagnostic"]["request"]["offset"] == 1000
    assert row["termination"] == termination
    if behavior == "upstream_quota":
        assert row["diagnostic"]["http_status"] == 429
        assert row["diagnostic"]["retry_after_seconds"] == 7200
        assert "Ozon сообщил" in row["diagnostic"]["message"]
    assert len(json.loads((folder / "analytics.json").read_bytes())) == 1
    assert calls == expected_calls


def test_retired_analytics_keeps_legacy_quota_and_historical_download(settings, monkeypatch):
    monkeypatch.setattr("app.main.OzonClient", lambda: limited_client(lambda _: analytics_response(0, 1)))
    settings = replace(settings, ozon_client_id=CLIENT_ID, ozon_api_key=KEY)
    app = create_app(settings)
    historical_raw = b'[{"parameters":{"dimension":["sku","day"]},"response":{"result":{"data":[]}}}]'
    with TestClient(app) as http:
        account = app.state.connections.ozon_credentials(create=True).account_ref
        quota_key = f"ozon_analytics_quota:{account}"
        old_quota = {"attempts": [int(time())] * 50}
        with app.state.sessions.begin() as db:
            db.add(Setting(key=quota_key, value=old_quota))
            job = Job(
                module=OZON_DIAGNOSTIC_MODULE,
                title="Старая аналитика",
                status="completed",
                file_ids=[],
                options={"kind": "download", "sources": ["analytics"], "mode": "full"},
            )
            db.add(job)
            db.flush()
            legacy_id = job.id
            folder = settings.data_dir / "results" / legacy_id
            folder.mkdir(parents=True)
            job.result = {
                "kind": "download",
                "outcome": "partial",
                "sources": [{"source": "analytics", "download": True, "records": 0}],
            }
            job.output_path = str(folder / "manifest.json")
            (folder / "analytics.json").write_bytes(historical_raw)
            (folder / "analytics.preview.json").write_bytes(b"[]")
            (folder / "manifest.json").write_bytes(b'{"dimension":["sku","day"]}')
        response = http.post(
            f"{BASE}/downloads",
            json={
                "mode": "trial",
                "sources": ["analytics"],
                "start": "2026-11-01",
                "end": "2026-11-30",
            },
        )
        assert response.status_code == 422
        history = {item["id"]: item for item in http.get(f"{BASE}/history").json()["items"]}
        assert history[legacy_id]["summary"]["sources"] == ["analytics"]
        assert legacy_id in history
        assert http.get(f"{BASE}/jobs/{legacy_id}").json()["result"]["outcome"] == "partial"
        url = f"{BASE}/jobs/{legacy_id}/data"
        assert http.get(f"{url}/analytics").content == historical_raw
        assert http.get(f"{url}/analytics?preview=true").json() == []
        assert http.get(f"{url}/manifest").json() == {"dimension": ["sku", "day"]}
        with app.state.sessions() as db:
            assert db.get(Setting, quota_key).value == old_quota


def test_seller_page_limit_reduction_keeps_the_cursor(tmp_path):
    query = []

    def respond(request):
        if request.url.path != ozon.METHODS["stocks_seller"]:
            return all_sources_response(request)
        params = json.loads(request.content)
        query.append((params["cursor"], params["limit"]))
        if params["limit"] == 1000:
            return httpx.Response(400, json={"message": "limit must be no greater than 100"})
        row = {"sku": 70918273, "warehouse_id": 1 if not params["cursor"] else 2}
        return httpx.Response(200, json={"products": [row], "has_next": not params["cursor"], "cursor": "p2"})

    client = limited_client(respond)
    row, _ = export_source(tmp_path, client, "stocks_seller")
    client.close()
    assert query == [("", 1000), ("", 100), ("p2", 100)]
    assert row["records"] == 2 and row["completeness"] == "complete"


def test_stocks_ozon_can_identify_failed_sku_in_full_batch(tmp_path):
    def respond(request):
        path = request.url.path
        params = json.loads(request.content)
        if path == ozon.METHODS["catalog"]:
            return httpx.Response(200, json={"result": {"items": [{"product_id": 17}], "last_id": ""}})
        if path == ozon.METHODS["detail"]:
            return httpx.Response(
                200,
                json={
                    "items": [{"id": 17, "sources": [{"sku": index} for index in range(100, 200)]}],
                },
            )
        ids = params["skus"]
        if "199" in ids:
            return httpx.Response(500)
        return httpx.Response(200, json={"items": [{"sku": sku, "warehouse_id": 1} for sku in ids]})

    client = limited_client(respond)
    row, _ = export_source(tmp_path, client, "stocks_ozon")
    client.close()
    assert row["diagnostic"]["unprocessed_skus"] == ["199"]
    assert row["records"] == 99
    assert row["completeness"] == "incomplete"


@pytest.mark.parametrize(
    ("mode", "end", "length", "expected"),
    [
        ("trial", "2026-11-30", 1, "trial"),
        ("full", "2026-12-15", 0, "complete"),
        ("full", "2026-11-01", 1, "complete"),
    ],
)
def test_analytics_uses_the_whole_period_even_for_a_sample(tmp_path, mode, end, length, expected):
    calls = []

    def respond(request):
        calls.append(json.loads(request.content))
        if length:
            return httpx.Response(
                200,
                content=b'{"result":{"data":[{"dimensions":[{"id":9007199254740993}],"metrics":[1,1.002030040056]}]}}',
            )
        return analytics_response(0, 0)

    client = limited_client(respond)
    folder = tmp_path / "window"
    result, *_ = run(
        client,
        CREDENTIALS,
        [],
        {"kind": "download", "mode": mode, "sources": ["analytics"], "start": "2026-11-01", "end": end},
        folder,
        lambda *_: None,
        None,
        storage=ExportStorage(ExportLimits()),
    )
    client.close()
    assert calls == [
        {
            "date_from": "2026-11-01",
            "date_to": end,
            "metrics": ["ordered_units", "revenue"],
            "dimension": ["sku"],
            "filters": [],
            "limit": 10 if mode == "trial" else 1000,
            "offset": 0,
        }
    ]
    row = result["sources"][0]
    assert (row["completeness"], row["records"], row["pages"], row["saved_responses"]) == (
        expected,
        length,
        length,
        1,
    )
    assert row["period"] == {"start": "2026-11-01", "end": end}
    if length:
        raw = (folder / "analytics.json").read_bytes()
        assert b"9007199254740993" in raw and b"1.002030040056" in raw
        assert sha256(raw).hexdigest() == row["sha256"]
