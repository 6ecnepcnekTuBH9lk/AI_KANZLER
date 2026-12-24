import json
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from decimal import Decimal
from time import monotonic, sleep
from uuid import UUID
from zipfile import ZipFile

import pytest
from app.core.config import Settings
from app.main import create_app
from app.modules.stock_kpi.corporate_gmroi.importers import add_months
from app.modules.stock_kpi.corporate_gmroi.models import GROUPS
from app.modules.stock_kpi.inventory_months import models
from app.modules.stock_kpi.inventory_months.analytics import analyze
from app.modules.stock_kpi.inventory_months.importers import load, parse
from app.modules.stock_kpi.inventory_months.metrics import scenario, target, tim
from app.modules.stock_kpi.inventory_months.models import NUMERIC
from app.modules.stock_kpi.inventory_months.operations import MODULE, PREFIX, TITLE
from app.modules.stock_kpi.inventory_months.reporting import word, workbook
from app.shared.exchange import Exchange, ExchangeError, Snapshot
from app.shared.report_bundle import request_report_bundle
from fastapi.testclient import TestClient
from openpyxl import load_workbook

BASE = date(2024, 12, 1)
LAST = date(2025, 2, 1)


def payload(*, outside=False, count=3):
    first = add_months(BASE, 1) if outside else BASE
    last = add_months(BASE, count - 1)
    points = []
    rows = []
    for i in range(count):
        day = add_months(BASE, i)
        points.append(
            {
                "ДатаРасчетнойТочки": str(day) + "T00:00:00",
                "ДатаНачалаПродажЗаТриМесяца": str(add_months(day, -3)) + "T00:00:00",
                "ДатаНачалаПродажЗаШестьМесяцев": str(add_months(day, -6)) + "T00:00:00",
                "ВходитВИсторическийРяд": day >= first,
                "ЭтоБазоваяТочка": i == 0,
                "КоличествоСтрок": 3,
            }
        )
        for j, group in enumerate(GROUPS, 1):
            stock = (100 if i == 0 else 80 if i == 1 else 90) * j
            sales3 = (15, 60, 105)[j - 1]
            sales6 = (60, 90, 210)[j - 1]
            values = dict.fromkeys(NUMERIC, 0) | {
                "warehouse_quantity": 2.5,
                "commission_quantity": -0.5,
                "quantity": 2,
                "warehouse_cost": stock - 5,
                "commission_cost": 5,
                "stock": stock,
                "sold3": 1.5,
                "sold6": 3,
                "q_retail3": 1.5,
                "q_retail6": 3,
                "c_retail3": sales3,
                "c_retail6": sales6,
                "sales3": sales3,
                "sales6": sales6,
            }
            rows.append(
                {
                    "ДатаРасчетнойТочки": points[-1]["ДатаРасчетнойТочки"],
                    "ГруппаНоменклатуры": group,
                    "ВидНоменклатуры": str(UUID(int=j)),
                    "НаименованиеВидаНоменклатуры": "Позиция" if j in (1, 2) and i == 0 else f"Вид {j}",
                    **{NUMERIC[key]: value for key, value in values.items()},
                }
            )
    return {
        "ВерсияСхемы": 1,
        "ДатаВыгрузки": f"{last:%Y-%m}-04T10:00:00",
        "ДатаНачалаРасчета": str(first) + "T00:00:00",
        "ДатаОкончанияРасчета": str(last) + "T00:00:00",
        "БазоваяДата": str(BASE) + "T00:00:00",
        "МинимальноеСнижениеTIMПроцентов": 15,
        "МаксимальноеСнижениеTIMПроцентов": 20,
        "КоличествоТочекИсторическогоРяда": count - int(outside),
        "КоличествоРасчетныхТочек": count,
        "КоличествоСтрокДанных": len(rows),
        "РасчетныеТочки": points,
        "ДанныеПоВидам": rows,
        "Диагностика": dict.fromkeys(
            (
                "КоличествоТочекБезСебестоимостиЗапасов",
                "КоличествоТочекБезСебестоимостиПродажЗаТриМесяца",
                "КоличествоТочекБезСебестоимостиПродажЗаШестьМесяцев",
                "КоличествоТочекСНеопределеннымКаналом",
                "КоличествоСтрокСОтрицательнымЗапасом",
                "КоличествоСтрокСЗапасомБезПродажЗаТриМесяца",
                "КоличествоСтрокСЗапасомБезПродажЗаШестьМесяцев",
            ),
            0,
        )
        | {"Предупреждения": []},
    }


def raw(data):
    return json.dumps(data, ensure_ascii=False).encode()


def payload_v2(**options):
    data = payload(**options)
    data["ВерсияСхемы"] = 2
    for key in (
        "БазоваяДата",
        "МинимальноеСнижениеTIMПроцентов",
        "МаксимальноеСнижениеTIMПроцентов",
        "КоличествоТочекИсторическогоРяда",
    ):
        del data[key]
    for point in data["РасчетныеТочки"]:
        del point["ВходитВИсторическийРяд"], point["ЭтоБазоваяТочка"]
    return data


def source(data):
    return parse(Snapshot("TIM.json", raw(data), 0))


@pytest.mark.parametrize("outside", [False, True])
def test_totals_dates_target_and_scenario(outside):
    src = source(payload(outside=outside))
    before = date(2025, 1, 1)
    data = analyze(src, src.data.first, LAST)
    jan, feb = data["points"][-2:]
    assert src.metadata()["dates"][-2:] == [before, LAST]
    assert src.metadata()["base"] == BASE
    assert len(source(payload(count=36)).metadata()["dates"]) == 36
    assert jan["groups"][-1]["tim3"] == jan["groups"][-1]["tim6"] == 8
    assert feb["groups"][-1]["tim3"] == feb["groups"][-1]["tim6"] == 9
    assert [g["tim3"] for g in feb["groups"][:2]] == [18, 9]
    assert [g["tim6"] for g in feb["groups"][:2]] == [9, 12]
    assert all(g["share"] is not None for g in feb["groups"])
    assert jan["groups"][-1]["goals"][3]["status"] == "В цели"
    goal = feb["groups"][-1]["goals"][3]
    assert goal == {
        "base": 10,
        "low": 8,
        "high": Decimal("8.5"),
        "status": "Не достигнута",
        "change": Decimal("-0.1"),
    }
    assert data["scenarios"][3]["stock_change"] == (30, 60)
    assert data["scenarios"][6]["sales_range"] == (Decimal(540) / Decimal("8.5"), Decimal("67.5"))
    assert data["factors"][3]["total"] == (1 if outside else -1)
    assert data["conclusions"][-1].startswith("Предупреждения качества источников")
    single = analyze(src, LAST, LAST)
    assert single["points"][0]["groups"][-1]["goals"][3] == goal
    assert single["factors"] == {3: None, 6: None}
    assert single["structure"] == {"up": [], "down": []}


@pytest.mark.parametrize(
    ("kind", "code"),
    [
        ("version", "schema_version"),
        ("row_type", "invalid_field"),
        ("missing", "invalid_field"),
        ("point_window", "invalid_export"),
        ("point_duplicate", "invalid_export"),
        ("row_duplicate", "invalid_export"),
        ("total", "invalid_export"),
        ("diagnostics", "invalid_export"),
        ("count", "invalid_export"),
        ("goal", "invalid_export"),
    ],
)
def test_strict_source(kind, code):
    data = payload()
    rows = data["ДанныеПоВидам"]
    points = data["РасчетныеТочки"]
    if kind == "version":
        data["ВерсияСхемы"] = 3
    elif kind == "row_type":
        rows[0][NUMERIC["quantity"]] = "2"
    elif kind == "missing":
        del rows[0][NUMERIC["sales6"]]
    elif kind == "point_window":
        points[1]["ДатаНачалаПродажЗаШестьМесяцев"] = points[1]["ДатаНачалаПродажЗаТриМесяца"]
    elif kind == "point_duplicate":
        points[1] = points[0]
    elif kind == "row_duplicate":
        rows[1] = rows[0]
    elif kind == "total":
        rows[0][NUMERIC["stock"]] += 1
    elif kind == "diagnostics":
        rows[0][NUMERIC["missing_sales_count3"]] = 1
    elif kind == "count":
        data["КоличествоТочекИсторическогоРяда"] += 1
    elif kind == "goal":
        data["МинимальноеСнижениеTIMПроцентов"] = 25
    with pytest.raises(ExchangeError) as exc:
        source(data)
    assert exc.value.code == code


def test_boundaries_diagnostics_and_uuid():
    test = payload()
    src = source(test)
    for value, status in [
        (None, "Не определен"),
        (8, "В цели"),
        (Decimal("8.5"), "В цели"),
        (Decimal("7.99999"), "Сильнее цели"),
        (Decimal("8.50001"), "Не достигнута"),
    ]:
        assert target(value, Decimal(10), src.data)["status"] == status
    assert target(10, Decimal(10), src.data, is_base=True)["status"] == "База"
    assert target(0, Decimal(0), src.data)["status"] == "Не определен"
    for stock, sales, expected in [(1, 1, 1), (0, 4, 0), (1, 0, None), (1, -2, None), (-1, 3, None)]:
        assert tim(Decimal(stock), Decimal(sales)) == expected
    for value in (Decimal("8.2"), Decimal("7.9")):
        assert scenario(600, 60, target(value, Decimal(10), src.data))["stock_change"] is None
    assert scenario(0, 60, target(Decimal(0), Decimal(10), src.data))["sales_range"] is None

    last = test["ДанныеПоВидам"][-3:]
    last[0]["ГруппаНоменклатуры"], last[1]["ГруппаНоменклатуры"] = (
        last[1]["ГруппаНоменклатуры"],
        last[0]["ГруппаНоменклатуры"],
    )
    last[1]["ВидНоменклатуры"] = str(UUID(int=17))
    last[2][NUMERIC["unknown_count3"]] = last[2][NUMERIC["missing_sales_count3"]] = 1
    last[2][NUMERIC["warehouse_quantity"]] = last[2][NUMERIC["quantity"]] = 0
    last[2][NUMERIC["warehouse_quantity"]] = 0.5
    test["Диагностика"]["КоличествоТочекСНеопределеннымКаналом"] = 1
    test["Диагностика"]["КоличествоТочекБезСебестоимостиПродажЗаТриМесяца"] = 1
    data = analyze(source(test), BASE, LAST)
    rows = {r["id"]: r for r in data["points"][-1]["types"]}
    assert rows[str(UUID(int=2))]["absent_current"]
    assert rows[str(UUID(int=17))]["absent_first"]
    assert rows[str(UUID(int=1))]["group"] == GROUPS[1]
    assert rows[str(UUID(int=1))]["name"] == "Вид 1"
    assert rows[str(UUID(int=1))]["change"] == -10
    assert rows[str(UUID(int=3))]["quantity"] == 0
    assert rows[str(UUID(int=3))]["issues"] == ["Продажи без себестоимости за 3 мес.", "Неопределенный канал"]
    assert data["structure"]["up"][0]["first"] is None
    assert data["structure"]["down"][0]["last"] is None


def test_report_formulas_and_word(tmp_path):
    src = source(payload(outside=True))
    data = analyze(src, LAST, LAST)
    xlsx, docx = tmp_path / "TIM.xlsx", tmp_path / "TIM.docx"
    workbook(xlsx, src, data)
    word(docx, data, "TIM.xlsx")
    book = load_workbook(xlsx)
    assert book.sheetnames == ["Динамика TIM", "Цель", "Выводы", "Данные по группам", "TIM по видам"]
    raw_sheet = book["TIM по видам"]
    group_sheet = book["Данные по группам"]
    assert raw_sheet.max_row == 7
    assert [raw_sheet[f"{col}2"].value for col in ("AM", "AN", "AO", "AP")] == [
        "=AD2/3",
        '=IF(OR(Y2<0,AM2<=0),"",Y2/AM2)',
        "=AI2/6",
        '=IF(OR(Y2<0,AO2<=0),"",Y2/AO2)',
    ]
    assert raw_sheet["C1"].value == "Вид номенклатуры"
    assert [cell.value for cell in raw_sheet["C"]].count("Позиция") == 2
    assert raw_sheet["Y1"].value == "Общая стоимость запаса, руб."
    assert not any("UUID" in str(c.value) for c in raw_sheet[1])
    assert not any(str(UUID(int=1)) == c.value for row in raw_sheet for c in row)
    assert group_sheet["B1"].value == "Товарная группа"
    assert "SUMIFS" in group_sheet["X2"].value
    assert book["Динамика TIM"]["B8"].value == "='Цель'!D7"
    assert book["Динамика TIM"]["B9"].value == "='Цель'!E7"
    assert book["Динамика TIM"]["B8"].number_format == "0.00"
    assert book["Динамика TIM"].conditional_formatting["B3"][1].dxf.fill.bgColor.rgb == "FFF4CCCC"
    assert "$B$1" in book["Цель"]["H4"].value
    with ZipFile(docx) as package:
        assert not any(n.startswith(("word/charts/", "word/media/")) for n in package.namelist())
        assert "Факторный анализ" in package.read("word/document.xml").decode()


def test_excel_undefined_tim_keeps_numeric_boundaries_blank(tmp_path):
    data = payload_v2()
    for row in data["ДанныеПоВидам"]:
        for key in ("sales3", "c_retail3"):
            row[NUMERIC[key]] = 0
    data["Диагностика"]["КоличествоСтрокСЗапасомБезПродажЗаТриМесяца"] = 9
    src = source(data)
    analysis = analyze(src, BASE, LAST, BASE)
    assert analysis["points"][0]["groups"][-1]["tim3"] is None
    assert analysis["points"][0]["groups"][-1]["goals"][3]["status"] == "Не определен"
    path = tmp_path / "undefined.xlsx"
    workbook(path, src, analysis)
    book = load_workbook(path)
    assert book["Динамика TIM"]["B8"].value == "='Цель'!D7"
    assert book["Цель"]["D7"].value.endswith(',"")')
    assert all(cell.data_type != "e" for sheet in book for cells in sheet for cell in cells)


def completed(client, identifier):
    deadline = monotonic() + 12
    while monotonic() < deadline:
        job = client.get(f"/api/jobs/{identifier}").json()
        if job["status"] not in {"queued", "running"}:
            break
        sleep(0.05)
    assert job["status"] == "completed", job
    return job


def test_exchange_and_historical_bundle(tmp_path, monkeypatch):
    exchange = tmp_path / "exchange"
    folder = exchange / "TIM"
    folder.mkdir(parents=True)
    file = folder / "TIM.json"
    settings = Settings(
        data_dir=tmp_path / "storage",
        database_url=f"sqlite:///{tmp_path.as_posix()}/test.sqlite3",
        exchange_dir=exchange,
        workers=2,
    )
    with pytest.raises(ExchangeError) as exc:
        load(Exchange(exchange, settings.max_upload_bytes))
    assert exc.value.code == "missing_file"
    file.write_bytes(b"{ broken")
    with TestClient(create_app(settings)) as client:
        assert client.get(f"{PREFIX}/source").json()["code"] == "invalid_json"
        legacy = payload()
        legacy["БазоваяДата"] = legacy["РасчетныеТочки"][1]["ДатаРасчетнойТочки"]
        legacy["РасчетныеТочки"][0]["ЭтоБазоваяТочка"] = False
        legacy["РасчетныеТочки"][1]["ЭтоБазоваяТочка"] = True
        file.write_bytes(raw(legacy))
        assert client.get(f"{PREFIX}/source").json()["code"] == "schema_version"
        data = payload_v2()
        file.write_bytes(raw(data))
        info = client.get(f"{PREFIX}/source").json()
        assert info["schema_version"] == 2 and "base" not in info
        assert info["min_reduction"] == 15
        retained = client.app.state.connections.source("TIM")
        custom = exchange / "Новый файл.json"
        custom.write_bytes(file.read_bytes())
        assert client.patch("/api/settings/connections", json={"paths": {"TIM": custom.name}}).is_success
        assert retained.read_json("TIM").name == "TIM.json"
        assert client.app.state.connections.source("TIM").read_json("TIM").name == custom.name
        file.write_bytes(b"invalid")
        assert client.get(f"{PREFIX}/source").json() == info
        file.write_bytes(custom.read_bytes())
        assert client.patch("/api/settings/connections", json={"paths": {"TIM": "TIM/TIM.json"}}).is_success
        period = {"first": str(BASE), "last": str(LAST)}
        dates = period | {"base": str(BASE)}
        assert client.post(f"{PREFIX}/analysis", json=dates).status_code == 200
        assert client.post(f"{PREFIX}/analysis", json=period).status_code == 422
        for invalid in (
            {"base": "2025-03-01"},
            {"base": "2025-02-15"},
            {"base": "bad"},
            {"last": str(BASE), "base": str(LAST)},
            {"first": str(LAST), "last": str(BASE)},
        ):
            assert client.post(f"{PREFIX}/analysis", json=dates | invalid).status_code == 422
        request = dates | {"version": info["version"]}
        with ThreadPoolExecutor(max_workers=2) as pool:
            replies = list(pool.map(lambda _: client.post(f"{PREFIX}/runs", json=request), range(2)))
        assert [r.status_code for r in replies] == [202, 202]
        identifier = replies[0].json()["id"]
        assert replies[1].json()["id"] == identifier
        job = completed(client, identifier)
        assert job["module"] == "inventory_months"
        assert set(job["result"]["reports"]) == {"xlsx", "docx"}
        assert client.get(f"{PREFIX}/runs/{identifier}").json()["source"]["base"] == str(BASE)
        second_request = request | {"base": str(LAST)}
        second = client.post(f"{PREFIX}/runs", json=second_request).json()["id"]
        assert second != identifier
        assert client.post(f"{PREFIX}/runs", json=second_request).json()["id"] == second
        completed(client, second)
        legacy_id = request_report_bundle(
            client.app.state.jobs,
            MODULE,
            TITLE,
            period | {"version": source(legacy).snapshot.digest, "report_version": 1},
            {"source.json": raw(legacy)},
            {},
        )
        completed(client, legacy_id)
        legacy_exports = {
            ext: client.get(f"{PREFIX}/runs/{legacy_id}/export/{ext}").content for ext in ("xlsx", "docx")
        }
        data["ДатаВыгрузки"] = "2025-02-05T10:00:00"
        file.write_bytes(raw(data))
        assert client.post(f"{PREFIX}/runs", json=request).status_code == 409
        file.unlink()
    monkeypatch.setattr(models, "GOAL_REDUCTIONS", (Decimal(10), Decimal(12)))
    with TestClient(create_app(settings)) as client:
        assert client.get(f"{PREFIX}/source").json()["code"] == "missing_file"
        assert client.get(f"{PREFIX}/runs/{identifier}").json()["source"]["min_reduction"] == 15
        saved = client.get(f"{PREFIX}/runs/{second}").json()
        assert saved["source"]["base"] == str(LAST)
        assert saved["points"][0]["groups"][-1]["goals"]["3"]["status"] == "До базовой даты"
        old = client.get(f"{PREFIX}/runs/{legacy_id}").json()
        assert old["source"]["schema_version"] == 1
        assert old["source"]["base"] == "2025-01-01"
        assert old["points"][0]["groups"][-1]["goals"]["3"]["status"] == "Не достигнута"
        for ext in ("xlsx", "docx"):
            assert client.get(f"{PREFIX}/runs/{identifier}/export/{ext}").content.startswith(b"PK")
            assert client.get(f"{PREFIX}/runs/{legacy_id}/export/{ext}").content == legacy_exports[ext]


def test_v2_analysis_and_report(tmp_path):
    src = source(payload_v2())
    middle = date(2025, 1, 1)
    full = analyze(src, BASE, LAST, BASE)
    late = analyze(src, BASE, LAST, middle)
    assert late["source"]["base"] == middle
    assert late["factors"] == full["factors"]
    assert late["structure"] == full["structure"]
    assert late["scenarios"] != full["scenarios"]
    for a, b in zip(full["points"], late["points"], strict=True):
        for left, right in zip(a["groups"], b["groups"], strict=True):
            assert {k: v for k, v in left.items() if k != "goals"} == {
                k: v for k, v in right.items() if k != "goals"
            }
    assert late["points"][0]["groups"][-1]["goals"][3] == {
        "base": 8,
        "change": None,
        "low": None,
        "high": None,
        "status": "До базовой даты",
    }
    last = analyze(src, BASE, LAST, LAST)["points"]
    assert [p["groups"][-1]["goals"][3]["status"] for p in last] == [
        "До базовой даты",
        "До базовой даты",
        "База",
    ]
    single = analyze(src, LAST, LAST, BASE)
    assert single["factors"] == {3: None, 6: None}
    assert single["points"][0]["groups"][-1]["goals"][3]["high"] == Decimal("8.5")
    settings = models.GoalSettings(BASE, Decimal(15), Decimal(20))
    assert target(0, Decimal(0), settings, is_base=True, legacy=False)["status"] == "Не определен"
    xlsx = tmp_path / "v2.xlsx"
    workbook(xlsx, src, late)
    sheet = load_workbook(xlsx)["Цель"]
    assert sheet["B1"].value.date() == middle
    assert "A4<$B$1" in sheet["H4"].value and "До базовой даты" in sheet["H4"].value
    assert "A4>=$B$1" in sheet["G4"].value
    assert all(
        "До базовой даты" not in rule.formula[0]
        for rules in sheet.conditional_formatting._cf_rules.values()
        for rule in rules
    )
    workbook(xlsx, src, single)
    book = load_workbook(xlsx)
    assert book["Динамика TIM"]["B2"].value.date() == LAST
    assert {r[0].date() for r in list(book["TIM по видам"].values)[1:]} == {BASE, LAST}


@pytest.mark.parametrize("change", ["extra", "month", "gap", "duplicate"])
def test_v2_contract(change):
    data = payload_v2()
    if change == "extra":
        data["РасчетныеТочки"][0]["ЭтоБазоваяТочка"] = True
    elif change == "month":
        data["ДатаВыгрузки"] = "2025-03-04T10:00:00"
    elif change == "gap":
        data["РасчетныеТочки"].pop(1)
        data["КоличествоРасчетныхТочек"] -= 1
    else:
        data["РасчетныеТочки"][1] = data["РасчетныеТочки"][0]
    with pytest.raises(ExchangeError):
        source(data)
