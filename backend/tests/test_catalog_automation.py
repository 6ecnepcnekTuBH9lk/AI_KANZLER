import json
from datetime import UTC, date, datetime, timedelta
from hashlib import sha256
from threading import Event, Lock
from time import monotonic, sleep

import pytest
from app.core import jobs
from app.core.config import Settings
from app.main import create_app
from app.modules.catalog_automation import management, service
from app.modules.lamoda_diagnostics import router as lamoda
from app.modules.ozon_diagnostics import router as ozon
from app.modules.product_matching.sources import discover
from app.modules.yandex_market_diagnostics import router as yandex
from app.shared.models import (
    LAMODA_DIAGNOSTIC_MODULE,
    OZON_DIAGNOSTIC_MODULE,
    WB_DIAGNOSTIC_MODULE,
    YANDEX_MARKET_DIAGNOSTIC_MODULE,
    Job,
    Setting,
)
from fastapi.testclient import TestClient
from sqlalchemy import select

ROOT = "/api/catalog-automation"
WINDOW = datetime(2026, 12, 16, 0, 30, tzinfo=UTC)


def export(module, options, directory, *, title="Товар", changed=False):
    manifest = {"outcome": "complete", "message": "Готово"}
    source = {"source": "products", "status": "ok", "completeness": "complete", "records": 1}
    barcode = "0002" if changed else "0001"
    if module == WB_DIAGNOSTIC_MODULE:
        pages = [
            {
                "response": {
                    "cards": [
                        {
                            "nmID": 11,
                            "title": title,
                            "sizes": [{"chrtID": 13, "skus": [barcode]}],
                        }
                    ]
                },
                "received_at": directory.name,
            }
        ]
    elif module == OZON_DIAGNOSTIC_MODULE:
        manifest["account_ref"] = options["_account_ref"]
        pages = [
            {"method": "/v3/product/list", "response": {"result": {"items": [{"product_id": 17}]}}},
            {"method": "/v3/product/info/list", "response": {"items": [{"id": 17, "barcodes": [barcode]}]}},
            {"method": "/v4/product/info/attributes", "response": {"result": [{"id": 17}]}},
        ]
    elif module == YANDEX_MARKET_DIAGNOSTIC_MODULE:
        manifest["shops"] = options["_shops"]
        source["business_ids"] = [7]
        pages = [
            {
                "scope": {"business_id": 7},
                "response": {
                    "result": {
                        "offerMappings": [
                            {"offer": {"offerId": "offer", "name": title, "barcodes": [barcode]}}
                        ]
                    }
                },
            }
        ]
    else:
        source["models"] = [model.upper() for model in options["models"]]
        source["records"] = len(source["models"])
        manifest["connections"] = [{"seller_id": model, "model": model} for model in source["models"]]
        pages = [
            {
                "scope": scope,
                "response": {"nomenclatures": [{"sku": "same", "name": title, "barcode": barcode}]},
            }
            for scope in manifest["connections"]
        ]
    raw = ("[\n" + ",\n".join(json.dumps(page, ensure_ascii=False) for page in pages) + "\n]\n").encode()
    source.update(bytes=len(raw), sha256=sha256(raw).hexdigest())
    manifest["sources"] = [source]
    directory.mkdir(parents=True)
    (directory / "products.json").write_bytes(raw)
    path = directory / "manifest.json"
    path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    return manifest, {}, path, path.name, []


def wait_for_job(app, identifier=None):
    deadline = monotonic() + 10
    while monotonic() < deadline:
        with app.state.sessions() as db:
            job = (
                db.get(Job, identifier)
                if identifier
                else db.scalar(
                    select(Job)
                    .where(Job.options["trigger"].as_string() == "automatic")
                    .order_by(Job.created_at.desc(), Job.id.desc())
                    .limit(1)
                )
            )
            if job and job.finished_at:
                return job
        sleep(0.025)
    raise AssertionError("Catalog job did not complete")


def wait_for_launch(app, captured, count):
    deadline = monotonic() + 6
    while len(captured) < count and monotonic() < deadline:
        sleep(0.025)
    assert len(captured) == count
    return wait_for_job(app, captured[-1][2])


@pytest.fixture
def configured(tmp_path, monkeypatch):
    clock = [WINDOW - timedelta(minutes=1)]
    monkeypatch.setattr(service.CatalogScheduler, "watch", lambda self: None)
    monkeypatch.setattr(jobs, "now", lambda: clock[0])
    root = tmp_path / "data"
    settings = Settings(
        root,
        f"sqlite:///{(root / 'ops.db').as_posix()}",
        wb_diagnostics=True,
        wb_api_token="fixture-wb",
        ozon_diagnostics=True,
        ozon_api_key="fixture-ozon",
        ozon_client_id="17",
        yandex_market_diagnostics=True,
        yandex_market_key="fixture-ym",
        lamoda_diagnostics=True,
        lamoda={
            f"lamoda_{model}_{field}": model.upper() if field == "seller_id" else f"fixture-{model}-{field}"
            for model in ("fbo", "fbs")
            for field in ("client_id", "client_secret", "seller_id")
        },
    )
    app = create_app(settings)
    with TestClient(app) as client:
        scheduler = app.state.catalog_automation
        scheduler.clock = lambda: clock[0]
        revision = app.state.connections.yandex_market_credentials(create=True)[1]
        with app.state.sessions.begin() as db:
            db.add(
                Job(
                    module=YANDEX_MARKET_DIAGNOSTIC_MODULE,
                    title="Проверка",
                    file_ids=[],
                    status="completed",
                    finished_at=clock[0],
                    options={"kind": "connection", "_key_revision": revision},
                    result={
                        "outcome": "complete",
                        "shops": [
                            {"campaign_id": 9, "business_id": 7, "model": "FBS", "name": "Доступный"},
                            {
                                "campaign_id": 10,
                                "business_id": 8,
                                "model": "FBS",
                                "availability": "MANUALLY_DISABLED",
                            },
                        ],
                    },
                )
            )
        yield app, client, scheduler, clock


def install_exporters(app, monkeypatch, action=export):
    captured = []

    def adapter(module):
        def run(*args, **kwargs):
            _, options, directory, _, _ = args[-5:]
            captured.append((module, options, directory.name))
            return action(module, options, directory)

        return run

    app.state.jobs.services[WB_DIAGNOSTIC_MODULE] = adapter(WB_DIAGNOSTIC_MODULE)
    for module, connector in (
        (OZON_DIAGNOSTIC_MODULE, ozon),
        (YANDEX_MARKET_DIAGNOSTIC_MODULE, yandex),
        (LAMODA_DIAGNOSTIC_MODULE, lamoda),
    ):
        monkeypatch.setattr(connector, "run", adapter(module))
    return captured


def test_marketplace_management_keeps_unavailable_schedules_and_lamoda_models_independent(configured):
    _, client, _, _ = configured
    yandex_url = f"{ROOT}/connectors/yandex"
    rows = {row["source"]: row for row in client.get(yandex_url).json()}
    assert rows["products"]["available"] and not rows["products"]["schedule"]["enabled"]
    assert not rows["stocks_market"]["available"] and rows["stocks_seller"]["available"]
    enabled = client.post(yandex_url, json={"enabled": True}).json()
    assert all(row["schedule"]["enabled"] == row["available"] for row in enabled)
    assert all(row["schedule"]["window"] == "03:30" for row in enabled)
    assert client.post(f"{ROOT}/lamoda-fbo-orders", json={"enabled": True}).status_code == 200
    lamoda_url = f"{ROOT}/connectors/lamoda"
    cards = {(row["source"], row["model"]): row for row in client.get(lamoda_url).json()}
    assert cards["orders", "fbo"]["schedule"]["enabled"]
    assert not cards["orders", "fbs"]["schedule"]["enabled"]
    assert not cards["fbs_shipments", ""]["available"]
    assert cards["fbs_shipments", ""]["schedule"] is None
    assert client.get("/api/lamoda/history").json()["total"] == 0


def test_retired_sources_are_excluded_from_new_downloads_but_keep_history(configured):
    from app.modules.catalog_automation.control import enabled_rows

    app, client, _, _ = configured
    retired = {"ozon-stocks_ozon", "ozon-analytics", "lamoda-fbo-promos", "lamoda-fbs-promos"}
    assert set(service.RETIRED_SCHEDULES) == retired
    assert not retired & service.ALL_SCHEDULES.keys()
    with app.state.sessions.begin() as db:
        db.add(Setting(key=service.SETTINGS_KEY, value={key: {"enabled": True} for key in service.HISTORY_SCHEDULES}))
        db.flush()
        assert set(enabled_rows(db)) == set(service.ALL_SCHEDULES)
    for key in retired:
        assert client.get(f"{ROOT}/{key}").status_code == 404
        assert client.post(f"{ROOT}/{key}", json={"enabled": True}).status_code == 404
    ozon_sources = {card["source"] for card in client.get(f"{ROOT}/connectors/ozon").json()}
    lamoda_sources = {card["source"] for card in client.get(f"{ROOT}/connectors/lamoda").json()}
    assert "stocks_ozon" not in ozon_sources
    assert "analytics" not in ozon_sources
    assert {"stocks", "stocks_seller", "fbo", "fbs"} <= ozon_sources
    assert "promos" not in lamoda_sources and {"prices", "minimum_prices"} <= lamoda_sources
    for mode in ("trial", "full"):
        assert client.post("/api/ozon/downloads", json={"sources": ["stocks_ozon"], "mode": mode}).status_code == 422
        assert client.post("/api/ozon/downloads", json={"sources": ["analytics"], "mode": mode}).status_code == 422
        for model in ("fbo", "fbs"):
            assert client.post("/api/lamoda/downloads", json={"sources": ["promos"], "models": [model], "mode": mode}).status_code == 422
    for index, (module, endpoint, source) in enumerate((
        (OZON_DIAGNOSTIC_MODULE, "ozon", "stocks_ozon"),
        (OZON_DIAGNOSTIC_MODULE, "ozon", "analytics"),
        (LAMODA_DIAGNOSTIC_MODULE, "lamoda", "promos"),
    ), 1):
        identifier = f"{index:032x}"
        directory = app.state.settings.data_dir / "results" / identifier
        directory.mkdir(parents=True)
        (directory / f"{source}.json").write_text("[]", encoding="utf-8")
        (directory / "manifest.json").write_text("{}", encoding="utf-8")
        with app.state.sessions.begin() as db:
            db.add(Job(id=identifier, module=module, title="Исторический источник", status="completed",
                       file_ids=[], options={"kind": "download", "sources": [source], "mode": "full"},
                       result={"kind": "download", "outcome": "complete", "sources": [{"source": source, "records": 0, "download": True}]},
                       output_path=str(directory / "manifest.json"), finished_at=WINDOW))
        api = f"/api/{endpoint}"
        assert client.get(f"{api}/jobs/{identifier}/data/{source}").json() == []
        assert client.get(f"{api}/jobs/{identifier}/data/manifest").json() == {}
        history = next(row for row in client.get(f"{api}/history").json()["items"] if row["id"] == identifier)
        assert history["summary"]["sources"] == [source]


def test_start_time_survives_restart_and_does_not_repeat_completed_day(configured, monkeypatch):
    app, client, scheduler, clock = configured
    captured = install_exporters(app, monkeypatch)
    wb_url = f"{ROOT}/connectors/wb/time"
    lamoda_url = f"{ROOT}/connectors/lamoda/time"
    assert client.put(wb_url, json={"time": "24:00"}).status_code == 422
    client.post(f"{ROOT}/wb", json={"enabled": True})
    assert client.put(wb_url, json={"time": "04:15"}).status_code == 200
    expected = WINDOW + timedelta(minutes=45)
    assert client.get(f"{ROOT}/wb").json()["next_at"] == expected.isoformat()
    clock[0] = WINDOW
    scheduler.tick()
    assert not captured
    clock[0] = expected
    scheduler.tick()
    assert wait_for_launch(app, captured, 1).status == "completed"
    assert client.put(wb_url, json={"time": "05:00"}).status_code == 200
    next_day = WINDOW + timedelta(days=1, minutes=90)
    assert client.get(f"{ROOT}/wb").json()["next_at"] == next_day.isoformat()
    clock[0] = WINDOW + timedelta(minutes=90)
    scheduler.tick()
    assert len(captured) == 1
    expected_next = clock[0] + timedelta(days=1)
    wb_status = client.get(f"{ROOT}/wb").json()
    assert wb_status["next_at"] == expected_next.isoformat() and wb_status["enabled"]

    client.post(f"{ROOT}/lamoda-fbo", json={"enabled": True})
    assert client.put(lamoda_url, json={"time": "19:20"}).status_code == 200
    fresh = create_app(app.state.settings)
    with TestClient(fresh) as restarted:
        fresh.state.catalog_automation.clock = lambda: clock[0]
        assert restarted.get(f"{ROOT}/wb").json()["next_at"] == expected_next.isoformat()
        assert restarted.get(f"{ROOT}/wb-orders").json()["window"] == "05:00"
        assert restarted.get(f"{ROOT}/ozon").json()["window"] == "03:30"
        fbo = restarted.get(f"{ROOT}/lamoda-fbo").json()
        fbs = restarted.get(f"{ROOT}/lamoda-fbs").json()
        assert fbo["window"] == fbs["window"] == "19:20"
        assert fbo["enabled"] and not fbs["enabled"]


def test_publication_waits_until_different_marketplace_slots_finish(configured, monkeypatch):
    app, _, _, _ = configured
    analytics = app.state.marketplace_analytics
    published = []
    monkeypatch.setattr(analytics, "submit", lambda **options: published.append(options))
    later = WINDOW + timedelta(hours=12)
    wb = {
        "enabled": True,
        "first_at": WINDOW.isoformat(),
        "slot": WINDOW.isoformat(),
        "state": "completed",
        "last_success_job": "brands",
    }
    ozon = {"enabled": True, "first_at": later.isoformat(), "state": "waiting"}
    with app.state.sessions.begin() as db:
        db.add(Setting(key=service.SETTINGS_KEY, value={"wb-orders": wb, "ozon-fbo": ozon}))
    analytics.refresh_after_downloads(WINDOW, service.SETTINGS_KEY)
    assert not published
    with app.state.sessions.begin() as db:
        db.get(Setting, service.SETTINGS_KEY).value = {
            "wb-orders": wb,
            "ozon-fbo": {
                **ozon,
                "slot": later.isoformat(),
                "state": "completed",
                "last_success_job": "sku",
            },
        }
    analytics.refresh_after_downloads(later, service.SETTINGS_KEY)
    assert len(published) == 1 and published[0]["today"] == WINDOW.date()


def test_marketplace_management_respects_reported_yandex_permissions(configured):
    app, client, _, _ = configured
    with app.state.sessions.begin() as db:
        checked = db.scalar(select(Job).where(Job.module == YANDEX_MARKET_DIAGNOSTIC_MODULE))
        checked.result = {**checked.result, "permitted_sources": ["orders", "orders_report"]}
    cards = client.post(f"{ROOT}/connectors/yandex", json={"enabled": True}).json()
    assert {card["source"] for card in cards if card["schedule"]["enabled"]} == {"orders", "orders_report"}


def test_marketplace_management_shows_last_manual_receipt_for_the_matching_model(configured):
    app, client, _, _ = configured
    revision = app.state.connections.lamoda_credentials(create=True)["fbo"].revision
    with app.state.sessions.begin() as db:
        db.add(
            Job(
                module=LAMODA_DIAGNOSTIC_MODULE,
                title="Выгрузка",
                file_ids=[],
                status="completed",
                finished_at=WINDOW,
                options={"kind": "download", "_revisions": {"fbo": revision}},
                result={
                    "sources": [{"source": "orders", "models": ["FBO"], "status": "ok", "download": True}]
                },
            )
        )
    cards = {(card["source"], card["model"]): card for card in client.get(f"{ROOT}/connectors/lamoda").json()}
    assert cards["orders", "fbo"]["last_received_at"] == WINDOW.isoformat()
    assert "last_received_at" not in cards["orders", "fbs"]


@pytest.mark.parametrize("connector", ["wb", "ozon", "yandex", "lamoda"])
def test_bulk_uses_one_existing_job_and_applies_each_connector_scope(configured, monkeypatch, connector):
    app, client, _, _ = configured
    monkeypatch.setattr(management, "report_day", lambda: WINDOW.date())
    captured = install_exporters(app, monkeypatch)
    url = f"{ROOT}/connectors/{connector}"
    cards = client.get(url).json()
    response = client.post(f"{url}/download", json={"mode": "full"})
    assert response.status_code == 202
    job = wait_for_job(app, response.json()["id"])
    assert len(captured) == 1 and job.options["trigger"] == "manual_batch"
    options = job.options
    assert options["sources"][0] == "products"
    assert set(options["sources"]) == {row["source"] for row in cards if row["available"]}
    assert options["mode"] == "full"
    assert options["start"] == "2026-12-02"
    assert options["end"] == "2026-12-15"
    if connector == "ozon":
        assert options["posting_period"] == {"start": "2026-11-01", "end": "2026-11-30"}
        assert options["end"] == "2026-12-15"
        assert "analytics" not in options["sources"] and "analytics_daily" not in options
    elif connector == "wb":
        assert options["finance_period"] == "daily"
        assert options["end"] == "2026-12-15"
    elif connector == "yandex":
        assert options["campaign_ids"] == [9]
        assert options["report_month"] == "2026-11"
        assert "stocks_market" not in options["sources"]
    else:
        assert options["source_models"]["products"] == ["fbo", "fbs"]
        assert options["source_models"]["returns"] == ["fbs"]
        assert options["source_models"]["fbo_shipments"] == ["fbo"]
    endpoint = {"wb": "wildberries", "ozon": "ozon", "yandex": "yandex-market", "lamoda": "lamoda"}[connector]
    row = next(row for row in client.get(f"/api/{endpoint}/history").json()["items"] if row["id"] == job.id)
    assert row["trigger"] == "manual_batch" and row["mode"] == "full"
    assert all(not card["schedule"]["enabled"] for card in client.get(url).json() if card["schedule"])


def test_bulk_preview_preserves_long_dates_and_discloses_source_exceptions(configured, monkeypatch):
    app, client, _, _ = configured
    monkeypatch.setattr(management, "report_day", lambda: date(2027, 1, 1))
    install_exporters(app, monkeypatch)
    url = f"{ROOT}/connectors/ozon/download"
    requested = {"mode": "full", "start": "2026-10-10", "end": "2026-12-15"}
    preview = client.get(f"{url}/preview", params=requested)
    assert preview.status_code == 200
    periods = {row["source"]: row["period"] for row in preview.json()["notices"]}
    assert periods == {
        "realization_daily": {"start": "2026-11-30", "end": "2026-12-15"},
        "realization_postings": {"start": "2026-12-01", "end": "2026-12-31"},
    }
    response = client.post(url, json=requested)
    assert response.status_code == 202
    options = wait_for_job(app, response.json()["id"]).options
    assert options["start"] == requested["start"] and options["end"] == requested["end"]
    assert options["source_periods"] == {"realization_daily": periods["realization_daily"]}
    assert options["posting_period"] == periods["realization_postings"]
    trial = client.get(f"{url}/preview", params={**requested, "mode": "trial"}).json()["notices"]
    assert next(row["period"] for row in trial if row["source"] == "fbo") == {
        "start": "2026-12-15",
        "end": "2026-12-15",
    }
    with app.state.sessions.begin() as db:
        checked = db.scalar(select(Job).where(Job.module == YANDEX_MARKET_DIAGNOSTIC_MODULE))
        checked.result = {**checked.result, "shops": [{"campaign_id": 11, "business_id": 7, "model": "FBY"}]}
    snapshot = client.get(f"{ROOT}/connectors/yandex/download/preview", params=requested).json()["notices"]
    assert next(row["period"] for row in snapshot if row["source"] == "turnover") == {
        "start": "2026-12-31",
        "end": "2026-12-31",
    }
    assert not any(row["source"] == "products" for row in snapshot)


def test_daily_queue_uses_shared_full_catalog_jobs_and_keeps_lamoda_separate(configured, monkeypatch):
    app, client, scheduler, clock = configured
    captured = install_exporters(app, monkeypatch)
    for key in service.SCHEDULES:
        empty = client.get(f"{ROOT}/{key}").json()
        assert not empty["enabled"] and empty["next_at"] is None
        assert client.post(f"{ROOT}/{key}", json={"enabled": True}).json()["next_at"] == WINDOW.isoformat()
    scheduler.tick()
    assert not captured
    clock[0] = WINDOW
    for key in service.SCHEDULES:
        scheduler.tick()
        status_url = f"{ROOT}/{key}"
        deadline = monotonic() + 10
        while monotonic() < deadline and client.get(status_url).json()["state"] != "completed":
            sleep(0.025)
        assert client.get(status_url).json()["state"] == "completed"
    scheduler.tick()
    assert {options["_schedule"] for _, options, _ in captured} == set(service.SCHEDULES)
    assert all(options["sources"] == ["products"] and options["mode"] == "full" for _, options, _ in captured)
    assert next(options for module, options, _ in captured if module == YANDEX_MARKET_DIAGNOSTIC_MODULE)["campaign_ids"] == [9]
    assert [options["models"] for module, options, _ in captured if module == LAMODA_DIAGNOSTIC_MODULE] == [["fbo"], ["fbs"]]
    snapshots = discover(app.state.sessions, app.state.settings.data_dir)
    assert len(snapshots) == 5 and all(value.content_digest for value in snapshots.values())
    assert client.get("/api/wildberries/history").json()["items"][0]["trigger"] == "automatic"
    recovered = service.CatalogScheduler(app.state, clock=lambda: clock[0])
    recovered.tick()
    assert len(captured) == 5
    completed = client.get(f"{ROOT}/control/history").json()["items"][0]
    directories = [app.state.settings.data_dir / "results" / identifier for _, _, identifier in captured]
    assert all(path.is_dir() for path in directories)
    result = client.request("DELETE", "/api/journals/cycles", json={"ids": [completed["id"]]}).json()
    assert result["deleted"] == 1
    assert all(not path.exists() for path in directories)
    assert not discover(app.state.sessions, app.state.settings.data_dir)
    assert client.get("/api/wildberries/history").json()["total"] == 0
    assert client.get(f"{ROOT}/control").json()["cycle"] is None
    recovered.tick()
    assert len(captured) == 5
    clock[0] += timedelta(days=1)
    recovered.tick()
    deadline = monotonic() + 10
    while len(captured) < 10 and monotonic() < deadline:
        sleep(0.025)
        recovered.tick()
    assert len(captured) == 10
    assert {options["_schedule"] for _, options, _ in captured[5:]} == set(service.SCHEDULES)
    for _, _, identifier in captured[5:]:
        assert wait_for_job(app, identifier).options["trigger"] == "automatic"


@pytest.mark.parametrize("cycle_kind", ["planned", "extraordinary"])
def test_four_lanes_progress_independently_and_keep_frozen_history(configured, monkeypatch, cycle_kind):
    from app.core.telemetry import counters, waiting

    app, client, scheduler, clock = configured
    modules = (WB_DIAGNOSTIC_MODULE, OZON_DIAGNOSTIC_MODULE, YANDEX_MARKET_DIAGNOSTIC_MODULE, LAMODA_DIAGNOSTIC_MODULE)
    gates = {module: Event() for module in modules}
    entered = {module: Event() for module in modules}
    fbs_entered, fbs_release = Event(), Event()
    guard = Lock()
    in_flight = set()

    def controlled(module, options, directory):
        with guard:
            assert module not in in_flight
            in_flight.add(module)
        try:
            if module == LAMODA_DIAGNOSTIC_MODULE and options["models"] == ["fbs"]:
                fbs_entered.set()
                assert fbs_release.wait(10)
            else:
                counters(records=24, pages=2)
                if module == WB_DIAGNOSTIC_MODULE:
                    with waiting(43):
                        entered[module].set()
                        assert gates[module].wait(10)
                else:
                    entered[module].set()
                    assert gates[module].wait(10)
            return export(module, options, directory)
        finally:
            with guard:
                in_flight.remove(module)

    captured = install_exporters(app, monkeypatch, controlled)
    if cycle_kind == "planned":
        for key in service.SCHEDULES:
            client.post(f"{ROOT}/{key}", json={"enabled": True})
        clock[0] = WINDOW
    else:
        clock[0] = WINDOW + timedelta(hours=2)
        with app.state.sessions.begin() as db:
            db.add(Setting(key=service.SETTINGS_KEY, value={key: {
                "enabled": True, "state": "completed", "slot": WINDOW.isoformat(), "completed_slot": WINDOW.isoformat(),
                "first_at": WINDOW.isoformat(), "attempts": 1,
            } for key in service.SCHEDULES}))
        assert client.post(f"{ROOT}/control").status_code == 202
    try:
        scheduler.tick()
        assert all(event.wait(3) for event in entered.values())
        status = client.get(f"{ROOT}/control").json()
        cycle_id = status["cycle"]["id"]
        assert status["cycle"]["type"] == cycle_kind
        assert len(status["cycle"]["sources"]) == 5
        assert len(status["current_sources"]) == status["active_jobs"] == 4
        assert next(row for row in status["current_sources"] if row["key"] == "wb")["wait_until"]
        assert not fbs_entered.is_set()
        assert client.post("/api/wildberries/downloads", json={"mode": "full", "sources": ["products"]}).status_code == 422
        assert client.post(f"{ROOT}/control").status_code == 422
        for module in modules[1:]:
            gates[module].set()
        for module, _, identifier in list(captured):
            if module != WB_DIAGNOSTIC_MODULE:
                assert wait_for_job(app, identifier).status == "completed"
                with app.state.sessions() as db:
                    assert jobs.selectable_marketplace_jobs(db, module, [identifier]) == []
        scheduler.tick()
        assert fbs_entered.wait(3)
        # Lamoda begins its second model while WB is still waiting for its API slot.
        status = client.get(f"{ROOT}/control").json()
        assert {row["key"] for row in status["current_sources"]} == {"wb", "lamoda-fbs"}
        assert status["active_jobs"] == 2
        assert status["cycle"]["id"] == cycle_id
    finally:
        for gate in gates.values():
            gate.set()
        fbs_release.set()
    assert len(captured) == 5
    for _, _, identifier in captured:
        job = wait_for_job(app, identifier)
        assert job.status == "completed"
        directory = app.state.settings.data_dir / "results" / identifier
        raw = (directory / "products.json").read_bytes()
        manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
        assert sha256(raw).hexdigest() == manifest["sources"][0]["sha256"]
        assert json.loads(raw)
    scheduler.tick()
    scheduler.tick()
    assert len(captured) == 5
    history = client.get(f"{ROOT}/control/history").json()
    assert history["total"] == 1 and history["items"][0]["id"] == cycle_id
    assert history["items"][0]["processed"] == history["items"][0]["successful"] == 5
    with app.state.sessions() as db:
        assert db.connection().exec_driver_sql("PRAGMA quick_check").scalar() == "ok"


def test_measured_parallel_dispatch_uses_four_independent_workers(configured):
    app, _, _, _ = configured
    modules = (WB_DIAGNOSTIC_MODULE, OZON_DIAGNOSTIC_MODULE, YANDEX_MARKET_DIAGNOSTIC_MODULE, LAMODA_DIAGNOSTIC_MODULE)

    def simulated(files, options, directory, progress, sessions):
        sleep(0.35)
        return {"outcome": "complete", "message": "Готово"}, {}, None, None, []

    started = monotonic()
    for module in modules:
        identifier = app.state.jobs.submit(module, [], {"kind": "download", "sources": ["fixture"]}, runner=simulated)
        assert wait_for_job(app, identifier).status == "completed"
    sequential = monotonic() - started
    started = monotonic()
    identifiers = [app.state.jobs.submit(module, [], {"kind": "download", "sources": ["fixture"]}, runner=simulated) for module in modules]
    assert all(wait_for_job(app, identifier).status == "completed" for identifier in identifiers)
    parallel = monotonic() - started
    print(f"Simulated sequential {sequential:.3f}s, parallel {parallel:.3f}s")
    assert parallel < sequential


def test_each_lane_retries_429_and_500_on_its_own_schedule(configured, monkeypatch):
    app, client, scheduler, clock = configured
    attempts = {WB_DIAGNOSTIC_MODULE: 0, OZON_DIAGNOSTIC_MODULE: 0}

    def fail_once(module, options, directory):
        attempts[module] += 1
        if attempts[module] == 1:
            diagnostic = {"http_status": 429, "code": "rate_limit", "retry_after_seconds": 2400} if module == WB_DIAGNOSTIC_MODULE else {"http_status": 500, "code": "server_error"}
            return {"outcome": "failed", "message": "Ошибка", "diagnostic": diagnostic}, {}, None, None, []
        return export(module, options, directory)

    captured = install_exporters(app, monkeypatch, fail_once)
    for key in ("wb", "ozon"):
        client.post(f"{ROOT}/{key}", json={"enabled": True})
    clock[0] = WINDOW
    scheduler.tick()
    wait_for_launch(app, captured, 2)
    for _, _, identifier in captured:
        wait_for_job(app, identifier)
    status = client.get(f"{ROOT}/control").json()
    assert status["active_jobs"] == 0
    assert {row["key"]: row["retry_at"] for row in status["waiting_sources"]} == {
        "wb": (WINDOW + timedelta(minutes=40)).isoformat(), "ozon": (WINDOW + timedelta(minutes=30)).isoformat(),
    }
    clock[0] = WINDOW + timedelta(minutes=30)
    scheduler.tick()
    wait_for_launch(app, captured, 3)
    assert captured[-1][0] == OZON_DIAGNOSTIC_MODULE
    clock[0] = WINDOW + timedelta(minutes=40)
    scheduler.tick()
    wait_for_launch(app, captured, 4)
    assert captured[-1][0] == WB_DIAGNOSTIC_MODULE
    scheduler.tick()
    summary = client.get(f"{ROOT}/control/history").json()["items"][0]
    assert summary["total_sources"] == summary["processed"] == summary["successful"] == 2
    assert attempts == {WB_DIAGNOSTIC_MODULE: 2, OZON_DIAGNOSTIC_MODULE: 2}


def test_manual_interaction_and_unchanged_content(configured, monkeypatch):
    app, client, scheduler, clock = configured
    started, release = Event(), Event()

    def controlled(module, options, directory):
        if options.get("trigger") == "automatic":
            started.set()
            assert release.wait(8)
        return export(module, options, directory)

    captured = install_exporters(app, monkeypatch, controlled)
    url = f"{ROOT}/wb"
    assert client.post(url, json={"enabled": True}).status_code == 200
    clock[0] = WINDOW
    manual = client.post("/api/wildberries/downloads", json={"mode": "full", "sources": ["products"]}).json()
    first = wait_for_job(app, manual["id"])
    scheduler.tick()
    assert len(captured) == 1
    assert client.get(url).json()["last_success_job"] == first.id
    scheduler.tick()
    cycle = client.get(f"{ROOT}/control/history").json()["items"][0]
    removed = client.request("DELETE", "/api/journals/cycles", json={"ids": [cycle["id"]]}).json()
    assert removed["deleted"] == 1
    assert client.get(url).json()["last_success_job"] == first.id
    assert (app.state.settings.data_dir / "results" / first.id).is_dir()
    assert client.get("/api/wildberries/history").json()["items"][0]["id"] == first.id
    clock[0] += timedelta(days=1)
    scheduler.tick()
    try:
        assert started.wait(5)
        scheduler.tick()
        assert (
            client.post(
                "/api/wildberries/downloads", json={"mode": "full", "sources": ["products"]}
            ).status_code
            == 422
        )
        assert client.post(url, json={"enabled": False}).json()["state"] == "running"
    finally:
        release.set()
    second = wait_for_job(app, captured[-1][2])
    assert first.result["sources"][0]["sha256"] != second.result["sources"][0]["sha256"]
    assert first.result["_catalog_versions"] == second.result["_catalog_versions"]
    assert client.get(url).json()["next_at"] is None
    assert client.get(url).json()["last_success_job"] == second.id


def test_retry_limits_permanent_failure_and_latest_catchup(configured, monkeypatch):
    app, client, scheduler, clock = configured

    def failing(module, options, directory):
        if module != WB_DIAGNOSTIC_MODULE:
            return export(module, options, directory)
        return (
            {
                "outcome": "failed",
                "message": "Ошибка",
                "sources": [
                    {
                        "source": "products",
                        "diagnostic": {"http_status": 429, "code": "rate_limit", "retry_after_seconds": 2400},
                    }
                ],
            },
            {},
            None,
            None,
            [],
        )

    captured = install_exporters(app, monkeypatch, failing)
    for key in ("wb", "ozon"):
        client.post(f"{ROOT}/{key}", json={"enabled": True})
    clock[0] = WINDOW + timedelta(days=5)
    scheduler.tick()
    wait_for_launch(app, captured, 2)
    wait_for_job(app, next(identifier for module, _, identifier in captured if module == WB_DIAGNOSTIC_MODULE))
    scheduled = client.get(f"{ROOT}/wb").json()
    assert scheduled["state"] == "retry"
    assert scheduled["next_at"] == (clock[0] + timedelta(minutes=40)).isoformat()
    scheduler.tick()
    assert {module for module, _, _ in captured} == {WB_DIAGNOSTIC_MODULE, OZON_DIAGNOSTIC_MODULE}
    for minutes in (40, 60):
        clock[0] += timedelta(minutes=minutes)
        scheduler.tick()
        wait_for_launch(app, captured, 3 if minutes == 40 else 4)
    scheduler.tick()
    assert [row[0] for row in captured].count(WB_DIAGNOSTIC_MODULE) == 3
    assert [row[0] for row in captured].count(OZON_DIAGNOSTIC_MODULE) == 1
    assert client.get(f"{ROOT}/wb").json()["state"] == "failed"

    def unauthorized(module, options, directory):
        return (
            {"outcome": "failed", "message": "Ошибка", "diagnostic": {"http_status": 403}},
            {},
            None,
            None,
            [],
        )

    captured = install_exporters(app, monkeypatch, unauthorized)
    clock[0] += timedelta(days=1)
    scheduler.tick()
    wait_for_launch(app, captured, 2)
    wait_for_job(app, next(identifier for module, _, identifier in captured if module == WB_DIAGNOSTIC_MODULE))
    assert client.get(f"{ROOT}/wb").json()["state"] == "failed"
    clock[0] += timedelta(hours=3)
    scheduler.tick()
    assert {row[0] for row in captured} == {WB_DIAGNOSTIC_MODULE, OZON_DIAGNOSTIC_MODULE}
    clock[0] += timedelta(days=1)
    scheduler.tick()
    assert len(captured) == 2


def test_lamoda_pagination_failure_does_not_block_next_slot(configured, monkeypatch):
    app, client, scheduler, clock = configured

    def partial(module, options, directory):
        return (
            {
                "outcome": "partial",
                "message": "Неполные поставки",
                "sources": [
                    {"source": "fbo_shipments", "diagnostic": {"code": "pagination"}, "completeness": "incomplete"}
                ],
            },
            {},
            None,
            None,
            [],
        )

    captured = install_exporters(app, monkeypatch, partial)
    monkeypatch.setattr(app.state.marketplace_analytics, "refresh_after_downloads", lambda *_: None)
    url = f"{ROOT}/lamoda-fbo-fbo_shipments"
    client.post(url, json={"enabled": True})
    clock[0] = WINDOW
    scheduler.tick()
    wait_for_launch(app, captured, 1)
    assert client.get(url).json()["state"] == "retry"
    clock[0] += timedelta(minutes=30)
    scheduler.tick()
    wait_for_launch(app, captured, 2)
    clock[0] += timedelta(hours=1)
    scheduler.tick()
    wait_for_launch(app, captured, 3)
    assert client.get(url).json()["state"] == "failed"
    clock[0] = WINDOW + timedelta(days=1)
    scheduler.tick()
    wait_for_launch(app, captured, 4)
    assert captured[-1][1]["models"] == ["fbo"]
    assert client.get(url).json()["state"] == "retry"


def test_rolling_window_includes_late_corrections():
    keys = (
        "wb-orders",
        "wb-sales",
        "ozon-fbo",
        "ozon-fbs",
        "yandex-orders",
        "lamoda-fbo-orders",
        "lamoda-fbs-orders",
    )
    for key in keys:
        spec = service.ANALYTICS_SCHEDULES[key]
        assert service.period(spec, WINDOW, (WINDOW - timedelta(days=1)).isoformat()) == {
            "start": "2026-12-02",
            "end": "2026-12-15",
        }


def test_legacy_equivalence_and_partial_export_keeps_last_snapshot(configured, monkeypatch):
    app, client, _, clock = configured
    url = "/api/wildberries/downloads"
    options = {"mode": "full", "sources": ["products"]}
    install_exporters(app, monkeypatch)
    first = wait_for_job(app, client.post(url, json=options).json()["id"])
    with app.state.sessions.begin() as db:
        old = db.get(Job, first.id)
        old.result = {k: v for k, v in old.result.items() if not k.startswith("_catalog_")}
    legacy = next(iter(discover(app.state.sessions, app.state.settings.data_dir).values()))
    assert not legacy.content_digest
    clock[0] += timedelta(days=1)
    revised = wait_for_job(app, client.post(url, json=options).json()["id"])
    current = next(iter(discover(app.state.sessions, app.state.settings.data_dir).values()))
    assert current.job == revised.id and current.digest != legacy.digest and current.matches(legacy.digest)

    def incomplete(module, options, directory):
        result, sections, output, filename, weekly = export(module, options, directory, changed=True)
        result["outcome"] = "partial"
        result["sources"][0]["completeness"] = "incomplete"
        output.write_text(json.dumps(result), encoding="utf-8")
        return result, sections, output, filename, weekly

    install_exporters(app, monkeypatch, incomplete)
    clock[0] += timedelta(days=1)
    newer = wait_for_job(app, client.post(url, json=options).json()["id"])
    assert newer.result["_catalog_versions"] == {}
    assert next(iter(discover(app.state.sessions, app.state.settings.data_dir).values())).job == revised.id

    install_exporters(
        app, monkeypatch, lambda module, options, directory: export(module, options, directory, changed=True)
    )
    clock[0] += timedelta(days=1)
    wait_for_job(app, client.post(url, json=options).json()["id"])
    changed = next(iter(discover(app.state.sessions, app.state.settings.data_dir).values()))
    assert changed.version != current.version and not changed.matches(legacy.digest)


def test_interrupted_job_is_reconciled_and_retried_once_at_its_due_time(configured, monkeypatch):
    app, client, scheduler, clock = configured
    captured = install_exporters(app, monkeypatch)
    url = f"{ROOT}/wb"
    client.post(url, json={"enabled": True})
    clock[0] = WINDOW
    with monkeypatch.context() as interrupted:
        interrupted.setattr(app.state.jobs.pool_for(WB_DIAGNOSTIC_MODULE), "submit", lambda *_: None)
        scheduler.tick()
    pending = client.get(url).json()["operation"]["id"]
    cycle_id = client.get(f"{ROOT}/control").json()["cycle"]["id"]
    assert not captured
    app.state.jobs.recover()
    restarted = service.CatalogScheduler(app.state, clock=lambda: clock[0])
    restarted.tick()
    assert client.get(url).json()["state"] == "retry"
    assert client.get(f"{ROOT}/control").json()["cycle"]["id"] == cycle_id
    assert client.get(url).json()["next_at"] == (WINDOW + timedelta(minutes=30)).isoformat()
    restarted.tick()
    assert not captured
    clock[0] += timedelta(minutes=30)
    restarted.tick()
    complete = wait_for_launch(app, captured, 1)
    assert complete.id != pending
    assert client.get(url).json()["last_success_job"] == complete.id
    restarted.tick()
    assert len(captured) == 1
    record = client.get(f"{ROOT}/control/{cycle_id}").json()
    assert [attempt["id"] for attempt in record["sources"]["wb"]["attempts"]] == [pending, complete.id]
    assert client.get(f"{ROOT}/control/history").json()["total"] == 1


def test_extraordinary_restart_keeps_completed_source_and_retries_only_interrupted_lane(configured, monkeypatch):
    app, client, scheduler, clock = configured
    clock[0] = WINDOW + timedelta(hours=2)
    with app.state.sessions.begin() as db:
        db.add(Setting(key=service.SETTINGS_KEY, value={key: {
            "enabled": True, "state": "completed", "slot": WINDOW.isoformat(), "completed_slot": WINDOW.isoformat(),
            "first_at": WINDOW.isoformat(), "attempts": 1,
        } for key in ("wb", "ozon")}))
    captured = install_exporters(app, monkeypatch)
    cycle_id = client.post(f"{ROOT}/control").json()["id"]
    with monkeypatch.context() as interrupted:
        interrupted.setattr(app.state.jobs.pool_for(OZON_DIAGNOSTIC_MODULE), "submit", lambda *_: None)
        scheduler.tick()
    first = wait_for_launch(app, captured, 1)
    pending = client.get(f"{ROOT}/control").json()["cycle"]["sources"]["ozon"]["job"]
    app.state.jobs.recover()
    restarted = service.CatalogScheduler(app.state, clock=lambda: clock[0])
    restarted.tick()
    status = client.get(f"{ROOT}/control").json()
    assert status["cycle"]["id"] == cycle_id and status["active_jobs"] == 0
    assert status["cycle"]["sources"]["ozon"]["state"] == "retry"
    assert status["cycle"]["sources"]["wb"]["success_job"] == first.id
    assert status["waiting_sources"][0]["reason"] == "retry"
    clock[0] += timedelta(minutes=30)
    restarted.tick()
    second = wait_for_launch(app, captured, 2)
    restarted.tick()
    record = client.get(f"{ROOT}/control/{cycle_id}").json()
    assert record["state"] == "complete" and record["sources"]["ozon"]["success_job"] == second.id
    assert [attempt["id"] for attempt in record["sources"]["ozon"]["attempts"]] == [pending, second.id]
    assert client.get(f"{ROOT}/control/history").json()["total"] == 1


def test_disabling_schedule_cancels_an_unstarted_job(configured, monkeypatch):
    app, client, scheduler, clock = configured
    captured = install_exporters(app, monkeypatch)
    url = f"{ROOT}/wb"
    client.post(url, json={"enabled": True})
    clock[0] = WINDOW
    dispatch = []
    with monkeypatch.context() as waiting:
        waiting.setattr(app.state.jobs.pool_for(WB_DIAGNOSTIC_MODULE), "submit", lambda *args: dispatch.append(args))
        scheduler.tick()
    assert client.get(url).json()["operation"]["status"] == "queued"
    assert client.post(url, json={"enabled": False}).json()["operation"] is None
    run, *args = dispatch[0]
    run(*args)
    assert not captured
    assert "отменен" in wait_for_job(app, args[0]).message


def test_control_cycle_runs_independently_of_completed_daily_slot(configured, monkeypatch):
    app, client, scheduler, clock = configured
    clock[0] = WINDOW + timedelta(hours=3)
    row = {
        "enabled": True,
        "state": "completed",
        "slot": WINDOW.isoformat(),
        "completed_slot": WINDOW.isoformat(),
        "first_at": WINDOW.isoformat(),
        "last_success_job": "previous",
        "last_success_at": WINDOW.isoformat(),
        "attempts": 1,
        "context": "legacy",
    }
    with app.state.sessions.begin() as db:
        db.add(Setting(key=service.SETTINGS_KEY, value={"wb-orders": row}))

    def fresh(module, options, directory):
        directory.mkdir(parents=True)
        raw = b'[\n{"response": []}\n]'
        (directory / "orders.json").write_bytes(raw)
        result = {
            "outcome": "complete",
            "message": "Готово",
            "sources": [
                {
                    "source": "orders",
                    "status": "empty",
                    "download": True,
                    "completeness": "complete",
                    "period": {"start": options["start"], "end": options["end"]},
                    "bytes": len(raw),
                    "sha256": sha256(raw).hexdigest(),
                }
            ],
        }
        path = directory / "manifest.json"
        path.write_text(json.dumps(result), encoding="utf-8")
        return result, {}, path, path.name, []

    captured = install_exporters(app, monkeypatch, fresh)
    url = f"{ROOT}/control"
    assert client.get(url).json()["can_start"]
    assert not captured
    created = client.post(url).json()
    assert created["state"] == "running" and created["day"] == "2026-12-16"
    assert client.post(url).status_code == 422
    assert not captured  # admission is by the existing scheduler, not the HTTP request
    scheduler.tick()
    attempt = wait_for_launch(app, captured, 1)
    assert attempt.options["trigger"] == "control" and attempt.options["control_cycle"] == created["id"]
    assert attempt.options["start"] == "2026-12-02" and attempt.options["end"] == "2026-12-15"
    scheduler.tick()
    state = client.get(url).json()["cycle"]
    assert state["state"] == "publishing"
    publication = wait_for_job(app, state["analytics_job"])
    assert publication.result["outcome"] == "complete"
    assert publication.options["control_cycle"] == created["id"]
    scheduler.tick()
    finished = client.get(url).json()["cycle"]
    assert finished["state"] == "complete"
    assert client.get(f"{url}/{created['id']}").json() == finished
    deletion = client.request("DELETE", "/api/journals/cycles", json={"all": True}).json()
    assert deletion["deleted"] == 0 and "витрин" in deletion["warning"]
    technical = client.request("DELETE", "/api/wildberries/history/selection", json={"ids": [attempt.id]}).json()
    assert technical["skipped_ids"] == [attempt.id] and "витрин" in technical["warning"]
    assert client.get(f"{url}/history").json()["total"] == 1
    assert client.get(f"{url}/{created['id']}").json() == finished
    assert (app.state.settings.data_dir / "results" / attempt.id / "orders.json").is_file()
    with app.state.sessions() as db:
        daily = db.get(Setting, service.SETTINGS_KEY).value["wb-orders"]
        assert daily["completed_slot"] == row["completed_slot"] and daily["last_success_job"] == "previous"
    clock[0] = WINDOW + timedelta(days=1)
    scheduler.tick()
    following = wait_for_launch(app, captured, 2)
    assert following.options["trigger"] == "automatic"
    assert following.options["start"] == "2026-12-03" and following.options["end"] == "2026-12-16"


def test_control_does_not_start_when_ordinary_cycle_pending(configured):
    _, client, _, _ = configured
    client.post(f"{ROOT}/wb", json={"enabled": True})
    assert not client.get(f"{ROOT}/control").json()["can_start"]
    assert client.post(f"{ROOT}/control").status_code == 422


def test_enabling_after_daily_time_allows_extraordinary_before_next_regular(configured, monkeypatch):
    app, client, scheduler, clock = configured
    clock[0] = WINDOW + timedelta(hours=2)
    client.post(f"{ROOT}/wb", json={"enabled": True})
    status = client.get(f"{ROOT}/control").json()
    assert status["next_regular"] == (WINDOW + timedelta(days=1)).isoformat()
    assert status["can_start"] and not status["ordinary_pending"]
    captured = install_exporters(app, monkeypatch)
    scheduler.tick()
    assert not captured
    assert client.post(f"{ROOT}/control").status_code == 202
    scheduler.tick()
    assert wait_for_launch(app, captured, 1).options["trigger"] == "control"
    scheduler.tick()
    assert client.get(f"{ROOT}/control").json()["cycle"]["state"] == "complete"


def test_retirement_finishes_frozen_control_without_downloading_again(configured, monkeypatch):
    from app.modules.catalog_automation.control import CURRENT, record_key

    app, client, scheduler, clock = configured
    clock[0] = WINDOW + timedelta(hours=2)
    captured = install_exporters(app, monkeypatch)
    identifier, source_id = "a" * 32, "b" * 32
    directory = app.state.settings.data_dir / "results" / source_id
    directory.mkdir(parents=True)
    raw = b'[\n{"response": []}\n]'
    (directory / "orders.json").write_bytes(raw)
    source = {"source": "orders", "status": "empty", "download": True, "completeness": "complete",
              "period": {"start": "2026-12-02", "end": "2026-12-15"}, "sha256": sha256(raw).hexdigest(), "bytes": len(raw)}
    result = {"kind": "download", "outcome": "complete", "sources": [source]}
    (directory / "manifest.json").write_text(json.dumps(result), encoding="utf-8")
    prior_attempts = [{"id": "old-attempt", "outcome": "partial", "completeness": "incomplete"}]
    rows = {"wb-orders": {"state": "complete", "job": None, "success_job": source_id, "attempts": []}}
    rows.update({key: {"state": "retry", "job": None, "attempts": prior_attempts,
                       "retry_at": WINDOW.isoformat()} for key in service.RETIRED_SCHEDULES})
    with app.state.sessions.begin() as db:
        db.add(Job(id=source_id, module=WB_DIAGNOSTIC_MODULE, title="Saved", status="completed", file_ids=[],
                   options={"kind": "download", "sources": ["orders"], "mode": "full", "start": "2026-12-02", "end": "2026-12-15"},
                   result=result, finished_at=clock[0], output_path=str(directory / "manifest.json")))
        db.add(Setting(key=CURRENT, value={"id": identifier}))
        db.add(Setting(key=record_key(identifier), value={"id": identifier, "day": "2026-12-16",
                   "started_at": WINDOW.isoformat(), "deadline": (WINDOW + timedelta(hours=20)).isoformat(),
                   "next_regular": (WINDOW + timedelta(days=1)).isoformat(), "state": "running", "sources": rows, "analytics_job": None}))
    scheduler.tick()
    state = client.get(f"{ROOT}/control").json()["cycle"]
    assert state["state"] == "publishing"
    assert len(state["sources"]) == 5
    for key in service.RETIRED_SCHEDULES:
        assert state["sources"][key]["state"] == "excluded"
        assert state["sources"][key]["state_before_retirement"] == "retry"
        assert state["sources"][key]["attempts"] == prior_attempts
    job = wait_for_job(app, state["analytics_job"])
    assert job.result["outcome"] == "complete" and job.options["cycle_sources"] == ["wb-orders"]
    scheduler.tick()
    finished = client.get(f"{ROOT}/control").json()["cycle"]
    assert finished["state"] == "partial" and finished["publication_outcome"] == "complete"
    assert not captured
    response = client.post(f"{ROOT}/control/{identifier}/rebuild")
    assert response.status_code == 202, response.text
    assert wait_for_job(app, response.json()["id"]).result["outcome"] == "complete"
    assert client.get(f"{ROOT}/control/{identifier}").json() == finished
    assert not captured


def test_upgrade_keeps_already_evaluated_legacy_failed_slot(configured, monkeypatch):
    app, _, scheduler, clock = configured
    clock[0] = WINDOW + timedelta(hours=3)
    captured = install_exporters(app, monkeypatch)
    monkeypatch.setattr(app.state.marketplace_analytics, "refresh_after_downloads", lambda *_: None)
    context = service.context_for(app.state, service.ALL_SCHEDULES["lamoda-fbo-fbo_shipments"])
    with app.state.sessions.begin() as db:
        db.add(
            Setting(
                key=service.SETTINGS_KEY,
                value={
                    "lamoda-fbo-fbo_shipments": {
                        "enabled": True,
                        "state": "failed",
                        "first_at": (WINDOW - timedelta(days=2)).isoformat(),
                        "slot": (WINDOW - timedelta(days=2)).isoformat(),
                        "evaluated_slot": WINDOW.isoformat(),
                        "context": context,
                        "blocked_context": context,
                        "attempts": 1,
                    }
                },
            )
        )
    scheduler.tick()
    assert not captured
    clock[0] = WINDOW + timedelta(days=1)
    scheduler.tick()
    wait_for_launch(app, captured, 1)


def test_control_respects_existing_defer_and_expires_without_touching_tomorrow(configured, monkeypatch):
    app, client, scheduler, clock = configured
    clock[0] = WINDOW + timedelta(hours=3)
    row = {
        "enabled": True,
        "state": "failed",
        "slot": WINDOW.isoformat(),
        "first_at": WINDOW.isoformat(),
        "deferred_until": (WINDOW + timedelta(hours=12)).isoformat(),
        "attempts": 3,
        "context": "legacy",
    }
    with app.state.sessions.begin() as db:
        db.add(Setting(key=service.SETTINGS_KEY, value={"wb": row}))
    captured = install_exporters(app, monkeypatch)
    control = client.post(f"{ROOT}/control").json()
    scheduler.tick()
    assert not captured
    clock[0] = datetime.fromisoformat(control["deadline"]) + timedelta(minutes=1)
    scheduler.tick()
    assert client.get(f"{ROOT}/control").json()["cycle"]["state"] == "partial"
    assert not captured
    clock[0] = WINDOW + timedelta(days=1)
    scheduler.tick()
    following = wait_for_launch(app, captured, 1)
    assert following.options["trigger"] == "automatic"

def test_control_live_progress_is_scoped_to_job_and_absolute():
    from app.core.telemetry import counters, snapshot, track, waiting

    with track("first"):
        counters(records=17050, pages=682)
        with waiting(43):
            assert snapshot("first")["records"] == 17050
            assert snapshot("first")["pages"] == 682
            assert snapshot("first")["wait_until"]
            assert snapshot("second") == {}
        assert "wait_until" not in snapshot("first")
        counters(records=17075, pages=683)
        assert snapshot("first")["records"] == 17075
    assert snapshot("first") == {}
    with track("second"):
        counters(records=250)
        assert snapshot("second")["pages"] is None
        assert snapshot("second")["records"] == 250


def test_control_forecast_uses_per_source_history_and_overlapping_retries():
    from app.modules.catalog_automation.control_progress import remaining_estimate

    at = WINDOW
    cycle = {"state": "running", "sources": {
        "wb-orders": {"state": "running"},
        "ozon-fbo": {"state": "retry", "retry_at": (at + timedelta(seconds=150)).isoformat()},
        "lamoda-fbo-prices": {"state": "waiting"},
        "ozon-analytics": {"state": "waiting"},
        "yandex-realization": {"state": "reused"},
    }}
    live = {"started_at": (at - timedelta(seconds=30)).isoformat(),
            "wait_until": (at + timedelta(seconds=50)).isoformat()}
    estimates = {"wb-orders": 60, "ozon-fbo": 100, "lamoda-fbo-prices": 120}
    assert remaining_estimate(cycle, at, estimates, 20, live, "wb-orders") == 270
    assert remaining_estimate(cycle, at, {}, 20, live, "wb-orders") is None
    assert remaining_estimate(cycle, at, estimates, None, live, "wb-orders") is None
    assert remaining_estimate({"state": "publishing"}, at, estimates, 60, live, None) == 30

def test_control_status_uses_live_job_and_preserves_frozen_sources(configured):
    from app.core.telemetry import counters, track, waiting
    from app.modules.catalog_automation.control import CURRENT, record_key
    from app.modules.catalog_automation.control_progress import source_info

    app, client, _, clock = configured
    identifier, job_id = "c" * 32, "d" * 32
    active = "lamoda-fbo-prices"
    keys = list(service.ALL_SCHEDULES)[:49]
    assert active in keys
    sources = {key: {"state": "complete", "attempts": []} for key in [*keys, *service.RETIRED_SCHEDULES]}
    sources[active] = {"state": "running", "attempts": [], "job": job_id}
    clock[0] = WINDOW + timedelta(hours=2)
    record = {"id": identifier, "day": "2026-12-16", "started_at": WINDOW.isoformat(),
              "deadline": (WINDOW + timedelta(hours=20)).isoformat(),
              "next_regular": (WINDOW + timedelta(days=1)).isoformat(),
              "state": "running", "sources": sources, "analytics_job": None}
    with app.state.sessions.begin() as db:
        db.add(Setting(key=CURRENT, value={"id": identifier}))
        db.add(Setting(key=record_key(identifier), value=record))
        db.add(Setting(key=service.SETTINGS_KEY, value={key: {"enabled": True} for key in keys}))
        db.add(Job(id=job_id, module=service.ALL_SCHEDULES[active].module, title="Test",
                   status="running", file_ids=[], options={}))
    with track(job_id):
        counters(records=17050, pages=682)
        with waiting(43):
            status = client.get(f"{ROOT}/control").json()
            assert status["enabled_sources"] == 49
            assert len(status["cycle"]["sources"]) == 53
            assert status["source_info"][active] == source_info(active)
            assert status["current_source"]["key"] == active
            assert status["current_source"]["records"] == 17050
            assert status["current_source"]["pages"] == 682
            assert status["current_source"]["wait_until"]
            assert "estimated_finish_at" not in status
        counters(records=17075, pages=683)
        status = client.get(f"{ROOT}/control").json()
        assert status["current_source"]["pages"] == 683
        assert "wait_until" not in status["current_source"]
    with app.state.sessions() as db:
        assert db.get(Setting, record_key(identifier)).value == record

def test_control_history_paginates_frozen_completed_cycles(configured):
    from app.modules.catalog_automation.control import CURRENT, record_key

    app, client, _, _ = configured
    keys = list(service.ALL_SCHEDULES)[:49]
    original_sources = {key: {"state": "complete", "attempts": []} for key in keys}
    original_sources[keys[0]]["state"] = "reused"
    original_sources.update({
        key: {"state": "failed" if key == "ozon-analytics" else "excluded", "attempts": [],
              "retired_at": WINDOW.isoformat()}
        for key in service.RETIRED_SCHEDULES
    })
    old_id, new_id, running_id = "1" * 32, "2" * 32, "3" * 32
    old = {
        "id": old_id, "started_at": "2026-12-21T08:06:07+00:00",
        "finished_at": "2026-12-21T13:15:16+00:00", "state": "partial",
        "sources": original_sources, "publication_outcome": "complete",
    }
    new = {
        "id": new_id, "started_at": "2026-12-22T08:06:07+00:00",
        "finished_at": "2026-12-22T12:15:16+00:00", "state": "complete",
        "sources": {key: {"state": "complete", "attempts": []} for key in keys},
    }
    running = {
        "id": running_id, "started_at": "2026-12-23T08:06:07+00:00", "state": "running",
        "sources": {keys[0]: {"state": "running", "attempts": []}},
    }
    with app.state.sessions.begin() as db:
        db.add(Setting(key=CURRENT, value={"id": running_id}))
        for cycle in (old, new, running):
            db.add(Setting(key=record_key(cycle["id"]), value=cycle))
    url = f"{ROOT}/control/history"
    page = client.get(f"{url}?offset=0&limit=1").json()
    assert page["total"] == 2 and page["offset"] == 0
    assert page["items"][0]["id"] == new_id
    assert page["items"][0]["successful"] == 49
    assert not page["items"][0]["problematic_sources"]
    result = client.get(f"{url}?offset=1&limit=1").json()["items"][0]
    assert result["id"] == old_id
    assert result["processed"] == result["total_sources"] == 53
    assert result["successful"] == 49 and result["state"] == "partial"
    assert {source["key"] for source in result["problematic_sources"]} == set(service.RETIRED_SCHEDULES)
    assert all(source["info"]["label"] for source in result["problematic_sources"])
    assert client.get(f"{url}?offset=2&limit=1").json()["items"] == []
    assert client.get(f"{ROOT}/control/{old_id}").json() == {**old, "type": "extraordinary"}
    assert client.get(f"{url}?limit=0").status_code == 422
    endpoint = "/api/journals/cycles"
    assert client.request("DELETE", endpoint, json={"ids": [old_id, running_id]}).status_code == 422
    assert client.get(url).json()["total"] == 2
    assert client.request("DELETE", endpoint, json={"ids": [old_id]}).json() == {"deleted": 1}
    assert client.get(url).json()["total"] == 1
    assert client.get(f"{ROOT}/control/{old_id}").status_code == 404
    assert client.request("DELETE", endpoint, json={"all": True}).json() == {"deleted": 1}
    assert client.get(url).json()["total"] == 0
    assert client.get(f"{ROOT}/control/{running_id}").json()["state"] == "running"
