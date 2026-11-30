import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime
from decimal import Decimal
from time import monotonic, sleep
from urllib.parse import unquote

import pytest
from app.core.config import Settings
from app.main import create_app
from app.modules.stock_kpi.corporate_gmroi import operations
from app.modules.stock_kpi.corporate_gmroi.analytics import analyze
from app.modules.stock_kpi.corporate_gmroi.importers import FOLDER, add_months, load, parse
from app.modules.stock_kpi.corporate_gmroi.metrics import factors, pace, target_gap
from app.modules.stock_kpi.corporate_gmroi.models import GROUPS
from app.modules.stock_kpi.corporate_gmroi.operations import PREFIX
from app.modules.stock_kpi.corporate_gmroi.reporting import word, workbook
from app.shared.exchange import Exchange, ExchangeError, Snapshot
from docx import Document
from docx.enum.section import WD_ORIENT
from fastapi.testclient import TestClient
from openpyxl import load_workbook

FIRST, LAST = date(2024, 1, 1), date(2024, 3, 1)
ORIGIN = date(2023, 1, 1)
TARGET = Decimal("2.8")


def month_at(index):
    return date(2023 + index // 12, index % 12 + 1, 1).isoformat() + "T00:00:00"


def fixture_payload(count=3):
    sales = []
    stocks = []
    for index in range(count + 12):
        for group_index, group in enumerate(GROUPS):
            balance = (100 + index * 13, 200, 300)[group_index]
            stocks.append(
                {
                    "ДатаРасчетнойТочки": month_at(index),
                    "ГруппаНоменклатуры": group,
                    "КоличествоНаСкладах": 9.5,
                    "СтоимостьНаСкладах": balance - 10,
                    "КоличествоУКомиссионеров": -0.5,
                    "СтоимостьУКомиссионеров": 10,
                    "ОбщееКоличествоЗапаса": 9,
                    "ОбщаяСтоимостьЗапаса": balance,
                    "КоличествоПозицийБезСебестоимости": int(index in (0, 14) and group_index == 0),
                    "КоличествоНаСкладахБезСебестоимости": -1 if index in (0, 14) and group_index == 0 else 0,
                    "КоличествоУКомиссионеровБезСебестоимости": 0,
                }
            )
        if index == count + 11:
            continue
        for group_index, channel in enumerate((1, 3 if index != 13 else 9)):
            revenue = (180 if index == 13 else 100) if group_index == 0 else 40
            cost = 40 if group_index == 0 else 20
            missing = index in (0, 2) and group_index == 0
            sales.append(
                {
                    "МесяцПродажи": month_at(index),
                    "ГруппаНоменклатуры": GROUPS[group_index],
                    "КодКаналаПродаж": channel,
                    "КаналПродаж": ("Розница", "Отчеты комиссионеров")[group_index],
                    "КоличествоПродано": -0.5
                    if index == 13 and group_index == 0
                    else 0
                    if group_index
                    else 1.5,
                    "ВыручкаСНДС": revenue,
                    "ВыручкаБезНДС": revenue - 10,
                    "СуммаВозвратовБезНДС": -5 if index == 13 and group_index == 0 else 0,
                    "ПлановаяСебестоимостьПродаж": cost,
                    "ВаловаяПрибыль": revenue - cost,
                    "КоличествоСтрокПродажБезСебестоимости": int(missing),
                    "КоличествоПроданоБезСебестоимости": -0.5 if missing else 0,
                    "ВыручкаСНДСБезПлановойСебестоимости": 0,
                    "ВыручкаБезНДСБезПлановойСебестоимости": 0,
                }
            )
    missing_dates = 1 + int(count >= 3)
    return {
        "ВерсияСхемы": 1,
        "ДатаВыгрузки": "2025-05-04T10:30:00",
        "ДатаНачалаРасчета": month_at(12),
        "ДатаОкончанияРасчета": month_at(count + 11),
        "ДатаНачалаИсходныхДанных": month_at(0),
        "ЦелевойGMROI": 2.8,
        "КоличествоРасчетныхТочек": count,
        "КоличествоМесяцевПродаж": count + 11,
        "КоличествоДатЗапасов": count + 12,
        "КоличествоСтрокПродаж": len(sales),
        "КоличествоСтрокЗапасов": len(stocks),
        "РасчетныеТочки": [
            {"ДатаРасчетнойТочки": month_at(i + 12), "ДатаНачалаОкна": month_at(i)} for i in range(count)
        ],
        "Продажи": sales,
        "Запасы": stocks,
        "Диагностика": {
            "КоличествоСтрокПродажБезСебестоимости": 2,
            "КоличествоПроданоБезСебестоимости": -1,
            "ВыручкаСНДСБезПлановойСебестоимости": 0,
            "ВыручкаБезНДСБезПлановойСебестоимости": 0,
            "КоличествоСтрокНеопределенногоКанала": int(count >= 3),
            "КоличествоПозицийЗапасаБезСебестоимостиПоТочкам": missing_dates,
            "КоличествоНаСкладахБезСебестоимостиПоТочкам": -missing_dates,
            "КоличествоУКомиссионеровБезСебестоимостиПоТочкам": 0,
            "КоличествоДатЗапасовБезСебестоимости": missing_dates,
            "КоличествоМесяцевПродажБезСебестоимости": 2,
            "Предупреждения": [],
        },
    }


def raw(payload):
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


def snapshot(payload):
    return parse(Snapshot("GMROI.json", raw(payload), 0))


def test_exact_rolling_windows_dashboard_and_diagnostics():
    source = snapshot(fixture_payload())
    report = analyze(source, FIRST, LAST)
    first, second, final = report["points"]
    assert [p["date"].isoformat() for p in report["points"]] == ["2024-01-01", "2024-02-01", "2024-03-01"]
    assert [row["date"] for row in final["months"]][-1] == date(2024, 2, 1)
    assert len(final["months"]) == 12 and len(final["stocks"]) == 13
    assert final["stocks"][0]["date"] == date(2023, 3, 1) and final["stocks"][-1]["date"] == LAST
    assert first["company"]["profit"] == 960 and second["company"]["profit"] == 960
    assert final["company"]["profit"] == 1040
    assert final["company"]["quantity"] == Decimal(16)
    assert final["company"]["returns"] == -5
    assert final["company"]["inventory"] == 782
    assert first["company"]["average_inventory"] == 678
    assert final["company"]["average_inventory"] == 704
    assert final["company"]["gmroi"] == Decimal(1040) / 704
    assert final["groups"][0]["gmroi"] == Decimal(800) / 204
    assert final["groups"][1]["gmroi"] == Decimal(240) / 200
    assert final["groups"][2]["gmroi"] == 0 and final["groups"][2]["margin"] is None
    assert final["company"]["margin"] == Decimal(1040) / 1760
    assert [row["code"] for row in final["channels"]] == [1, 3, 9]
    assert final["channels"][-1]["margin"] == Decimal("0.5")
    assert final["goal"]["deviation"] == Decimal(1040) / 704 - TARGET
    assert final["goal"]["execution"] == Decimal(1040) / 704 / TARGET
    assert final["goal"]["profit_shortfall"] == Decimal("931.2")
    assert final["goal"]["inventory_excess"] == 704 - Decimal(1040) / TARGET
    assert report["factors"]["profit"] > 0 > report["factors"]["inventory"]
    assert report["factors"]["profit_share"] is None
    assert abs(
        report["factors"]["profit"] + report["factors"]["inventory"] - report["factors"]["total"]
    ) < Decimal("1e-26")
    assert report["pace"]["intervals"] == 2
    assert report["pace"]["monthly"] == (Decimal(1040) / 704 - Decimal(960) / 678) / 2
    assert report["diagnostics"]["missing_rows"] == 2
    assert report["source_diagnostics"]["missing_rows"] == 2
    assert report["diagnostics"]["missing_revenue"] == 0
    assert report["conclusions"][-1].startswith("Предупреждения качества источников")
    assert "Канал 9" in report["conclusions"][-1] and "1С" in report["conclusions"][-1]
    assert len(report["sensitivities"]) == 2
    one = analyze(source, LAST, LAST)
    assert one["points"] == [final]
    assert one["changes"]["gmroi"] == {"absolute": None, "relative": None}
    assert one["factors"] is None and one["pace"]["monthly"] is None
    assert one["diagnostics"]["missing_rows"] == 1
    assert one["diagnostics"]["missing_quantity"] == Decimal("-0.5")
    assert one["diagnostics"]["missing_positions"] == 1


def test_target_reached_zero_denominator_no_profit_and_pace():
    reached = target_gap(
        {"profit": Decimal(350), "average_inventory": Decimal(100), "gmroi": Decimal("3.5")}, TARGET
    )
    assert reached["achieved"] and reached["execution"] == Decimal("1.25")
    assert reached["profit_shortfall"] == reached["inventory_excess"] == 0
    for profit in (0, -50):
        loss = target_gap(
            {"profit": Decimal(profit), "average_inventory": Decimal(100), "gmroi": Decimal(profit) / 100},
            TARGET,
        )
        assert loss["required_profit"] == 280
        assert loss["profit_growth"] is loss["allowed_inventory"] is loss["inventory_excess"] is None
    invalid = target_gap({"profit": Decimal(10), "average_inventory": Decimal(0), "gmroi": None}, TARGET)
    assert invalid["deviation"] is invalid["required_profit"] is invalid["inventory_excess"] is None
    a = {
        "date": FIRST,
        "company": {"profit": Decimal(200), "average_inventory": Decimal(100), "gmroi": Decimal(2)},
    }
    b = {
        "date": LAST,
        "company": {"profit": Decimal(460), "average_inventory": Decimal(200), "gmroi": Decimal("2.3")},
    }
    assert pace(a, b, TARGET)["estimated_date"] == date(2024, 7, 1)
    b["company"].update(profit=Decimal(400), gmroi=Decimal(2))
    assert factors(a, b)["total"] == 0
    assert factors(a, b)["profit_share"] is None
    assert pace(a, b, TARGET)["months_to_target"] is None
    assert add_months(date(2024, 2, 1), 12) == date(2025, 2, 1)


@pytest.mark.parametrize(
    ("change", "code"),
    [
        (lambda d: d.update(ВерсияСхемы=2), "schema_version"),
        (lambda d: d.pop("ЦелевойGMROI"), "invalid_field"),
        (lambda d: d.update(ЦелевойGMROI="2.8"), "invalid_field"),
        (lambda d: d.update(ЦелевойGMROI=0), "invalid_field"),
        (lambda d: d.update(ДатаНачалаРасчета="2024-01-01T00:00:00+03:00"), "invalid_field"),
        (lambda d: d.update(ДатаОкончанияРасчета="2024-03-12T00:00:00"), "invalid_field"),
        (lambda d: d.update(КоличествоСтрокЗапасов=3), "invalid_export"),
        (lambda d: d.update(ДатаНачалаИсходныхДанных=month_at(1)), "invalid_export"),
        (lambda d: d["РасчетныеТочки"].reverse(), "invalid_export"),
        (lambda d: d["РасчетныеТочки"][1].update(ДатаРасчетнойТочки=month_at(12)), "invalid_export"),
        (lambda d: d["Продажи"].__setitem__(1, d["Продажи"][0]), "duplicate_rows"),
        (lambda d: d["Запасы"].__setitem__(1, d["Запасы"][0]), "duplicate_rows"),
        (lambda d: d["Продажи"][0].update(КодКаналаПродаж=4), "invalid_export"),
        (lambda d: d["Продажи"][0].update(ВаловаяПрибыль=2), "invalid_export"),
        (lambda d: d["Запасы"][0].update(ОбщееКоличествоЗапаса=62), "invalid_export"),
        (lambda d: d["Запасы"][0].update(ОбщаяСтоимостьЗапаса=6), "invalid_export"),
        (lambda d: d["Запасы"][0].update(ГруппаНоменклатуры="Другая"), "invalid_field"),
        (lambda d: d["Диагностика"].update(КоличествоДатЗапасовБезСебестоимости=42), "invalid_export"),
        (lambda d: d.update(Продажи=d["Продажи"][2:], КоличествоСтрокПродаж=26), "missing_sales"),
        (lambda d: d.update(Запасы=d["Запасы"][1:], КоличествоСтрокЗапасов=44), "missing_stock"),
    ],
)
def test_source_rejects_inconsistent_data(change, code):
    payload = fixture_payload()
    change(payload)
    with pytest.raises(ExchangeError) as exc:
        snapshot(payload)
    assert exc.value.code == code


def test_bom_and_source_state(tmp_path):
    with pytest.raises(ExchangeError, match="не настроен"):
        load(Exchange(None))
    with pytest.raises(ExchangeError, match="отсутствует"):
        load(Exchange(tmp_path))
    folder = tmp_path / FOLDER
    folder.mkdir()
    (folder / "GMROI.bak.json").write_bytes(raw(fixture_payload()))
    with pytest.raises(ExchangeError, match="отсутствует GMROI.json"):
        load(Exchange(tmp_path))
    path = folder / "GMROI.json"
    for broken in (b"{", b'{"n": NaN}', b'{"a":2,"a":3}'):
        path.write_bytes(broken)
        with pytest.raises(ExchangeError) as exc:
            load(Exchange(tmp_path))
        assert exc.value.code == "invalid_json"
    content = b"\xef\xbb\xbf" + raw(fixture_payload())
    path.write_bytes(content)
    source = load(Exchange(tmp_path))
    assert source.data.first == FIRST and source.snapshot.raw == content


def test_excel_cell_ranges_independent_recalculation_and_word(tmp_path):
    source = snapshot(fixture_payload())
    options = analyze(source, FIRST, LAST)
    path = tmp_path / "report.xlsx"
    workbook(path, source, options)
    book = load_workbook(path)
    assert book.sheetnames == ["Динамика GMROI", "Продажи", "Запас", "К цели"]
    assert all(
        sheet.sheet_view.showGridLines and sheet.freeze_panes and sheet.auto_filter.ref for sheet in book
    )
    assert book.calculation.fullCalcOnLoad
    main = book.active
    assert main["B3"].value == '=IF(H3=0,"",E3/H3)'
    assert "=SUMIFS(" in main["E3"].value and '"<"&B$2' in main["E3"].value
    assert "=AVERAGEIFS(" in main["H3"].value and '"<="&B$2' in main["H3"].value
    assert main["B3"].fill.patternType is None
    rule = main.conditional_formatting["B3:D6"][0]
    assert rule.formula == ["AND(ISNUMBER(B3),B3<B$7)"]
    assert rule.dxf.fill.bgColor.rgb == "FFF4CCCC"
    assert book["К цели"]["H2"].value == '=IF(ISNUMBER(G2),MAX(0,G2-B2),"")'
    all_sales = list(book["Продажи"].values)[1:]
    assert book["Продажи"]["C1"].value == "Канал"
    assert all(row[8] == f"=E{i}-H{i}" for i, row in enumerate(all_sales, 2))
    all_stocks = list(book["Запас"].values)[1:]
    assert len(all_sales) == 28 and len(all_stocks) == 45
    for point in options["points"]:
        lower, upper = point["start"], point["date"]
        profit = sum(
            Decimal(str(row[4])) - Decimal(str(row[7])) for row in all_sales if lower <= row[0].date() < upper
        )
        average = (
            sum(
                Decimal(str(row[3])) + Decimal(str(row[5]))
                for row in all_stocks
                if lower <= row[0].date() <= upper
            )
            / 13
        )
        assert profit / average == point["company"]["gmroi"]
    book.close()
    path = tmp_path / "report.docx"
    large = snapshot(fixture_payload(20))
    word(path, analyze(large, large.data.first, large.data.last), "Контроль.xlsx")
    document = Document(path)
    assert [item.orientation for item in document.sections] == [
        WD_ORIENT.LANDSCAPE,
        WD_ORIENT.PORTRAIT,
    ]
    assert not document.inline_shapes
    headings = [p.text for p in document.paragraphs if p.style.name == "Heading 1"]
    assert not any("График" in text for text in headings)
    assert headings.count("Расстояние до цели") == 1
    assert "Что влияет на достижение цели" in headings
    assert document.styles["Normal"].font.name == "Times New Roman"
    assert len(document.tables) == 7 and document.paragraphs[-1].text.endswith("Контроль.xlsx")
    word(path, analyze(source, FIRST, FIRST), "Контроль.xlsx")
    single = Document(path)
    assert not single.inline_shapes
    assert len(single.tables) == 4
    assert single.tables[0].cell(4, 1).text == "1,42"
    assert single.tables[3].cell(1, 1).text == "1,42"


def completed(client, identifier):
    deadline = monotonic() + 25
    while monotonic() < deadline:
        job = client.get(f"/api/jobs/{identifier}").json()
        if job["status"] not in ("queued", "running"):
            assert job["status"] == "completed", job
            return job
        sleep(0.04)
    pytest.fail("Комплект не сформирован за 25 секунд")


def test_api_versions_concurrency_restart_and_history(tmp_path, monkeypatch):
    monkeypatch.setattr("app.shared.export_names.now", lambda: datetime(2026, 1, 31, 21, tzinfo=UTC))
    exchange = tmp_path / "exchange"
    path = exchange / FOLDER / "GMROI.json"
    path.parent.mkdir(parents=True)
    path.write_bytes(raw(fixture_payload()))
    storage = tmp_path / "app"
    settings = Settings(
        storage, f"sqlite:///{(storage / 'database/test.db').as_posix()}", exchange_dir=exchange
    )
    period = {"first": FIRST.isoformat(), "last": LAST.isoformat()}
    with TestClient(create_app(settings)) as client:
        source = client.get(PREFIX + "/source").json()
        assert source["available"] and len(source["dates"]) == 3
        value = client.post(PREFIX + "/analysis", json=period).json()
        assert value["points"][-1]["company"]["gmroi"] == pytest.approx(1040 / 704)
        assert client.get("/api/history").json()["total"] == 0
        assert client.post(PREFIX + "/analysis", json={**period, "first": "2023-01-01"}).status_code == 422
        assert (
            client.post(
                PREFIX + "/analysis", json={"first": period["last"], "last": period["first"]}
            ).status_code
            == 422
        )

        def submit(format):
            response = client.post(
                PREFIX + "/runs", json={**period, "version": source["version"], "format": format}
            )
            assert response.status_code == 202, response.text
            return response.json()["id"]

        with monkeypatch.context() as previous:
            previous.setattr(operations, "REPORT_VERSION", operations.REPORT_VERSION - 1)
            old_id = submit("docx")
            completed(client, old_id)
            old_word = client.get(f"{PREFIX}/runs/{old_id}/export/docx").content
        with ThreadPoolExecutor(2) as pool:
            requested = list(pool.map(submit, ("xlsx", "docx")))
        identifier = requested[0]
        assert identifier != old_id
        assert requested == [identifier, identifier]
        job = completed(client, identifier)
        assert client.get("/api/history").json()["items"][0]["module"] == "corporate_gmroi"
        assert job["result"]["reports"]["xlsx"] == "Корпоративный GMROI 2026-02-01.xlsx"
        assert submit("xlsx") == identifier
        path.write_bytes(path.read_bytes() + b" ")
        conflict = client.post(PREFIX + "/runs", json={**period, "version": source["version"]})
        assert conflict.status_code == 409
        next_source = client.get(PREFIX + "/source").json()
        created = client.post(PREFIX + "/runs", json={**period, "version": next_source["version"]}).json()[
            "id"
        ]
        assert created != identifier
        completed(client, created)
    path.unlink()
    with TestClient(create_app(settings)) as client:
        assert client.get(PREFIX + "/source").json()["code"] == "missing_file"
        assert client.get(PREFIX + "/runs/" + identifier).json() == value
        old_download = client.get(f"{PREFIX}/runs/{old_id}/export/docx")
        assert old_download.status_code == 200 and old_download.content == old_word
        for ext in ("xlsx", "docx"):
            response = client.get(f"{PREFIX}/runs/{identifier}/export/{ext}")
            assert response.content.startswith(b"PK")
            assert job["result"]["reports"][ext] in unquote(response.headers["content-disposition"])
