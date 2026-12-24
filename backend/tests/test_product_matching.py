import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from threading import Event
from time import monotonic, sleep
from uuid import uuid4

import pytest
from app.core.config import Settings
from app.core.exceptions import BusinessError
from app.main import create_app
from app.modules.product_matching import service as matching_service
from app.modules.product_matching.algorithm import OZON_CONFIRMED_ATTRIBUTES, decide
from app.modules.product_matching.sources import MODULES, Product, Scope, discover, read_catalog
from app.shared.models import Job, now
from fastapi.testclient import TestClient
from test_master_data import C1, C2, ITEM, MISSING, SHARED, snapshot, write

BASE = "/api/product-matching"
SCOPE = Scope("ozon", "synthetic-account")
A, B = ("a", "s"), ("b", "m")
TARGET_A = {
    "item": "a",
    "characteristic": "s",
    "size": "S",
    "article": "A",
    "deleted": 0,
    "characteristic_deleted": 0,
}
TARGET_B = {
    "item": "b",
    "characteristic": "m",
    "size": "M",
    "article": "B",
    "deleted": 0,
    "characteristic_deleted": 0,
}


def product(barcodes=("0001",), **values):
    return Product(SCOPE, "product_id", "12", "", "A", "Тест", barcodes, {"product_id": "12"}, **values)


def barcode(pair, *, usable=True, quantity=True, package="pack", gtin=False):
    return {
        "item": pair[0],
        "characteristic": pair[1],
        "package": package,
        "identifiable": usable,
        "quantity_valid": quantity,
        "is_gtin": gtin,
    }


@pytest.mark.parametrize(
    ("barcodes", "hits", "options", "fallback", "status", "warning"),
    [
        (("0001",), {"0001": [barcode(A)]}, {}, [], "automatic", None),
        (("0001", "0002"), {"0001": [barcode(A)], "0002": [barcode(A)]}, {}, [], "automatic", None),
        (("0001", "0002"), {"0001": [barcode(A)], "0002": [barcode(B)]}, {}, [], "conflict", None),
        (("0001",), {"0001": [barcode(A), barcode(B)]}, {}, [], "ambiguous", None),
        (("0001",), {"0001": [barcode(A, usable=False)]}, {}, [], "quarantine", None),
        (("0001",), {"0001": [barcode(("b", ""), usable=False)]}, {}, [], "no_characteristic", None),
        (("0001",), {"0001": [barcode(A, quantity=False)]}, {}, [], "automatic", "quantity_unavailable"),
        (("0001",), {"0001": [barcode(A, gtin=True)]}, {}, [], "review", "invalid_gtin"),
        ((), {}, {"sizes": ("S",)}, [A], "review", None),
        (("0001",), {"0001": [barcode(A)]}, {"sizes": ("2XL",)}, [], "automatic", "size_unverified"),
        (
            ("0001",),
            {"0001": [barcode(A)]},
            {"signals": {"attribute_8292": ["other"]}},
            [],
            "automatic",
            "ozon_attribute_8292",
        ),
        (("9999",), {}, {}, [], "not_found", None),
    ],
)
def test_decisions(barcodes, hits, options, fallback, status, warning):
    decision = decide(product(barcodes, **options), hits, {A: TARGET_A, B: TARGET_B}, set(), fallback)
    assert decision.status == status
    assert bool(decision.target) == (status == "automatic")
    if warning:
        assert warning in decision.warnings
    if warning == "quantity_unavailable":
        assert decision.identifiable and not decision.quantity_valid


def test_existing_master_variant_and_verified_alternative(monkeypatch):
    simple = {**TARGET_A, "characteristic": "", "size": "", "deleted": 1}
    decision = decide(product(), {"0001": [barcode(("a", ""))]}, {("a", ""): simple}, set(), ())
    assert decision.status == "automatic" and "item_deleted" in decision.warnings
    monkeypatch.setitem(
        OZON_CONFIRMED_ATTRIBUTES,
        "demo",
        frozenset({"article"}),
    )
    decision = decide(
        product(category="demo", signals={"attribute_8292": ["other"]}),
        {"0001": [barcode(A)]},
        {A: TARGET_A},
        set(),
        (),
    )
    assert decision.status == "conflict" and "article_conflict" in decision.warnings


@pytest.fixture
def matching_app(tmp_path):
    root = tmp_path / "data"
    exchange = tmp_path / "source"
    source = exchange / "Номенклатура" / "Номенклатура.json"
    source.parent.mkdir(parents=True)
    write(source, snapshot())
    cfg = Settings(
        root, f"sqlite:///{(root / 'ops.db').as_posix()}", master_exchange_dir=exchange, master_reserve_mib=64
    )
    app = create_app(cfg)
    with TestClient(app) as client:
        yield app, client, source


def wait_job(client, identifier, url="/api/jobs/", expected="completed"):
    deadline = monotonic() + 12
    while monotonic() < deadline:
        result = client.get(url + identifier).json()
        if result.get("status") in {"completed", "failed"}:
            assert result["status"] == expected, result
            return result
        sleep(0.05)
    raise AssertionError("Job timed out")


def seed(app, market, pages, records, fields=None, extra=None, complete=True):
    module = next(key for key, value in MODULES.items() if value == market)
    uid = uuid4().hex
    destination = app.state.settings.data_dir / "results" / uid
    destination.mkdir(parents=True)
    body = ("[\n" + ",\n".join(json.dumps(page, ensure_ascii=False) for page in pages) + "\n]\n").encode()
    item = {
        "source": "products",
        "status": "ok",
        "completeness": "complete" if complete else "partial",
        "records": records,
        "bytes": len(body),
        "sha256": sha256(body).hexdigest(),
        **(extra or {}),
    }
    manifest = {"sources": [item], **(fields or {})}
    (destination / "products.json").write_bytes(body)
    (destination / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    with app.state.sessions.begin() as db:
        db.add(
            Job(
                id=uid,
                module=module,
                title=market,
                status="completed",
                file_ids=[],
                options={},
                result=manifest,
                finished_at=now(),
            )
        )
    return uid


def wb_page(code="0000000000017", size="48"):
    return {
        "response": {
            "cards": [
                {
                    "nmID": 100,
                    "vendorCode": "A",
                    "title": "Тестовый товар",
                    "sizes": [{"chrtID": 101, "techSize": size, "skus": [code]}],
                }
            ]
        }
    }


def test_register_runs_manual_history_and_partial_catalog(matching_app):
    app, client, source = matching_app
    assert client.post(BASE + "/run").json()["state"] == "master_unavailable"
    imported = client.post("/api/master-data/check").json()
    wait_job(client, imported["id"], "/api/master-data/history/")
    seed(app, "wb", [wb_page()], 1)
    run = client.post(BASE + "/run", json={}).json()
    assert run["state"] == "queued"
    assert wait_job(client, run["id"])["module"] == "product_matching"
    assert client.post(BASE + "/run", json={}).json()["state"] == "unchanged"
    page = client.get(BASE + "/items", params={"q": "0000000000017", "limit": 1}).json()
    entry = page["items"][0]
    assert page["total"] == 1
    assert entry["decision"]["status"] == "automatic"
    assert entry["decision"]["target"]["characteristic"] == C1
    path = f"{BASE}/items/{entry['id']}"
    params = {
        "item": ITEM,
        "characteristic": C1,
        "confirmed": True,
        "revision": entry["revision"],
        "mode": "confirm",
    }
    assert client.post(path + "/decision", json={**params, "characteristic": MISSING}).status_code == 422
    assert (
        client.post(path + "/decision", json=params, headers={"Origin": "https://other.test"}).status_code
        == 403
    )
    changed = client.post(path + "/decision", json=params).json()
    assert changed["decision"]["status"] == "manual"
    assert client.post(path + "/decision", json=params).status_code == 422
    history = client.get(path + "/history").json()["items"]
    assert len(history) == 2 and history[0]["reason"] == ""
    deletion = client.request("DELETE", path + "/history", json={"ids": [str(changed["revision"])]}).json()
    assert deletion["deleted"] == 0 and "Ручные" in deletion["warning"]
    assert client.get(path + "/history").json()["items"] == history
    assert (
        client.post(
            path + "/decision",
            json={
                **params,
                "revision": changed["revision"],
                "item": SHARED,
                "characteristic": C2,
                "mode": "replace",
            },
        ).status_code
        == 422
    )
    assert client.post(BASE + "/lookup", json={"keys": [entry["id"]]}).json()["items"][entry["id"]]["mapping"]
    assert client.get(BASE + "/items", params={"sort": "not a column"}).status_code == 422
    seed(app, "wb", [{"response": {"cards": []}}], 0, complete=False)
    assert client.post(BASE + "/run", json={}).json()["state"] == "unchanged"
    assert client.get(path).json()["available"]
    write(source, snapshot(101))
    imported = client.post("/api/master-data/check").json()
    wait_job(client, imported["id"], "/api/master-data/history/")
    stale = client.get(BASE + "/items", params={"state": "stale"}).json()
    assert stale["total"] == 1 and stale["items"][0]["decision"]["status"] == "stale"
    assert (
        client.post(BASE + "/lookup", json={"keys": [entry["id"]]}).json()["items"][entry["id"]]["mapping"]
        is None
    )
    wait_job(client, client.post(BASE + "/run", json={}).json()["id"])
    current = client.get(path).json()
    assert current["decision"]["status"] == "manual"
    assert current["decision"]["target"]["item"] == ITEM
    revoked = {**params, "revision": current["revision"], "mode": "revoke"}
    assert client.post(path + "/decision", json=revoked).status_code == 422
    revoked["reason"] = "Проверено"
    assert client.post(path + "/decision", json=revoked).json()["decision"]["status"] == "review"
    wait_job(client, client.post(BASE + "/run", json={}).json()["id"])
    assert client.get(path).json()["decision"]["status"] == "automatic"
    seed(app, "wb", [{"response": {"cards": []}}], 0)
    wait_job(client, client.post(BASE + "/run", json={}).json()["id"])
    assert not client.get(path).json()["available"]
    assert (
        client.post(BASE + "/lookup", json={"keys": [entry["id"]]}).json()["items"][entry["id"]]["mapping"]
        is None
    )
    historic = client.post(
        BASE + "/lookup", json={"keys": [entry["id"]], "revision": entry["revision"]}
    ).json()
    assert historic["items"][entry["id"]]["mapping"]["item"] == ITEM


def test_manual_replacement_during_publication_keeps_target_and_period(matching_app, monkeypatch):
    app, client, _ = matching_app
    imported = client.post("/api/master-data/check").json()
    wait_job(client, imported["id"], "/api/master-data/history/")
    conflicted = wb_page()
    conflicted["response"]["cards"][0]["sizes"][0]["skus"].append("shared")
    seed(app, "wb", [conflicted], 1)
    wait_job(client, client.post(BASE + "/run", json={}).json()["id"])
    entry = client.get(BASE + "/items").json()["items"][0]
    path = f"{BASE}/items/{entry['id']}"
    initial = client.post(
        path + "/decision",
        json={
            "mode": "confirm",
            "revision": entry["revision"],
            "item": ITEM,
            "characteristic": C1,
            "confirmed": True,
        },
    ).json()
    assert initial["decision"]["status"] == "manual"
    ready, release = Event(), Event()
    publish = app.state.matching.registry.publish

    def delayed_publish(*args, **kwargs):
        ready.set()
        assert release.wait(10)
        return publish(*args, **kwargs)

    monkeypatch.setattr(app.state.matching.registry, "publish", delayed_publish)
    revised = conflicted
    revised["response"]["cards"][0]["title"] += " второго каталога"
    seed(app, "wb", [revised], 1)
    run = client.post(BASE + "/run", json={}).json()
    try:
        assert ready.wait(5)
        assert client.post(BASE + "/run", json={}).json()["state"] == "busy"
        decision = client.post(
            path + "/decision",
            json={
                "mode": "replace",
                "revision": initial["revision"],
                "item": SHARED,
                "characteristic": C2,
                "reason": "Проверен вариант",
                "confirmed": True,
                "valid_from": "2026-11-01",
                "valid_until": "2026-12-01",
            },
        )
        assert decision.status_code == 200, decision.json()
    finally:
        release.set()
    wait_job(client, run["id"])
    current = client.get(path).json()
    assert current["decision"]["status"] == "manual"
    assert current["decision"]["target"]["item"] == SHARED
    assert current["decision"]["target"]["characteristic"] == C2
    original, _, _ = client.get(path + "/history").json()["items"]
    assert original["valid_from"] == "2026-11-01"
    assert original["valid_until"] == "2026-12-01"
    assert current["revision"] == original["revision"]
    assert original["reason"] == "Проверен вариант"


def test_source_keys_and_no_manifests_from_partials(matching_app):
    app, _, _ = matching_app
    cfg = app.state.settings
    card = wb_page()["response"]["cards"][0]
    card["sizes"].append({"chrtID": 102, "techSize": "50", "skus": ["003"]})
    seed(app, "wb", [{"response": {"cards": [card]}}], 1)
    offer = {"offerId": "shared-offer", "name": "Тест", "campaigns": [{"campaignId": 15}, {"campaignId": 16}]}
    seed(
        app,
        "yandex",
        [
            {"scope": {"business_id": n}, "response": {"result": {"offerMappings": [{"offer": offer}]}}}
            for n in (1, 2)
        ],
        2,
        extra={"business_ids": [1, 2]},
    )
    lm = {"sku": "shared-sku", "externalSku": "X"}
    seed(
        app,
        "lamoda",
        [
            {"scope": {"seller_id": "1", "model": model}, "response": {"nomenclatures": [lm]}}
            for model in ("FBO", "FBS")
        ],
        2,
        fields={"connections": [{"model": model, "seller_id": "1"} for model in ("FBO", "FBS")]},
        extra={"models": ["FBO", "FBS"]},
    )
    seed(
        app,
        "ozon",
        [
            {"method": "/v3/product/list", "response": {"result": {"items": [{"product_id": 1}]}}},
            {
                "method": "/v3/product/info/list",
                "response": {
                    "items": [
                        {
                            "id": 1,
                            "sku": 5,
                            "offer_id": "X",
                            "sources": [{"source": "fbo", "sku": 6}, {"source": "fbs", "sku": 7}],
                        }
                    ]
                },
            },
            {"method": "/v4/product/info/attributes", "response": {"result": [{"id": 1}]}},
        ],
        1,
        fields={"account_ref": "test-seller"},
    )
    sources = discover(app.state.sessions, cfg.data_dir)
    products = [product for source in sources.values() for product in read_catalog(source).values()]
    assert len(products) == len({value.id for value in products}) == 7
    ozon = next(value for value in products if value.scope.market == "ozon")
    assert ozon.identifiers["sku"] == "5" and ozon.identifiers["fbo_sku"] == ["6"]
    assert {value.external_key for value in products if value.scope.market == "wb"} == {"100:101", "100:102"}
    assert all(
        value.identifiers["campaigns"] == ["15", "16"] for value in products if value.scope.market == "yandex"
    )


def seed_lamoda(app, model, name):
    return seed(
        app,
        "lamoda",
        [
            {
                "scope": {"seller_id": "1", "model": model},
                "response": {
                    "nomenclatures": [
                        {"sku": "shared-key", "name": name, "barcode": "0000000000017"},
                    ]
                },
            },
        ],
        1,
        fields={"connections": [{"seller_id": "1", "model": model}]},
        extra={"models": [model]},
    )


def test_checks_reprocess_all_available_scopes_and_keep_history_for_unchanged_decisions(
    matching_app, monkeypatch
):
    app, client, source = matching_app
    matching = app.state.matching
    matching.settings = replace(matching.settings, master_auto=True)
    tick = now() + timedelta(minutes=15)
    monkeypatch.setattr(matching_service, "now", lambda: tick)
    assert client.get(BASE + "/status").json()["state"] == "master_unavailable"
    imported = client.post("/api/master-data/check").json()
    wait_job(client, imported["id"], "/api/master-data/history/")
    assert client.get(BASE + "/status").json()["state"] == "catalogs_unavailable"
    seed(app, "wb", [wb_page()], 1)
    seed_lamoda(app, "FBO", "Первый FBO")
    seed_lamoda(app, "FBS", "Первый FBS")
    assert client.get(BASE + "/status").json()["state"] == "not_run"
    assert matching.latest_job() is None
    read = []

    def tracked(source):
        read.append((source.scope.market, source.scope.model))
        return read_catalog(source)

    monkeypatch.setattr(matching_service, "read_catalog", tracked)

    def checked_run():
        response = matching.check("automatic")
        assert response["state"] == "queued"
        return wait_job(client, response["id"])

    initial = checked_run()
    assert set(read) == {("wb", ""), ("lamoda", "FBO"), ("lamoda", "FBS")}
    status = client.get(BASE + "/status").json()
    assert status["state"] == "completed"
    assert status["last_check_at"] == tick.isoformat()
    assert status["next_check_at"] == (tick + timedelta(minutes=15)).isoformat()
    assert status["interval_seconds"] == 900
    read.clear()
    tick += timedelta(minutes=15)
    assert client.post(BASE + "/run").json() == {"state": "unchanged"}
    assert not read
    assert matching.latest_job()["id"] == initial["id"]
    checked = client.get(BASE + "/status").json()
    assert checked["state"] == "unchanged"
    assert checked["last"] == status["last"]
    assert checked["last_check_at"] == tick.isoformat()
    assert checked["next_check_at"] == (tick + timedelta(minutes=15)).isoformat()
    fbo = client.get(BASE + "/items", params={"market": "lamoda", "model": "FBO"}).json()["items"]
    fbs = client.get(BASE + "/items", params={"market": "lamoda", "model": "FBS"}).json()["items"]
    assert len(fbo) == len(fbs) == 1 and fbo[0]["id"] != fbs[0]["id"]
    assert client.get(BASE + "/items", params={"market": "wb", "model": "FBO"}).status_code == 422

    seed_lamoda(app, "FBS", "Обновленный FBS")
    assert client.get(BASE + "/status").json()["state"] == "detected"
    assert matching.latest_job()["id"] == initial["id"] and not read
    tick += timedelta(minutes=15)
    checked_run()
    assert set(read) == {("wb", ""), ("lamoda", "FBO"), ("lamoda", "FBS")}
    assert client.get(BASE + "/items/" + fbo[0]["id"]).json()["revision"] == fbo[0]["revision"]
    assert client.get(BASE + "/items/" + fbs[0]["id"]).json()["revision"] == fbs[0]["revision"]

    read.clear()
    seed_lamoda(app, "FBO", "Обновленный FBO")
    wb = wb_page()
    wb["response"]["cards"][0]["title"] += " новый"
    seed(app, "wb", [wb], 1)
    tick += timedelta(minutes=15)
    combined = checked_run()
    assert set(read) == {("wb", ""), ("lamoda", "FBO"), ("lamoda", "FBS")}
    assert combined["result"]["variants"] == 3

    read.clear()
    write(source, snapshot(102))
    imported = client.post("/api/master-data/check").json()
    wait_job(client, imported["id"], "/api/master-data/history/")
    assert matching.latest_job()["id"] == combined["id"] and not read
    tick += timedelta(minutes=15)
    checked_run()
    assert set(read) == {("wb", ""), ("lamoda", "FBO"), ("lamoda", "FBS")}
    read.clear()

    seed_lamoda(app, "FBO", "Следующий FBO")
    seed_lamoda(app, "FBS", "Следующий FBS")
    manual = client.post(BASE + "/run").json()
    wait_job(client, manual["id"])
    assert set(read) == {("wb", ""), ("lamoda", "FBO"), ("lamoda", "FBS")}
    read.clear()
    tick += timedelta(minutes=15)
    assert matching.check("automatic") == {"state": "unchanged"} and not read


def test_scheduled_retry_preserves_register_and_handles_new_source_after_running(matching_app, monkeypatch):
    app, client, _ = matching_app
    matching = app.state.matching
    imported = client.post("/api/master-data/check").json()
    wait_job(client, imported["id"], "/api/master-data/history/")
    seed_lamoda(app, "FBS", "Исходный")
    wait_job(client, client.post(BASE + "/run", json={}).json()["id"])
    before = client.get(BASE + "/items").json()["items"][0]
    started, release = Event(), Event()
    attempts = []

    def affected(source):
        attempts.append(source.digest)
        if len(attempts) in (1, 2, 3):
            started.set()
            assert release.wait(10)
            if len(attempts) == 1:
                raise BusinessError("Временная ошибка чтения.")
        return read_catalog(source)

    monkeypatch.setattr(matching_service, "read_catalog", affected)
    seed_lamoda(app, "FBS", "В пути")
    assert matching.check("automatic")["state"] == "queued"
    job = matching.latest_job()["id"]
    try:
        assert started.wait(5)
        seed_lamoda(app, "FBS", "Последний")
        assert client.post(BASE + "/run", json={}).json()["state"] == "busy"
        assert matching.check("automatic")["state"] == "busy"
    finally:
        release.set()
    wait_job(client, job, expected="failed")
    assert matching.latest_job()["id"] == job
    assert client.get(BASE + "/status").json()["state"] == "failed"
    retained = client.get(BASE + "/items").json()["items"][0]
    assert retained["product"] == before["product"] and retained["revision"] == before["revision"]
    assert retained["decision"]["status"] == "stale"
    assert "catalog_unavailable" in retained["decision"]["warnings"]
    started.clear()
    release.clear()
    assert matching.check("automatic")["state"] == "queued"
    retry = matching.latest_job()["id"]
    try:
        assert started.wait(5)
        assert client.get(BASE + "/items").json()["items"][0]["decision"]["status"] == "stale"
    finally:
        release.set()
    wait_job(client, retry)
    assert len(attempts) == 2 and len(set(attempts)) == 2
    assert client.get(BASE + "/items").json()["items"][0]["product"]["name"] == "Последний"

    started.clear()
    release.clear()
    seed_lamoda(app, "FBS", "Закрепленный")
    assert matching.check("automatic")["state"] == "queued"
    pinned = matching.latest_job()["id"]
    try:
        assert started.wait(5)
        seed_lamoda(app, "FBS", "Получен во время операции")
    finally:
        release.set()
    wait_job(client, pinned)
    assert client.get(BASE + "/items").json()["items"][0]["product"]["name"] == "Закрепленный"
    assert matching.latest_job()["id"] == pinned
    assert matching.check("automatic")["state"] == "queued"
    wait_job(client, matching.latest_job()["id"])
    assert client.get(BASE + "/items").json()["items"][0]["product"]["name"] == "Получен во время операции"


def test_schedule_resumes_from_persisted_check_with_controllable_wait(matching_app, monkeypatch):
    app, client, _ = matching_app
    matching = app.state.matching
    tick = datetime(2026, 12, 16, 10, tzinfo=UTC)
    monkeypatch.setattr(matching_service, "now", lambda: tick)
    assert matching.check("automatic")["state"] == "master_unavailable"
    tick += timedelta(minutes=5)
    resumed = matching_service.MatchingService(
        replace(matching.settings, master_auto=True),
        app.state.jobs,
        app.state.master,
    )
    monkeypatch.setattr(
        matching_service, "Thread", lambda **kwargs: type("Thread", (), {"start": lambda _: None})()
    )
    resumed.startup()
    assert resumed.next_check == tick + timedelta(minutes=10)
    waits = []

    def wait(seconds):
        nonlocal tick
        waits.append(seconds)
        if len(waits) == 1:
            assert resumed.check()["state"] == "master_unavailable"
            tick += timedelta(seconds=seconds)
            return False
        if len(waits) == 2:
            assert resumed.registry.last_check()["checked"] == (tick - timedelta(minutes=10)).isoformat()
            tick += timedelta(seconds=seconds)
            return False
        return True

    monkeypatch.setattr(resumed.stop, "wait", wait)
    resumed.watch()
    assert waits == [600, 300, 900]
    assert resumed.registry.last_check()["checked"] == tick.isoformat()
    assert client.get(BASE + "/status").json()["automatic"] is False


def test_existing_registry_reuses_published_inputs_after_upgrade(matching_app):
    app, client, _ = matching_app
    matching = app.state.matching
    imported = client.post("/api/master-data/check").json()
    wait_job(client, imported["id"], "/api/master-data/history/")
    seed_lamoda(app, "FBS", "Опубликованный вариант")
    run = client.post(BASE + "/run", json={}).json()
    wait_job(client, run["id"])
    entry = client.get(BASE + "/items").json()["items"][0]
    with matching.registry.transaction(write=True) as db:
        db.execute("DROP TABLE matching_scope_inputs")
        db.execute("PRAGMA user_version=0")

    upgraded = matching_service.MatchingService(matching.settings, app.state.jobs, app.state.master)
    assert upgraded.check() == {"state": "unchanged"}
    assert upgraded.latest_job()["id"] == run["id"]
    assert upgraded.get_product_record(entry["id"]) == entry


def test_unavailable_catalog_keeps_previous_links_without_reverting_to_an_older_export(matching_app):
    app, client, _ = matching_app
    imported = client.post("/api/master-data/check").json()
    wait_job(client, imported["id"], "/api/master-data/history/")
    seed_lamoda(app, "FBS", "Старый")
    latest = seed_lamoda(app, "FBS", "Опубликованный")
    wait_job(client, client.post(BASE + "/run").json()["id"])
    path = app.state.settings.data_dir / "results" / latest / "products.json"
    path.unlink()
    seed(app, "wb", [wb_page()], 1)
    job = wait_job(client, client.post(BASE + "/run").json()["id"])
    assert job["result"]["variants"] == 1
    rows = client.get(BASE + "/items", params={"market": "lamoda", "state": "stale"}).json()["items"]
    assert len(rows) == 1 and rows[0]["available"]
    entry = rows[0]
    assert entry["product"]["name"] == "Опубликованный"
    assert "catalog_unavailable" in entry["decision"]["warnings"]
    lookup = client.post(BASE + "/lookup", json={"keys": [entry["id"]]}).json()
    assert lookup["items"][entry["id"]]["mapping"] is None
    assert len(client.get(BASE + "/items/" + entry["id"] + "/history").json()["items"]) == 1


def test_inline_and_queued_journals_do_not_change_register(matching_app):
    app, client, source = matching_app
    imported = client.post("/api/master-data/check").json()
    wait_job(client, imported["id"], "/api/master-data/history/")
    seed(app, "wb", [wb_page()], 1)
    run = client.post(BASE + "/run").json()
    wait_job(client, run["id"])
    seed(app, "wb", [wb_page(size="56")], 1)
    matcher = app.state.matching
    assert matcher.check("automatic", inline_operation=uuid4().hex)["state"] == "complete"
    journal = client.get(BASE + "/history").json()
    assert journal["total"] == 2
    inline, manual = journal["items"]
    assert manual["id"] == run["id"] and manual["trigger"] == "manual"
    assert manual["breakdown"][0]["matched"] == 1
    assert inline["trigger"] == "automatic" and inline["variants"] == 1
    assert all(row["started_at"] and row["finished_at"] for row in journal["items"])
    assert client.get("/api/history").json()["total"] == 0
    assert client.delete("/api/history").json()["deleted"] == 0
    record = client.get(BASE + "/items").json()["items"][0]
    url = BASE + "/items/" + record["id"] + "/history"
    before = matcher.registry.history(record["id"])
    assert before
    deleted = client.request("DELETE", url, json={"all": True}).json()
    assert deleted["deleted"] == len(before) - 1 and "регистром" in deleted["warning"]
    assert len(client.get(url).json()["items"]) == 1
    assert matcher.registry.history(record["id"]) == before[:1]
    result = client.request(
        "DELETE", "/api/journals/matching", json={"ids": [manual["id"], inline["id"]]}
    ).json()
    assert result["deleted"] == 1 and "регистром" in result["warning"]
    assert client.get(BASE + "/history").json()["total"] == 1
    assert client.get(BASE + "/items").json()["items"][0] == record
    assert matcher.check("automatic")["state"] == "unchanged"
    assert source.exists() and len(matcher.registry.runs()) == 1


def test_legacy_inline_run_has_no_synthetic_job_or_counts(matching_app):
    app, client, _ = matching_app
    imported = client.post("/api/master-data/check").json()
    wait_job(client, imported["id"], "/api/master-data/history/")
    seed(app, "wb", [wb_page()], 1)
    matcher = app.state.matching
    sources, _ = matcher.catalogs(None)
    identifier = uuid4().hex
    # Before the upgrade an analytics worker called run directly under its own operation ID.
    matcher.run(
        identifier,
        matcher.active_master_id(),
        "legacy",
        sources,
        0,
        [],
        {},
        None,
        lambda *_: None,
        app.state.sessions,
    )
    assert matcher.latest_job() is None
    for _ in range(2):
        history = client.get(BASE + "/history").json()
        assert history["total"] == 1
        row = history["items"][0]
        assert row["id"] == identifier and row["finished_at"]
        assert not row.get("started_at") and not row.get("trigger")
    assert client.get("/api/history").json()["total"] == 0
    removal = client.request("DELETE", "/api/journals/matching", json={"all": True}).json()
    assert removal["deleted"] == 0 and "регистром" in removal["warning"]
    assert client.get(BASE + "/history").json()["total"] == 1
    assert matcher.registry.last_run()["id"] == identifier
