import json
import socket
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from functools import partial
from hashlib import file_digest, sha256
from pathlib import Path
from threading import Event
from time import monotonic, sleep
from types import SimpleNamespace
from zipfile import ZipFile

import httpx
import pytest
from app.core.config import Settings
from app.main import create_app
from app.modules.wildberries_diagnostics import service
from app.modules.wildberries_diagnostics.router import DownloadRequest
from app.modules.wildberries_diagnostics.storage import ExportStorage
from app.shared.export_names import report_day
from app.shared.marketplaces.wildberries.client import RateLimiter, WildberriesClient, WildberriesError
from app.shared.marketplaces.wildberries.limits import MIB, ExportLimits
from app.shared.marketplaces.wildberries.sources import FINANCE_PAGE_SIZE, FULL_PAGE_SIZE, pages
from app.shared.models import WB_DIAGNOSTIC_MODULE, Job, Setting, uid
from fastapi import HTTPException
from fastapi.testclient import TestClient

from scripts import package_release

PLACEHOLDER = "synthetic.wildberries.header"
DAY = date(2026, 11, 13)


class Clock:
    value = 0

    def now(self):
        return self.value

    def sleep(self, seconds):
        self.value += seconds


@pytest.fixture
def client_factory():
    clients = []

    def create(handler, token=PLACEHOLDER):
        clock = Clock()
        requests = []

        def transport(request):
            assert request.headers["Authorization"] == PLACEHOLDER
            assert request.url.scheme == "https"
            assert request.url.host.endswith(".wildberries.ru")
            requests.append((request, clock.now()))
            return handler(request)

        client = WildberriesClient(
            token, transport=httpx.MockTransport(transport), limiter=RateLimiter(clock.now, clock.sleep)
        )
        clients.append(client)
        return client, requests

    yield create
    for client in clients:
        client.close()


def raw(status=200, data=b"[]", **kwargs):
    return httpx.Response(status, content=data, **kwargs)


@pytest.mark.parametrize("token", ["", " \t\n"])
def test_empty_token(client_factory, token):
    client, requests = client_factory(lambda _: pytest.fail("network"), token)
    assert not client.configured
    with pytest.raises(WildberriesError, match="не настроен"):
        client.read("sales", {}, 100, lambda: None)
    assert requests == []


@pytest.mark.parametrize(
    ("status", "code", "calls"),
    [
        (400, "bad_parameters", 1),
        (401, "unauthorized", 1),
        (402, "payment_required", 1),
        (403, "forbidden", 1),
        (404, "unavailable_method", 1),
        (500, "server", 3),
        (503, "server", 3),
        (302, "http_error", 1),
    ],
)
def test_http_statuses(client_factory, status, code, calls):
    client, requests = client_factory(
        lambda _: raw(status, PLACEHOLDER.encode(), headers={"Location": "https://example.invalid/"})
    )
    with pytest.raises(WildberriesError) as error:
        client.read("products", {}, 100, lambda: None)
    assert error.value.code == code
    assert error.value.status == status
    assert len(requests) == calls
    assert PLACEHOLDER not in str(error.value.diagnostic())


@pytest.mark.parametrize(
    ("body", "code"),
    [
        (b"[", "invalid_response"),
        (b'{"error":true}', "upstream_error"),
        (json.dumps({"token": PLACEHOLDER}).encode(), "invalid_response"),
        (b'["synthetic\\u002ewildberries.header"]', "invalid_response"),
        (b'{"rows":[],"rows":[]}', "invalid_response"),
    ],
)
def test_untrusted_json(client_factory, body, code):
    client, requests = client_factory(lambda _: raw(data=body))
    with pytest.raises(WildberriesError) as error:
        client.read("prices", {}, 100, lambda: None)
    assert error.value.code == code
    assert len(requests) == 1


def test_type_restriction_and_empty_responses(client_factory):
    client, _ = client_factory(lambda _: raw(403, b'{"detail":"Forbidden token type"}'))
    with pytest.raises(WildberriesError) as error:
        client.read("finance", {}, 100, lambda: None)
    assert error.value.code == "token_type"
    client, _ = client_factory(lambda _: raw(204, b""))
    assert client.read("stocks_wb", {}, 100, lambda: None).body == []
    with pytest.raises(WildberriesError):
        client.read("prices", {}, 100, lambda: None)


@pytest.mark.parametrize("error_type", ["dns", "network", "timeout"])
def test_transient_network_failures(client_factory, error_type):
    def handler(request):
        if error_type == "dns":
            raise httpx.ConnectError("internal", request=request) from socket.gaierror()
        if error_type == "timeout":
            raise httpx.ReadTimeout("internal", request=request)
        raise httpx.ConnectError("internal", request=request)

    client, requests = client_factory(handler)
    with pytest.raises(WildberriesError) as error:
        client.read("products", {}, 100, lambda: None)
    assert [sent for _, sent in requests] == [0, 2, 6]
    assert error.value.code == error_type


@pytest.mark.parametrize(("header", "interval"), [("5", 5), ("bad", 2), ("0", 2), ("inf", 2)])
def test_429_wait_and_retry(client_factory, header, interval):
    responses = iter([raw(429, headers={"X-Ratelimit-Retry": header}), raw()])
    client, requests = client_factory(lambda _: next(responses))
    assert client.read("prices", {}, 100, lambda: None).body == []
    assert [sent for _, sent in requests] == [0, interval]


def test_shared_category_limit_and_retry_ceiling(client_factory):
    client, requests = client_factory(lambda _: raw())
    client.read("stocks_wb", {}, 100, lambda: None)
    client.read("stocks_seller", {}, 100, lambda: None)
    client.read("sales_funnel", {}, 100, lambda: None)
    assert [sent for _, sent in requests] == [0, 20, 40]
    client, calls = client_factory(lambda _: raw(429, headers={"X-Ratelimit-Retry": "120"}))
    with pytest.raises(WildberriesError) as error:
        client.read("prices", {}, 100, lambda: None)
    assert error.value.status == 429
    assert len(calls) == 1


@pytest.mark.parametrize("source", ["prices", "stocks_wb", "stocks_seller", "sales_funnel"])
def test_offset_sources(client_factory, monkeypatch, source):
    monkeypatch.setitem(FULL_PAGE_SIZE, source, 1)
    field = {"prices": "listGoods", "sales_funnel": "products"}.get(source, "items")
    answers = iter([[{"nmId": 1}], [{"nmId": 2}], []])
    client, calls = client_factory(lambda _: httpx.Response(200, json={"data": {field: next(answers)}}))
    result = list(pages(client, source, DAY, DAY, False, "weekly", 100, lambda: None))
    assert [len(page.records) for page in result] == [1, 1, 0]
    requests = [
        json.loads(request.content) if request.method == "POST" else dict(request.url.params)
        for request, _ in calls
    ]
    assert [int(parameters["offset"]) for parameters in requests] == [0, 1, 2]
    if source == "sales_funnel":
        assert requests[0]["selectedPeriod"] == {"start": DAY.isoformat(), "end": DAY.isoformat()}
    else:
        assert "selectedPeriod" not in requests[0]


def test_cards_composite_cursor_and_repeated_cursor(client_factory, monkeypatch):
    monkeypatch.setitem(FULL_PAGE_SIZE, "products", 1)
    answers = iter([1, 2])

    def respond(_):
        return httpx.Response(
            200,
            json={
                "cards": [{"nmID": next(answers)}],
                "cursor": {"total": 1, "updatedAt": "same-time", "nmID": 1},
            },
        )

    client, requests = client_factory(respond)
    with pytest.raises(WildberriesError) as error:
        list(pages(client, "products", None, None, False, "weekly", 100, lambda: None))
    assert error.value.code == "repeated_page"
    params = [json.loads(request.content)["settings"]["cursor"] for request, _ in requests]
    assert params == [{"limit": 1}, {"limit": 1, "updatedAt": "same-time", "nmID": 1}]


def test_repeated_rows_with_different_response_metadata(client_factory, monkeypatch):
    monkeypatch.setitem(FULL_PAGE_SIZE, "prices", 1)
    responses = iter([1, 2])
    client, calls = client_factory(
        lambda _: httpx.Response(200, json={"data": {"listGoods": [{"nmID": 7}]}, "version": next(responses)})
    )
    with pytest.raises(WildberriesError, match="повторил страницу"):
        list(pages(client, "prices", None, None, False, "weekly", 100, lambda: None))
    assert len(calls) == 2


@pytest.mark.parametrize("source", ["orders", "sales"])
def test_daily_statistics_with_equal_change_dates(client_factory, source):
    def respond(request):
        day = request.url.params["dateFrom"]
        assert dict(request.url.params) == {"dateFrom": day, "flag": "1"}
        return httpx.Response(
            200,
            json=[
                {
                    "date": f"{day}T01:00:00",
                    "lastChangeDate": "2026-11-20T01:00:00",
                    "saleID": operation,
                    "barcode": "00123",
                    "supplierArticle": "003",
                }
                for operation in ["S1", "R1"]
            ],
        )

    client, calls = client_factory(respond)
    result = list(pages(client, source, DAY, DAY + timedelta(days=1), False, "weekly", 100, lambda: None))
    assert [len(page.records) for page in result] == [2, 2]
    assert [sent for _, sent in calls] == [0, 60]
    result = list(pages(client, source, DAY, DAY + timedelta(days=1), True, "weekly", 200, lambda: None))
    assert result[0].parameters["dateFrom"] == "2026-11-14"


def test_finance_lossless_id_decimals_and_204(client_factory, tmp_path):
    identifier = 9007199254740999
    body = b'[{"rrdId":9007199254740999,"amount":1.23000000000000000001,"barcode":"00123"}]'
    answers = iter([raw(data=body), raw(204, b"")])
    client, calls = client_factory(lambda _: next(answers))
    result, _, manifest, _, _ = service.run(
        client,
        [],
        {
            "kind": "download",
            "sources": ["finance"],
            "mode": "full",
            "start": DAY.isoformat(),
            "end": DAY.isoformat(),
            "finance_period": "daily",
        },
        tmp_path / "job",
        lambda *_: None,
        None,
    )
    assert [json.loads(req.content)["rrdId"] for req, _ in calls] == [0, identifier]
    stored = (manifest.parent / "finance.json").read_bytes()
    assert body in stored
    saved = json.loads(stored, parse_float=Decimal)
    assert saved[0]["response"][0]["amount"] == Decimal("1.23000000000000000001")
    assert saved[1]["response"] is None
    assert result["sources"][0]["sha256"] == sha256(stored).hexdigest()
    assert result["outcome"] == "complete"
    assert result["sources"][0]["records"] == 1


def monthly_finance(period="daily", **options):
    return {
        "kind": "download",
        "sources": ["finance"],
        "mode": "full",
        "start": "2026-11-01",
        "end": "2026-11-30",
        "finance_period": period,
        **options,
    }


@pytest.mark.parametrize("period", ["daily", "weekly"])
def test_finance_month_continues_past_short_pages_and_old_deadline(client_factory, tmp_path, period):
    def respond(request):
        params = json.loads(request.content)
        assert {
            "dateFrom": "2026-11-01",
            "dateTo": "2026-11-30",
            "period": period,
            "limit": FINANCE_PAGE_SIZE,
        } == {key: value for key, value in params.items() if key != "rrdId"}
        cursor = params["rrdId"]
        return raw(204, b"") if cursor == 20 else httpx.Response(200, json=[{"rrdId": cursor + 1}])

    client, calls = client_factory(respond)
    updates = []
    result, _, manifest, _, _ = service.run(
        client, [], monthly_finance(period), tmp_path / "job", lambda *update: updates.append(update), None
    )
    source = result["sources"][0]
    assert result["outcome"] == "complete"
    assert (source["pages"], source["records"]) == (21, 20)
    assert [instant for _, instant in calls] == [60 * index for index in range(21)]
    assert source["pagination"] == {
        "initial_limit": 5000,
        "used_limits": [5000],
        "adjustments": [],
        "last_rrd_id": 20,
        "terminal_http_status": 204,
    }
    assert json.loads(manifest.read_bytes()) == result
    assert all(percent == 0 for percent, _ in updates)
    assert any("Страниц: 12. Записей: 12." in message and "Ожидание" in message for _, message in updates)


def test_finance_adapts_on_same_cursor_and_keeps_full_fields(client_factory, tmp_path, monkeypatch):
    monkeypatch.setattr("app.shared.marketplaces.wildberries.client.MAX_PAGE_BYTES", 128)
    identifier = 9007199254740999

    def respond(request):
        params = json.loads(request.content)
        if params["rrdId"] == identifier + 1:
            return raw(204, b"")
        if params["rrdId"] == identifier and params["limit"] > 1250:
            return raw(data=b" " * 129)
        number = identifier if params["rrdId"] == 0 else identifier + 1
        return raw(data=f'[{{"rrdId":{number},"commission":-1.234567890123456789}}]'.encode())

    client, calls = client_factory(respond)
    result, _, manifest, _, _ = service.run(
        client, [], monthly_finance(), tmp_path / "job", lambda *_: None, None
    )
    params = [json.loads(request.content) for request, _ in calls]
    assert [(p["rrdId"], p["limit"]) for p in params] == [
        (0, 5000),
        (identifier, 5000),
        (identifier, 2500),
        (identifier, 1250),
        (identifier + 1, 1250),
    ]
    assert [instant for _, instant in calls] == [0, 60, 120, 180, 240]
    source = result["sources"][0]
    assert source["pagination"]["used_limits"] == [5000, 1250]
    assert [item["received_at_least_bytes"] for item in source["pagination"]["adjustments"]] == [129, 129]
    stored = json.loads((manifest.parent / "finance.json").read_bytes(), parse_float=Decimal)
    assert [page["response"][0]["rrdId"] for page in stored[:-1]] == [identifier, identifier + 1]
    assert stored[0]["response"][0]["commission"] == Decimal("-1.234567890123456789")
    assert all("fields" not in p for p in params)


@pytest.mark.parametrize(
    ("scenario", "code"),
    [
        ("oversize", "page_resize_limit"),
        ("empty_200", "finance_missing_end"),
        ("repeated", "repeated_page"),
        ("pages", "page_limit"),
        ("time", "time_limit"),
    ],
)
def test_finance_stops_with_partial_result(client_factory, tmp_path, monkeypatch, scenario, code):
    limits = ExportLimits(
        finance_pages=1 if scenario == "pages" else 240, finance_seconds=55 if scenario == "time" else 21600
    )
    monkeypatch.setattr("app.shared.marketplaces.wildberries.client.MAX_PAGE_BYTES", 128)

    def respond(request):
        if json.loads(request.content)["rrdId"] == 0 or scenario == "repeated":
            return raw(data=b'[{"rrdId":9}]')
        if scenario == "oversize":
            return raw(data=b" " * 129)
        return raw()

    client, calls = client_factory(respond)
    result, _, manifest, _, _ = service.run(
        client, [], monthly_finance(), tmp_path / "job", lambda *_: None, None, storage=ExportStorage(limits)
    )
    summary = result["sources"][0]
    assert result["outcome"] == "partial" and summary["diagnostic"]["code"] == code
    assert summary["pages"] == summary["records"] == 1
    assert summary["pagination"]["last_rrd_id"] == 9
    assert summary["pagination"]["terminal_http_status"] is None
    assert len(json.loads((manifest.parent / "finance.json").read_bytes())) == 1
    if scenario == "oversize":
        assert [json.loads(request.content)["limit"] for request, _ in calls] == [
            5000,
            5000,
            2500,
            1250,
            625,
            312,
            156,
            100,
        ]
        assert summary["diagnostic"]["requested_limit"] == 100
        assert summary["diagnostic"]["limit_bytes"] == 128
    if scenario == "time":
        assert summary["diagnostic"]["limit_seconds"] == 55
        assert len(calls) == 1


def test_finance_trial_uses_one_small_page(client_factory, tmp_path):
    client, calls = client_factory(lambda _: raw(data=b'[{"rrdId":9}]'))
    result, _, _, _, _ = service.run(
        client, [], monthly_finance(mode="trial"), tmp_path / "job", lambda *_: None, None
    )
    assert result["outcome"] == "trial"
    assert json.loads(calls[0][0].content)["limit"] == 10
    assert len(calls) == 1


@pytest.mark.parametrize(
    ("limited", "code"),
    [
        ("source_bytes", "source_size"),
        ("job_bytes", "job_size"),
        ("active_bytes", "active_size"),
        ("free", "disk_space"),
    ],
)
def test_export_byte_and_disk_limits_preserve_previous_page(
    client_factory, tmp_path, monkeypatch, limited, code
):
    limits = ExportLimits(disk_reserve_bytes=100)
    if limited != "free":
        limits = replace(limits, **{limited: 500})
    free = iter([1500, 200])
    if limited == "free":
        monkeypatch.setattr(
            "app.modules.wildberries_diagnostics.storage.disk_usage",
            lambda _: SimpleNamespace(free=next(free)),
        )
    answers = iter([raw(data=b'[{"rrdId":9}]' + b" " * 250), raw(data=b'[{"rrdId":10}]' + b" " * 250)])
    client, _ = client_factory(lambda _: next(answers))
    result, _, manifest, _, _ = service.run(
        client, [], monthly_finance(), tmp_path / "job", lambda *_: None, None, storage=ExportStorage(limits)
    )
    source = result["sources"][0]
    assert source["diagnostic"]["code"] == code and result["outcome"] == "partial"
    assert source["pages"] == 1
    assert source["diagnostic"].get("limit_bytes", source["diagnostic"].get("reserve_bytes")) in (100, 500)
    assert json.loads((manifest.parent / "finance.json").read_bytes())[0]["response"] == [{"rrdId": 9}]


def test_shared_active_quota_releases_only_finished_operations(tmp_path):
    storage = ExportStorage(ExportLimits(active_bytes=600, disk_reserve_bytes=1))
    with storage.operation() as first:
        with first.add_page(tmp_path, 400, 400):
            pass
        with (
            storage.operation() as second,
            pytest.raises(WildberriesError) as error,
            second.add_page(tmp_path, 300, 300),
        ):
            pytest.fail("active quota exceeded")
        assert error.value.code == "active_size"
    with storage.operation() as next_job, next_job.add_page(tmp_path, 300, 300):
        assert next_job.bytes == 0


def test_write_failure_rolls_back_partial_page(client_factory, tmp_path, monkeypatch):
    original = service.write_all
    answers = iter([raw(data=b'[{"rrdId":9}]'), raw(data=b'[{"rrdId":10}]')])
    client, _ = client_factory(lambda _: next(answers))

    def fail_write(stream, data):
        if b'"rrdId":10' in data:
            stream.write(data[:3])
            raise PermissionError("fixture")
        original(stream, data)

    monkeypatch.setattr(service, "write_all", fail_write)
    result, _, manifest, _, _ = service.run(
        client, [], monthly_finance(), tmp_path / "job", lambda *_: None, None
    )
    source = result["sources"][0]
    raw_file = (manifest.parent / "finance.json").read_bytes()
    assert result["outcome"] == "partial" and source["diagnostic"]["code"] == "file_write"
    assert json.loads(raw_file)[0]["response"] == [{"rrdId": 9}]
    assert source["sha256"] == sha256(raw_file).hexdigest() and source["bytes"] == len(raw_file)


@pytest.mark.parametrize("unpublished", ["finance.json", "manifest.json"])
def test_failed_publication_preserves_download(
    history_client, client_factory, tmp_path, monkeypatch, unpublished
):
    app, client, _ = history_client
    answers = iter([raw(data=b'[{"rrdId":9}]'), raw(204, b"")])
    wb, _ = client_factory(lambda _: next(answers))
    app.state.jobs.services[WB_DIAGNOSTIC_MODULE] = partial(
        service.run_with_credentials, wb, lambda: PLACEHOLDER, storage=ExportStorage(ExportLimits())
    )
    original = Path.replace

    def deny(path, target):
        if target.name == unpublished:
            raise PermissionError("fixture")
        return original(path, target)

    monkeypatch.setattr(Path, "replace", deny)
    base = "/api/wildberries"
    identifier = client.post(
        base + "/downloads", json={key: value for key, value in monthly_finance().items() if key != "kind"}
    ).json()["id"]
    job = finished_job(client, identifier)
    result = job["result"]
    assert result["outcome"] == "partial"
    diagnostic = result["sources"][0]["diagnostic"] if unpublished == "finance.json" else result["diagnostic"]
    assert diagnostic["code"] == "json_finalize"
    assert "finance.json" not in job["missing_files"]
    data = f"{base}/jobs/{identifier}/data"
    assert client.get(data + "/finance").json()[0]["response"] == [{"rrdId": 9}]
    assert client.get(data + "/finance?preview=true").status_code == 200
    assert client.get(data + "/manifest").status_code == (404 if unpublished == "manifest.json" else 200)
    assert client.delete(base + "/history").json()["failed"] == 0
    assert not (tmp_path / "results" / identifier).exists()


def test_large_combined_export_streams_download_and_small_preview(client_factory, tmp_path, monkeypatch):
    class PaddedResponse(httpx.SyncByteStream):
        padding = b" " * MIB

        def __init__(self, body):
            self.body = json.dumps(body).encode()

        def __iter__(self):
            yield self.body
            for _ in range(8):
                yield self.padding

    def respond(request):
        if request.url.path.endswith("/detailed"):
            cursor = json.loads(request.content)["rrdId"]
            return (
                httpx.Response(200, stream=PaddedResponse([{"rrdId": cursor + 1}]))
                if cursor < 18
                else raw(204, b"")
            )
        index = int(request.url.params["offset"]) // FULL_PAGE_SIZE["prices"]
        data = {"data": {"listGoods": [{"nmID": index + 1}] if index < 18 else []}}
        return (
            httpx.Response(200, stream=PaddedResponse(data)) if index < 18 else httpx.Response(200, json=data)
        )

    wb, calls = client_factory(respond)
    monkeypatch.setattr("app.main.WildberriesClient", lambda _: wb)
    settings = Settings(
        tmp_path,
        f"sqlite:///{(tmp_path / 'large.db').as_posix()}",
        wb_diagnostics=True,
        wb_api_token=PLACEHOLDER,
    )
    base = "/api/wildberries"
    with TestClient(create_app(settings), base_url="http://127.0.0.1") as client:
        options = monthly_finance(sources=["prices", "finance"])
        del options["kind"]
        response = client.post(base + "/downloads", json=options)
        assert response.status_code == 202
        identifier = response.json()["id"]
        job = finished_job(client, identifier, timeout=30)
        result = job["result"]
        assert result["outcome"] == "complete"
        assert client.get(base + "/history").json()["total"] == 1
        assert sum(row["bytes"] for row in result["sources"]) > 256 * MIB
        for row in result["sources"]:
            source = row["source"]
            assert row["bytes"] > 96 * MIB and row["records"] == 18 and row["pages"] == 19
            path = tmp_path / "results" / identifier / f"{source}.json"
            with path.open("rb") as stream:
                assert file_digest(stream, "sha256").hexdigest() == row["sha256"]
            resource = f"{base}/jobs/{identifier}/data/{source}"
            part = client.get(resource, headers={"Range": "bytes=-2"})
            assert part.status_code == 206 and part.content == b"\n]"
            assert part.headers["content-range"].endswith(f"/{row['bytes']}")
            assert "attachment" in part.headers["content-disposition"]
            preview = client.get(resource + "?preview=true").json()
            assert len(preview) == 5
            assert len(json.dumps(preview)) < 512
        assert len(calls) == 38
        assert client.get(f"{base}/jobs/{identifier}/data/manifest").json() == result
        assert client.delete(base + "/history").json()["deleted_ids"] == [identifier]
        assert not (tmp_path / "results" / identifier).exists()


def test_export_limits_are_configurable(monkeypatch):
    monkeypatch.setenv("KANZLER_WB_SOURCE_MIB", "700")
    monkeypatch.setenv("KANZLER_WB_FINANCE_MAX_MINUTES", "45")
    limits = Settings.from_env().wb_limits
    assert limits.source_bytes == 700 * MIB
    assert limits.finance_seconds == 45 * 60
    monkeypatch.setenv("KANZLER_WB_FINANCE_MAX_PAGES", "1001")
    with pytest.raises(ValueError, match="KANZLER_WB_FINANCE_MAX_PAGES"):
        Settings.from_env()


def test_request_validation():
    today = DAY + timedelta(days=1)
    defaults = DownloadRequest(sources=["sales", "sales", "products"]).options(today)
    assert defaults["sources"] == ["products", "sales"]
    assert defaults["start"] == "2026-11-07"
    with pytest.raises(HTTPException, match="завершенные"):
        DownloadRequest(sources=["finance"], end=today).options(today)
    with pytest.raises(HTTPException, match="минимальная"):
        DownloadRequest(sources=["orders"], start=DAY - timedelta(days=90), mode="full").options(today)
    trial = DownloadRequest(sources=["orders", "sales"], start=today - timedelta(days=120), end=DAY)
    assert trial.options(today)["end"] == DAY.isoformat()
    with pytest.raises(HTTPException, match="минимальная"):
        trial.model_copy(update={"end": today - timedelta(days=91)}).options(today)


@pytest.mark.parametrize("source", ["orders", "sales"])
@pytest.mark.parametrize("count", [1, 12, 13, 30, 31, 60, 90])
def test_statistics_full_period(client_factory, tmp_path, monkeypatch, source, count):
    today = date(2026, 12, 1)
    monkeypatch.setattr("app.shared.marketplaces.wildberries.sources.report_day", lambda: today)
    start, end = today - timedelta(days=count), today - timedelta(days=1)
    expected = [(start + timedelta(days=index)).isoformat() for index in range(count)]

    def respond(request):
        day = request.url.params["dateFrom"]
        assert dict(request.url.params) == {"dateFrom": day, "flag": "1"}
        if day == expected[-1] and count > 1:
            return raw()
        return httpx.Response(
            200, json=[{"date": day, "lastChangeDate": "2026-12-01", "saleID": op} for op in ("S1", "R1")]
        )

    wb, calls = client_factory(respond)
    options = DownloadRequest(sources=[source], mode="full", start=start, end=end).options(today)
    updates = []
    result, _, manifest, _, _ = service.run(
        wb, [], options, tmp_path / "job", lambda *update: updates.append(update), None
    )
    summary = result["sources"][0]
    assert result["outcome"] == "complete"
    assert summary["days"] == {
        "total": count,
        "processed": expected,
        "empty": expected[-1:] if count > 1 else [],
        "failed": [],
        "not_processed": [],
        "outside_history": [],
    }
    assert [request.url.params["dateFrom"] for request, _ in calls] == expected
    assert [instant for _, instant in calls] == [60 * index for index in range(count)]
    assert [percent for percent, _ in updates] == sorted(percent for percent, _ in updates)
    assert updates[-1][0] == 99
    assert f"Обработано {count} из {count}" in updates[-1][1]
    assert any("Ожидание лимита API" in message for _, message in updates) == (count > 1)
    stored = (manifest.parent / f"{source}.json").read_bytes()
    assert [row["saleID"] for row in json.loads(stored)[0]["response"]] == ["S1", "R1"]
    assert summary["sha256"] == sha256(stored).hexdigest()
    assert json.loads(manifest.read_bytes()) == result


@pytest.mark.parametrize("failure", ["forbidden", "date_mismatch", "date_out_of_history"])
def test_statistics_incomplete_period(client_factory, tmp_path, monkeypatch, failure):
    today = date(2026, 12, 1)
    monkeypatch.setattr("app.shared.marketplaces.wildberries.sources.report_day", lambda: today)
    start = today - timedelta(days=90)
    end = start + timedelta(days=4)
    requested = [(start + timedelta(days=i)).isoformat() for i in range(5)]

    def respond(request):
        nonlocal today
        day = request.url.params["dateFrom"]
        if day == requested[1]:
            if failure == "forbidden":
                return raw(403)
            if failure == "date_out_of_history":
                today += timedelta(days=3)
                return raw()
            return httpx.Response(200, json=[{"date": requested[0]}])
        return httpx.Response(200, json=[{"date": day}])

    wb, calls = client_factory(respond)
    options = DownloadRequest(sources=["sales"], mode="full", start=start, end=end).options(today)
    result, _, manifest, _, _ = service.run(wb, [], options, tmp_path / "job", lambda *_: None, None)
    summary = result["sources"][0]
    assert len(calls) == 2
    assert result["outcome"] == "partial"
    assert summary["download"] and summary["completeness"] == "incomplete"
    assert summary["diagnostic"]["code"] == failure
    days = summary["days"]
    assert days["processed"] == requested[:1]
    assert not days["empty"]
    if failure == "date_out_of_history":
        assert days["outside_history"] == requested[1:3]
        assert days["not_processed"] == requested[3:]
        assert not days["failed"]
    else:
        assert days["failed"] == [{"date": requested[1], "diagnostic": summary["diagnostic"]}]
        assert not days["outside_history"]
        assert days["not_processed"] == requested[2:]
    stored = json.loads((manifest.parent / "sales.json").read_bytes())
    assert stored[0]["response"] == [{"date": requested[0]}]
    assert len(stored) == (1 if failure == "forbidden" else 2)
    assert json.loads(manifest.read_bytes())["sources"][0]["days"] == days


def test_statistics_combined_job_and_trial(client_factory, monkeypatch, tmp_path):
    today = report_day()
    start, end = today - timedelta(days=90), today - timedelta(days=1)
    wb, calls = client_factory(lambda _: raw())
    monkeypatch.setattr("app.main.WildberriesClient", lambda _: wb)
    config = Settings(
        tmp_path,
        f"sqlite:///{(tmp_path / 'test.db').as_posix()}",
        wb_diagnostics=True,
        wb_api_token=PLACEHOLDER,
    )
    base = "/api/wildberries"
    with TestClient(create_app(config), base_url="http://127.0.0.1", client=("127.0.0.1", 5555)) as client:
        options = {
            "sources": ["orders", "sales"],
            "mode": "full",
            "start": start.isoformat(),
            "end": end.isoformat(),
        }
        response = client.post(base + "/downloads", json=options)
        assert response.status_code == 202
        identifier = response.json()["id"]
        job = finished_job(client, identifier)
        assert job["result"]["outcome"] == "complete" and job["progress"] == 100
        assert client.get(base + "/history").json()["total"] == 1
        data = f"{base}/jobs/{identifier}/data"
        assert client.get(data + "/manifest").json() == job["result"]
        for source in ("orders", "sales"):
            received = client.get(data + "/" + source).json()
            assert [row["parameters"]["dateFrom"] for row in received] == [
                (start + timedelta(days=index)).isoformat() for index in range(90)
            ]
        assert [instant for _, instant in calls] == [60 * index for index in range(180)]
        options.update(mode="trial", start=(today - timedelta(days=120)).isoformat())
        response = client.post(base + "/downloads", json=options)
        assert response.status_code == 202
        trial = finished_job(client, response.json()["id"])["result"]
        assert trial["outcome"] == "trial"
        assert all(row["days"]["processed"] == [end.isoformat()] for row in trial["sources"])
        assert [request.url.params["dateFrom"] for request, _ in calls[180:]] == [end.isoformat()] * 2


def test_internal_package_excludes_marketplace_environment(monkeypatch, tmp_path):
    sources = {
        "backend/app/main.py",
        "backend/migrations/env.py",
        "backend/app/shared/marketplaces/wildberries/client.py",
        "backend/app/modules/wildberries_diagnostics/router.py",
        "frontend/src/main.tsx",
        "frontend/src/pages/WildberriesPage.tsx",
        "backend/app/shared/marketplaces/ozon/client.py",
        "backend/app/modules/ozon_diagnostics/router.py",
        "frontend/src/pages/OzonPage.tsx",
        "frontend/src/pages/MarketplaceDiagnosticsPage.tsx",
        "backend/app/shared/marketplaces/yandex_market/client.py",
        "backend/app/modules/yandex_market_diagnostics/router.py",
        "frontend/src/pages/YandexMarketPage.tsx",
    }
    root = tmp_path / "source"
    excluded = {
        ".env.example",
        "credentials/ozon.key",
        "credentials/market.key",
        "data/results/ozon.json",
        "data/results/market.json",
        "data/results/market-report.zip",
        "data/platform.sqlite",
        "test-results/market-data-audit/notes.md",
    }
    kit = package_release.kit
    sources.update(kit.REQUIRED | {kit.HISTORY})
    excluded.add("backend/app/shared/_corporate_smb.py")
    for name in {*sources, *excluded}:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("placeholder", encoding="utf-8")
    (root / ".env").write_text(
        f"KANZLER_WB_API_TOKEN={PLACEHOLDER}\nKANZLER_SMB_USERNAME=synthetic-user\n"
        "KANZLER_OZON_CLIENT_ID=9182736450918273\nKANZLER_OZON_API_KEY=synthetic-ozon-secret\n"
        "KANZLER_YANDEX_MARKET_API_KEY=synthetic-market-secret\n"
        "KANZLER_SMB_PASSWORD=synthetic-credential\n",
        encoding="utf-8",
    )
    (root / "frontend/package.json").write_text('{"version":"0.1.0"}', encoding="utf-8")
    monkeypatch.setattr(kit, "HISTORY_DIGEST", kit.digest(b"placeholder"))
    (root / kit.LIST).write_bytes(kit.build_list({name: (root / name).read_bytes() for name in sources}))
    archive = package_release.build_archive(root, tmp_path / "output")
    with ZipFile(archive) as release:
        assert sources <= set(release.namelist())
        assert {".env", *excluded}.isdisjoint(release.namelist())
        for name in release.namelist():
            assert all(
                secret not in release.read(name)
                for secret in (
                    PLACEHOLDER.encode(),
                    b"synthetic-credential",
                    b"synthetic-user",
                    b"9182736450918273",
                    b"synthetic-ozon-secret",
                    b"synthetic-market-secret",
                )
            )


def test_source_keeps_accepted_pages_after_failure(client_factory, tmp_path, monkeypatch):
    monkeypatch.setitem(FULL_PAGE_SIZE, "prices", 1)
    answers = iter([httpx.Response(200, json={"data": {"listGoods": [{"nmID": 1}]}}), raw(403)])
    client, _ = client_factory(lambda _: next(answers))
    result, _, manifest, _, _ = service.run(
        client,
        [],
        {"kind": "download", "sources": ["prices"], "mode": "full"},
        tmp_path / "job",
        lambda *_: None,
        None,
    )
    summary = result["sources"][0]
    assert (summary["records"], summary["pages"], summary["completeness"]) == (1, 1, "incomplete")
    assert result["outcome"] == "partial"
    assert json.loads((manifest.parent / "prices.json").read_bytes())[0]["response"]["data"]["listGoods"]


def test_api_partial_history_and_private_downloads(client_factory, monkeypatch, tmp_path, caplog):
    release = Event()
    entered = Event()

    def respond(request):
        if request.url.path == "/ping":
            return (
                raw(403, PLACEHOLDER.encode())
                if request.url.host.startswith("finance")
                else (httpx.Response(200, json={"Status": "OK"}))
            )
        if request.url.host.startswith("finance"):
            return raw(403, PLACEHOLDER.encode())
        entered.set()
        assert release.wait(5)
        return httpx.Response(200, json={"cards": [{"vendorCode": "001"}], "cursor": {"total": 1}})

    wb, _ = client_factory(respond)
    monkeypatch.setattr("app.main.WildberriesClient", lambda token: wb if token else WildberriesClient(""))
    config = Settings(
        tmp_path,
        f"sqlite:///{(tmp_path / 'test.db').as_posix()}",
        wb_diagnostics=True,
        wb_api_token=PLACEHOLDER,
    )
    base = "/api/wildberries"
    with TestClient(create_app(config), base_url="http://127.0.0.1", client=("127.0.0.1", 5555)) as client:
        assert (
            client.get("/api/settings").json()["modules"]
            and len(client.get("/api/settings").json()["modules"]) == 11
        )
        assert client.get(base + "/status").json()["configured"]
        check_id = client.post(base + "/connection").json()["id"]
        check = finished_job(client, check_id)
        assert check["result"]["outcome"] == "partial"
        assert check["result"]["categories"]["finance"]["http_status"] == 403
        assert client.get(base + "/status").json()["last_connection"]["outcome"] == "partial"
        options = {"sources": ["products", "finance"], "end": (report_day() - timedelta(days=1)).isoformat()}
        identifier = client.post(base + "/downloads", json=options).json()["id"]
        try:
            assert entered.wait(5)
            assert client.post(base + "/downloads", json=options).json()["id"] == identifier
        finally:
            release.set()
        job = finished_job(client, identifier)
        assert job["result"]["outcome"] == "partial"
        assert PLACEHOLDER not in json.dumps(job)
        assert client.get("/api/jobs/" + identifier).status_code == 404
        assert client.get("/api/history").json()["total"] == 0
        assert client.delete("/api/history").json()["deleted"] == 0
        assert client.get(base + "/history").json()["total"] == 2
        assert (
            client.post(base + "/connection", headers={"Origin": "https://example.invalid"}).status_code
            == 403
        )
    with TestClient(
        create_app(replace(config, wb_api_token="")), base_url="http://localhost", client=("127.0.0.1", 5555)
    ) as client:
        assert not client.get(base + "/status").json()["configured"]
        assert client.post(base + "/connection").status_code == 409
        data_url = f"{base}/jobs/{identifier}/data"
        response = client.get(data_url + "/products")
        assert response.json()[0]["response"]["cards"] == [{"vendorCode": "001"}]
        assert response.headers["cache-control"] == "no-store"
        assert "attachment" in response.headers["content-disposition"]
        assert "001" in client.get(data_url + "/products?preview=true").json()[0]
        assert client.get(data_url + "/finance").status_code == 404
        assert client.get(data_url + "/manifest").json()["outcome"] == "partial"
    with TestClient(
        create_app(replace(config, wb_api_token="", wb_diagnostics=False)),
        base_url="http://localhost",
        client=("127.0.0.1", 5555),
    ) as client:
        assert client.get(base + "/availability").json() == {"enabled": False}
        for path in ("/status", "/history", f"/jobs/{identifier}", f"/jobs/{identifier}/data/products"):
            assert client.get(base + path).status_code == 404
        assert client.get("/api/jobs/" + identifier).status_code == 404
    assert PLACEHOLDER not in caplog.text


@pytest.fixture
def history_client(client_factory, monkeypatch, tmp_path):
    wb, requests = client_factory(lambda _: httpx.Response(200, json={"Status": "OK"}))
    monkeypatch.setattr("app.main.WildberriesClient", lambda _: wb)
    settings = Settings(
        tmp_path,
        f"sqlite:///{(tmp_path / 'history.db').as_posix()}",
        wb_diagnostics=True,
        wb_api_token=PLACEHOLDER,
    )
    app = create_app(settings)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        yield app, client, requests


def insert_history_job(
    app, *, identifier=None, module=WB_DIAGNOSTIC_MODULE, status="completed", kind="download"
):
    with app.state.sessions.begin() as db:
        job = Job(
            id=identifier,
            module=module,
            title="Test",
            status=status,
            file_ids=[],
            options={"kind": kind},
            result={"kind": kind, "outcome": "complete"},
        )
        db.add(job)
        db.flush()
        return job.id


def test_history_summary_uses_parameters_and_stored_metadata(history_client, tmp_path):
    app, client, requests = history_client
    download = insert_history_job(app, status="failed")
    connection = insert_history_job(app, kind="connection")
    legacy = insert_history_job(app)
    root = tmp_path / "results" / legacy
    root.mkdir(parents=True)
    (root / "manifest.json").write_text(
        json.dumps(
            {
                "kind": "download",
                "outcome": "complete",
                "sources": [{"source": "products", "records": 22}],
            }
        ),
        encoding="utf-8",
    )
    with app.state.sessions.begin() as db:
        job = db.get(Job, download)
        job.options = {
            "kind": "download",
            "mode": "trial",
            "sources": ["products", "orders", "finance"],
            "start": "2026-11-01",
            "end": "2026-11-30",
        }
        job.result = {
            "outcome": "partial",
            "sources": [
                {"source": "products", "records": 4315},
                {"source": "orders", "records": 10},
                {"source": "finance", "records": 0},
            ],
        }
        job.created_at = datetime(2026, 12, 7, 14, 59, tzinfo=UTC)
        job.finished_at = job.created_at + timedelta(seconds=72)
        old = db.get(Job, legacy)
        old.result = None
        old.output_path = str(root / "manifest.json")
        db.get(Job, connection).result = {"outcome": "partial", "categories": {"common": {}, "finance": {}}}
    rows = {item["id"]: item for item in client.get("/api/wildberries/history").json()["items"]}
    assert rows[download]["outcome"] == "partial"
    assert rows[download]["summary"] == {
        "sources": ["products", "orders", "finance"],
        "snapshot": True,
        "records": 4325,
        "periods": [
            {"start": "2026-11-30", "end": "2026-11-30"},
            {"start": "2026-11-01", "end": "2026-11-30"},
        ],
        "selected_period": {"start": "2026-11-01", "end": "2026-11-30"},
        "duration_seconds": 72,
    }
    assert rows[connection]["summary"] == {"categories": 2, "duration_seconds": None}
    assert rows[legacy]["summary"]["records"] == 22 and rows[legacy]["summary"]["snapshot"]
    assert not requests


def test_delete_selected_keeps_other_jobs_and_reports_skips(history_client, tmp_path, monkeypatch):
    app, client, requests = history_client
    completed = insert_history_job(app, kind="connection")
    blocked = insert_history_job(app, status="failed")
    unselected = insert_history_job(app)
    running = insert_history_job(app, status="running")
    business = insert_history_job(app, module="merchandise")
    paths = {}
    for identifier in (completed, blocked, unselected, running, business):
        folder = tmp_path / "results" / identifier
        folder.mkdir(parents=True)
        (folder / "manifest.json").write_text("{}", encoding="utf-8")
        paths[identifier] = folder

    rename = Path.rename

    def remove(path, target):
        if path == paths[blocked]:
            raise PermissionError("locked")
        return rename(path, target)

    monkeypatch.setattr(Path, "rename", remove)
    url = "/api/wildberries/history/selection"
    ids = [completed, blocked, running, business, uid(), completed]
    assert set(client.post(url, json={"ids": ids}).json()["ids"]) == {completed, blocked}
    assert (
        client.request(
            "DELETE", url, json={"ids": ids}, headers={"Origin": "http://other.example"}
        ).status_code
        == 403
    )
    result = client.request("DELETE", url, json={"ids": ids}).json()
    assert result["deleted_ids"] == [completed]
    assert result["failed_ids"] == [blocked] and result["failed"] == 1
    assert result["skipped_ids"] == ids[2:5] and result["active"] == 1
    assert result["last_connection"] is None and not paths[completed].exists()
    assert all(path.is_dir() for identifier, path in paths.items() if identifier != completed)
    assert client.get("/api/history").json()["items"][0]["id"] == business
    assert client.get("/api/wildberries/status").json()["configured"]
    assert client.delete("/api/wildberries/history").status_code == 409
    assert not requests


def test_clear_wildberries_history_across_pages(history_client, tmp_path):
    app, client, requests = history_client
    base = "/api/wildberries"
    connection = insert_history_job(app, kind="connection")
    downloads = [
        insert_history_job(app, status="failed" if index == 1 else "completed") for index in range(12)
    ]
    unrelated = insert_history_job(app, module="merchandise")
    leftovers = {
        identifier: tmp_path / "results" / identifier for identifier in (*downloads, unrelated, uid())
    }
    for directory in leftovers.values():
        directory.mkdir(parents=True)
        for name in ("manifest.json", "orders.json", "orders.preview.json", "unfinished.tmp"):
            (directory / name).write_text("{}", encoding="utf-8")
    configured = {"wb_token": PLACEHOLDER, "smb_username": "fixture-user", "smb_password": "fixture-pass"}
    assert client.patch("/api/settings/connections", json=configured).status_code == 200
    with app.state.sessions.begin() as db:
        db.add(Setting(key="untouched", value={"value": 7}))
        saved = db.get(Setting, "connections").value
        db.get(Job, downloads[0]).output_path = str(leftovers[unrelated] / "manifest.json")
    assert client.get(base + "/status").json()["last_connection"] is not None
    second_page = client.get(base + "/history?offset=10&limit=10").json()
    assert second_page["total"] == 13 and len(second_page["items"]) == 3
    assert client.delete(base + "/history", headers={"Origin": "http://external.example"}).status_code == 403
    response = client.delete(base + "/history").json()
    assert set(response["deleted_ids"]) == {connection, *downloads}
    assert response["failed"] == 0 and response["last_connection"] is None
    assert client.get(base + "/history").json()["total"] == 0
    assert client.get(base + "/jobs/" + downloads[0]).status_code == 404
    assert client.get(base + "/jobs/" + downloads[0] + "/data/manifest").status_code == 404
    assert all(
        directory.exists() == (identifier not in downloads) for identifier, directory in leftovers.items()
    )
    assert client.get("/api/history").json()["items"][0]["id"] == unrelated
    assert client.get(base + "/status").json()["configured"]
    with app.state.sessions() as db:
        assert db.get(Setting, "connections").value == saved
        assert db.get(Setting, "untouched").value == {"value": 7}
    assert not requests
    new_connection = client.post(base + "/connection").json()["id"]
    assert finished_job(client, new_connection)["result"]["outcome"] == "complete"


@pytest.mark.parametrize("status", ["queued", "running"])
def test_clear_wildberries_history_blocked_by_active_job(history_client, tmp_path, status):
    app, client, _ = history_client
    completed = insert_history_job(app)
    active = insert_history_job(app, status=status)
    directory = tmp_path / "results" / completed
    directory.mkdir(parents=True)
    artifact = directory / "orders.json"
    artifact.write_text("[]", encoding="utf-8")
    base = "/api/wildberries/history"
    page = client.get(base + "?offset=1&limit=1").json()
    assert page["active"] == 1 and all(row["id"] != active for row in page["items"])
    assert client.delete(base).status_code == 409
    assert client.get(base).json()["total"] == 2
    assert artifact.is_file()


def test_clear_wildberries_history_partial_and_retry(history_client, monkeypatch, tmp_path):
    app, client, _ = history_client
    blocked = insert_history_job(app)
    finished = insert_history_job(app)
    malformed = insert_history_job(app, identifier="../outside")
    directory = tmp_path / "results" / blocked
    directory.mkdir(parents=True)
    (directory / "manifest.json").write_text("{}", encoding="utf-8")
    outside = tmp_path / "outside"
    outside.mkdir()

    def locked(path, target):
        assert path == directory
        raise PermissionError("fixture file is in use")

    base = "/api/wildberries/history"
    with monkeypatch.context() as patch:
        patch.setattr(Path, "rename", locked)
        response = client.delete(base).json()
    assert response["deleted_ids"] == [finished] and response["failed"] == 2
    assert {row["id"] for row in client.get(base).json()["items"]} == {blocked, malformed}
    assert directory.exists() and outside.exists()
    retry = client.delete(base).json()
    assert retry["deleted_ids"] == [blocked] and retry["failed"] == 1
    assert not directory.exists() and outside.exists()


def finished_job(client, identifier, timeout=5):
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        job = client.get(f"/api/wildberries/jobs/{identifier}").json()
        if job["status"] in {"completed", "failed"}:
            return job
        sleep(0.01)
    pytest.fail("operation did not complete")
