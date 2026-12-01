import json
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from time import monotonic, sleep
from uuid import UUID

import pytest
from app.core.config import Settings
from app.main import create_app
from app.modules.stock_kpi.seasonal_gmroi import operations
from app.modules.stock_kpi.seasonal_gmroi.analytics import analyze, defaults
from app.modules.stock_kpi.seasonal_gmroi.importers import MODULE_FOLDER, discover, parse
from app.modules.stock_kpi.seasonal_gmroi.models import GROUPS
from app.modules.stock_kpi.seasonal_gmroi.reporting import workbook
from app.shared.exchange import Exchange, ExchangeError, Snapshot
from docx import Document
from fastapi.testclient import TestClient
from openpyxl import load_workbook

PREFIX = "/api/stock-kpi/seasonal-gmroi"
ID = str(UUID(int=101))


def export(year=2031, kind="A", age=35, *, identifier=ID, status="Готово"):
    start = datetime.combine(date(year, 9 if kind == "A" else 3, 4), time.min)
    limit = datetime.combine(date(year + 1, 3, 1) if kind == "A" else date(year, 9, 1), time.min)
    calculated = start + timedelta(days=age)
    end = min(limit, calculated)
    durations = list(range(0, (end - start).days + 1, 30))
    if durations[-1] < (end - start).days:
        durations.append((end - start).days)
    inactive = status in {"НетДанныхДляРасчета", "ПорогНеДостигнут"}
    if inactive:
        durations = []
    dates = [start + timedelta(days=offset) for offset in durations]
    code = f"{year % 10}{kind}"
    name = f"{'Осень-Зима' if kind == 'A' else 'Весна-Лето'} {year}"
    points, stocks, sales = [], [], []
    for step, (days, when) in enumerate(zip(durations, dates, strict=True)):
        duration = days - durations[step - 1] if step else 0
        points.append(
            {
                "НомерШага": step,
                "ДатаРасчетнойТочки": when.isoformat(),
                "ДнейОтНачала": days,
                "ДлительностьШага": duration,
                "НеполныйШаг": 0 < duration < 30,
            }
        )
        for group in GROUPS:
            warehouse = [150, 90, 60][min(step, 2)] if group == "Одежда" else 0
            stocks.append(
                {
                    "КодКоллекции": code,
                    "ДатаРасчетнойТочки": when.isoformat(),
                    "ГруппаНоменклатуры": group,
                    "КоличествоНаСкладах": 3.25 if warehouse else 0,
                    "СтоимостьНаСкладах": warehouse,
                    "КоличествоУКомиссионеров": 0.5 if warehouse else 0,
                    "СтоимостьУКомиссионеров": warehouse / 3,
                    "ОбщееКоличествоЗапаса": 3.75 if warehouse else 0,
                    "ОбщаяСтоимостьЗапаса": warehouse * 4 / 3,
                    "КоличествоПозицийБезСебестоимости": int(group == "Одежда" and step == 0),
                    "КоличествоНаСкладахБезСебестоимости": 1 if group == "Одежда" and step == 0 else 0,
                    "КоличествоУКомиссионеровБезСебестоимости": 0,
                }
            )
        if step:
            values = [(1, "Розница", 2.5, 210, 100, 1), (9, "Неопределенный канал", 0, 20, 10, 0)]
            if step > 1:
                values = [(1, "Розница", -0.5, -30, -10, 0)]
            for channel, channel_name, qty, revenue, cost, missing in values:
                sales.append(
                    {
                        "КодКоллекции": code,
                        "НомерШага": step,
                        "НачалоШага": dates[step - 1].isoformat(),
                        "КонецШага": when.isoformat(),
                        "ГруппаНоменклатуры": "Одежда",
                        "КодКаналаПродаж": channel,
                        "КаналПродаж": channel_name,
                        "КоличествоПродано": qty,
                        "ВыручкаСНДС": revenue,
                        "ПлановаяСебестоимостьПродаж": cost,
                        "ВаловаяПрибыль": revenue - cost,
                        "КоличествоСтрокПродажБезСебестоимости": missing,
                        "КоличествоПроданоБезСебестоимости": missing,
                        "ВыручкаБезПлановойСебестоимости": missing * 20,
                    }
                )
    no_purchase = status == "НетДанныхДляРасчета"
    return {
        "ВерсияСхемы": 1,
        "ИдентификаторКоллекции": identifier,
        "Коллекция": name,
        "КодКоллекции": code,
        "ГодКоллекции": year,
        "ТипКоллекции": kind,
        "ДатаРасчета": calculated.isoformat(),
        "ГраницаПлановойСебестоимости": "2025-01-01T00:00:00",
        "ДатаВыгрузки": calculated.isoformat(),
        "ДатаОкончанияСезона": (limit - timedelta(seconds=1)).isoformat(),
        "СезонЗавершен": calculated >= limit,
        "ДатаПоследнейДопустимойТочки": end.isoformat(),
        "ДатаДостиженияПорога": None if inactive else (start - timedelta(days=1)).date().isoformat(),
        "ДатаНачалаРасчета": None if inactive else start.isoformat(),
        "СтоимостьЗапасаПриДостиженииПорога": None if inactive else 160,
        "КоличествоЗапасаПриДостиженииПорога": None if inactive else 5,
        "СтатусРасчета": status,
        "ПричинаОтсутствияРасчета": "" if status == "Готово" else "Причина контрольного сценария",
        "КоличествоРасчетныхТочек": len(points),
        "КоличествоСтрокЗапасов": len(stocks),
        "КоличествоСтрокПродаж": len(sales),
        "РасчетныеТочки": points,
        "Запасы": stocks,
        "Продажи": sales,
        "Закупка": {
            "КодКоллекции": code,
            "КоличествоПозицийНоменклатуры": 0 if no_purchase else 10,
            "КоличествоЗакуплено": 0 if no_purchase else 22.5,
            "СтоимостьЗакупки": 0 if no_purchase else 1000,
            "СтоимостьПорогаНачалаРасчета": 0 if no_purchase else 150,
            "КоличествоПозицийБезСебестоимости": 0 if no_purchase else 1,
            "КоличествоЗакупленоБезСебестоимости": 0 if no_purchase else 2.5,
            "ДатаПервогоПриобретения": None if no_purchase else (start - timedelta(days=20)).isoformat(),
            "ДатаПоследнегоПриобретения": None if no_purchase else calculated.isoformat(),
            "БазоваяДата": None if no_purchase else (start - timedelta(days=40)).isoformat(),
        },
        "Диагностика": {
            "КоличествоСтрокДвиженийБезСебестоимости": 1 if stocks else 0,
            "КоличествоПозицийЗапасаБезСебестоимостиПоТочкам": int(bool(stocks)),
            "КоличествоСтрокПродажБезСебестоимости": int(bool(sales)),
            "КоличествоСтрокНеопределенногоКанала": int(bool(sales)),
            "Предупреждения": [],
        },
    }


def snapshot(data, name="source.json", *, bom=False):
    return Snapshot(name, json.dumps(data, ensure_ascii=False).encode("utf-8-sig" if bom else "utf-8"), 0)


def entry(data):
    return analyze([parse(snapshot(data))])["collections"][0]


def test_workbook_uses_collection_and_step_across_full_source_ranges(tmp_path):
    name = "=Тестовая коллекция"
    items = [
        parse(snapshot(export(identifier=str(UUID(int=identifier))) | {"Коллекция": name}))
        for identifier in (101, 102)
    ]
    path = tmp_path / "report.xlsx"
    workbook(path, analyze(items), items)
    with path.open("rb") as file:
        book = load_workbook(file)
    for sheet_name in ("Запас", "Продажи"):
        source = book[sheet_name]
        assert {cell.value for cell in source["B"][1:]} == {f"{name} (1)", f"{name} (2)"}
        assert all(cell.data_type == "s" for cell in source["B"][1:])
        formulas = [
            cell.value
            for row in book.active
            for cell in row
            if cell.data_type == "f" and f"'{sheet_name}'!" in cell.value
        ]
        assert formulas and all(f"$B$2:$B${source.max_row}" in formula for formula in formulas)
    assert all(cell.data_type != "f" for cell in book.active["A"])


def test_duplicate_exchange_keys_are_rejected():
    existing = snapshot(export())
    raw = '{"ВерсияСхемы":2,'.encode() + existing.raw[1:]
    with pytest.raises(ExchangeError) as error:
        parse(Snapshot(existing.name, raw, 0))
    assert error.value.code == "invalid_json"


def test_exact_metrics_and_group_channel_rules():
    result = entry(export())
    first, full, partial = result["points"]
    assert first["gmroi"] is None
    assert first["realization"] == 0
    assert first["inventory"] == 200
    assert full["average_inventory"] == 160
    assert full["gmroi"] == Decimal("0.75")
    assert full["units"] == Decimal("2.5")
    assert full["revenue"] == 230
    assert partial["interval"]["units"] == Decimal("-0.5")
    assert partial["revenue"] == 200
    assert partial["cost"] == 100
    assert partial["profit"] == 100
    assert partial["average_inventory"] == Decimal(400) / 3
    assert partial["gmroi"] == Decimal("0.75")
    assert partial["margin"] == Decimal("0.5")
    assert partial["realization"] == Decimal("0.1")
    assert partial["remaining"] == Decimal("0.08")
    assert partial["partial"] and partial["days"] == 35
    assert result["groups"]["Одежда"][-1]["gmroi"] == Decimal("0.75")
    assert result["groups"]["Аксессуары"][-1]["gmroi"] is None
    assert result["groups"]["Одежда"][-1]["realization"] is None
    assert result["channels"]["total"][1]["code"] == 9
    assert result["channels"]["total"][1]["units"] == 0
    assert result["channels"]["total"][1]["share"] == Decimal(".1")
    assert len(result["channels"]["steps"][2]) == 1
    assert any("себестоимость" in message for message in result["warnings"])


@pytest.mark.parametrize(
    ("status", "age", "quantity"),
    [
        ("НетДанныхДляРасчета", 35, 0),
        ("ПорогНеДостигнут", 35, 22.5),
        ("ТолькоНулеваяТочка", 0, 22.5),
    ],
)
def test_valid_no_result(status, age, quantity):
    result = entry(export(age=age, status=status))
    assert result["summary"]["gmroi"] is None
    assert result["purchase"]["quantity"] == Decimal(str(quantity))
    assert result["metadata"]["reason"]
    if age == 0:
        assert result["summary"]["inventory"] == 200 and len(result["points"]) == 1


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        (lambda d: d.update(ВерсияСхемы=2), "schema_version"),
        (lambda d: d.pop("Закупка"), "invalid_field"),
        (lambda d: d.update(ИдентификаторКоллекции="invalid"), "invalid_field"),
        (lambda d: d.update(КоличествоСтрокЗапасов=0), "row_count"),
        (lambda d: d.update(КодКоллекции="1S"), "identity"),
        (lambda d: d.update(ДатаОкончанияСезона="2032-02-14T00:00:00"), "season_dates"),
        (lambda d: d["Закупка"].update(СтоимостьПорогаНачалаРасчета=149), "threshold"),
        (lambda d: d.update(СтоимостьЗапасаПриДостиженииПорога=140), "threshold"),
        (lambda d: d.update(ДатаНачалаРасчета="2031-09-05T00:00:00"), "threshold"),
        (lambda d: d["РасчетныеТочки"][1].update(ДлительностьШага=29), "points"),
        (lambda d: d["Запасы"].__setitem__(1, d["Запасы"][0]), "stocks"),
        (lambda d: d["Запасы"][0].update(ОбщаяСтоимостьЗапаса=201), "stock_totals"),
        (lambda d: d["Продажи"].__setitem__(1, d["Продажи"][0]), "duplicate_sales"),
        (lambda d: d["Продажи"][0].update(НачалоШага="2031-09-03T00:00:00"), "sales"),
        (lambda d: d["Продажи"][0].update(ВаловаяПрибыль=999), "profit"),
        (lambda d: d["Диагностика"].update(КоличествоСтрокНеопределенногоКанала=3), "diagnostics"),
        (lambda d: d["Продажи"][0].update(КоличествоПродано=float("inf")), "invalid_json"),
    ],
)
def test_validation(change, reason):
    data = export()
    change(data)
    with pytest.raises(ExchangeError) as error:
        parse(snapshot(data))
    assert error.value.code == reason


def test_default_selection_and_comparison_do_not_mix_types_or_partial_steps():
    data = [
        export(),
        export(year=2030, age=250, identifier=str(UUID(int=102))),
        export(year=2029, age=250, identifier=str(UUID(int=103))),
        export(year=2031, kind="S", age=65, identifier=str(UUID(int=104))),
    ]
    items = [parse(snapshot(item)) for item in data]
    assert defaults(items) == [ID, str(UUID(int=102)), str(UUID(int=103))]
    report = analyze(items)
    assert [point["days"] for point in report["comparison"]["S"]] == [30, 60]
    assert 35 not in {point["days"] for point in report["comparison"]["A"]}
    for point in report["comparison"]["A"][1:]:
        assert ID not in point["values"]
    assert report["warnings"]
    assert any("полный шаг 30" in line for line in report["conclusions"])


def test_discovery_versions_missing_invalid_and_bom(tmp_path):
    exchange = Exchange(tmp_path)
    assert discover(exchange)[1]["status"] == "missing_directory"
    folder = tmp_path / MODULE_FOLDER
    folder.mkdir()
    data = export()
    (folder / "a.json").write_bytes(snapshot(data, bom=True).raw)
    (folder / "copy.json").write_bytes((folder / "a.json").read_bytes())
    (folder / "a.tmp.json").write_text("bad", encoding="utf-8")
    (folder / "b.json").write_text("bad", encoding="utf-8")
    items, status = discover(exchange)
    assert list(items) == [UUID(ID)]
    assert {issue["code"] for issue in status["issues"]} == {"invalid_json", "duplicate_collection"}
    conflict = deepcopy(data)
    conflict["Диагностика"]["Предупреждения"] = ["Конфликт"]
    (folder / "copy.json").write_bytes(snapshot(conflict).raw)
    assert discover(exchange)[1]["status"] == "invalid_exports"
    newer = export(age=39, status="ПорогНеДостигнут")
    (folder / "copy.json").write_bytes(snapshot(newer).raw)
    assert discover(exchange)[0][UUID(ID)].data.status == "ПорогНеДостигнут"


def test_finished_collection_updates_purchase_and_calculated_ratios():
    data = export(year=2030, age=250)
    original = entry(data)
    assert original["metadata"]["finished"]
    assert original["purchase"]["last"] > original["metadata"]["season_end"]
    data["Закупка"].update(СтоимостьЗакупки=2000, СтоимостьПорогаНачалаРасчета=300)
    data["СтоимостьЗапасаПриДостиженииПорога"] = 320
    updated = entry(data)
    assert updated["metadata"]["version"] != original["metadata"]["version"]
    assert updated["summary"]["gmroi"] == original["summary"]["gmroi"]
    assert updated["summary"]["realization"] * 2 == original["summary"]["realization"]
    assert updated["summary"]["remaining"] * 2 == original["summary"]["remaining"]


def test_undefined_margins_and_zero_stock_denominator():
    data = export(age=30)
    for stock in data["Запасы"]:
        stock.update(СтоимостьНаСкладах=0, СтоимостьУКомиссионеров=0, ОбщаяСтоимостьЗапаса=0)
    for sale in data["Продажи"]:
        sale.update(ВыручкаСНДС=0, ВаловаяПрибыль=-sale["ПлановаяСебестоимостьПродаж"])
    result = entry(data)
    assert result["summary"]["gmroi"] is None
    assert result["summary"]["margin"] is None
    assert result["summary"]["profit"] == -110


def wait(client, identifier):
    stop = monotonic() + 12
    while monotonic() < stop:
        job = client.get(f"/api/jobs/{identifier}").json()
        if job["status"] not in {"queued", "running"}:
            assert job["status"] == "completed", job
            return job
        sleep(0.025)
    pytest.fail("Report did not finish")


def test_bundle_reports_history_concurrency_stale_and_restart(tmp_path, monkeypatch):
    folder = tmp_path / "exchange" / MODULE_FOLDER
    folder.mkdir(parents=True)
    data = export()
    other = str(UUID(int=102))
    first_file = folder / "a.json"
    first_file.write_bytes(snapshot(data).raw)
    second = folder / "b.json"
    second.write_bytes(snapshot(export(year=2030, age=250, identifier=other)).raw)
    storage = tmp_path / "storage"
    settings = Settings(
        storage, f"sqlite:///{(storage / 'db.sqlite').as_posix()}", exchange_dir=folder.parent
    )
    app = create_app(settings)
    with TestClient(app) as client:
        catalog = client.get(PREFIX + "/collections").json()
        assert catalog["defaults"] == [ID, other]
        selected = [ID, other]
        result = client.post(PREFIX + "/analysis", json={"ids": selected}).json()
        assert result["collections"][0]["summary"]["gmroi"] == 0.75
        assert client.get("/api/history").json()["total"] == 0
        versions = result["versions"]

        def submit(pair):
            ids, format = pair
            response = client.post(
                PREFIX + "/runs", json={"ids": ids, "versions": versions, "format": format}
            )
            assert response.status_code == 202, response.text
            return response.json()["id"]

        with monkeypatch.context() as previous:
            previous.setattr(operations, "REPORT_VERSION", operations.REPORT_VERSION - 1)
            old_id = submit((selected, "docx"))
            wait(client, old_id)
            old_word = client.get(f"{PREFIX}/runs/{old_id}/export/docx").content
        with ThreadPoolExecutor(2) as pool:
            ids = list(pool.map(submit, [(selected, "xlsx"), (selected[::-1], "docx")]))
        identifier = ids[0]
        assert identifier != old_id
        assert ids == [identifier, identifier]
        job = wait(client, identifier)
        assert set(job["result"]["reports"]) == {"xlsx", "docx"}
        assert client.get("/api/history").json()["total"] == 2
        assert submit((selected, "docx")) == identifier
        report_dir = Path(storage) / "results" / identifier
        book = load_workbook(report_dir / "report.xlsx")
        assert book.sheetnames == ["Сезонный GMROI", "Запас", "Продажи", "Диагностика"]
        assert book.calculation.fullCalcOnLoad
        assert any(
            isinstance(cell.value, str) and "AVERAGE(J" in cell.value
            for cells in book.worksheets[0]
            for cell in cells
        )
        assert any(
            isinstance(cell.value, str) and "SUMPRODUCT(--EXACT('Запас'!$B$2:" in cell.value
            for cells in book.worksheets[0]
            for cell in cells
        )
        assert book["Продажи"]["H1"].value == "Продано, ед."
        assert book["Продажи"]["H2"].number_format.startswith("#,##0;")
        assert book["Продажи"]["H2"].data_type == "n"
        assert all(
            "UUID" not in str(cell.value) and "SHA-256" not in str(cell.value)
            for sheet in book
            for cells in sheet
            for cell in cells
        )
        document = Document(report_dir / "report.docx")
        paragraphs = "\n".join(p.text for p in document.paragraphs)
        assert not document.inline_shapes
        assert "График" not in paragraphs and "По оси X" not in paragraphs
        assert "Сравнение на полных шагах" in paragraphs
        rows = [[cell.text for cell in row.cells] for row in document.tables[0].rows]
        assert rows[0][0] == "Дней" and rows[-1][0] == "Итог, факт. дни"
        assert any("0,75" in " ".join(row) for row in rows[1:])
        assert document.styles["Normal"].font.name == "Times New Roman"
        assert "Сезонный (коллекционный) GMROI" in paragraphs
        assert job["result"]["reports"]["xlsx"] in paragraphs and "10-15" in paragraphs
        assert "Отсутствует себестоимость" in paragraphs
        assert (report_dir / f"{ID}.json").read_bytes() == first_file.read_bytes()
        first_file.write_bytes(first_file.read_bytes() + b" ")
        stale = client.post(PREFIX + "/runs", json={"ids": selected, "versions": versions})
        assert stale.status_code == 409
        versions = client.post(PREFIX + "/analysis", json={"ids": selected}).json()["versions"]
        updated = submit((selected, "xlsx"))
        assert updated != identifier
        wait(client, updated)
        (storage / "results" / updated / "report.docx").write_bytes(b"invalid")
        regenerated = submit((selected, "docx"))
        assert regenerated not in {identifier, updated}
        wait(client, regenerated)
    first_file.unlink()
    second.unlink()
    with TestClient(create_app(settings)) as client:
        assert client.get(PREFIX + "/collections").json()["items"] == []
        assert client.get(f"{PREFIX}/runs/{identifier}").json()["versions"] == result["versions"]
        old_download = client.get(f"{PREFIX}/runs/{old_id}/export/docx")
        assert old_download.status_code == 200 and old_download.content == old_word
        for format in ("xlsx", "docx"):
            response = client.get(f"{PREFIX}/runs/{identifier}/export/{format}")
            assert response.status_code == 200 and response.content.startswith(b"PK")
