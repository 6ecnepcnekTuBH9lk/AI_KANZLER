import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from threading import Barrier
from time import monotonic, sleep
from uuid import UUID

import pytest
from app.core.config import Settings
from app.main import create_app
from app.modules.stock_kpi.delivery_gmroi import operations
from app.modules.stock_kpi.delivery_gmroi.analytics import analyze, delivery_count
from app.modules.stock_kpi.delivery_gmroi.importers import MODULE_FOLDER, discover, parse
from app.shared.exchange import Exchange, ExchangeError, Snapshot
from app.shared.models import Job
from docx import Document
from fastapi.testclient import TestClient
from openpyxl import load_workbook

ID = UUID(int=1)
START = datetime.fromisoformat("2026-01-02")
DAYS = (0, 30, 60, 90, 120, 150, 180, 210, 240, 270, 280)


def export():
    calculation = (START + timedelta(days=DAYS[-1])).isoformat()
    rows = []
    for nos in (0, 1):
        for step, day in enumerate(DAYS):
            rows.append(
                {
                    "Сезон": "Учебный сезон",
                    "ДатаРасчета": calculation,
                    "ПризнакNOS": nos,
                    "НомерПоставки": "00001",
                    "КодПоставщика": " 00001 " if not nos else "00002",
                    "Поставщик": "Учебный поставщик",
                    "КоличествоПоставщиковПоКлючу": 1,
                    "ДатаПервогоПоступления": (START - timedelta(days=1)).isoformat(),
                    "КоличествоПоставки": 100,
                    "Шаг": step,
                    "ДатаТочки": (START + timedelta(days=day)).isoformat(),
                    "ДнейОтНачала": day,
                    "ЗапасТысячРублей": 0 if nos else 50,
                    "ЗапасЕдиниц": 0 if nos else 75,
                    "ВыручкаЗаШагТысячРублей": 20 if step else 0,
                    "СебестоимостьЗаШагТысячРублей": 10 if step else 0,
                    "ПроданоЗаШаг": -1 if step == 10 else 2 if step else 0,
                    "ПоступилоНарастающимИтогом": 100,
                }
            )
    return {
        "ВерсияСхемы": 1,
        "ИдентификаторСезона": str(ID),
        "Сезон": "Учебный сезон",
        "ДатаРасчета": calculation,
        "БазоваяДата": "2026-01-01",
        "ДатаВыгрузки": calculation,
        "КоличествоСтрок": len(rows),
        "Данные": rows,
    }


def snapshot(data, encoding="utf-8"):
    return Snapshot("Учебный сезон.json", json.dumps(data, ensure_ascii=False).encode(encoding), 0)


def test_calculation_horizons_groups_and_quality():
    season = parse(snapshot(export(), "utf-8-sig"))
    deliveries, report = analyze(season)
    seasonal, nos = report["deliveries"]
    assert len(deliveries) == 2
    assert seasonal["number"] == nos["number"] == "00001"
    assert [item["supplier_code"] for item in (seasonal, nos)] == ["00001", "00002"]
    assert deliveries[0].points[0].summary()["gmroi"] is None
    assert deliveries[0].points[0].summary()["margin"] is None
    assert seasonal["sold"] == 17
    assert seasonal["received"] == 100
    assert seasonal["average_inventory"] == 50
    assert seasonal["units"] == 75
    assert [seasonal[f"gmroi_{day}"] for day in (90, 180, 270)] == [
        Decimal("0.6"),
        Decimal("1.2"),
        Decimal("1.8"),
    ]
    assert seasonal["gmroi"] == 2 and nos["gmroi"] is None
    assert report["total"]["gmroi"] == 4
    assert max(point["days"] for point in report["dynamics"]) == 270
    assert nos["first_positive_interval_end"] == 30
    assert {item["code"] for item in report["warnings"]} == {"zero_average", "negative_sales"}
    assert analyze(season, "seasonal", ["00002"])[1]["total"]["gmroi"] is None
    assert len(analyze(season, suppliers=["00002"])[1]["suppliers"]) == 1


@pytest.mark.parametrize(
    ("number", "expected"),
    [
        (1, "1 поставка"),
        (2, "2 поставки"),
        (5, "5 поставок"),
        (11, "11 поставок"),
        (14, "14 поставок"),
        (21, "21 поставка"),
        (22, "22 поставки"),
        (25, "25 поставок"),
    ],
)
def test_delivery_count_declension(number, expected):
    assert delivery_count(number) == expected


def test_conclusions_include_selected_warning_details_and_source_issues_once():
    season = parse(snapshot(export()))
    issue = {"file": "broken.json", "message": "Некорректная выгрузка."}
    _, report = analyze(season, "nos", source_issues=[issue, issue])
    summary = report["conclusions"][-1]
    assert "Зафиксировано предупреждений качества данных - 3." in summary
    assert summary.count("Источник broken.json:") == 1
    assert "Поставка 00001 (NOS): Средняя стоимость запаса равна нулю, GMROI не определен." in summary
    assert "Поставка 00001 (NOS), шаг 10: Отрицательное количество продаж за шаг." in summary
    assert "(Сезонные)" not in summary
    assert any(line.count("(1 поставка)") == 2 for line in report["conclusions"])
    assert not any(
        "предупреждений качества данных" in line
        for line in analyze(season, "nos", ["00001"])[1]["conclusions"]
    )


@pytest.mark.parametrize(
    ("change", "code"),
    [
        (lambda x: x.update(ВерсияСхемы=2), "schema_version"),
        (lambda x: x.update(КоличествоСтрок=0), "row_count"),
        (lambda x: x.update(ИдентификаторСезона="wrong"), "invalid_field"),
        (lambda x: x["Данные"][0].pop("Поставщик"), "invalid_field"),
        (lambda x: x["Данные"][0].update(КодПоставщика=10), "invalid_field"),
        (lambda x: x["Данные"][0].update(ПризнакNOS=True), "invalid_field"),
        (lambda x: x["Данные"][0].update(ЗапасТысячРублей=float("nan")), "invalid_json"),
        (lambda x: x["Данные"][0].update(Шаг=1), "invalid_steps"),
        (lambda x: x["Данные"][1].update(Шаг=25), "invalid_steps"),
        (lambda x: x["Данные"][1].update(ДнейОтНачала=29), "invalid_points"),
        (lambda x: x["Данные"][1].update(КоличествоПоставки=99), "delivery_metadata"),
    ],
)
def test_validation(change, code):
    data = export()
    change(data)
    with pytest.raises(ExchangeError) as error:
        parse(snapshot(data))
    assert error.value.code == code


def test_discovery_and_stable_exchange(tmp_path, monkeypatch):
    monkeypatch.setenv("KANZLER_1C_EXCHANGE_DIR", str(tmp_path))
    assert Settings.from_env().exchange_dir == tmp_path
    exchange = Exchange(tmp_path)
    assert discover(Exchange(None))[1]["status"] == "not_configured"
    assert discover(exchange)[1]["status"] == "missing_directory"
    folder = tmp_path / MODULE_FOLDER
    folder.mkdir()
    assert discover(exchange)[1]["status"] == "empty"
    (folder / "draft.json.tmp").write_bytes(b"bad")
    (folder / "bad.json").write_bytes(b"bad")
    (folder / str(ID)).with_suffix(".json").write_bytes(snapshot(export()).raw)
    current = export()
    current["ДатаВыгрузки"] = "2026-11-01"
    (folder / "Новая выгрузка.json").write_bytes(snapshot(current, "utf-8-sig").raw)
    available, status = discover(exchange)
    assert available[ID].source.name == "Новая выгрузка.json"
    assert {item["code"] for item in status["issues"]} == {"duplicate_season", "invalid_json"}
    current["Данные"][0]["ЗапасЕдиниц"] += 1
    (folder / "Конфликт.json").write_bytes(snapshot(current).raw)
    other = export()
    other["ИдентификаторСезона"] = str(UUID(int=2))
    (folder / "Другой сезон.json").write_bytes(snapshot(other).raw)
    assert set(discover(exchange)[0]) == {UUID(int=2)}
    with pytest.raises(ExchangeError, match="Недопустимое имя"):
        exchange.read(MODULE_FOLDER, "../bad.json")
    with pytest.raises(ExchangeError, match="Недопустимое имя"):
        exchange.directory("../other")
    pauses = []
    monkeypatch.setattr("app.shared.exchange.sleep", pauses.append)
    with pytest.raises(ExchangeError) as error:
        exchange.read(MODULE_FOLDER, "absent.json")
    assert error.value.code == "unstable_file" and pauses == [0.05, 0.1]


def test_exchange_retries_when_file_changes(tmp_path, monkeypatch):
    folder = tmp_path / MODULE_FOLDER
    folder.mkdir()
    file = folder / "file.json"
    file.write_bytes(b"old")
    original = Path.stat
    observed = 0

    def stat(path, *args, **kwargs):
        nonlocal observed
        if path == file and not kwargs:
            observed += 1
            if observed == 2:
                path.write_bytes(b"new contents")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", stat)
    found = Exchange(tmp_path).read(MODULE_FOLDER, file.name)
    assert found.raw == b"new contents" and observed >= 4


def test_exchange_access_error(tmp_path, monkeypatch):
    def denied(_path):
        raise PermissionError

    monkeypatch.setattr(Path, "iterdir", denied)
    assert discover(Exchange(tmp_path))[1]["status"] == "unavailable"


def test_api_immutable_reports_and_history(tmp_path):
    folder = tmp_path / "exchange" / MODULE_FOLDER
    folder.mkdir(parents=True)
    file = folder / "Выгрузка.json"
    raw = snapshot(export()).raw
    file.write_bytes(raw)
    (folder / "broken.json").write_text("{", encoding="utf-8")
    storage = tmp_path / "storage"
    settings = Settings(
        storage, f"sqlite:///{(storage / 'db.sqlite').as_posix()}", exchange_dir=folder.parent
    )
    prefix = "/api/stock-kpi/delivery-gmroi"
    with TestClient(create_app(settings)) as client:
        assert client.get("/api/health").json()["status"] == "ok"
        assert client.get("/api/integrations/1c/status").status_code == 404
        assert client.get(f"{prefix}/seasons").json()["items"][0]["id"] == str(ID)
        dashboard = client.get(f"{prefix}/seasons/{ID}", params={"suppliers": "00001"}).json()
        assert len(dashboard["deliveries"]) == 1
        assert dashboard["summaries"]["seasonal"]["gmroi"] == 2
        assert any("GMROI 2, остаток" in line for line in dashboard["conclusions"])
        delivery = dashboard["deliveries"][0]
        version = dashboard["season"]["version"]
        detail = client.get(f"{prefix}/seasons/{ID}/deliveries/{delivery['id']}", params={"version": version})
        assert detail.json()["points"][0]["gmroi"] is None
        payload = {"season_id": str(ID), "version": version, "suppliers": ["00001"], "format": "both"}
        accepted = client.post(f"{prefix}/runs", json=payload)
        assert accepted.status_code == 202
        identifier = accepted.json()["id"]
        file.write_bytes(raw + b"\n")
        assert client.post(f"{prefix}/runs", json=payload).status_code == 409
        stop = monotonic() + 15
        while monotonic() < stop:
            job = client.get(f"/api/jobs/{identifier}").json()
            if job["status"] not in {"running", "queued"}:
                break
            sleep(0.02)
        assert job["status"] == "completed", job
        assert job["result"]["season"]["version"] == version
        assert job["result"]["summaries"]["seasonal"]["gmroi"] == 2
        assert job["result"]["summaries"]["nos"]["gmroi"] is None
        file.unlink()
        assert client.get(f"{prefix}/seasons").json()["status"] == "invalid_exports"
        assert client.get("/api/history").json()["items"][0]["id"] == identifier
        for ext in ("xlsx", "docx"):
            assert client.get(f"{prefix}/runs/{identifier}/export/{ext}").content.startswith(b"PK")
    directory = storage / "results" / identifier
    assert (directory / "source.json").read_bytes() == raw
    book = load_workbook(directory / "report.xlsx")
    assert book.sheetnames == ["Поставки", "Данные", "Динамика", "По поставщикам"]
    assert book["Данные"]["C2"].value == "00001"
    assert book["Данные"]["S2"].value is None
    assert book["Поставки"].max_column == 21
    assert book["Данные"]["A1"].value == "Тип"
    assert "SUMPRODUCT(--EXACT(" in book["По поставщикам"]["E2"].value
    assert book["Поставки"]["T9"].data_type == "f"
    assert book.calculation.fullCalcOnLoad
    assert "GMROI - накопленная валовая прибыль" in book["Поставки"]["A3"].value
    assert "—" not in book["Поставки"]["A3"].value
    document = Document(directory / "report.docx")
    assert not document.inline_shapes
    assert document.tables[0].rows[1].cells[-1].text == "2,00"
    assert any(p.text.startswith("Excel - ") for p in document.paragraphs)
    assert sum("Источник broken.json:" in p.text for p in document.paragraphs) == 1
    assert all("—" not in p.text and "–" not in p.text for p in document.paragraphs)


REPORT_API = "/api/stock-kpi/delivery-gmroi"


@pytest.fixture
def report_environment(tmp_path):
    folder = tmp_path / "exchange" / MODULE_FOLDER
    folder.mkdir(parents=True)
    source = folder / "season.json"
    source.write_bytes(snapshot(export()).raw)
    storage = tmp_path / "data"
    settings = Settings(
        storage, f"sqlite:///{(storage / 'db.sqlite').as_posix()}", exchange_dir=folder.parent
    )
    return settings, source


def request_report(client, payload, format="xlsx"):
    response = client.post(f"{REPORT_API}/runs", json={**payload, "format": format})
    assert response.status_code == 202, response.text
    return response.json()["id"]


def await_report(client, identifier):
    stop = monotonic() + 15
    while monotonic() < stop:
        job = client.get(f"/api/jobs/{identifier}").json()
        if job["status"] not in {"running", "queued"}:
            return job
        sleep(0.02)
    pytest.fail("Report job did not finish")


def payload_for(client, identifier=ID):
    report = client.get(f"{REPORT_API}/seasons/{identifier}").json()
    return {"season_id": str(identifier), "version": report["season"]["version"]}


@pytest.mark.parametrize(("first", "second"), [("xlsx", "docx"), ("docx", "xlsx")])
def test_report_pair_reused_across_formats_and_restart(report_environment, first, second):
    settings, source = report_environment
    with TestClient(create_app(settings)) as client:
        payload = {**payload_for(client), "suppliers": ["00002", "00001", "00001"]}
        identifier = request_report(client, payload, first)
        result = await_report(client, identifier)
        assert result["status"] == "completed", result
        assert set(result["result"]["reports"]) == {"xlsx", "docx"}
        assert result["result"]["season"]["version"] == payload["version"]
        assert result["result"]["suppliers"] == ["00001", "00002"]
        assert (
            settings.data_dir / "results" / identifier / "source.json"
        ).read_bytes() == source.read_bytes()
        assert request_report(client, {**payload, "suppliers": ["00001", "00002"]}, second) == identifier
        assert payload_for(client)["version"] == payload["version"]
        assert request_report(client, payload, first) == identifier
        assert client.get("/api/history").json()["total"] == 1
    restarted = create_app(settings)
    with TestClient(restarted) as client:
        assert request_report(client, payload, second) == identifier
        assert client.get("/api/history").json()["total"] == 1
        source.unlink()
        for format in ("xlsx", "docx"):
            assert client.get(f"{REPORT_API}/runs/{identifier}/export/{format}").content.startswith(b"PK")


def test_concurrent_requests_enqueue_only_once(report_environment, monkeypatch):
    settings, _ = report_environment
    app = create_app(settings)
    with TestClient(app) as client:
        payload = payload_for(client)
        enqueued = []
        execute = app.state.jobs.enqueue
        monkeypatch.setattr(app.state.jobs, "enqueue", enqueued.append)
        gate = Barrier(2, timeout=5)

        def submit(format):
            gate.wait()
            # An independent client represents another tab.
            return request_report(TestClient(app), payload, format)

        with ThreadPoolExecutor(max_workers=2) as pool:
            identifiers = list(pool.map(submit, ("xlsx", "docx")))
        assert identifiers[0] == identifiers[1]
        assert enqueued == identifiers[:1]
        assert client.get("/api/history").json()["total"] == 1
        execute(identifiers[0])
        assert await_report(client, identifiers[0])["status"] == "completed"


def test_bundle_identity_and_recovery_preserve_old_history(report_environment, monkeypatch):
    settings, source = report_environment
    app = create_app(settings)
    with TestClient(app) as client:
        payload = payload_for(client)
        original = request_report(client, payload)
        assert await_report(client, original)["status"] == "completed"
        path = settings.data_dir / "results" / original
        with app.state.sessions.begin() as db:
            parent = db.get(Job, original)
            db.add(
                Job(
                    id="legacy",
                    module=parent.module,
                    title=parent.title,
                    status="completed",
                    file_ids=[],
                    options={"format": "xlsx"},
                    output_path=parent.output_path,
                    output_name=parent.output_name,
                    result={**parent.result, "reports": {"xlsx": parent.result["reports"]["xlsx"]}},
                )
            )
        assert client.get(f"{REPORT_API}/runs/legacy/export/xlsx").status_code == 200
        assert client.get(f"{REPORT_API}/runs/legacy/export/docx").status_code == 404
        assert request_report(client, payload) == original
        (path / "report.docx").write_bytes(b"damaged")
        repaired = request_report(client, payload, "docx")
        assert repaired != original
        assert await_report(client, repaired)["status"] == "completed"

        with monkeypatch.context() as local:

            def fail(*args):
                raise RuntimeError("report failure")

            local.setitem(app.state.jobs.services, "delivery_gmroi", fail)
            filtered = {**payload, "suppliers": ["00001"]}
            failed = request_report(client, filtered)
            assert await_report(client, failed)["status"] == "failed"
        retried = request_report(client, filtered)
        assert retried != failed
        assert await_report(client, retried)["status"] == "completed"
        different_kind = request_report(client, {**payload, "kind": "nos"})
        assert different_kind not in {original, repaired, failed, retried}
        assert await_report(client, different_kind)["status"] == "completed"

        source.write_bytes(source.read_bytes() + b"\n")
        assert client.post(f"{REPORT_API}/runs", json=payload).status_code == 409
        assert client.get("/api/history").json()["total"] == 6
        updated = request_report(client, payload_for(client))
        assert await_report(client, updated)["status"] == "completed"
        data = export()
        other_id = UUID(int=2)
        data["ИдентификаторСезона"] = str(other_id)
        source.with_name("second.json").write_bytes(snapshot(data).raw)
        other = request_report(client, payload_for(client, other_id))
        assert await_report(client, other)["status"] == "completed"
        assert len({original, repaired, failed, retried, different_kind, updated, other}) == 7
        assert client.get("/api/history").json()["total"] == 8

        monkeypatch.setattr(operations, "REPORT_VERSION", operations.REPORT_VERSION + 1)
        new_generator = request_report(client, payload_for(client, other_id))
        assert new_generator != other
        assert await_report(client, new_generator)["status"] == "completed"
        assert client.get("/api/history").json()["total"] == 9

        journal = "/api/journals/general"
        assert client.request("DELETE", journal, json={"ids": [original]}).status_code == 422
        assert client.get(f"{REPORT_API}/runs/legacy/export/xlsx").status_code == 200
        removed = client.request("DELETE", journal, json={"ids": [original, "legacy"]}).json()
        assert set(removed["deleted_ids"]) == {original, "legacy"}
        assert not path.exists()
        assert client.get(f"{REPORT_API}/runs/{repaired}/export/docx").status_code == 200
        assert client.request("DELETE", journal, json={"all": True}).json()["deleted"] == 7
        assert not list((settings.data_dir / "results").iterdir())
        assert source.is_file()


def test_platform_starts_without_exchange(tmp_path, monkeypatch):
    monkeypatch.delenv("KANZLER_1C_EXCHANGE_DIR", raising=False)
    monkeypatch.setenv("KANZLER_1C_ENABLED", "invalid-legacy-setting")
    settings = Settings(tmp_path, f"sqlite:///{(tmp_path / 'db.sqlite').as_posix()}")
    with TestClient(create_app(settings)) as client:
        assert client.get("/api/health").json()["status"] == "ok"
        assert client.get("/api/settings").json()["workers"] == 10
        result = client.get("/api/stock-kpi/delivery-gmroi/seasons").json()
        assert result["status"] == "not_configured" and not result["items"]


def test_catalog_changes_are_visible_without_restart(tmp_path, monkeypatch):
    root = tmp_path / "exchange"
    folder = root / MODULE_FOLDER
    folder.mkdir(parents=True)
    assert Exchange(root).directory(MODULE_FOLDER) == folder
    storage = tmp_path / "storage"
    settings = Settings(storage, f"sqlite:///{(storage / 'db.sqlite').as_posix()}", exchange_dir=root)
    url = "/api/stock-kpi/delivery-gmroi/seasons"
    calculations = []

    def selected_analysis(season, *args, **kwargs):
        calculations.append(season.export.id)
        return analyze(season, *args, **kwargs)

    monkeypatch.setattr("app.modules.stock_kpi.delivery_gmroi.router.analyze", selected_analysis)
    with TestClient(create_app(settings)) as client:
        expected = {}

        def read():
            response = client.get(url)
            assert response.status_code == 200
            return response.json()

        assert read()["status"] == "empty"
        for i in range(1, 61):
            identifier = str(UUID(int=i))
            name = f"Учебный сезон {i}"
            data = export()
            data.update(ИдентификаторСезона=identifier, Сезон=name)
            for row in data["Данные"]:
                row["Сезон"] = name
            (folder / f"arbitrary-{i}.json").write_bytes(snapshot(data).raw)
            expected[identifier] = name
            if i in {1, 2, 5, 60}:
                assert {item["id"]: item["season"] for item in read()["items"]} == expected
        assert not calculations
        data["ДатаВыгрузки"] = "2026-11-01"
        (folder / "arbitrary-60.json").write_bytes(snapshot(data).raw)
        (folder / "arbitrary-1.json").unlink()
        items = {item["id"]: item for item in read()["items"]}
        assert str(ID) not in items and len(items) == 59
        assert items[identifier]["exported"] == "2026-11-01T00:00:00"
        assert client.get(f"{url}/{identifier}").json()["season"]["version"] == items[identifier]["version"]
        assert calculations == [UUID(identifier)]


def test_unavailable_exchange_does_not_affect_platform(tmp_path, monkeypatch):
    folder = tmp_path / "exchange" / MODULE_FOLDER
    folder.mkdir(parents=True)
    original = Path.iterdir

    def iterdir(path):
        if path == folder:
            raise PermissionError
        return original(path)

    monkeypatch.setattr(Path, "iterdir", iterdir)
    monkeypatch.setenv("KANZLER_1C_EXCHANGE_DIR", str(folder.parent))
    monkeypatch.setenv("KANZLER_DATA_DIR", str(tmp_path / "storage"))
    monkeypatch.delenv("KANZLER_DATABASE_URL", raising=False)
    with TestClient(create_app()) as client:
        source = client.get("/api/stock-kpi/delivery-gmroi/seasons").json()
        assert source["status"] == "unavailable" and "Нет доступа" in source["message"]
        assert client.get("/api/health").json()["status"] == "ok"
        assert client.get("/api/history").json()["total"] == 0
