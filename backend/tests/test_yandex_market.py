import io
import json
from datetime import UTC, date, datetime
from hashlib import sha256
from time import monotonic, sleep
from zipfile import ZipFile

import httpx
import pytest
from app.core.config import Settings
from app.main import create_app
from app.modules.yandex_market_diagnostics import service
from app.modules.yandex_market_diagnostics.api_data import batches
from app.modules.yandex_market_diagnostics.router import DownloadRequest
from app.shared.marketplaces.yandex_market import client as market_http
from app.shared.marketplaces.yandex_market.archive import inspect_zip
from app.shared.marketplaces.yandex_market.client import MarketError, YandexMarketClient, approved_report_url
from app.shared.marketplaces.yandex_market.sources import LABELS, applicable, report_requests
from fastapi.testclient import TestClient

BASE = "/api/yandex-market"
SETTINGS = "/api/settings/connections"
KEY = "synthetic-yandex-read-key"
CAMPAIGN = {
    "id": 21,
    "domain": "Пример",
    "business": {"id": 100},
    "placementType": "FBY",
    "apiAvailability": "AVAILABLE",
}


def zip_bytes(name="offers.csv", csv="SHOP_SKU;PRICE;CONTACT\nA-01;1200;private-fixture\n"):
    content = io.BytesIO()
    with ZipFile(content, "w") as archive:
        archive.writestr(name, csv)
    return content.getvalue()


def run_job(client, endpoint, body=None):
    created = client.post(f"{BASE}/{endpoint}", json=body)
    assert created.status_code == 202, created.text
    identifier = created.json()["id"]
    deadline = monotonic() + 5
    while monotonic() < deadline:
        job = client.get(f"{BASE}/jobs/{identifier}").json()
        if job["status"] in {"completed", "failed"}:
            return identifier, job["result"]
        sleep(0.015)
    pytest.fail("Задание не завершилось")


@pytest.fixture
def settings(tmp_path):
    return Settings(
        tmp_path,
        f"sqlite:///{(tmp_path / 'local.sqlite').as_posix()}",
        wb_diagnostics=True,
        ozon_diagnostics=True,
        yandex_market_diagnostics=True,
    )


def test_rotation_archives_and_isolation(settings, monkeypatch, caplog):
    calls, downloads = [], []
    original = zip_bytes()
    signed = (
        "https://market-mbi-prod.s3-private.mds.yandex.net/fixture/reports.zip?signature=temporary-fixture"
    )

    def upstream(request):
        path = request.url.path
        calls.append((path, request.headers["Api-Key"]))
        if path.endswith("/auth/token"):
            return httpx.Response(200, json={"result": {"apiKey": {"authScopes": ["ALL_METHODS_READ_ONLY"]}}})
        if path.endswith("/campaigns"):
            if request.url.params.get("pageToken") == "two":
                return httpx.Response(
                    200, json={"campaigns": [{**CAMPAIGN, "id": 22, "placementType": "FBS"}]}
                )
            return httpx.Response(200, json={"campaigns": [CAMPAIGN], "paging": {"nextPageToken": "two"}})
        if path.endswith("/offer-mappings"):
            body = json.loads(request.content)
            if request.url.params.get("pageToken") == "next":
                return httpx.Response(
                    200, json={"result": {"offerMappings": [{"offer": {"offerId": "B-01"}}]}}
                )
            if body["archived"]:
                return httpx.Response(200, json={"result": {"offerMappings": []}})
            return httpx.Response(
                200,
                json={
                    "result": {
                        "offerMappings": [{"offer": {"offerId": "A-01"}}],
                        "paging": {"nextPageToken": "next"},
                    }
                },
            )
        if path.endswith("/offer-cards"):
            return httpx.Response(200, json={"result": {"offerCards": [{"offerId": "A-01"}]}})
        if path.endswith("/shows-sales/generate"):
            assert request.url.params["format"] == "CSV"
            assert json.loads(request.content) == {
                "campaignId": 21,
                "dateFrom": "2026-11-01",
                "dateTo": "2026-11-30",
                "grouping": "OFFERS",
            }
            return httpx.Response(200, json={"result": {"reportId": "report-123"}})
        if path.endswith("/info/report-123"):
            return httpx.Response(200, json={"result": {"status": "DONE", "file": signed}})
        pytest.fail(f"Неожиданный тестовый endpoint {path}")

    def file_host(request):
        assert "Api-Key" not in request.headers and "Cookie" not in request.headers
        assert "Authorization" not in request.headers
        downloads.append(request.url.path)
        return httpx.Response(200, content=original)

    monkeypatch.setattr(
        "app.main.YandexMarketClient",
        lambda: YandexMarketClient(
            httpx.MockTransport(upstream),
            httpx.MockTransport(file_host),
        ),
    )
    with TestClient(create_app(settings)) as client:
        assert client.get(f"{BASE}/status").json()["configured"] is False
        assert client.post(f"{BASE}/connection").status_code == 409
        assert (
            client.patch(SETTINGS, json={"yandex_market_api_key": KEY}).json()["yandex_market_api_key"]
            is True
        )
        assert client.get(f"{BASE}/shops").json() == {"shops": []}
        assert calls == []
        connection, connected = run_job(client, "connection")
        assert len(connected["shops"]) == 2
        assert connected["categories"]["analytics"]["http_status"] is None
        assert connected["categories"]["analytics"]["status"] == "declared"

        identifier, result = run_job(
            client,
            "downloads",
            {
                "sources": ["products", "analytics"],
                "campaign_ids": [21],
                "mode": "full",
                "start": "2026-11-01",
                "end": "2026-11-30",
            },
        )
        assert result["outcome"] == "complete", result
        products, analytics = result["sources"]
        assert (products["pages"], products["records"], products["auxiliary_records"]) == (4, 2, 1)
        assert analytics["records"] == 1 and len(analytics["archives"]) == 1
        root = f"{BASE}/jobs/{identifier}"
        manifest = client.get(f"{root}/data/manifest")
        assert signed not in manifest.text and KEY not in manifest.text
        assert manifest.json()["sources"][1]["reports"][0]["sha256"] == sha256(original).hexdigest()
        preview = client.get(f"{root}/data/analytics?preview=true").json()
        assert preview[0]["records"] == [{"SHOP_SKU": "A-01", "PRICE": "1200"}]
        assert client.get(f"{root}/archives/analytics-0001.zip").content == original
        assert client.get(f"{root}/sheets/analytics-0001-sheet-001.csv").content == (
            b"SHOP_SKU;PRICE;CONTACT\nA-01;1200;private-fixture\n"
        )
        assert client.get(f"{root}/archives/analytics-0002.zip").status_code == 404
        assert downloads == ["/fixture/reports.zip"]
        assert client.get("/api/history").json()["total"] == 0
        assert client.get(f"/api/ozon/jobs/{identifier}").status_code == 404
        assert client.get(f"/api/wildberries/jobs/{identifier}").status_code == 404
        assert client.patch(SETTINGS, json={"yandex_market_api_key": "second-fixture"}).status_code == 200
        assert client.get(f"{BASE}/status").json()["last_connection"] is None
        assert client.get(f"{BASE}/shops").json() == {"shops": []}
        assert client.get(f"{root}/data/products").status_code == 200
        deleted = client.request("DELETE", f"{BASE}/history/selection", json={"ids": [identifier]})
        assert deleted.json()["deleted_ids"] == [identifier]
        assert client.get(f"{root}/archives/analytics-0001.zip").status_code == 404
        assert client.delete(f"{BASE}/history").json()["deleted_ids"] == [connection]
    assert KEY not in caplog.text and signed not in caplog.text


def test_partial_page_and_trustworthy_termination(settings, monkeypatch):
    def respond(request):
        if request.url.path.endswith("/auth/token"):
            return httpx.Response(200, json={"result": {"apiKey": {"authScopes": ["ALL_METHODS_READ_ONLY"]}}})
        if request.url.path.endswith("/campaigns"):
            return httpx.Response(200, json={"campaigns": [CAMPAIGN]})
        return httpx.Response(
            200,
            json={
                "result": {
                    "offerMappings": [{"offer": {"offerId": "A"}}],
                    "paging": {"nextPageToken": "repeated"},
                }
            },
        )

    monkeypatch.setattr(
        "app.main.YandexMarketClient", lambda: YandexMarketClient(httpx.MockTransport(respond))
    )
    with TestClient(create_app(settings)) as client:
        client.patch(SETTINGS, json={"yandex_market_api_key": KEY})
        run_job(client, "connection")
        identifier, result = run_job(client, "downloads", {"sources": ["products"], "mode": "full"})
        assert result["outcome"] == "partial"
        assert result["sources"][0]["diagnostic"]["code"] == "pagination"
        assert len(client.get(f"{BASE}/jobs/{identifier}/data/products").json()) == 1


@pytest.mark.parametrize(
    "name", ["../escape.csv", "/absolute.csv", "C:/drive.csv", "dir/CON.csv", "dir\\outside.csv"]
)
def test_unsafe_archive_names_are_rejected(tmp_path, name):
    path = tmp_path / "archive.zip"
    # The Windows ZIP writer normalizes backslashes, so construct that fixture on the wire.
    content = zip_bytes(name.replace("\\", "/"))
    if "\\" in name:
        content = content.replace(name.replace("\\", "/").encode(), name.encode())
    path.write_bytes(content)
    with pytest.raises(MarketError, match="ZIP отчета"):
        inspect_zip(path, monotonic() + 5)


def test_redirect_is_revalidated():
    def redirect(_):
        return httpx.Response(302, headers={"Location": "https://127.0.0.1/results.zip"})

    client = YandexMarketClient(download_transport=httpx.MockTransport(redirect))
    try:
        with pytest.raises(MarketError) as error:
            list(client.report_chunks("https://storage.yandexcloud.net/a.zip", monotonic() + 5))
        assert error.value.code == "report_host"
    finally:
        client.close()


@pytest.mark.parametrize("status", [400, 401, 403, 420, 429, 500, 502, 503, 504])
def test_report_generation_does_not_repeat_on_http_error(status):
    requests = []

    def reject(request):
        requests.append(request.url)
        assert request.headers["Api-Key"] == KEY
        return httpx.Response(status, json={"error": "fixture-private-text"})

    client = YandexMarketClient(transport=httpx.MockTransport(reject))
    try:
        with pytest.raises(MarketError) as error:
            client.api(KEY, "POST", "/v2/reports/shows-sales/generate", monotonic() + 5, generate=True)
        assert error.value.status == status
        assert "fixture-private-text" not in error.value.message
        assert len(requests) == 1 and requests[0].host == "api.partner.market.yandex.ru"
    finally:
        client.close()


@pytest.mark.parametrize("address", ["127.0.0.1", "10.12.10.2", "::1", "::ffff:127.0.0.1", "fe80::1"])
def test_file_host_resolution_rejects_private_destination(monkeypatch, address):
    monkeypatch.setattr(
        "socket.getaddrinfo",
        lambda *args, **kwargs: [
            (2, 1, 6, "", (address, 443)),
        ],
    )
    client = YandexMarketClient()
    try:
        with pytest.raises(MarketError) as error:
            list(client.report_chunks("https://storage.yandexcloud.net/a.zip", monotonic() + 5))
        assert error.value.code == "report_address"
    finally:
        client.close()


@pytest.mark.parametrize(
    "authority",
    [
        "market-mbi-prod.s3-private.mds.yandex.net.attacker.invalid",
        "some-other-bucket.s3-private.mds.yandex.net",
        "user@market-mbi-prod.s3-private.mds.yandex.net",
        "market-mbi-prod.s3-private.mds.yandex.net:444",
    ],
)
def test_report_rejects_unapproved_authorities(authority):
    with pytest.raises(MarketError) as error:
        approved_report_url(f"https://{authority}/archive?sig=test-secret")
    assert error.value.code == "report_host"
    assert "test-secret" not in str(error.value.diagnostic())


def test_each_report_uses_its_own_period():
    today = date(2026, 12, 11)
    inputs = DownloadRequest(sources=list(LABELS), mode="full", start="2026-11-01", end="2026-11-30")
    options = inputs.options(today)
    shops = [{"campaign_id": 21, "business_id": 100, "model": "FBY"}]
    assert list(report_requests("realization", shops, options)) == [
        {"campaignId": 21, "year": 2026, "month": 11}
    ]
    assert list(report_requests("stocks_market", shops, options)) == [
        {"campaignId": 21, "reportDate": "2026-12-01"}
    ]
    assert list(report_requests("turnover", shops, options)) == [{"campaignId": 21, "date": "2026-11-30"}]
    assert list(report_requests("returns", shops, options)) == [
        {
            "businessId": 100,
            "campaignIds": [21],
            "dateFrom": "2026-11-01",
            "dateTo": "2026-11-30",
        }
    ]


def test_laas_supports_market_stocks_and_movement_only_among_model_specific_sources():
    shops = [{"campaign_id": 25, "business_id": 100, "model": "LAAS"}]
    assert applicable("stocks_market", shops) == shops
    assert applicable("movement", shops) == shops
    assert applicable("turnover", shops) == []
    assert applicable("stocks_seller", shops) == []


def test_orders_cover_inclusive_days_across_windows_and_keep_original_numbers():
    raw = b'{"orders":[{"orderId":9007199254740993,"price":0.1234567890123456789}]}'
    windows = []

    def upstream(request):
        assert request.url.path == "/v1/businesses/100/orders"
        windows.append(json.loads(request.content)["dates"])
        return httpx.Response(200, content=raw)

    client = YandexMarketClient(transport=httpx.MockTransport(upstream))
    try:
        shop = {"campaign_id": 21, "business_id": 100, "model": "FBY"}
        options = {"mode": "full", "start": "2026-11-01", "end": "2026-12-03"}
        records = list(batches(client, KEY, "orders", [shop], options, monotonic() + 5))
        assert windows == [
            {"creationDateFrom": "2026-11-01", "creationDateTo": "2026-12-01"},
            {"creationDateFrom": "2026-12-01", "creationDateTo": "2026-12-04"},
        ]
        assert all(row[1][0]["orderId"] == 9007199254740993 and row[2] == raw for row in records)
    finally:
        client.close()


@pytest.mark.parametrize("availability", ["AVAILABLE", "MANUALLY_DISABLED", "UNKNOWN", None])
def test_mixed_cabinet_and_report_routing(settings, monkeypatch, availability):
    from app.shared.marketplaces.yandex_market import client as market_client

    generation = []
    campaigns = [{**CAMPAIGN, "id": index, "placementType": "FBS"} for index in range(1, 6)] + [
        {**CAMPAIGN, "apiAvailability": availability},
        {**CAMPAIGN, "id": 24, "placementType": "OTHER"},
    ]

    def upstream(request):
        path = request.url.path
        if path.endswith("/auth/token"):
            return httpx.Response(200, json={"result": {"apiKey": {"authScopes": ["ALL_METHODS_READ_ONLY"]}}})
        if path.endswith("/campaigns"):
            return httpx.Response(200, json={"campaigns": campaigns})
        if path.endswith("/generate"):
            generation.append((path, json.loads(request.content)["campaignId"]))
            return httpx.Response(200, json={"result": {"reportId": "empty-report"}})
        if path.endswith("/info/empty-report"):
            return httpx.Response(200, json={"result": {"status": "DONE", "subStatus": "NO_DATA"}})
        pytest.fail(f"Unexpected path {path}")

    monkeypatch.setattr(market_client, "wait", lambda *_: None)
    monkeypatch.setattr(
        "app.main.YandexMarketClient", lambda: YandexMarketClient(httpx.MockTransport(upstream))
    )
    sources = ["stocks_market", "movement", "turnover"]
    with TestClient(create_app(settings)) as client:
        client.patch(SETTINGS, json={"yandex_market_api_key": KEY})
        run_job(client, "connection")
        for identifier in (1, 24):
            assert (
                client.post(
                    f"{BASE}/downloads", json={"sources": sources, "campaign_ids": [identifier]}
                ).status_code
                == 422
            )
        if availability not in (None, "AVAILABLE"):
            assert client.post(f"{BASE}/downloads", json={"sources": sources}).status_code == 422
            assert (
                client.post(f"{BASE}/downloads", json={"sources": sources, "campaign_ids": [21]}).status_code
                == 422
            )
            assert not generation
            return
        operation, result = run_job(client, "downloads", {"sources": sources})
        assert result["outcome"] == "trial"
        assert [campaign for _, campaign in generation] == [21] * 3
        assert all(row["campaign_ids"] == [21] for row in result["sources"])
        root = f"{BASE}/jobs/{operation}/data"
        for source in sources:
            report = client.get(f"{root}/{source}").json()["reports"][0]
            assert (report["state"], report["generation_status"], report["generation_substatus"]) == (
                "empty",
                "DONE",
                "NO_DATA",
            )
            assert client.get(f"{root}/{source}?preview=true").json() == []
        assert (
            client.post(
                f"{BASE}/downloads", json={"sources": ["stocks_seller"], "campaign_ids": [21]}
            ).status_code
            == 422
        )


def test_seller_stocks_real_discovery_shape_and_shared_warehouse():
    requests = []

    def upstream(request):
        path = request.url.path
        if path == "/v2/businesses/100/settings":
            return httpx.Response(200, json={"result": {"settings": {"warehouseModel": "CAMPAIGN"}}})
        body = json.loads(request.content)
        requests.append((path, body, request.url.params.get("pageToken")))
        if path == "/v2/businesses/100/warehouses":
            assert request.url.params["limit"] == "30"
            assert body == {"campaignIds": [1, 2]}
            return httpx.Response(
                200,
                json={
                    "status": "OK",
                    "result": {
                        "warehouses": [{"id": 501, "campaignId": 1}, {"id": 501, "campaignId": 2}],
                        "paging": {},
                    },
                },
            )
        if path == "/v3/businesses/100/warehouses":
            assert request.url.params["limit"] == "30"
            return httpx.Response(
                200,
                json={
                    "status": "OK",
                    "result": {
                        "warehouses": [
                            {"id": 500, "models": [{"placementType": "FBS"}]},
                            {"id": 501, "models": [{"campaignId": 1}, {"campaignId": 2}]},
                        ]
                    },
                },
            )
        assert path == "/v3/businesses/100/offers/stocks" and body["partnerWarehouseId"] == 501
        assert request.url.params["limit"] == "100"
        result = {"partnerWarehouseId": 501, "offers": []}
        if not body["archived"] and "pageToken" not in request.url.params:
            result.update(
                offers=[
                    {
                        "offerId": "fixture",
                        "stocks": [{"type": "FIT", "count": 0}, {"type": "DEFECT", "count": 3}],
                    }
                ],
                paging={"nextPageToken": "another"},
            )
        return httpx.Response(200, json={"status": "OK", "result": result})

    client = YandexMarketClient(httpx.MockTransport(upstream))
    shops = [{"campaign_id": number, "business_id": 100, "model": "FBS"} for number in (1, 2)]
    try:
        pages = list(batches(client, KEY, "stocks_seller", shops, {"mode": "full"}, monotonic() + 10))
    finally:
        client.close()
    assert [len(rows) for _, rows, _ in pages] == [1, 0, 0]
    assert all(scope["campaign_ids"] == [1, 2] for scope, _, _ in pages)
    assert pages[0][1][0]["stocks"] == [{"type": "FIT", "count": 0}, {"type": "DEFECT", "count": 3}]
    assert [call[1]["archived"] for call in requests[2:]] == [False, False, True]


@pytest.mark.parametrize("selected", [(1,), (1, 2)])
def test_stock_trial_on_independent_warehouses(selected):
    queried = []

    def upstream(request):
        path = request.url.path
        if path.endswith("/settings"):
            return httpx.Response(200, json={"result": {"settings": {"warehouseModel": "WAREHOUSE"}}})
        if path.endswith("/warehouses"):
            assert path == "/v3/businesses/100/warehouses" and dict(request.url.params) == {"limit": "30"}
            result = {"warehouses": [{"id": 500 + i, "models": [{"campaignId": i}]} for i in (1, 2)]}
        else:
            assert path == "/v3/businesses/100/offers/stocks" and dict(request.url.params) == {"limit": "10"}
            body = json.loads(request.content)
            queried.append(body["partnerWarehouseId"])
            assert body == {"partnerWarehouseId": queried[-1], "archived": False}
            result = {"partnerWarehouseId": queried[-1], "offers": [{"offerId": "Ёлка", "stocks": []}]}
        return httpx.Response(200, json={"result": result})

    client = YandexMarketClient(httpx.MockTransport(upstream))
    shops = [{"campaign_id": number, "business_id": 100, "model": "FBS"} for number in selected]
    try:
        pages = list(batches(client, KEY, "stocks_seller", shops, {"mode": "trial"}, monotonic() + 10))
    finally:
        client.close()
    assert queried == [500 + number for number in selected]
    assert [scope["campaign_ids"] for scope, _, _ in pages] == [[number] for number in selected]
    assert all(
        rows[0]["offerId"] == "Ёлка" and "Ёлка" == json.loads(raw)["result"]["offers"][0]["offerId"]
        for _, rows, raw in pages
    )


def test_safe_stock_http_diagnostic():
    def upstream(_request):
        return httpx.Response(
            400,
            json={
                "errors": [
                    {
                        "code": "BAD_REQUEST",
                        "message": "Parameter limit must be less than or equal to 30 (rejected value: 100)",
                    }
                ]
            },
        )

    client = YandexMarketClient(httpx.MockTransport(upstream))
    try:
        with pytest.raises(MarketError) as captured:
            client.api(
                KEY,
                "POST",
                "/v2/businesses/100/warehouses",
                monotonic() + 10,
                params={"limit": 100, "pageToken": KEY},
                body={"campaignIds": [1, 2]},
            )
    finally:
        client.close()
    error = captured.value.diagnostic()
    assert error["http_status"] == 400 and error["api_error_code"] == "BAD_REQUEST"
    assert error["message"] == "Допустимый размер страницы — 30. Передано 100."
    assert error["request"]["query"] == {"limit": 100, "page_token_present": True}
    assert KEY not in str(error)


@pytest.mark.parametrize(
    ("message", "expected_delay"),
    [
        ("Hit rate limit of 1 requests per 10 minutes for resource fixture", 80),
        ("Active reports limit exceeded, limit='1'", 15),
        ("Hit rate limit of 4 parallel requests for businessId fixture", 15),
    ],
)
def test_rate_limit_uses_rfc822_reset_for_resource_quota(monkeypatch, message, expected_delay):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 11, 9, 0, tzinfo=UTC).astimezone(tz)

    monkeypatch.setattr(market_http, "datetime", Clock)
    response = httpx.Response(
        420,
        headers={
            "X-RateLimit-Resource-Limit": "1",
            "X-RateLimit-Resource-Remaining": "0",
            "X-RateLimit-Resource-Until": "Fri, 11 Dec 2026 12:01:20 +0300",
            "Retry-After": "15",
        },
        json={"errors": [{"code": "LIMIT_EXCEEDED", "message": message}]},
    )
    error = market_http.upstream_error(
        response,
        "POST",
        "/v2/reports/shows-sales/generate",
        monotonic() + 5,
        {"format": "CSV"},
        {"campaignId": 1},
        True,
    )
    assert error.details["rate_limit"]["resource_reset_seconds"] == 80
    assert error.details["rate_limit"]["retry_after_seconds"] == expected_delay


def test_realization_recognizes_sheet_specific_headers_and_preserves_original(tmp_path):
    original = tmp_path / "realization.zip"
    members = {
        "delivered": "DELIVERY_DATE",
        "transferred_to_delivery": "TRANSFERRED_TO_DELIVERY_DATE",
        "unredeemed": "UNREDEEMED_WAREHOUSE_OR_SC_ACCEPT_DATE",
        "returned": "RETURN_WAREHOUSE_OR_SC_ACCEPT_DATE",
        "lost_items": "COMPENSATION_DATE",
    }
    with ZipFile(original, "w") as archive:
        for sheet, date_column in members.items():
            header = f"EXTRA,ORDER_ID,{date_column},YOUR_SKU,ORGANIZATION\n"
            values = "" if sheet == "lost_items" else "extra,71,2026-11-30,Ёлка,private\n"
            archive.writestr(sheet + ".csv", header + values)
        archive.writestr("unknown.csv", "YOUR_SKU,ORDER_ID\nignored,71\n")
    before = original.read_bytes()
    sheets = inspect_zip(original, monotonic() + 10, source="realization")
    assert [sheet["records"] for sheet in sheets] == [1, 1, 1, 1, 0, None]
    assert sheets[0]["preview"] == [{"ORDER_ID": "71", "DELIVERY_DATE": "2026-11-30", "YOUR_SKU": "Ёлка"}]
    assert sheets[4]["preview"] == [] and "preview" not in sheets[5]
    assert original.read_bytes() == before


@pytest.mark.parametrize("recovers", [True, False])
@pytest.mark.parametrize(("source", "interval"), [("analytics", 600), ("realization", 120)])
def test_generation_retries_only_second_campaign_and_keeps_first(
    settings, monkeypatch, recovers, source, interval
):
    time, generations, polled = [100.0], [], []
    campaigns = [{**CAMPAIGN, "id": number, "placementType": "FBS"} for number in (1, 2)]
    monkeypatch.setattr(market_http, "monotonic", lambda: time[0])
    monkeypatch.setattr(market_http, "sleep", lambda delay: time.__setitem__(0, time[0] + delay))
    monkeypatch.setattr(service, "monotonic", lambda: time[0])
    signed = "https://storage.yandexcloud.net/report.zip?signature=private-fixture"

    def upstream(request):
        path = request.url.path
        if path.endswith("/auth/token"):
            return httpx.Response(200, json={"result": {"apiKey": {"authScopes": ["ALL_METHODS_READ_ONLY"]}}})
        if path.endswith("/campaigns"):
            return httpx.Response(200, json={"campaigns": campaigns})
        if path.endswith("/generate"):
            body = json.loads(request.content)
            expected = {"grouping", "dateFrom", "dateTo"} if source == "analytics" else {"year", "month"}
            assert body.keys() == {"campaignId", *expected}
            generations.append((body["campaignId"], time[0]))
            if body["campaignId"] == 2 and (len(generations) == 2 or not recovers):
                return httpx.Response(
                    420 if source == "realization" or len(generations) == 2 else 429,
                    headers={
                        "Retry-After": "17",
                        "X-RateLimit-Resource-Limit": "1",
                        "X-RateLimit-Resource-Remaining": "0",
                    },
                    json={"errors": [{"code": "LIMIT_EXCEEDED", "message": "Resource limit exceeded"}]},
                )
            return httpx.Response(200, json={"result": {"reportId": f"report-{body['campaignId']}"}})
        polled.append(path.rsplit("/", 1)[-1])
        return httpx.Response(200, json={"result": {"status": "DONE", "file": signed}})

    original = (
        zip_bytes("delivered.csv", "ORDER_ID,YOUR_SKU,DELIVERY_DATE\n42,A-01,2026-11-30\n")
        if source == "realization"
        else zip_bytes()
    )
    monkeypatch.setattr(
        "app.main.YandexMarketClient",
        lambda: YandexMarketClient(
            httpx.MockTransport(upstream),
            httpx.MockTransport(lambda _: httpx.Response(200, content=original)),
        ),
    )
    with TestClient(create_app(settings)) as client:
        client.patch(SETTINGS, json={"yandex_market_api_key": KEY})
        run_job(client, "connection")
        operation, result = run_job(client, "downloads", {"sources": [source]})
        assert result["outcome"] == ("trial" if recovers else "partial")
        row = result["sources"][0]
        assert row["reports_downloaded"] == (2 if recovers else 1)
        assert row.get("unprocessed_campaign_ids") == (None if recovers else [2])
        root = f"{BASE}/jobs/{operation}"
        index = client.get(f"{root}/data/{source}").json()["reports"]
        assert index[1]["planned_wait_seconds"] == ([interval, 17.0] if recovers else [interval, 17.0, 17.0])
        assert index[1]["generation_limits"][0]["rate_limit"] == {
            "kind": "resource",
            "remaining": 0,
            "limit": 1,
            "retry_after_seconds": 17,
        }
        assert client.get(f"{root}/archives/{source}-0001.zip").content == original
    assert generations[:3] == [(1, 100), (2, 100 + interval), (2, 117 + interval)]
    assert polled == (["report-1", "report-2"] if recovers else ["report-1"])


def test_generation_window_applies_across_jobs_without_delaying_other_endpoints(monkeypatch):
    clock, calls, delays = [100.0], [], []
    realization = "/v2/reports/goods-realization/generate"
    analytics = "/v2/reports/shows-sales/generate"
    info = "/v2/reports/info/first"
    monkeypatch.setattr(market_http, "monotonic", lambda: clock[0])

    def upstream(request):
        calls.append((request.url.path, clock[0]))
        headers = {}
        if request.url.path == realization:
            headers = {"X-RateLimit-Resource-Remaining": "0", "X-RateLimit-Resource-Until": "240"}
        return httpx.Response(200, headers=headers, json={"result": {"reportId": "first"}})

    def wait_for_slot(delay):
        delays.append(delay)
        clock[0] += delay

    client = YandexMarketClient(httpx.MockTransport(upstream))
    try:
        with client.report_generation(realization, 1000, wait_for_slot):
            client.api(KEY, "POST", realization, 1000, body={"campaignId": 1}, generate=True)
            client.defer_generation(realization, 120)
            client.api(KEY, "GET", info, 1000)
        with client.report_generation(analytics, 1000, wait_for_slot):
            client.api(KEY, "POST", analytics, 1000, body={"campaignId": 2}, generate=True)
        with client.report_generation(realization, 1000, wait_for_slot):
            client.api(KEY, "POST", realization, 1000, body={"campaignId": 2}, generate=True)
        assert delays == [240]
        assert calls == [(realization, 100), (info, 100), (analytics, 100), (realization, 340)]
    finally:
        client.close()


def test_grouped_seller_preserves_additional_warehouses_and_marks_incomplete(settings, monkeypatch):
    calls = []
    campaigns = [{**CAMPAIGN, "id": number, "placementType": "FBS"} for number in (1, 2, 3)]

    def upstream(request):
        path = request.url.path
        if path.endswith("/auth/token"):
            return httpx.Response(200, json={"result": {"apiKey": {"authScopes": ["ALL_METHODS_READ_ONLY"]}}})
        if path.endswith("/campaigns"):
            return httpx.Response(200, json={"campaigns": campaigns})
        if path.endswith("/settings"):
            return httpx.Response(200, json={"result": {"settings": {"warehouseModel": "CAMPAIGN"}}})
        if path.endswith("/warehouses"):
            return httpx.Response(
                200,
                json={
                    "status": "OK",
                    "result": {
                        "warehouses": [
                            {"id": 501, "campaignId": 1, "groupInfo": {"id": 300}},
                            {"id": 502, "campaignId": 2, "groupInfo": {"id": 300}},
                            {"id": 503, "campaignId": 3},
                        ]
                    },
                },
            )
        calls.append(path)
        if path == "/v2/campaigns/3/offers/stocks":
            return httpx.Response(
                200, json={"status": "OK", "result": {"warehouses": [{"warehouseId": 503}]}}
            )
        assert path == "/v2/campaigns/1/offers/stocks"
        offer = {"offerId": "fixture", "stocks": []}
        return httpx.Response(
            200,
            json={
                "status": "OK",
                "result": {
                    "warehouses": [
                        {"warehouseId": 501, "offers": [offer]},
                        {"warehouseId": 900, "offers": [offer]},
                    ]
                },
            },
        )

    monkeypatch.setattr(
        "app.main.YandexMarketClient", lambda: YandexMarketClient(httpx.MockTransport(upstream))
    )
    with TestClient(create_app(settings)) as client:
        client.patch(SETTINGS, json={"yandex_market_api_key": KEY})
        run_job(client, "connection")
        operation, result = run_job(client, "downloads", {"sources": ["stocks_seller"]})
        assert result["outcome"] == "partial"
        row = result["sources"][0]
        assert row["records"] == 1
        assert row["diagnostic"]["field"] == "offers"
        assert row["diagnostic"]["endpoint"] == "POST /v2/campaigns/3/offers/stocks"
        data = client.get(f"{BASE}/jobs/{operation}/data/stocks_seller").json()
        assert len(data[0]["response"]["result"]["warehouses"]) == 2
        assert data[0]["scope"]["response_warehouses"][-1] == {"warehouse_id": 900, "kind": "unconfirmed"}
        assert data[0]["scope"]["campaign_ids"] == [1, 2]
        assert calls == ["/v2/campaigns/1/offers/stocks", "/v2/campaigns/3/offers/stocks"]


@pytest.mark.parametrize(
    ("result", "code"),
    [
        ({"status": "DONE"}, "report_missing_file"),
        ({"status": "FAILED"}, "report_failed"),
        ({"status": "FAILED", "subStatus": "RESOURCE_NOT_FOUND"}, "report_not_found"),
        ({"status": "FAILED", "subStatus": "TOO_LARGE"}, "report_too_large"),
    ],
)
def test_report_terminal_failures_are_not_empty(result, code):
    from app.modules.yandex_market_diagnostics.service import poll

    client = YandexMarketClient(httpx.MockTransport(lambda _: httpx.Response(200, json={"result": result})))
    try:
        metadata = {}
        with pytest.raises(MarketError) as error:
            poll(client, KEY, "fixture", monotonic() + 5, lambda _: None, metadata)
        assert error.value.code == code
        assert metadata["generation_status"] == result["status"]
    finally:
        client.close()


def test_refreshes_report_link_once_without_generating_again(settings, monkeypatch, caplog):
    from app.shared.marketplaces.yandex_market import client as market_client

    file_origin = "https://market-mbi-prod.s3-private.mds.yandex.net"
    counts = {"generate": 0, "info": 0}

    def upstream(request):
        path = request.url.path
        if path.endswith("/auth/token"):
            return httpx.Response(200, json={"result": {"apiKey": {"authScopes": ["ALL_METHODS_READ_ONLY"]}}})
        if path.endswith("/campaigns"):
            return httpx.Response(200, json={"campaigns": [CAMPAIGN]})
        if path.endswith("/generate"):
            counts["generate"] += 1
            return httpx.Response(200, json={"result": {"reportId": "test-report"}})
        counts["info"] += 1
        status = "PROCESSING" if counts["info"] == 1 else "DONE"
        return httpx.Response(
            200,
            json={"result": {"status": status, "file": f"{file_origin}/{counts['info']}?sig=secret-example"}},
        )

    def file_host(request):
        assert not {"api-key", "cookie", "authorization"} & set(request.headers)
        if request.url.path == "/2":
            return httpx.Response(403)
        if request.url.path == "/3":
            return httpx.Response(302, headers={"Location": "https://storage.yandexcloud.net/redirect"})
        assert request.url.path == "/redirect"
        return httpx.Response(200, content=zip_bytes("unrecognized.json"))

    monkeypatch.setattr(market_client, "wait", lambda *_: None)
    monkeypatch.setattr("app.modules.yandex_market_diagnostics.service.wait", lambda *_: None)
    monkeypatch.setattr(
        "app.main.YandexMarketClient",
        lambda: YandexMarketClient(httpx.MockTransport(upstream), httpx.MockTransport(file_host)),
    )
    with TestClient(create_app(settings)) as client:
        client.patch(SETTINGS, json={"yandex_market_api_key": KEY})
        run_job(client, "connection")
        identifier, result = run_job(client, "downloads", {"sources": ["orders_report"]})
        assert counts == {"generate": 1, "info": 3}
        assert result["outcome"] == "partial" and result["sources"][0]["records"] is None
        assert result["sources"][0]["diagnostic"]["code"] == "unknown_sheets"
        assert "secret-example" not in client.get(f"{BASE}/jobs/{identifier}/data/manifest").text
    assert "secret-example" not in caplog.text
