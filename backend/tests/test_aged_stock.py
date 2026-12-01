import json
from datetime import date
from decimal import Decimal
from time import monotonic, sleep
from uuid import UUID
from zipfile import ZipFile

import pytest
from app.core.config import Settings
from app.core.exceptions import InputError
from app.main import create_app
from app.modules.stock_kpi.aged_stock.analytics import analyze
from app.modules.stock_kpi.aged_stock.importers import FILENAME, FOLDER, parse
from app.modules.stock_kpi.aged_stock.metrics import calendar, classifications
from app.modules.stock_kpi.aged_stock.models import BALANCES, Diagnostics, Export, Point, Row
from app.modules.stock_kpi.aged_stock.operations import PREFIX
from app.modules.stock_kpi.corporate_gmroi.importers import add_months
from app.modules.stock_kpi.corporate_gmroi.models import GROUPS
from app.shared.exchange import ExchangeError, Snapshot
from fastapi.testclient import TestClient
from openpyxl import load_workbook

FIRST = date(2026, 8, 1)
LAST = date(2026, 9, 1)
SUMMER = "Весна-Лето 2026"


def aliases(model, values):
    return {model.model_fields[key].alias: value for key, value in values.items()}


def payload(negative=False):
    points, rows = [], []
    for day in (FIRST, LAST):
        points.append(
            aliases(
                Point,
                {
                    "date": str(day),
                    "six": str(add_months(day, -6)),
                    "twelve": str(add_months(day, -12)),
                    "twenty_four": str(add_months(day, -24)),
                    "count": 5,
                },
            )
        )
        for index, (name, age, cost, count) in enumerate(
            [
                (SUMMER, 2, 80 if day == FIRST else 70, 2),
                ("NOS", 4, 20, 1),
                ("Осень-Зима 2025", 1, 10, 1),
                ("", 5, -5, -0.25),
                (SUMMER, 1, -130 if negative else 5, 1),
            ]
        ):
            rows.append(
                aliases(
                    Row,
                    dict.fromkeys(BALANCES, 0)
                    | {
                        "date": str(day),
                        "id": str(UUID(int=0 if index == 3 else index + 1)),
                        "group": GROUPS[index % 3],
                        "name": name,
                        "age": age,
                        "positions": 1,
                        "cost": cost,
                        "quantity": count,
                        "warehouse_cost": cost,
                        "warehouse_quantity": count,
                        "missing_positions": 0,
                        "warehouse_missing": 0,
                        "consignment_missing": 0,
                    },
                )
            )
    return aliases(
        Export,
        {
            "schema_version": 1,
            "exported": "2026-09-03T14:00:00",
            "first": str(FIRST),
            "last": str(LAST),
            "point_count": 2,
            "row_count": 10,
            "points": points,
            "rows": rows,
            "diagnostics": aliases(
                Diagnostics,
                {
                    "missing_cost": 0,
                    "negative": 4 if negative else 2,
                    "unassigned": 2,
                    "no_receipt": 2,
                    "no_receipt_positions": 2,
                    "nonpositive": 2 if negative else 0,
                    "warnings": [],
                },
            ),
        },
    )


def raw(data):
    return json.dumps(data, ensure_ascii=False).encode()


def load(data=None):
    return parse(Snapshot(FILENAME, raw(payload() if data is None else data), 0))


@pytest.mark.parametrize(
    ("day", "expected"),
    [
        (date(2027, 1, 1), ["Осень-Зима 2026", "Весна-Лето 2027", "Осень-Зима 2026 переходящий остаток"]),
        (FIRST, [SUMMER, "Осень-Зима 2026", SUMMER + " переходящий остаток"]),
        (LAST, ["Осень-Зима 2026", "Весна-Лето 2027", "Осень-Зима 2026 переходящий остаток"]),
    ],
)
def test_calendar(day, expected):
    assert calendar(day) == expected


def test_metrics_and_reclassification():
    source = load()
    auto = analyze(source, FIRST, LAST, classifications(source, FIRST, LAST, {}))
    edited = analyze(source, FIRST, LAST, classifications(source, FIRST, LAST, {FIRST: []}))
    initial, final = [point["groups"][-1] for point in auto["points"]]
    assert (initial["cost"], initial["old_collection"], initial["old_arrival"]) == (110, 5, 75)
    assert (final["cost"], final["old_collection"], final["old_arrival"]) == (100, 80, 65)
    assert final["nos_older"] == 20
    assert final["ages"][-1]["cost"] == -5
    assert [row["cost"] for row in final["matrix"]] == [20, 0, 15, 65]
    factor = auto["factors"]
    assert factor["intermediate"] == Decimal("0.05")
    assert factor["delta"] == factor["stock"] + factor["classification"]
    assert factor["money_delta"] == factor["money_stock"] + factor["money_classification"] == 75
    assert edited["points"][0]["classification"] == {"names": [], "manual": True}
    assert edited["points"][0]["groups"][-1]["old_collection"] == 90
    assert edited["points"][0]["groups"][-1]["old_arrival"] == 75
    for name in ["NOS", "Коллекция не указана", "отсутствующая коллекция"]:
        with pytest.raises(InputError):
            classifications(source, FIRST, LAST, {FIRST: [name]})


def test_negative_and_undefined_share():
    source = load(payload(negative=True))
    data = analyze(source, FIRST, LAST, classifications(source, FIRST, LAST, {}))
    assert data["points"][-1]["groups"][-1]["cost"] == -35
    assert data["points"][-1]["groups"][-1]["share_arrival"] is None
    assert data["factors"]["stock"] is None
    assert data["factors"]["money_stock"] == 0


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("КоличествоСтрокДанных", 99),
        ("ДатаОкончанияРасчета", "2026-10-01"),
        ("Диагностика", payload()["Диагностика"] | {"КоличествоСтрокБезКоллекции": 0}),
        ("ДанныеПоКоллекциям", [payload()["ДанныеПоКоллекциям"][0]] * 10),
    ],
)
def test_invalid_export(field, value):
    with pytest.raises(ExchangeError):
        load(payload() | {field: value})


def test_archived_report_bundle(tmp_path):
    exchange = tmp_path / "exchange"
    folder = exchange / FOLDER
    folder.mkdir(parents=True)
    source = folder / FILENAME
    settings = Settings(
        data_dir=tmp_path / "data",
        database_url=f"sqlite:///{tmp_path.as_posix()}/test.sqlite3",
        exchange_dir=exchange,
    )
    with TestClient(create_app(settings)) as client:
        assert client.get(PREFIX + "/source").json()["code"] == "missing_file"
        source.write_bytes(b'{"duplicate":1,"duplicate":2}')
        assert client.get(PREFIX + "/source").json()["code"] == "invalid_json"
        source.write_bytes(raw(payload()))
        info = client.get(PREFIX + "/source").json()
        body = {"first": str(FIRST), "last": str(LAST), "overrides": {str(FIRST): [SUMMER, SUMMER]}}
        live = client.post(PREFIX + "/analysis", json=body).json()
        assert live["points"][0]["classification"] == {"names": [SUMMER], "manual": True}
        assert client.post(PREFIX + "/runs", json=body | {"version": "0" * 64}).status_code == 409
        body["version"] = info["version"]
        response = client.post(PREFIX + "/runs", json=body | {"format": "xlsx"})
        assert response.status_code == 202
        job = response.json()["id"]
        assert (
            client.post(
                PREFIX + "/runs", json=body | {"format": "docx", "overrides": {str(FIRST): [SUMMER]}}
            ).json()["id"]
            == job
        )
        other = client.post(PREFIX + "/runs", json=body | {"overrides": {str(FIRST): []}}).json()["id"]
        assert other != job
        source.unlink()
        deadline = monotonic() + 12
        while monotonic() < deadline:
            status = client.get("/api/jobs/" + job).json()["status"]
            if status not in {"running", "queued"}:
                break
            sleep(0.05)
        assert status == "completed"
        assert client.get(PREFIX + "/runs/" + job).json() == live | {"report_version": 1}

        directory = settings.data_dir / "results" / job
        book = load_workbook(directory / "report.xlsx")
        assert book.sheetnames == ["Итог", "Динамика", "Данные", "По коллекциям"]
        assert book["Итог"]["D12"].data_type == "f"
        assert book["Данные"].max_row == 11
        assert book["Данные"].conditional_formatting
        assert any(cell.value == -0.25 for cell in book["Данные"]["J"])
        assert all(cell.value != str(UUID(int=1)) for row in book["Данные"] for cell in row)
        assert all(
            client.get(f"{PREFIX}/runs/{job}/export/{ext}").status_code == 200 for ext in ("xlsx", "docx")
        )
        with ZipFile(directory / "report.docx") as doc:
            assert not any(name.startswith(("word/charts/", "word/media/")) for name in doc.namelist())
            assert "tblHeader" in doc.read("word/document.xml").decode()

        source.write_bytes(raw(payload()))
        (directory / "analysis.json").rename(directory / "analysis-backup.json")
        assert client.get(PREFIX + "/runs/" + job).status_code == 404
        replacement = client.post(PREFIX + "/runs", json=body).json()["id"]
        assert replacement not in {job, other}
        assert (directory / "report.xlsx").is_file()
