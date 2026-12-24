"""Exercise the public lifecycle with disposable storage and offline connector doubles."""

import json
import sqlite3
from datetime import timedelta
from decimal import Decimal
from hashlib import sha256
from time import monotonic, sleep
from types import SimpleNamespace

import pytest
from app.core.config import Settings
from app.core.exceptions import BusinessError
from app.main import create_app
from app.modules.catalog_automation.service import CatalogScheduler
from app.modules.marketplace_analytics import upgrade
from app.modules.marketplace_analytics.adapters import Event
from app.modules.marketplace_analytics.operational import (
    LAMODA_KINDS,
    YANDEX_KINDS,
    OperationalInput,
    preserve_operational_basis,
    value_operational_costs,
)
from app.modules.marketplace_analytics.ozon_currency import report_currency
from app.modules.marketplace_analytics.service import insert_events
from app.modules.marketplace_analytics.storage import Storage
from app.modules.master_data.service import DIRECTORY, FILENAME, MasterService
from app.modules.product_matching.service import MatchingService
from app.modules.product_matching.sources import Scope
from fastapi.testclient import TestClient
from test_catalog_automation import ROOT, WINDOW, export, install_exporters, wait_for_job
from test_master_data import SECTIONS, snapshot, write

ANALYTICS = "/api/marketplace-analytics"


def test_upgrade_rollback_and_reopen(tmp_path, monkeypatch):
    store = Storage(tmp_path)
    store.path.parent.mkdir()
    with sqlite3.connect(store.path) as db:
        db.execute("CREATE TABLE publication(id INTEGER PRIMARY KEY,payload TEXT)")
        db.execute("INSERT INTO publication VALUES(1,'{}')")

    def fail(db, schema):
        db.execute("DELETE FROM publication")
        raise RuntimeError("interrupted")

    with monkeypatch.context() as patch:
        patch.setattr(upgrade, "seed", fail)
        with pytest.raises(RuntimeError), store.snapshot(write=True):
            pytest.fail("Uncommitted migration")
    with store.snapshot() as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 0
        assert db.execute("SELECT payload FROM publication").fetchone()[0] == "{}"
        assert not db.execute("SELECT 1 FROM sqlite_master WHERE name='events'").fetchone()
    for _ in range(2):
        with store.snapshot(write=True) as db:
            assert db.execute("SELECT count(*) FROM analytics_upgrades").fetchone()[0] == 1
    assert len(list((store.path.parent / "backups").glob("*.sqlite3"))) == 2


def test_incompatible_ledger_does_not_advance_version(tmp_path):
    store = Storage(tmp_path)
    store.path.parent.mkdir()
    with sqlite3.connect(store.path) as db:
        db.execute("CREATE TABLE ozon_return_links (wrong TEXT)")
    with pytest.raises(BusinessError, match="Структура"), store.snapshot(write=True):
        pytest.fail("Incompatible schema")
    with store.snapshot() as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 0


def test_russian_realization_preserves_explicit_currency():
    assert report_currency({}, {}, {}) == "RUB"
    assert report_currency({}, {"currency": "USD"}, {}) == "USD"
    assert report_currency({"currency": "KZT"}, {}, {"currency": "RUB"}) == "KZT"


@pytest.mark.parametrize(("market", "kinds"), [("yandex", YANDEX_KINDS), ("lamoda", LAMODA_KINDS)])
def test_original_cost_survives_window_and_trimmed_register(tmp_path, market, kinds):
    scope = Scope(market, "seller")
    store = Storage(tmp_path)
    for index, day in enumerate(("2026-12-01", "2026-12-20")):
        with store.snapshot(write=True) as db:
            db.execute("DELETE FROM events")
            event = Event(day, kinds[index], "event", "order", scope, 1, Decimal(100), "RUB", (),
                          original="reference", sale_day="2026-12-01")
            insert_events(db, OperationalInput("fixture", [event]), None, None)
            db.execute("UPDATE events SET item='item',base_units='2'")
            costs = [("item", "2026-12-15", "1", "90")] if index else [("item", "2026-11-01", "1", "40")]
            value_operational_costs(db, SimpleNamespace(iter_item_costs=lambda _, costs=costs: costs))
            preserve_operational_basis(db)
            assert Decimal(db.execute("SELECT book_cost FROM events").fetchone()[0]) == 80


def collect(module, options, directory):
    if options["kind"] == "connection":
        return ({"outcome": "complete", "message": "OK",
                 "shops": [{"campaign_id": 9, "business_id": 7, "model": "FBS", "name": "Test"}]},
                {}, None, None, [])
    source = options["sources"][0]
    if source == "products":
        result, files, path, name, extra = export(module, options, directory)
        product = directory / "products.json"
        raw = product.read_bytes().replace(b'"0001"', b'"0000000000017"')
        product.write_bytes(raw)
        result["sources"][0].update(bytes=len(raw), sha256=sha256(raw).hexdigest())
        path.write_text(json.dumps(result), encoding="utf-8")
        return result, files, path, name, extra
    day = options["end"]
    if source == "finance":
        row = {"rrDate": day, "saleDt": day, "reportId": 10, "rrdId": int(day[-2:]), "srid": day,
               "docTypeName": "Продажа", "sellerOperName": "Продажа", "currency": "RUB", "quantity": 2,
               "retailPriceWithDisc": "100", "retailAmount": "200", "sku": "0000000000017"}
    else:
        assert source == "orders"
        row = {"date": day, "srid": day, "priceWithDisc": 100, "currency": "RUB", "barcode": "0000000000017"}
    raw = b"[\n" + json.dumps({"response": [row]}).encode() + b"\n]"
    directory.mkdir(parents=True)
    (directory / f"{source}.json").write_bytes(raw)
    result = {"outcome": "complete", "message": "OK", "sources": [
        {"source": source, "status": "ok", "download": True, "completeness": "complete",
         "period": {"start": options["start"], "end": day}, "bytes": len(raw), "sha256": sha256(raw).hexdigest()}
    ]}
    path = directory / "manifest.json"
    path.write_text(json.dumps(result), encoding="utf-8")
    return result, {}, path, path.name, []


def cycle(app, client, *, interrupt=False):
    deadline = monotonic() + 25
    while monotonic() < deadline:
        app.state.catalog_automation.tick()
        record = client.get(ROOT + "/control").json()["cycle"]
        if record and interrupt and record["state"] == "publishing":
            return record
        if record and record["state"] == "complete":
            return record
        if record and record["state"] == "partial":
            pytest.fail(str(record.get("publication_diagnostics") or record["sources"]))
        sleep(0.03)
    pytest.fail(str(record))


def stall_guarded_job(fn, identifier, runner, finalizer, terminal):
    # Emulate OS release of the admission lock on process exit, leaving the durable job queued.
    finalizer()


def test_import_restart_and_older_file(tmp_path, monkeypatch):
    path = tmp_path / "exchange" / DIRECTORY / FILENAME
    path.parent.mkdir(parents=True)
    write(path, snapshot())
    root = tmp_path / "store"
    settings = Settings(root, f"sqlite:///{(root / 'platform.db').as_posix()}",
                        master_exchange_dir=path.parents[1], master_reserve_mib=64)
    app = create_app(settings)
    with TestClient(app):
        monkeypatch.setattr(app.state.jobs.pool, "submit", stall_guarded_job)
        pending = app.state.master.check("automatic")["id"]
    app = create_app(settings)
    with TestClient(app) as client:
        assert wait_for_job(app, pending).error["interrupted"]
        imported = wait_for_job(app, app.state.master.check("automatic")["id"])
        assert imported.result["outcome"] == "active"
        older = snapshot(102)
        metadata = next(name for name, key in SECTIONS.items() if key == "metadata")
        older[metadata]["ДатаВыгрузки"] = "2026-10-31T12:00:00"
        write(path, older)
        assert wait_for_job(app, app.state.master.check("automatic")["id"]).result["outcome"] == "failed"
        assert client.get("/api/master-data/status").json()["active"]["id"] == imported.result["version"]


def test_corporate_lifecycle(tmp_path, monkeypatch):
    root = tmp_path / "store"
    path = tmp_path / "exchange" / DIRECTORY / FILENAME
    path.parent.mkdir(parents=True)
    settings = Settings(root, f"sqlite:///{(root / 'platform.db').as_posix()}", workers=1,
                        master_exchange_dir=path.parents[1], master_auto=True, master_reserve_mib=64,
                        wb_diagnostics=True, ozon_diagnostics=True, lamoda_diagnostics=True,
                        yandex_market_diagnostics=True)
    clock = [WINDOW - timedelta(minutes=1)]
    monkeypatch.setattr("app.core.jobs.now", lambda: clock[0])
    monkeypatch.setattr("app.modules.marketplace_analytics.service.report_day", lambda: clock[0].date())
    for cls, method in [(CatalogScheduler, "watch"), (MatchingService, "watch"), (MasterService, "_watch")]:
        monkeypatch.setattr(cls, method, lambda _: None)
    monkeypatch.setattr(upgrade, "RESOURCE", tmp_path / "absent")
    app = create_app(settings)
    with TestClient(app) as client:
        captured = install_exporters(app, monkeypatch, collect)
        app.state.catalog_automation.clock = lambda: clock[0]
        credentials = {"wb_token": "mock", "ozon_client_id": "17", "ozon_api_key": "mock", "ozon_currency": "RUB",
                       "yandex_market_api_key": "mock", "lamoda_fbo_client_id": "mock",
                       "lamoda_fbo_client_secret": "mock", "lamoda_fbo_seller_id": "FBO"}
        assert client.patch("/api/settings/connections", json=credentials).status_code == 200
        connection = app.state.connections
        assert "ozon_currency" not in connection.saved()
        check = client.post("/api/yandex-market/connection").json()
        assert wait_for_job(app, check["id"]).status == "completed"
        assert app.state.master.check("automatic")["state"] == "unavailable"
        write(path, snapshot())
        assert wait_for_job(app, app.state.master.check("automatic")["id"]).result["outcome"] == "active"
        assert app.state.master.check("automatic")["state"] == "unchanged"
        keys = ["wb", "ozon", "yandex", "lamoda-fbo", "wb-orders", "wb-finance"]
        for key in keys:
            assert client.post(f"{ROOT}/{key}", json={"enabled": True}).status_code == 200
        clock[0] = WINDOW
        first = cycle(app, client)
        assert len(first["sources"]) == len(keys)
        for tab in ("overview", "assortment", "finance", "extended", "recommendations"):
            assert client.get(f"{ANALYTICS}/snapshot/{tab}").json()["publication"]
        with app.state.marketplace_analytics.storage.snapshot() as db:
            value = db.execute("SELECT item,book_cost FROM events WHERE kind='report_sale'").fetchone()
            assert value["item"] and value["book_cost"], tuple(value)
        number = len(captured)
        manual = client.post(ANALYTICS + "/build").json()
        assert wait_for_job(app, manual["id"]).result["outcome"] == "complete"
        assert len(captured) == number
        clock[0] += timedelta(days=1)
        changed = snapshot(101)
        changed[next(name for name, key in SECTIONS.items() if key == "costs")][0]["ЦенаПолнаяРегл"] = 3
        write(path, changed)
        assert wait_for_job(app, app.state.master.check("automatic")["id"]).result["outcome"] == "active"
        with monkeypatch.context() as patch:
            patch.setattr(app.state.jobs.pool, "submit", stall_guarded_job)
            stalled = app.state.matching.check("automatic")["id"]
    app = create_app(settings)
    with TestClient(app) as client:
        assert wait_for_job(app, stalled).error["interrupted"]
        install_exporters(app, monkeypatch, collect)
        app.state.catalog_automation.clock = lambda: clock[0]
        pool = app.state.jobs.pool
        submit = pool.submit

        def interrupt_build(fn, *args, **kwargs):
            if fn == app.state.jobs.execute:
                return None
            return submit(fn, *args, **kwargs)

        monkeypatch.setattr(pool, "submit", interrupt_build)
        pending = cycle(app, client, interrupt=True)
        assert pending["id"] != first["id"]
    restarted = create_app(settings)
    with TestClient(restarted) as client:
        downloads = install_exporters(restarted, monkeypatch, collect)
        restarted.state.catalog_automation.clock = lambda: clock[0]
        final = cycle(restarted, client)
        assert final["id"] == pending["id"] and final["analytics_job"] != pending["analytics_job"]
        assert not downloads
        with restarted.state.marketplace_analytics.storage.snapshot() as db:
            assert float(db.execute("SELECT book_cost FROM events WHERE kind='report_sale'").fetchone()[0]) == 6
            assert db.execute("PRAGMA quick_check").fetchone()[0] == "ok"
        clock[0] += timedelta(hours=1)
        assert client.post(ROOT + "/control").status_code in (200, 202)
        control = cycle(restarted, client)
        assert control["id"] != final["id"] and control["publication_outcome"] == "complete"
        monkeypatch.setattr(restarted.state.jobs.pool, "submit", lambda *_: None)
        abandoned = client.post(ANALYTICS + "/build").json()["id"]
    app = create_app(settings)
    with TestClient(app) as client:
        assert wait_for_job(app, abandoned).error["interrupted"]
        latest = client.get(ANALYTICS + "/operations").json()["items"][0]
        assert latest["id"] != abandoned
        assert wait_for_job(app, latest["id"]).result["outcome"] == "complete"
