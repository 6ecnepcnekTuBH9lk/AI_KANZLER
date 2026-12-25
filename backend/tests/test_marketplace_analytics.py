import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from hashlib import sha256
from threading import Event
from time import monotonic, sleep

import pytest
from app.core.config import Settings
from app.main import create_app
from app.modules.catalog_automation.service import ANALYTICS_SCHEDULES, CatalogScheduler, period
from app.modules.marketplace_analytics.domain import HistoricalCosts, finance_metrics, windows
from app.modules.marketplace_analytics.inputs import wb_archive_pages
from app.modules.marketplace_analytics.overview import comparison
from app.modules.marketplace_analytics.storage import published
from app.modules.marketplace_analytics.view_cache import STANDARD, SharedCache, ViewCache
from app.shared.marketplaces.ozon.client import Response
from app.shared.marketplaces.ozon.sources import analytics_by_dimension
from app.shared.models import (
    LAMODA_DIAGNOSTIC_MODULE,
    MARKETPLACE_ANALYTICS_MODULE,
    OZON_DIAGNOSTIC_MODULE,
    WB_DIAGNOSTIC_MODULE,
    YANDEX_MARKET_DIAGNOSTIC_MODULE,
    Job,
)
from fastapi.testclient import TestClient

TODAY = date(2026, 12, 17)
START, END = "2026-12-03", "2026-12-16"
ROOT = "/api/marketplace-analytics"


@pytest.fixture
def platform(tmp_path, monkeypatch):
    monkeypatch.setattr("app.modules.marketplace_analytics.service.report_day", lambda at=None: TODAY)
    monkeypatch.setattr(CatalogScheduler, "watch", lambda self: None)
    root = tmp_path / "data"
    settings = Settings(
        root,
        f"sqlite:///{(root / 'ops.db').as_posix()}",
        master_exchange_dir=root / "offline-1c",
        master_auto=False,
        wb_diagnostics=True,
        wb_api_token="fixture-wb",
        ozon_diagnostics=True,
        ozon_client_id="101",
        ozon_api_key="fixture-ozon",
        yandex_market_diagnostics=True,
        yandex_market_key="fixture-yandex",
        lamoda_diagnostics=True,
        lamoda={
            f"lamoda_{model}_{field}": f"fixture-{model}-{field}"
            for model in ("fbo", "fbs")
            for field in ("client_id", "client_secret", "seller_id")
        },
    )
    app = create_app(settings)
    with TestClient(app) as client:
        yield app.state, client


def export(state, module, source, pages, *, start=START, end=END, complete=True, received_at=None, **options):
    raw = ("[\n" + ",\n".join(json.dumps(page, ensure_ascii=False) for page in pages) + "\n]").encode()
    with state.sessions.begin() as db:
        job = Job(
            module=module,
            title="Тестовая выгрузка",
            status="completed",
            file_ids=[],
            options={
                "kind": "download",
                "mode": "full",
                "sources": [source],
                "start": start,
                "end": end,
                **options,
            },
            result={
                "sources": [
                    {
                        "source": source,
                        "status": "ok" if complete else "partial",
                        "download": True,
                        "completeness": "complete" if complete else "incomplete",
                        "bytes": len(raw),
                        "sha256": sha256(raw).hexdigest(),
                        "period": {"start": start, "end": end},
                        "received_at": received_at,
                    }
                ]
            },
            finished_at=datetime.now(UTC),
        )
        db.add(job)
        db.flush()
        folder = state.settings.data_dir / "results" / job.id
        folder.mkdir(parents=True)
        path = folder / f"{source}.json"
        path.write_bytes(raw)
    return path


def build(client):
    response = client.post(f"{ROOT}/build")
    assert response.status_code == 202
    job = response.json()["id"]
    deadline = monotonic() + 10
    while monotonic() < deadline:
        operation = client.get(f"{ROOT}/operations/{job}").json()
        if operation["finished_at"]:
            return operation
        sleep(0.03)
    pytest.fail("Analytical build did not finish")


def test_operational_publication_does_not_substitute_finances_and_survives_bad_snapshot(platform):
    state, client = platform
    wb = state.connections.wb_job_options({})
    old = {
        "date": "2026-12-09T21:30:00Z",
        "srid": "previous",
        "gNumber": "group-1",
        "finishedPrice": 0.1,
        "priceWithDisc": 0.1,
        "currency": "RUB",
        "supplierArticle": "Тест-1",
        "isCancel": True,
    }
    latest = {**old, "srid": "current", "finishedPrice": 120.15, "priceWithDisc": 120.15, "gNumber": "group-2", "currency": "KZT"}
    export(state, WB_DIAGNOSTIC_MODULE, "orders", [{"response": [old]}], **wb)
    current = export(
        state, WB_DIAGNOSTIC_MODULE, "orders", [{"response": [latest, latest]}], start="2026-12-10", **wb
    )
    export(
        state,
        WB_DIAGNOSTIC_MODULE,
        "orders",
        [{"response": [{**latest, "srid": "partial"}]}],
        complete=False,
        **wb,
    )
    rev = state.connections.yandex_market_credentials(create=True)[1]
    scope = {"business_id": 10, "campaign_ids": [20]}
    shop_options = {"_key_revision": rev, "_shops": [{"campaign_id": 20, "name": "Тестовый магазин"}]}
    line = {
        "id": 9,
        "offerId": "ABC",
        "offerName": "Тестовый товар",
        "count": 2,
        "prices": {
            "payment": {"value": 0.1, "currencyId": "RUR"},
            "cashback": {"value": 0.2, "currencyId": "RUR"},
        },
    }
    order = {"orderId": 100, "campaignId": 20, "creationDate": "2026-12-16T22:30:00+03:00", "items": [line]}
    export(
        state,
        YANDEX_MARKET_DIAGNOSTIC_MODULE,
        "orders",
        [
            {
                "scope": scope,
                "response": {
                    "orders": [order, {**order, "orderId": 99, "fake": True}],
                },
            }
        ],
        **shop_options,
    )
    ozon = state.connections.ozon_credentials(create=True)
    export(
        state,
        OZON_DIAGNOSTIC_MODULE,
        "fbo",
        [
            {
                "response": {
                    "postings": [
                        {
                            "posting_number": "test-posting",
                            "order_id": 38,
                            "in_process_at": "2026-12-16T12:00:00Z",
                            "products": [
                                {
                                    "sku": 1234,
                                    "offer_id": "OZON-TEST",
                                    "quantity": 8,
                                    "price": {"amount": "120.00", "currency": "RUB"},
                                }
                            ],
                        }
                    ]
                }
            }
        ],
        _key_revision=ozon.revision,
        _account_ref=ozon.account_ref,
    )
    for model, credential in state.connections.lamoda_credentials(create=True).items():
        item = {"id": 1, "sku": "LM-TEST", "salePrice": {"amount": 5000, "currency": "RUB"}}
        detail = {
            "id": "test-lamoda",
            "createdAt": "2026-12-16T12:00:00+03:00",
            "currency": "RUB",
            "items": [item],
        }
        export(
            state,
            LAMODA_DIAGNOSTIC_MODULE,
            "orders",
            [
                {
                    "scope": {
                        "model": model.upper(),
                        "seller_id": credential.seller_id,
                        "endpoint": "/v2/orders/test",
                        "primary": False,
                    },
                    "response": detail,
                }
            ],
            models=[model],
            _revisions={model: credential.revision},
        )
        field, stock_source = ("stocks", "stocks_market") if model == "fbo" else ("data", "stocks_seller")
        stock = {
            "sku": "LM-TEST",
            "lamodaSku": "LM-TEST",
            "warehouseCode": "test",
            "quantity": 0 if model == "fbo" else 5,
        }
        export(
            state,
            LAMODA_DIAGNOSTIC_MODULE,
            stock_source,
            [
                {
                    "scope": {"model": model.upper(), "seller_id": credential.seller_id, "primary": True},
                    "response": {field: [stock]},
                }
            ],
            models=[model],
            _revisions={model: credential.revision},
            received_at="2026-12-17T05:30:00+03:00",
        )

    assert build(client)["status"] == "completed"
    response = client.get(f"{ROOT}/snapshot/overview")
    assert response.headers["cache-control"] == "no-store"
    data = response.json()
    price_params = {"price_source": "wb-prices", "price_currency": "RUB", "published_at": data["publication"]["published_at"]}
    price_history = client.get(f"{ROOT}/price-history", params=price_params)
    assert price_history.status_code == 200 and price_history.json()["offers"] == []
    stale = client.get(f"{ROOT}/price-history", params={**price_params, "published_at": "other"})
    assert stale.status_code == 422
    assert data["current"]["order_units"] == 13
    assert Decimal(data["current"]["order_amount"]) == Decimal("1060.30")
    assert data["current"]["net_sales"] is None and data["current"]["ros"] is None
    assert data["series"][0]["order_units"] == 1  # UTC date is the previous day
    results = {row["market"]: row["current"]["order_units"] for row in data["markets"]}
    assert results["lamoda"] == results["lamoda-fbo"] + results["lamoda-fbs"] == 2
    assert results["ozon"] == 8
    stock_rows = client.get(f"{ROOT}/snapshot/extended?market=lamoda").json()["stocks"]
    assert [row["units"] for row in stock_rows] == [0, 5]
    assert all(row["observed_at"] == "2026-12-17T05:30:00+03:00" for row in stock_rows)
    history = client.get(f"{ROOT}/snapshot/extended?market=lamoda").json()
    assert len(history["stock_history"]) == 2 and not history["previous_reach"]
    assert history["reach"]["stock"]["positions"] == 2
    assert history["reach"]["stock"]["sources"] == 2
    old = client.get(f"{ROOT}/snapshot/extended?market=lamoda&end={END}").json()
    assert old["stocks"] == [] and not old["stock_history"] and "stock" not in old["reach"]
    store = client.get(f"{ROOT}/snapshot/assortment", params={"shop": "Тестовый магазин", "limit": 1}).json()
    assert store["total"] == 1 and store["items"][0]["units"] == 2
    assert client.get(f"{ROOT}/snapshot/overview?start=2026-11-01").status_code == 422
    assert (
        client.get(f"{ROOT}/snapshot/overview", headers={"Origin": "https://outside.example"}).status_code
        == 403
    )
    assert client.get("/api/history").json()["total"] == 0
    assert client.get(f"{ROOT}/operations").json()["items"][0]["module"] == MARKETPLACE_ANALYTICS_MODULE
    with state.marketplace_analytics.storage.snapshot() as db:
        first = published(db)["id"]
    current.write_bytes(current.read_bytes().replace(b"120.15", b"999.99"))
    assert build(client)["status"] == "failed"
    with state.marketplace_analytics.storage.snapshot() as db:
        assert published(db)["id"] == first
    assert client.get(f"{ROOT}/snapshot/overview").json()["current"] == data["current"]


def test_windows_cost_and_financial_formulas():
    previous, current = windows(TODAY)
    assert (previous.start.isoformat(), current.end.isoformat()) == (START, END)
    assert (previous.end.isoformat(), current.start.isoformat()) == ("2026-12-09", "2026-12-10")
    history = HistoricalCosts(
        [
            ("item", "2026-01-01", "10", "100.10"),
            ("item", "2026-12-10T23:59:59+03:00", "30", "200.10"),
            ("item", "2026-12-11T00:00:00+03:00", "1", "500"),
            ("item", "2026-01-02", "0", "9999"),
        ]
    )
    assert history.get("item", date(2026, 12, 10)) == Decimal("175.10")
    assert history.get("item", date(2025, 12, 31)) is None
    data = finance_metrics(
        gross=Decimal(120),
        refunds=Decimal(20),
        cost=Decimal(50),
        expenses=Decimal(15),
        compensation=Decimal(5),
    )
    assert data["mup"] == 2 and data["ros"] == 40 and data["profit"] == 40
    data = finance_metrics(
        gross=Decimal(20), refunds=Decimal(20), cost=Decimal(-10), expenses=None, compensation=None
    )
    assert data["mup"] is None and data["ros"] is None and data["profit"] is None


def test_analytical_schedule_defaults_off_and_uses_rolling_window(platform):
    _, client = platform
    assert {row["key"] for row in client.get("/api/catalog-automation/wb/analytics").json()} >= {
        "wb-finance",
        "wb-orders",
    }
    for key in ("wb-orders", "ozon-finance", "yandex-payments", "lamoda-fbo-orders", "lamoda-fbs-returns"):
        status = client.get(f"/api/catalog-automation/{key}").json()
        assert status["enabled"] is False and status["window"] == "03:30"
    slot = datetime(2026, 12, 17, 0, 30, tzinfo=UTC)
    spec = ANALYTICS_SCHEDULES["wb-orders"]
    assert period(spec, slot) == {"start": START, "end": END}
    assert period(spec, slot, (slot - timedelta(hours=23)).isoformat()) == {"start": START, "end": END}


def test_saved_wb_export_before_slot_is_reused_and_multiline_pages_are_read(platform):
    state, _ = platform
    slot = datetime(2026, 12, 17, 0, 30, tzinfo=UTC)
    path = export(state, WB_DIAGNOSTIC_MODULE, "orders", [{"response": []}])
    raw = b'[\n{"parameters": {}, "response": [\n{"sku": 1}\n]}\n,\n{"parameters": {}, "response": []}\n]'
    digest = sha256(raw).hexdigest()
    path.write_bytes(raw)
    assert [p["response"] for p in wb_archive_pages(path, digest, json.loads)] == [[{"sku": 1}], []]
    (path.parent / "manifest.json").write_text("{}", encoding="utf-8")
    with state.sessions.begin() as db:
        job = db.get(Job, path.parent.name)
        job.finished_at = slot - timedelta(hours=1)
        job.result = {"sources": [{**job.result["sources"][0], "bytes": len(raw), "sha256": digest}]}
    spec = ANALYTICS_SCHEDULES["wb-orders"]
    with state.sessions() as db:
        assert (
            state.catalog_automation.manual_success(db, spec, "legacy", slot, period(spec, slot)).id
            == path.parent.name
        )
        path.write_bytes(raw.replace(b'"sku": 1', b'"sku": 2'))
        assert state.catalog_automation.manual_success(db, spec, "legacy", slot, period(spec, slot)) is None


def test_overlapping_wb_funnel_exports_keep_exact_comparison_windows(platform):
    state, client = platform
    for start, end, count in (
        (START, "2026-12-09", 30),
        ("2026-12-04", "2026-12-10", 40),
        ("2026-12-10", END, 50),
    ):
        entry = {
            "product": {"nmId": 7},
            "statistic": {"selected": {"period": {"start": start, "end": end}, "openCount": count}},
        }
        export(
            state,
            WB_DIAGNOSTIC_MODULE,
            "sales_funnel",
            [{"response": {"data": {"products": [entry]}}}],
            start=start,
            end=end,
        )
    assert build(client)["status"] == "completed"
    response = client.get(f"{ROOT}/snapshot/extended?market=wb")
    assert response.json()["wb_funnel"]["opens"] == 50
    assert response.json()["previous_engagement"]["wb_funnel"]["opens"] == 30
    previous = client.get(f"{ROOT}/snapshot/extended?market=wb&start={START}&end=2026-12-09")
    assert previous.json()["wb_funnel"]["opens"] == 30


def test_ozon_daily_pagination_allows_same_sku_on_distinct_days():
    body = {
        "result": {
            "data": [
                {"dimensions": [{"id": "37"}, {"id": "2026-12-15"}], "metrics": [1, "100.22"]},
                {"dimensions": [{"id": "37"}, {"id": "2026-12-16"}], "metrics": [2, "200.44"]},
            ]
        }
    }

    def read(method, params):
        assert method == "analytics" and params["dimension"] == ["sku", "day"]
        return Response(b"{}", body, 200)

    result = list(
        analytics_by_dimension(read, date(2026, 12, 15), date(2026, 12, 16), False, None, ("sku", "day"))
    )
    assert len(result) == 1 and result[0].terminal and len(result[0].records) == 2


@pytest.mark.parametrize("valid_archive", [True, False])
def test_enabled_source_feeds_automatic_publication_once(platform, monkeypatch, valid_archive):
    state, client = platform
    previous = None
    if not valid_archive:
        export(state, WB_DIAGNOSTIC_MODULE, "orders", [{"response": []}])
        assert build(client)["status"] == "completed"
        with state.marketplace_analytics.storage.snapshot() as db:
            previous = published(db)
    scheduler = state.catalog_automation
    slot = datetime(2026, 12, 17, 0, 30, tzinfo=UTC)
    clock = [slot - timedelta(minutes=1)]
    scheduler.clock = lambda: clock[0]
    monkeypatch.setattr("app.core.jobs.now", lambda: clock[0])
    submissions = []

    def collect(_files, options, directory, _progress, _sessions):
        submissions.append(options)
        directory.mkdir(parents=True)
        page = {"response": [{"srid": "order", "date": END, "finishedPrice": 42, "priceWithDisc": 42, "currency": "RUB"}]}
        raw = b"[\n" + json.dumps(page).encode() + b"\n]"
        (directory / "orders.json").write_bytes(raw)
        result = {
            "outcome": "complete",
            "message": "Готово",
            "sources": [{
                "source": "orders", "status": "ok", "completeness": "complete", "download": True,
                "sha256": sha256(raw).hexdigest(), "bytes": len(raw), "period": {"start": START, "end": END},
            }],
        }
        manifest = directory / "manifest.json"
        if valid_archive:
            manifest.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
        return result, {}, manifest, manifest.name, []

    state.jobs.services[WB_DIAGNOSTIC_MODULE] = collect
    url = "/api/catalog-automation/wb-orders"
    assert client.post(url, json={"enabled": True}).json()["next_at"] == slot.isoformat()
    scheduler.tick()
    assert not submissions
    clock[0] = slot
    scheduler.tick()
    deadline = monotonic() + 8
    while monotonic() < deadline and client.get(url).json()["state"] != "completed":
        sleep(0.025)
    assert client.get(url).json()["state"] == "completed"
    scheduler.tick()
    deadline = monotonic() + 8
    while monotonic() < deadline:
        operations = client.get(f"{ROOT}/operations").json()["items"]
        if len(operations) == (1 if valid_archive else 2) and operations[0]["finished_at"]:
            break
        sleep(0.025)
    automatic = next(operation for operation in operations if operation["status"] == ("completed" if valid_archive else "failed"))
    assert automatic["status"] == ("completed" if valid_archive else "failed")
    scheduler.tick()
    assert len(submissions) == 1 and client.get(f"{ROOT}/operations").json()["total"] == (1 if valid_archive else 2)
    if valid_archive:
        assert client.get(f"{ROOT}/snapshot/overview").json()["current"]["order_units"] == 1
    else:
        with state.marketplace_analytics.storage.snapshot() as db:
            assert published(db) == previous
    history = client.get("/api/catalog-automation/control/history").json()
    assert history["total"] == 1 and history["items"][0]["type"] == "planned"
    assert history["items"][0]["successful"] == (1 if valid_archive else 0)


def test_planned_publication_waits_for_every_marketplace_before_one_build(platform, monkeypatch):
    from app.modules.ozon_diagnostics import router as ozon

    state, client = platform
    scheduler = state.catalog_automation
    slot = datetime(2026, 12, 17, 0, 30, tzinfo=UTC)
    clock = [slot - timedelta(minutes=1)]
    scheduler.clock = lambda: clock[0]
    monkeypatch.setattr("app.core.jobs.now", lambda: clock[0])
    gates = {"orders": Event(), "fbo": Event()}
    entered = {source: Event() for source in gates}

    def collect(*args, **kwargs):
        _, options, directory, _, _ = args[-5:]
        source = options["sources"][0]
        entered[source].set()
        assert gates[source].wait(8)
        directory.mkdir(parents=True)
        response = [] if source == "orders" else {"postings": []}
        raw = b"[\n" + json.dumps({"response": response}).encode() + b"\n]"
        (directory / f"{source}.json").write_bytes(raw)
        result = {"outcome": "complete", "message": "Готово", "sources": [{
            "source": source, "status": "empty", "download": True, "completeness": "complete",
            "sha256": sha256(raw).hexdigest(), "bytes": len(raw), "period": {"start": START, "end": END},
        }]}
        manifest = directory / "manifest.json"
        manifest.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
        return result, {}, manifest, manifest.name, []

    state.jobs.services[WB_DIAGNOSTIC_MODULE] = collect
    monkeypatch.setattr(ozon, "run", collect)
    for source in ("wb-orders", "ozon-fbo"):
        client.post(f"/api/catalog-automation/{source}", json={"enabled": True})
    clock[0] = slot
    try:
        scheduler.tick()
        assert all(event.wait(3) for event in entered.values())
        gates["orders"].set()
        deadline = monotonic() + 5
        while monotonic() < deadline and client.get("/api/catalog-automation/wb-orders").json()["state"] != "completed":
            sleep(.025)
        scheduler.tick()
        assert client.get(f"{ROOT}/operations").json()["total"] == 0
    finally:
        for gate in gates.values():
            gate.set()
    deadline = monotonic() + 8
    while monotonic() < deadline:
        scheduler.tick()
        cycle = client.get("/api/catalog-automation/control").json()["cycle"]
        if cycle["state"] == "complete":
            break
        sleep(.025)
    assert cycle["state"] == "complete" and cycle["publication_outcome"] == "complete"
    assert cycle["analytics_job"]
    for _ in range(3):
        scheduler.tick()
    assert client.get(f"{ROOT}/operations").json()["total"] == 1
    assert client.get("/api/catalog-automation/control/history").json()["total"] == 1


def test_required_failure_preserves_publication_and_records_cycle(platform):
    state, client = platform
    export(state, WB_DIAGNOSTIC_MODULE, "orders", [{"response": []}])
    assert build(client)["status"] == "completed"
    with state.marketplace_analytics.storage.snapshot() as db:
        old = published(db)
    job = state.marketplace_analytics.submit(
        today=TODAY,
        trigger="automatic",
        batch="required-failure",
        cycle_sources=["wb-orders", "ozon-fbs"],
        failed_sources=["ozon-fbs"],
        cycle_state={"wb-orders": {"state": "completed"}, "ozon-fbs": {"state": "failed"}},
    )
    deadline = monotonic() + 10
    while monotonic() < deadline:
        operation = client.get(f"{ROOT}/operations/{job}").json()
        if operation["finished_at"]:
            break
        sleep(0.02)
    assert operation["status"] == "failed"
    assert operation["result"]["outcome"] == "blocked"
    assert "ozon-fbs" in operation["result"]["missing_sources"]
    with state.marketplace_analytics.storage.snapshot() as db:
        assert published(db) == old
    overview = client.get(f"{ROOT}/snapshot/overview").json()
    assert "ozon-fbs" in overview["update_attempt"]["missing_sources"]
    report = client.get(f"/api/catalog-automation/cycles/{TODAY}").json()
    assert report["expected"] == 2 and report["publication"]["outcome"] == "blocked"
    assert report["publication"]["retained_publication"]["id"] == old["id"]


def test_additional_failure_allows_publication_with_visible_limitation(platform):
    state, client = platform
    export(state, WB_DIAGNOSTIC_MODULE, "orders", [{"response": []}])
    job = state.marketplace_analytics.submit(
        today=TODAY,
        trigger="automatic",
        batch="optional-failure",
        cycle_sources=["wb-orders", "lamoda-fbo-order_statuses"],
        failed_sources=["lamoda-fbo-order_statuses"],
    )
    deadline = monotonic() + 10
    while monotonic() < deadline:
        operation = client.get(f"{ROOT}/operations/{job}").json()
        if operation["finished_at"]:
            break
        sleep(0.02)
    assert operation["status"] == "completed"
    overview = client.get(f"{ROOT}/snapshot/overview").json()
    assert overview["publication"]["source_failures"] == ["lamoda-fbo-order_statuses"]
    assert operation["result"]["publication"]["metric_summary"]["wb"]["current"]["coverage"] == 7


def test_missing_day_of_required_source_is_not_treated_as_empty(platform):
    state, client = platform
    export(state, WB_DIAGNOSTIC_MODULE, "orders", [{"response": []}], start="2026-12-04")
    job = state.marketplace_analytics.submit(today=TODAY, cycle_sources=["wb-orders"])
    deadline = monotonic() + 10
    while monotonic() < deadline:
        operation = client.get(f"{ROOT}/operations/{job}").json()
        if operation["finished_at"]:
            break
        sleep(0.02)
    assert operation["result"]["missing_sources"] == {"wb-orders": [START]}


def test_ozon_daily_currency_scope():
    from types import SimpleNamespace

    from app.modules.marketplace_analytics.adapters import ozon_events

    source = SimpleNamespace(options={"_account_ref": "test"})
    body = {"rows": [{"rowNumber": 1, "item": {"sku": 1},
                      "delivery_commission": {"quantity": 1, "amount": 100},
                      "return_commission": {"quantity": 1, "amount": 40, "currency": "KZT"}}]}
    params = {"year": 2026, "month": 12, "day": 1}
    events = list(ozon_events(source, "realization_daily", body, params))
    assert [event.currency for event in events] == ["RUB", "KZT"]
    body["currency"] = "EUR"
    assert next(ozon_events(source, "realization_daily", body, params)).currency == "EUR"


def test_recover_committed_publication_after_interruption(platform):
    state, client = platform
    export(state, WB_DIAGNOSTIC_MODULE, "orders", [{"response": []}])
    operation = build(client)
    assert operation["status"] == "completed"
    with state.marketplace_analytics.storage.snapshot() as db:
        original = published(db)
    with state.sessions.begin() as db:
        job = db.get(Job, operation["id"])
        job.status, job.result = "failed", None
        job.error = {"message": "Interrupted after publication"}
    state.marketplace_analytics.recover_publication()
    restored = client.get(f"{ROOT}/operations/{operation['id']}").json()
    assert restored["status"] == "completed" and restored["result"]["publication"] == original
    with state.marketplace_analytics.storage.snapshot() as db:
        assert published(db) == original


def test_legacy_publication_displays_actual_missing_enabled_source(platform):
    from app.modules.catalog_automation.service import SETTINGS_KEY
    from app.shared.models import Setting

    state, client = platform
    export(state, WB_DIAGNOSTIC_MODULE, "orders", [{"response": []}])
    assert build(client)["status"] == "completed"
    with state.marketplace_analytics.storage.snapshot(write=True) as db:
        old = published(db)
        old.pop("source_dependencies")
        db.execute("UPDATE publication SET payload=?", (json.dumps(old),))
    with state.sessions.begin() as db:
        db.add(Setting(key=SETTINGS_KEY, value={"ozon-fbo": {"enabled": True}}))
    overview = client.get(f"{ROOT}/snapshot/overview").json()
    assert overview["publication"]["source_failures"] == ["ozon-fbo"]
    assert overview["publication"]["current"] == old["current"]


def test_ozon_order_uses_creation_date_and_seller_price_without_double_counting_cancelled(platform):
    state, client = platform
    credentials = state.connections.ozon_credentials(create=True)
    fbo = {"posting_number": "fbo-1", "order_id": 101, "created_at": "2026-12-11T20:55:00Z",
           "in_process_at": "2026-12-11T21:05:00Z", "status": "cancelled",
           "products": [{"sku": 1234, "offer_id": "OZON-TEST", "quantity": 2,
                         "price": {"amount": "199.90", "currency": "RUB"}}]}
    fbs = {"posting_number": "fbs-2", "order_id": 101, "in_process_at": "2026-12-12T08:00:00Z",
           "status": "delivered", "products": [{"sku": 1234, "offer_id": "OZON-TEST", "quantity": 3,
                          "price": {"amount": "700.00", "currency": "KZT"}}]}
    for flow, posting in (("fbo", fbo), ("fbs", fbs)):
        export(state, OZON_DIAGNOSTIC_MODULE, flow, [{"response": {"postings": [posting, posting]}}],
               _key_revision=credentials.revision, _account_ref=credentials.account_ref)
    assert build(client)["status"] == "completed"
    view = client.get(f"{ROOT}/snapshot/overview?market=ozon").json()
    assert view["current"]["order_units"] == 5
    assert Decimal(view["current"]["order_amount"]) == Decimal("399.80")
    assert view["current"]["orders"] == 1
    assert not view["current"]["money_complete"]
    by_day = {row["day"]: row for row in view["series"]}
    assert by_day["2026-12-11"]["order_units"] == 2 and by_day["2026-12-12"]["order_units"] == 3
    extended = client.get(f"{ROOT}/snapshot/extended?market=ozon").json()
    assert sum(row["units"] for row in extended["cancellations"]) == 2
    with state.marketplace_analytics.storage.snapshot() as db:
        assert db.execute("SELECT count(*) FROM events WHERE market='ozon' AND kind='order'").fetchone()[0] == 2
        assert db.execute("SELECT count(*) FROM events WHERE market='ozon' AND kind='posting'").fetchone()[0] == 2


def test_wb_order_price_uses_seller_currency_evidence_and_preserves_unknowns(platform):
    state, client = platform
    state.connections.update({"wb_token": "fixture-wb"})
    options = state.connections.wb_job_options({})
    orders = [
        {"date": "2026-12-10", "srid": "valid", "totalPrice": 100, "priceWithDisc": 80,
         "finishedPrice": 50, "isCancel": True},
        {"date": "2026-12-11", "srid": "unknown-currency", "priceWithDisc": 40, "finishedPrice": 20},
        {"date": "2026-12-10", "srid": "unfilled-price", "priceWithDisc": 0, "finishedPrice": 30},
        {"date": "2026-12-10", "srid": "explicit-currency", "currency": "KZT", "priceWithDisc": 60},
    ]
    export(state, WB_DIAGNOSTIC_MODULE, "orders", [{"response": orders}], **options)
    export(state, WB_DIAGNOSTIC_MODULE, "settlement", [{"response": [
        {"reportId": 1, "dateFrom": "2026-12-10", "dateTo": "2026-12-10", "currency": "RUB"},
    ]}], finance_period="daily", **options)
    assert build(client)["status"] == "completed"
    view = client.get(f"{ROOT}/snapshot/overview?market=wb").json()
    assert view["current"]["order_units"] == 4
    assert view["current"]["order_amount"] == "80"
    assert view["current"]["metric_status"]["order_amount"]["complete"] == []
    assert view["changes"]["order_amount"] is None
    assert view["categories"][0]["category"] == "Без категории"
    assert view["categories"][0]["markets"]["wb"]["order_amount"] == "80"
    with state.marketplace_analytics.storage.snapshot() as db:
        normalized = {json.loads(row["operation"])[0]: (row["amount"], row["currency"], row["state"])
                      for row in db.execute("SELECT operation,amount,currency,state FROM events WHERE kind='order'")}
        assert normalized == {"valid": ("80", "RUB", "cancelled"), "unknown-currency": ("40", "", ""),
                              "unfilled-price": (None, "RUB", ""), "explicit-currency": ("60", "KZT", "")}


def test_overview_compares_confirmed_ruble_amounts_without_converting_other_currencies(platform):
    state, client = platform
    orders = [
        {"date": "2026-12-08", "srid": "previous-rub", "priceWithDisc": 100, "currency": "RUB"},
        {"date": "2026-12-08", "srid": "previous-kzt", "priceWithDisc": 200, "currency": "KZT"},
        {"date": "2026-12-15", "srid": "current-rub", "priceWithDisc": 150, "currency": "RUB"},
        {"date": "2026-12-15", "srid": "current-kzt", "priceWithDisc": 400, "currency": "KZT"},
    ]
    export(state, WB_DIAGNOSTIC_MODULE, "orders", [{"response": orders}])
    assert build(client)["status"] == "completed"
    view = client.get(f"{ROOT}/snapshot/overview?market=wb").json()
    assert view["current"]["order_amount"] == "150" and view["previous"]["order_amount"] == "100"
    assert view["changes"]["order_amount"] == 50
    assert view["current"]["metric_status"]["order_amount"]["complete"] == []
    assert view["current"]["metric_status"]["order_amount"]["comparable"] == ["wb"]


def test_shared_cache_one_computation_budget_and_retry():
    cache = SharedCache(6)
    started, ready = Event(), Event()
    calls = []

    def compute():
        calls.append(1)
        started.set()
        assert ready.wait(5)
        return b"abc"

    with ThreadPoolExecutor(20) as pool:
        requests = [pool.submit(cache.get_or_build, ("v", 1, "a"), compute) for _ in range(20)]
        assert started.wait(5)
        ready.set()
        assert [request.result() for request in requests] == [b"abc"] * 20
    assert calls == [1]
    with pytest.raises(InterruptedError):
        cache.get_or_build(("v", 1, "b"), lambda: (_ for _ in ()).throw(InterruptedError()))
    assert not cache.pending
    for name in ("b", "a", "c"):
        cache.get_or_build(("v", 1, name), lambda: b"123")
    assert list(cache.entries) == [("v", 1, "a"), ("v", 1, "c")]
    assert cache.used == 6
    cache.retain(("v", 2))
    assert cache.used == 0


def test_standard_views_restart_wal_failed_publication_and_refresh(platform, monkeypatch):
    state, client = platform
    service = state.marketplace_analytics

    def feed(count):
        start = "2026-12-10"
        entry = {
            "product": {"nmId": 7},
            "statistic": {"selected": {"period": {"start": start, "end": END}, "openCount": count}},
        }
        export(state, WB_DIAGNOSTIC_MODULE, "sales_funnel",
               [{"response": {"data": {"products": [entry]}}}], start=start, end=END)

    feed(50)
    assert build(client)["status"] == "completed"
    with service.storage.snapshot() as db:
        meta = published(db)
        assert db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    service.views = ViewCache(service.storage)
    views = service.views
    url = f"{ROOT}/snapshot/extended"
    with monkeypatch.context() as patch:
        patch.setattr("app.modules.marketplace_analytics.view_cache.snapshot", lambda *_a, **_kw: pytest.fail("cache miss"))
        for tab in STANDARD:
            assert views.path(meta, tab).is_file()
            assert client.get(f"{ROOT}/snapshot/{tab}").json()["publication"]["published_at"] == meta["published_at"]
        before = client.get(url).json()
        assert before["wb_funnel"]["opens"] == 50
        assert before["previous_engagement"]["wb_funnel"] is None
    views.path(meta, "extended").write_bytes(b"interrupted")
    service.views = ViewCache(service.storage)
    assert client.get(url).json() == before
    assert service.views.load(views.path(meta, "extended"))
    feed(75)
    entered, finish = Event(), Event()

    def interrupt(*args):
        entered.set()
        assert finish.wait(6)
        raise InterruptedError()

    with monkeypatch.context() as patch, ThreadPoolExecutor(1) as pool:
        patch.setattr(service.views, "prepare", interrupt)
        writing = pool.submit(build, client)
        try:
            assert entered.wait(6)
            assert client.get(url).json() == before
        finally:
            finish.set()
        assert writing.result()["status"] != "completed"
    assert client.get(url).json() == before
    assert build(client)["status"] == "completed"
    after = client.get(url).json()
    assert after["publication"]["published_at"] != meta["published_at"]
    assert after["wb_funnel"]["opens"] == 75
    assert not views.path(meta, "extended").exists()


def test_comparison_checks_scope_without_using_list_order():
    def period(value, included, comparable, basis="operational"):
        state = {"included": included, "comparable": comparable, "basis": dict.fromkeys(included, basis)}
        return {"mup": value, "metric_status": {"mup": state}}

    now = period("2.051", ["wb", "ozon"], ["wb", "ozon"])
    prev = period("2.119", ["ozon", "wb"], ["ozon", "wb"])
    assert comparison(now, prev, True, ["mup"])["mup"]["absolute"] == Decimal("-0.068")
    prev["metric_status"]["mup"]["comparable"] = ["wb"]
    blocked = comparison(now, prev, True, ["mup"])["mup"]
    assert blocked["absolute"] is None and "предыдущий период - Ozon" in blocked["reason"]
    other = period("2", ["wb"], ["wb"])
    assert "состав" in comparison(now, other, True, ["mup"])["mup"]["reason"]
    assert "база" in comparison(other, period("2", ["wb"], ["wb"], "report"), True, ["mup"])["mup"]["reason"]


def test_reach_uses_period_closes_even_after_new_morning_snapshot(platform):
    state, client = platform
    credential = state.connections.lamoda_credentials(create=True)["fbo"]
    for day, amount in (("2026-12-09", 2), (END, 3), ("2026-12-17", 4)):
        stock = {"sku": "LM-1", "lamodaSku": "LM-1", "warehouseCode": "test", "quantity": amount}
        export(
            state, LAMODA_DIAGNOSTIC_MODULE, "stocks_market",
            [{"scope": {"model": "FBO", "seller_id": credential.seller_id, "primary": True},
              "response": {"stocks": [stock]}}],
            models=["fbo"], _revisions={"fbo": credential.revision}, received_at=day + "T05:30:00+03:00",
        )
    assert build(client)["status"] == "completed"
    result = client.get(f"{ROOT}/snapshot/extended?market=lamoda").json()
    assert result["previous_reach"]["stock"]["day"] == "2026-12-09"
    assert result["reach"]["stock"]["day"] == END
    assert result["stocks"][0]["units"] == 4


def test_empty_previous_period_distinguishes_zero_from_low_coverage():
    state = {"included": ["ozon"], "comparable": ["ozon"]}
    paid = {**state, "cost_coverage": {"line_coverage": 100, "amount_coverage": 100}}
    empty = {**state, "operations": {"total": 0}}
    missing = {"included": [], "reasons": ["Знаменатель коэффициента равен нулю или отрицателен."]}
    current = {"cost": "20", "mup": "2.15", "metric_status": {"cost": paid, "mup": paid}}
    previous = {"cost": "0", "mup": None, "metric_status": {"cost": empty, "mup": missing}}
    details = comparison(current, previous, True, ["cost", "mup"])
    assert details["cost"]["relative"] is None and "нулевой базы" in details["cost"]["reason"]
    assert details["mup"]["absolute"] is None and "предыдущем периоде себестоимость" in details["mup"]["reason"]
