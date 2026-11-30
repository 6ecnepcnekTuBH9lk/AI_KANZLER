from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from time import monotonic, sleep
from types import SimpleNamespace
from zipfile import ZipFile

import pytest
from app.core.config import Settings
from app.core.exceptions import InputError
from app.main import create_app
from app.modules.shipment_schedule import reporting, review, service
from fastapi.testclient import TestClient
from openpyxl import Workbook, load_workbook
from openpyxl.formatting.rule import CellIsRule
from openpyxl.styles import Alignment, Font
from openpyxl.worksheet.datavalidation import DataValidation

TODAY = "2026-11-20"
DATE = datetime(2026, 10, 15, tzinfo=UTC).replace(tzinfo=None)
ORDER = ["SKU", "Description", "Quantity", "Price USD", "Shipment date", "PO", 46, 48, 50, None, 46, 48, 50]


@pytest.fixture
def books(tmp_path):
    targets = [tmp_path / f"{name}.xlsx" for name in ("master", "order", "suppliers")]
    wb = Workbook()
    sheet = wb.active
    sheet.title = "SS27"
    sheet.append(["График"])
    sheet.merge_cells("A1:C1")
    sheet.append(
        [
            "Коллекция",
            "Страна",
            "Менеджер",
            "Supplier Name",
            "Supplier Code",
            "Артикул",
            "Количество",
            "Price USD",
            "Total Price USD",
            "Дата отгрузки поставщика",
            "Заказ",
            "Описание",
            "Размерная сетка",
            "Цвет",
            "Price EUR",
            "Total Price EUR",
        ]
    )
    sheet.append(
        [
            "SS27",
            "Индия",
            "Тен",
            "From registry",
            "SHP",
            "ORIG",
            10,
            2,
            "=G3*H3",
            DATE,
            "PO-OLD",
            "Pants",
            "46-48",
            "Navy",
            None,
            "=G3*O3",
        ]
    )
    sheet["F3"].alignment = Alignment(horizontal="center", wrap_text=True)
    sheet["H3"].font = Font(name="Arial", size=12)
    sheet["J3"].number_format = "dd.mm.yyyy"
    sheet["P4"] = "=G4*O4"
    sheet["A20"] = "Служебные данные"
    sheet.row_dimensions[3].height = 24
    sheet.column_dimensions["F"].width = 23
    sheet.freeze_panes = "A3"
    sheet.auto_filter.ref = "A2:P4"
    sheet.print_title_rows = "1:2"
    sheet.print_area = "A1:P20"
    sheet.page_setup.orientation = "landscape"
    sheet.conditional_formatting.add("G3:G4", CellIsRule(operator="greaterThan", formula=["0"]))
    validation = DataValidation(type="whole", operator="greaterThanOrEqual", formula1=0)
    sheet.add_data_validation(validation)
    validation.add("G3:G4")
    wb.create_sheet("Справка")["A2"] = "Не менять"
    wb.save(targets[0])
    wb = Workbook()
    sheet = wb.active
    sheet.title = "Pants"
    sheet.append(["Pants AW27", *([None] * 9), "MOSCOW"])
    sheet.append(ORDER)
    sheet.append([17, "Pants", 10, 2.5, DATE, "PO-NEW", 3, 3, 4, None, 30, 30, 40])
    sheet["A3"].number_format = "00000"
    sheet.append(["TOTAL", None, 10])
    archive = wb.create_sheet("Archive")
    archive.append(["SS22"])
    archive.append(ORDER)
    archive.append(["ARCHIVE-1", "Jacket", 4, 2, DATE, None, 0, 0, 4])
    wb.save(targets[1])
    wb = Workbook()
    wb.active.append(["Country", "Manager", "Supplier Name", "Supplier Code"])
    wb.active.append(["Индия", "Тен", "From registry", "SHP"])
    wb.active.append(["КНР", "Иванов", "Other supplier", "SHP2"])
    wb.save(targets[2])
    return targets


def source(files):
    return [
        SimpleNamespace(
            path=p, original_name=p.name, module=service.MODULE, sha256=sha256(p.read_bytes()).hexdigest()
        )
        for p in files
    ]


def check(files, **choices):
    return review.build(source(files), "\u200b shp ", review.Decisions(**choices), TODAY)


def change(path, sheet, edit):
    wb = load_workbook(path)
    edit(wb[sheet])
    wb.save(path)
    wb.close()


def test_preview_preserves_identifier_sources_and_ignores_regions(books):
    default = check(books)
    assert not default["ready"]
    assert [(g["sheet"], g["count"], g["collections"]) for g in default["groups"]] == [
        ("Pants", 1, ["AW27"]),
        ("Archive", 1, ["SS22"]),
    ]
    plan = check(books, selected=["Pants"])
    assert plan["ready"] and plan["destination"] == "SS27"
    row = plan["rows"][0]
    assert row["article"] == "00017" and row["collection"] == "AW27"
    assert row["fields"]["quantity"] == 10 and row["fields"]["sizes"] == "46-50"
    assert row["fields"]["amount_USD"] == 25 and row["fields"]["supplier_name"] == "From registry"
    assert row["warnings"] == ["Дата отгрузки уже прошла. Проверьте актуальность данных заказа."]
    assert plan["rows"][1]["action"] == "excluded"


def test_alternative_supplier_and_exact_code(books):
    assert not review.build(source(books), "SH", review.Decisions(selected=["Pants"]), TODAY)["ready"]
    wb = load_workbook(books[2])
    wb.active.append(["КНР", "Петров", "Alternative", "SHP"])
    wb.save(books[2])
    wb.close()
    plan = check(books, selected=["Pants"])
    assert not plan["ready"] and len(plan["supplier_options"]) == 2
    assert check(books, selected=["Pants"], supplier_record=plan["supplier_options"][1]["id"])["ready"]


@pytest.mark.parametrize(
    ("address", "value", "issue"),
    [
        ("C3", 12, "size_check"),
        ("C3", "bad", "quantity"),
        ("E3", "07/09/2026", "shipment_date"),
        ("D2", "Price", "currency"),
        ("D2", "Price CNY", "target_price_CNY"),
        ("D3", "EUR 2", "currency"),
        ("D3", "unknown", "price_value"),
    ],
)
def test_unsound_values_need_resolution(books, address, value, issue):
    change(books[1], "Pants", lambda sheet: setattr(sheet[address], "value", value))
    plan = check(books, selected=["Pants"])
    assert not plan["ready"] and f"Pants!3:{issue}" in {item.get("id") for item in plan["issues"]}


def test_shared_sheet_collection_selection_and_quantity_override(books):
    def edit(sheet):
        sheet["N2"] = "Collection"
        sheet["O2"] = "New Quantity"
        sheet["N3"] = "AW27"
        sheet["O3"] = 11
        sheet.append(["OLD", "Pants", 10, "€2,5", DATE, "PO-NEW", 3, 3, 4, None, None, None, None, "SS22"])

    change(books[1], "Pants", edit)
    assert not check(books, selected=["Pants"])["ready"]
    plan = check(
        books, selected=["Pants"], collections={"Pants": ["AW27"]}, answers={"Pants!3:quantity": "10"}
    )
    assert plan["ready"] and [row["article"] for row in plan["rows"] if row["included"]] == ["00017"]


def test_choose_destination_and_invalid_headers(books):
    wb = load_workbook(books[0])
    wb.copy_worksheet(wb.active).title = "Другой"
    wb.save(books[0])
    wb.close()
    assert not check(books, selected=["Pants"])["ready"]
    assert check(books, selected=["Pants"], destination="Другой")["ready"]
    change(books[0], "SS27", lambda sheet: setattr(sheet["G2"], "value", "Неизвестное количество"))
    plan = check(books, selected=["Pants"], destination="SS27")
    assert any(item.get("id") == "schedule:SS27:quantity" for item in plan["issues"])
    assert check(books, selected=["Pants"], destination="SS27", answers={"schedule:SS27:quantity": "7"})[
        "ready"
    ]


@pytest.mark.parametrize("action", ["", "add", "update", "skip", "defer"])
def test_duplicates_are_user_decisions(books, action):
    def prepare(sheet):
        sheet["A3"] = "AW27"
        sheet["F3"] = "00017"

    change(books[0], "SS27", prepare)
    reviewer = {
        "Pants!3": {
            "action": action,
            "target": 3,
            "fields": ["order_number"],
            "destination": "SS27",
            "article": "00017",
        }
    }
    plan = check(books, selected=["Pants"], rows=reviewer)
    row = plan["rows"][0]
    assert row["duplicate"] and row["candidates"][0]["changes"]["order_number"]["from"] == "PO-OLD"
    assert plan["ready"] == bool(action)
    if action:
        assert row["action"] == action
    if action == "update":
        assert row["fields"] == {"order_number": "PO-NEW"}
    if action in {"add", "update"}:
        reviewer["Pants!3"]["destination"] = "Другой график"
        assert not check(books, selected=["Pants"], rows=reviewer)["ready"]


def test_other_collection_and_competing_duplicate_targets(books):
    change(books[0], "SS27", lambda sheet: setattr(sheet["F3"], "value", "00017"))
    assert not check(books, selected=["Pants"])["rows"][0]["duplicate"]

    def duplicate(sheet):
        sheet["A3"] = "AW27"
        for cell in sheet[3]:
            sheet.cell(5, cell.column, cell.value)

    change(books[0], "SS27", duplicate)
    plan = check(
        books, selected=["Pants"], rows={"Pants!3": {"action": "update", "fields": ["order_number"]}}
    )
    assert not plan["ready"] and [candidate["row"] for candidate in plan["rows"][0]["candidates"]] == [3, 5]


def test_export_preserves_native_structures_and_formulas(books, tmp_path):
    before = [p.read_bytes() for p in books]
    target = tmp_path / "export.xlsx"
    plan = check(books, selected=["Pants", "Archive"])
    result = reporting.export(books[0], target, plan)
    assert result == {"Pants!3": 4, "Archive!3": 5}
    assert [p.read_bytes() for p in books] == before
    wb = load_workbook(target)
    sheet = wb["SS27"]
    assert sheet.freeze_panes == "A3" and sheet.auto_filter.ref == "A2:P5"
    assert sheet.print_title_rows == "$1:$2" and "$A$1:$P$20" in sheet.print_area
    assert sheet.page_setup.orientation == "landscape" and "A1:C1" in sheet.merged_cells
    assert next(iter(sheet.conditional_formatting)).sqref == "G3:G5"
    assert str(sheet.data_validations.dataValidation[0].sqref) == "G3:G5"
    assert sheet["I3"].value == "=G3*H3" and sheet["P4"].value == "=G4*O4"
    assert sheet["I4"].value == "=ROUND(G4*H4,2)" and sheet["P5"].value == "=G5*O5"
    assert sheet["A20"].value == "Служебные данные" and wb["Справка"]["A2"].value == "Не менять"
    assert sheet["A4"].value == "AW27" and sheet["A5"].value == "SS22"
    assert sheet["J4"].value == DATE and sheet["J4"].number_format == "dd.mm.yyyy"
    assert sheet.column_dimensions["J"].width >= 13
    assert sheet["F4"].style_id == sheet["F3"].style_id and sheet["H4"].style_id == sheet["H3"].style_id
    assert sheet.row_dimensions[4].height == 24 and sheet.column_dimensions["F"].width == 23
    wb.close()
    with ZipFile(target) as archive:
        assert archive.testzip() is None


def test_refuses_overwrite_of_service_row(books):
    change(books[0], "SS27", lambda sheet: setattr(sheet["A4"], "value", "Служебная строка"))
    with pytest.raises(InputError, match="служебные данные"):
        reporting.prepare_patch(books[0], check(books, selected=["Pants"]))


def test_refuses_to_replace_unrecognized_amount_formula(books):
    change(books[0], "SS27", lambda sheet: setattr(sheet["I3"], "value", "=G3*H3*0.9"))
    with pytest.raises(InputError, match="безопасно продолжить формулу стоимости"):
        reporting.prepare_patch(books[0], check(books, selected=["Pants"]))


def poll(client, job, status):
    deadline = monotonic() + 12
    while monotonic() < deadline:
        payload = client.get(f"/api/jobs/{job}").json()
        if payload["status"] in (status, "failed"):
            assert payload["status"] == status, payload
            return payload
        sleep(0.05)
    pytest.fail(f"Задание {job} не достигло {status}")


def payload(path):
    return path.name, path.read_bytes()


def test_api_preview_review_restart_and_idempotent_confirm(books, tmp_path):
    directory = tmp_path / "data"
    settings = Settings(directory, f"sqlite:///{(directory / 'database' / 'test.db').as_posix()}")
    api = "/api/shipment-schedule"
    with TestClient(create_app(settings)) as client:
        registry = client.post(f"{api}/suppliers", files={"file": payload(books[2])}).json()
        submitted = client.post(
            f"{api}/runs",
            data={"supplier": "SHP", "suppliers_id": registry["id"]},
            files={"schedule": payload(books[0]), "order": payload(books[1])},
        )
        assert submitted.status_code == 202
        job = submitted.json()["id"]
        route = f"{api}/runs/{job}"
        poll(client, job, "awaiting_review")
        assert client.get(route + "/preview").json()["ready"] is False
        assert client.get(route + "/export").status_code == 409
        assert client.post(route + "/confirm", json={"revision": 0}).status_code == 422
        saved = client.post(route + "/review", json={"revision": 0, "decisions": {"selected": ["Pants"]}})
        assert saved.status_code == 200 and saved.json()["ready"]
        assert client.post(route + "/review", json={"revision": 0, "decisions": {}}).status_code == 409
    with TestClient(create_app(settings)) as client:
        assert client.get(route + "/preview").json()["decisions"]["selected"] == ["Pants"]
        for _ in range(2):
            assert client.post(route + "/confirm", json={"revision": 1}).status_code == 202
        done = poll(client, job, "completed")
        assert done["result"]["counts"] == {"add": 1, "excluded": 1}
        assert client.get(route + "/items").json()["total"] == 2
        assert client.get(route + "/export").content.startswith(b"PK")
        assert client.get(route + "/report?detailed=true").json()["decisions"]["selected"] == ["Pants"]
        assert client.get("/api/history").json()["items"][0]["id"] == job


def test_detects_changed_input(books):
    files = source(books)
    hashes = [f.sha256 for f in files]
    Path(files[1].path).write_bytes(b"tampered")
    with pytest.raises(InputError, match="изменился"):
        service.validate_inputs(files, hashes)
