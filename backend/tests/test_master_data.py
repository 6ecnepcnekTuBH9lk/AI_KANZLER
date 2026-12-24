import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from time import monotonic, sleep
from uuid import UUID

import pytest
from app.core.config import Settings
from app.main import create_app
from app.modules.master_data.catalog import MasterData
from app.modules.master_data.importer import build
from app.modules.master_data.service import DIRECTORY, FILENAME
from app.modules.master_data.stream import COUNTERS, SECTIONS, InvalidSnapshot
from app.shared.exchange import Exchange, ExchangeError
from app.shared.models import Job
from fastapi.testclient import TestClient

BASE = "/api/master-data"
ITEM, SHARED, SIMPLE, KIND, C1, C2, PACK, GOOD_PACK, PROP = [str(UUID(int=i)) for i in range(1, 10)]
MISSING = str(UUID(int=99))


def ref(identifier, kind="Справочник.Номенклатура", label="Тест"):
    return {"Идентификатор": identifier, "Тип": kind, "Представление": label}


def enum(code):
    return {"Код": code, "Тип": "Перечисление.ИспользованиеХарактеристик", "Представление": code}


def snapshot(number=100, bad=False):
    def item(uid, usage, kind_id=None):
        return {
            "ИдентификаторНоменклатуры": uid,
            "Код": uid[-1],
            "Наименование": "Пиджак",
            "Артикул": "A",
            "Б_Идентификатор": "A",
            "ВидНоменклатуры": ref(kind_id, "Справочник.ВидыНоменклатуры"),
            "ИспользованиеХарактеристик": enum(usage),
            "ЕдиницаИзмерения": ref(KIND, "Справочник.Единицы"),
            "ПометкаУдаления": uid == SIMPLE,
            "ТестовоеЛогическое": False,
            "ТестовоеNull": None,
        }

    def char(uid, owner, kind):
        return {
            "ИдентификаторХарактеристики": uid,
            "ИдентификаторВладельца": owner,
            "Владелец": ref(owner, kind),
            "Наименование": "48",
            "Б_Идентификатор": "R",
        }

    def bar(code, i, c, p, gtin=False):
        return {
            "Штрихкод": code,
            "ИдентификаторНоменклатуры": i,
            "ИдентификаторХарактеристики": c,
            "ИдентификаторУпаковки": p,
            "ЭтоGTIN": gtin,
        }

    sections = {
        "items": [
            item(ITEM, "ИндивидуальныеДляНоменклатуры"),
            item(SHARED, "ОбщиеДляВидаНоменклатуры", KIND),
            item(SIMPLE, "НеИспользовать"),
        ],
        "characteristics": [
            char(C1, ITEM, "Справочник.Номенклатура"),
            char(C2, KIND, "Справочник.ВидыНоменклатуры"),
        ],
        "packages": [
            {"ИдентификаторУпаковки": PACK, "Числитель": 0, "Знаменатель": 0},
            {"ИдентификаторУпаковки": GOOD_PACK, "Числитель": 1, "Знаменатель": 1},
        ],
        "barcodes": [
            bar("0000000000017", ITEM, C1, GOOD_PACK, True),
            bar("external", ITEM, C1, GOOD_PACK),
            bar("shared", SHARED, C2, GOOD_PACK),
            bar("simple", SIMPLE, None, None),
        ],
        "properties": [
            {
                "ИдентификаторНоменклатуры": ITEM,
                "ИдентификаторСвойства": PROP,
                "Свойство": "Материал",
                "НомерСтроки": 1,
                "Значение": False,
                "ТипЗначения": "Булево",
            }
        ],
        "costs": [
            {
                "ИдентификаторНоменклатуры": ITEM,
                "ИдентификаторХарактеристики": C1,
                "Период": "2026-11-01",
                "КоличествоЗакупки": 7,
                "ЦенаПолнаяРегл": 1,
                "ЦенаЗакупкиРегл": 1,
                "ЦенаДопРасходовРегл": 0,
            }
        ],
    }
    if bad:
        sections["barcodes"].extend(
            [
                bar("broken", ITEM, MISSING, GOOD_PACK),
                bar("orphan", MISSING, C1, GOOD_PACK),
                bar("bad-ratio", ITEM, C1, PACK),
                bar("bad-owner", ITEM, C2, GOOD_PACK),
                bar("external", SHARED, C2, GOOD_PACK),
                bar("0000000000018", ITEM, C1, GOOD_PACK, True),
            ]
        )
        sections["properties"].append({**sections["properties"][0], "ИдентификаторСвойства": MISSING})
    sections["metadata"] = {
        "ВерсияСхемы": 1,
        "ИдентификаторВыгрузки": str(UUID(int=number)),
        "ДатаВыгрузки": "2026-11-01T12:00:00",
        "Источник": "УТ11",
        "Режим": "ПолныйСнимок",
    }
    sections["diagnostics"] = {field: len(sections[key]) for key, field in COUNTERS.items()}
    sections["diagnostics"]["ДатаОкончания"] = "2026-11-01T13:00:00"
    return {name: sections[key] for name, key in SECTIONS.items()}


def write(path, payload):
    path.write_text(
        json.dumps(payload, ensure_ascii=False).replace(
            '"ЦенаПолнаяРегл": 1', '"ЦенаПолнаяРегл": 1.234567890123456789'
        ),
        encoding="utf8",
    )


@pytest.fixture
def instance(tmp_path):
    data = tmp_path / "data"
    root = tmp_path / "exchange"
    source = root / DIRECTORY / FILENAME
    source.parent.mkdir(parents=True)
    db = data / "platform.db"
    settings = Settings(
        data,
        f"sqlite:///{db.as_posix()}",
        master_exchange_dir=root,
        master_reserve_mib=64,
    )
    app = create_app(settings)
    with TestClient(app) as client:
        yield app, client, source


def await_job(client, identifier):
    deadline = monotonic() + 8
    while monotonic() < deadline:
        record = client.get(BASE + "/history/" + identifier).json()
        if record["status"] not in {"running", "queued"}:
            return record
        sleep(0.04)
    raise AssertionError("Master operation did not complete")


def submit(client):
    response = client.post(BASE + "/check")
    assert response.status_code == 202, response.text
    return await_job(client, response.json()["id"])


def test_import_links_exact_values_and_protected_api(instance):
    app, client, source = instance
    assert client.get(BASE + "/status").json()["active"] is None
    assert client.get(BASE + "/items").status_code == 422
    write(source, snapshot(bad=True))
    first = submit(client)
    assert first["status"] == "completed", first
    active = client.get(BASE + "/status").json()["active"]
    assert active["summary"]["variants"] == 3
    flags = active["summary"]["issues"]
    for issue in (
        "missing_characteristic",
        "missing_item",
        "incompatible_owner",
        "invalid_package_ratio",
        "conflicting_barcode",
        "invalid_gtin",
    ):
        assert any(issue in key for key in flags)
    assert flags["warning:duplicate_bitrix:items"] == 3
    assert flags["warning:duplicate_property_name:properties"] == 2
    r = client.get(BASE + "/items", params={"q": "0000000000017", "limit": 1}).json()
    assert r["total"] == 1 and r["items"][0]["id"] == ITEM
    detail = client.get(f"{BASE}/items/{ITEM}").json()["item"]["source"]
    assert detail["ТестовоеЛогическое"] is False and detail["ТестовоеNull"] is None
    assert detail["ИспользованиеХарактеристик"]["Код"] == "ИндивидуальныеДляНоменклатуры"
    assert client.get(f"{BASE}/items/{ITEM}/costs").json()["items"][0]["full_cost"] == "1.234567890123456789"
    issue_page = client.get(BASE + "/issues", params={"severity": "local", "code": "missing_characteristic"})
    assert issue_page.status_code == 200 and issue_page.json()["total"] == 1
    export = client.get(BASE + "/issues-export")
    assert (
        export.status_code == 200
        and "missing_characteristic" in export.text
        and "1.234567890123456789" not in export.text
    )
    with MasterData(app.state.master.store).snapshot() as view:
        x = view.find_barcodes(["external", "bad-ratio", "broken", "not-found"])["results"]
        assert x[0]["ambiguous"] and not x[0]["candidates"][0]["identifiable"]
        b = x[1]["candidates"][0]
        assert b["identifiable"] and not b["quantity_valid"]
        assert not x[2]["candidates"][0]["identifiable"] and x[3]["missing"]
        assert (
            view.get_variants([(SIMPLE, ""), (SHARED, C2)])["results"][1]["candidates"][0]["origin"]
            == "shared"
        )
    status = client.get(BASE + "/status", headers={"Origin": "http://testserver"})
    assert status.status_code == 200
    assert status.headers["Cache-Control"] == "no-store"
    assert client.get(BASE + "/status", headers={"Origin": "http://other.invalid"}).status_code == 403
    assert client.post(BASE + "/check", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert client.get(BASE + "/items", params={"sort": "bad sql"}).status_code == 422
    assert client.get(BASE + "/items", params={"limit": 101}).status_code == 422
    assert client.get("/api/jobs/" + first["id"]).status_code == 404
    with app.state.master.jobs.sessions.begin() as db:
        job = db.get(Job, first["id"])
        job.title = "Мастер-справочник 1С"
        job.message = "Мастер-справочник обновлен."
        job.result = {**job.result, "message": job.message}
    history = client.get(BASE + "/history").json()["items"][0]
    detail = client.get(BASE + "/history/" + first["id"]).json()
    for entry in (history, detail):
        assert entry["title"] == "Справочник номенклатуры 1С"
        assert entry["message"] == entry["result"]["message"] == "Справочник номенклатуры обновлен."
    with app.state.master.jobs.sessions() as db:
        assert db.get(Job, first["id"]).message == "Мастер-справочник обновлен."
    assert client.post(BASE + "/check").json()["state"] == "unchanged"


def test_versions_rollback_pin_and_same_export_conflict(instance):
    app, client, source = instance
    store = app.state.master.store
    write(source, snapshot(100))
    a = submit(client)["version"]["id"]
    with MasterData(store).snapshot() as read:
        assert read.version["id"] == a
        write(source, snapshot(101))
        second = submit(client)
        assert second["version"], second
        b = second["version"]["id"]
        write(source, snapshot(102))
        c = submit(client)["version"]["id"]
        assert store.active()["id"] == c and store.version_path(a).is_file()
        assert read.get_item(ITEM)["id"] == ITEM
        assert a in client.get(BASE + "/status").json()["protected"]
        assert client.post(BASE + "/rollback", json={}).status_code == 422
        rollback = client.post(BASE + "/rollback", json={"confirmed": True}).json()["id"]
        assert await_job(client, rollback)["status"] == "completed"
        assert store.active()["id"] == b and store.version_path(c).is_file()
    store.clean_versions()
    assert not store.version_path(a).exists()
    data = snapshot(102)
    data["Метаданные"]["Источник"] = "same id changed"
    write(source, data)
    job = submit(client)
    assert job["status"] == "failed" and store.active()["id"] == b
    assert "идентификатор" in job["message"]
    assert "id" not in client.post(BASE + "/check").json()


@pytest.mark.parametrize(
    "problem",
    ["syntax", "unfinished", "duplicate_key", "schema", "missing_array", "duplicate_guid", "counter"],
)
def test_critical_snapshot_errors(tmp_path, problem):
    source = tmp_path / "in.json"
    target = tmp_path / "out.sqlite"
    data = snapshot()
    if problem == "schema":
        data["Метаданные"]["ВерсияСхемы"] = 2
    elif problem == "missing_array":
        del data["Упаковки"]
    elif problem == "duplicate_guid":
        data["Номенклатура"].append(data["Номенклатура"][0])
    elif problem == "counter":
        data["Диагностика"]["КоличествоШтрихкодов"] += 1
    write(source, data)
    if problem in {"syntax", "unfinished", "duplicate_key"}:
        raw = source.read_text(encoding="utf8")
        transforms = {
            "syntax": lambda _: "nonsense",
            "unfinished": lambda v: v[:-2],
            "duplicate_key": lambda v: v.replace('"ВерсияСхемы": 1', '"ВерсияСхемы": 1, "ВерсияСхемы": 1'),
        }
        source.write_text(transforms[problem](raw), encoding="utf8")
    with pytest.raises(InvalidSnapshot):
        build(source, target, lambda p, m: None, lambda: None)


def test_admission_manual_and_automatic_restart_and_space(instance, monkeypatch):
    app, client, source = instance
    service = app.state.master
    write(source, snapshot())
    monkeypatch.setattr(
        "app.modules.master_data.service.disk_usage", lambda _: type("Disk", (), {"free": 0})()
    )
    with ThreadPoolExecutor(max_workers=2) as pool:
        a = pool.submit(service.check, "automatic")
        b = pool.submit(service.check, "manual")
        states = [a.result(), b.result()]
    assert sorted(v["state"] for v in states) == ["busy", "queued"]
    job = await_job(client, next(x["id"] for x in states if x["state"] == "queued"))
    assert job["status"] == "failed" and "Недостаточно" in job["message"]
    uid = UUID(int=200).hex
    (service.store.staging / f"{uid}.sqlite").touch()
    service.recover()
    assert not (service.store.staging / f"{uid}.sqlite").exists()


def test_stable_copy_checks_source_change(tmp_path, monkeypatch):
    directory = tmp_path / DIRECTORY
    directory.mkdir()
    source = directory / FILENAME
    source.write_bytes(b"example")
    exchange = Exchange(tmp_path)
    identity = exchange.file_metadata(DIRECTORY, FILENAME)
    original = Exchange._file_metadata
    calls = 0

    def fake(self, module, name):
        nonlocal calls
        calls += 1
        row = original(self, module, name)
        if calls > 1:
            row[3] += 1
        return row

    monkeypatch.setattr(Exchange, "_file_metadata", fake)
    with pytest.raises(ExchangeError, match="изменился"):
        exchange.copy_file(DIRECTORY, FILENAME, tmp_path / "copy.json", identity)


def test_cost_history_uses_application_access_rules(instance):
    _, client, source = instance
    write(source, snapshot())
    submit(client)
    path = f"{BASE}/items/{ITEM}/costs"
    response = client.get(path)
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    assert response.json()["items"][0]["full_cost"] == "1.234567890123456789"
    for headers in ({"Origin": "http://other.invalid"}, {"Sec-Fetch-Site": "cross-site"}):
        response = client.get(path, headers=headers)
        assert response.status_code == 403
        assert "1.234567890123456789" not in response.text


def test_configurable_review_and_explicit_approval(instance):
    app, client, source = instance
    app.state.master.settings = replace(app.state.master.settings, master_review_drop_pct=25)
    write(source, snapshot(100))
    first = submit(client)["version"]["id"]
    data = snapshot(101)
    data["Номенклатура"].pop()
    data["Диагностика"]["КоличествоНоменклатуры"] -= 1
    write(source, data)
    waiting = submit(client)["version"]
    assert waiting["status"] == "pending_review"
    state = client.get(BASE + "/status").json()
    assert state["active"]["id"] == first
    assert state["pending_review"]["id"] == waiting["id"]
    assert client.post(BASE + "/approve", json={"confirmed": False}).status_code == 422
    approval = client.post(BASE + "/approve", json={"confirmed": True})
    assert approval.status_code == 202
    assert await_job(client, approval.json()["id"])["status"] == "completed"
    assert app.state.master.store.active()["id"] == waiting["id"]


def test_catalogue_sort_filter_and_resolve_presentations_in_batches(instance):
    app, client, source = instance
    data = snapshot(bad=True)
    items = data["Номенклатура"]
    brand = ref(MISSING, "Справочник.Марки", "Ателье")
    for row, article, name, label, collection in zip(
        items,
        ("Б02", "а03", "A01"),
        ("Пальто", "аНОРАК", "Blazer"),
        (brand, brand, ref(KIND, "Справочник.Марки", "Ярлык")),
        ("Осень", "Весна", "Лето"),
        strict=True,
    ):
        row.update(
            Артикул=article,
            Наименование=name,
            Марка=label,
            КоллекцияНоменклатуры=ref(
                row["ИдентификаторНоменклатуры"], "Справочник.КоллекцииНоменклатуры", collection
            ),
        )
    items[0].pop("ПометкаУдаления")
    data["Упаковки"][1]["Наименование"] = "штука"
    broken = next(row for row in data["Штрихкоды"] if row["Штрихкод"] == "broken")
    broken["ИдентификаторУпаковки"] = MISSING
    data["ПлановаяСебестоимость"][0]["ЦенаПолнаяУпр"] = 9_007_199_254_740_993
    data["ПлановаяСебестоимость"][0]["ИдентификаторДокументаПоставки"] = PROP
    data["ПлановаяСебестоимость"][0]["ДокументПоставки"] = ref(
        PROP, "Документ.ПриобретениеТоваровУслуг", "Поставка 458"
    )
    write(source, data)
    assert submit(client)["status"] == "completed"

    orders = {
        "code": (["1", "2", "3"], ["3", "2", "1"]),
        "article": (["3", "2", "1"], ["1", "2", "3"]),
        "name": (["3", "2", "1"], ["1", "2", "3"]),
        "brand": (["1", "2", "3"], ["3", "1", "2"]),
        "collection": (["2", "3", "1"], ["1", "3", "2"]),
    }
    for sort, (ascending, descending) in orders.items():
        for desc, codes in ((False, ascending), (True, descending)):
            response = client.get(BASE + "/items", params={"sort": sort, "descending": desc})
            assert [row["code"] for row in response.json()["items"]] == codes

    options = client.get(BASE + "/filters").json()
    assert {"value": MISSING, "label": "Ателье"} in options["brand"]
    params = {"brand": MISSING, "sort": "article", "descending": True, "limit": 1, "offset": 1}
    result = client.get(BASE + "/items", params=params).json()
    assert result["total"] == 2
    row = result["items"][0]
    assert row["id"] == SHARED and row["brand_label"] == "Ателье"
    assert row["collection_label"] == "Весна" and row["deletion"] == 0
    assert (
        client.get(BASE + "/items", params={"q": "1", "brand": MISSING}).json()["items"][0]["deletion"]
        is None
    )
    assert client.get(BASE + "/items", params={"q": "3"}).json()["items"][0]["deletion"] == 1

    barcodes = client.get(f"{BASE}/items/{ITEM}/barcodes").json()["items"]
    by_code = {row["code"]: row for row in barcodes}
    assert by_code["0000000000017"]["characteristic_label"] == "48"
    assert by_code["0000000000017"]["package_label"] == "штука"
    assert by_code["broken"]["characteristic_label"] == "Характеристика не найдена"
    assert by_code["broken"]["package_label"] == "Упаковка не найдена"
    plain = client.get(f"{BASE}/items/{SIMPLE}/barcodes").json()["items"][0]
    assert plain["characteristic_label"] is None and plain["package_label"] is None
    costs = client.get(f"{BASE}/items/{ITEM}/costs").json()["items"]
    assert costs[0]["full_cost"] == "1.234567890123456789" and costs[0]["characteristic_label"] == "48"
    assert costs[0]["source"]["ЦенаПолнаяУпр"] == "9007199254740993"
    assert costs[0]["cost_reference_labels"]["ДокументПоставки"] == "Поставка 458"
    issues = client.get(BASE + "/issues", params={"code": "missing_characteristic"}).json()
    problem = issues["items"][0]
    assert problem["characteristic_label"] == "Характеристика не найдена"
    assert problem["message"] == issues["labels"]["missing_characteristic"]
    assert problem["item_label"] == "1"

    with MasterData(app.state.master.store).snapshot() as view:
        for get_page in (
            lambda limit: view.list_items("", {}, "brand", False, 0, limit),
            lambda limit: view.children(ITEM, "barcodes", limit=limit),
        ):
            executed = []
            view.db.set_trace_callback(executed.append)
            get_page(1)
            calls = len(executed)
            executed.clear()
            get_page(25)
            assert len(executed) == calls
        view.db.set_trace_callback(None)


def test_paths_snapshot_auto_check_restart_and_safe_cleanup(tmp_path, monkeypatch):
    monkeypatch.delenv("KANZLER_MERCHANDISE_RESOURCES_DIR", raising=False)
    data = tmp_path / "data"
    config = Settings(data, f"sqlite:///{tmp_path.as_posix()}/platform.sqlite", master_reserve_mib=64)
    root = tmp_path / "exchange"
    source = root / DIRECTORY / FILENAME
    source.parent.mkdir(parents=True)
    write(source, snapshot())
    other = root / "Новый.json"
    write(other, snapshot(102))
    patch = "/api/settings/connections"
    listing = "/api/settings/source-paths"
    with TestClient(create_app(config)) as client:
        assert client.patch(patch, json={"smb_password": "sample-only", "wb_token": "test-only"}).is_success
        assert client.patch(patch, json={"paths": {"root": str(root)}}).is_success
        assert client.get(listing).json()[DIRECTORY] == f"{DIRECTORY}/{FILENAME}"
        first = client.post(BASE + "/check").json()["id"]
        assert client.patch(patch, json={"paths": {DIRECTORY: other.name}}).is_success
        original = await_job(client, first)
        assert original["result"]["export_id"] == str(UUID(int=100))
        service = client.app.state.master
        next_run = service.check("automatic")
        automatic = await_job(client, next_run["id"])
        assert automatic["result"]["export_id"] == str(UUID(int=102))
        assert service.connections.smb_overrides()["smb_password"] == "sample-only"
        assert service.connections.wb_token() == "test-only"
        assert "sample-only" not in client.get(listing).text
        assert (
            client.patch(patch, json={"paths": {DIRECTORY: "../bad.json"}, "wb_token": "wrong"}).status_code
            == 422
        )
        assert service.connections.wb_token() == "test-only"
        assert client.patch(patch, json={"paths": {DIRECTORY: "missing.json"}}).is_success
        assert client.post(BASE + "/check").json()["state"] == "unavailable"
        rows = client.get(BASE + "/history").json()["items"]
        assert len(rows) == 3 and rows[0]["status"] == "failed" and rows[1]["trigger"] == "automatic"
        assert client.get("/api/history").json()["total"] == 0
        deleted = client.request("DELETE", "/api/journals/master", json={"all": True}).json()
        assert deleted["deleted"] == 2 and "Действующая версия" in deleted["warning"]
        assert not service.store.version_path(first).exists()
        assert service.store.version_path(next_run["id"]).is_file()
        active = client.get(BASE + "/status").json()["active"]
        assert active["summary"]["counts"]["costs"] > 0
    with TestClient(create_app(config)) as client:
        assert client.get(listing).json()[DIRECTORY] == "missing.json"
        assert client.get(BASE + "/status").json()["active"] == active
        assert client.get(BASE + "/history").json()["total"] == 1
        assert client.get(BASE + "/history/" + first).status_code == 404
        assert source.exists() and other.exists()
