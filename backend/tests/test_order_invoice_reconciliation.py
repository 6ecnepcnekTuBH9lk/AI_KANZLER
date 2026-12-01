from datetime import date
from decimal import Decimal
from hashlib import sha256
from time import monotonic, sleep
from types import SimpleNamespace

import pytest
from app.core.config import Settings
from app.core.exceptions import InputError
from app.main import create_app
from app.modules.order_invoice_reconciliation import importers, matching, service
from app.shared.models import now
from fastapi.testclient import TestClient
from openpyxl import Workbook, load_workbook
from openpyxl.utils.datetime import MAC_EPOCH


def make_book(path, sheets):
    book = Workbook()
    book.remove(book.active)
    for name, rows in sheets.items():
        sheet = book.create_sheet(name)
        for row in rows:
            sheet.append(row)
    book.save(path)
    book.close()
    return SimpleNamespace(path=path, original_name=path.name, sha256=sha256(path.read_bytes()).hexdigest())


@pytest.fixture
def documents(tmp_path):
    orders = make_book(
        tmp_path / "Orders.xlsx",
        {
            "Clothing": [
                ["SKU", "Model", "Description", "Quantity", "Price USD", "Shipping date", "Order number"],
                ["0001-A", "M-A", "Pants", 4, 10, "2026-09-01", "P1"],
                ["0002-B", "M-B", "Pants", 5, 10, "2026-09-01", "P1"],
            ]
        },
    )
    first = make_book(
        tmp_path / "Invoice.xlsx",
        {
            " invoice ": [
                ["Invoice No.", "INV-1"],
                ["ART NO", "Qty", "Price USD", "Shipment Date"],
                ["0001-A", 3, 11, "2026-09-03"],
                ["0002-B", 5, 10, "2026-09-01"],
            ]
        },
    )
    second = make_book(
        tmp_path / "Extra.xlsx",
        {
            "Invoice": [["ART NO", "Article / Model", "Qty", "Price INR"], ["0001-A", "M-B", 1, 100]],
            "Packing List": [["ART NO", "Article / Model", "Qty"], ["0002-B", "M-B", 1]],
        },
    )
    return [orders, first, second]


@pytest.mark.parametrize(
    ("decision", "qty", "delta", "deferred"),
    [
        ("0:Clothing:2", (4, 5), 0, 0),
        ("0:Clothing:3", (3, 6), 0, 0),
        ("defer", (3, 5), -1, 1),
    ],
)
def test_conflict_requires_explicit_decision(documents, decision, qty, delta, deferred):
    groups = ["order", "invoice", "invoice"]
    decisions = {"sheets:0": ["Clothing"]}
    draft = matching.analyze(documents, groups, decisions)
    assert not draft["ready"] and len(draft["questions"]) == 1
    assert draft["verdict"] == "incomplete"
    question = draft["questions"][0]
    assert len(question["evidence"]) == 2 and set(question["options"]) == {
        "0:Clothing:2",
        "0:Clothing:3",
        "defer",
    }
    comparison = question["comparison"]
    assert comparison["invoice_position"] == 2 and comparison["conflict"]
    assert (comparison["primary"]["article"], comparison["primary"]["quantity"]) == ("0001-A", 1)
    assert comparison["supporting"][0]["coordinates"] == "Packing List!A2 / B2"
    assert comparison["candidates"]["0:Clothing:3"]["basis"] == "model_packing"
    assert next(issue for issue in draft["issues"] if issue["code"] == "aux_sku")["display"] == {
        "comparison": comparison,
    }
    final = matching.analyze(documents, groups, {**decisions, question["id"]: decision})
    assert final["ready"] and tuple(row["qty_invoice"] for row in final["rows"][:2]) == qty
    assert final["verdict"] == "deviations"
    assert (final["summary"]["quantity_delta"], final["summary"]["deferred_qty"]) == (delta, deferred)
    assert final["rows"][0]["ship_delta"] == 2
    assert final["rows"][0]["status"] in {"multiple", "price"}


def test_line_resolution_checks_po_and_variant():
    cls = importers.Line
    rows = [
        cls(0, "A", 2, sku="000-A", color="Blue", size="M", po="PO1", line="1"),
        cls(1, "B", 2, sku="000-A", color="Blue", size="L", po="PO2", line="1"),
    ]
    index = matching.OrderIndex.build(rows)
    assert matching.resolve_line(cls(2, "Invoice", 1, sku="000-A"), index, [])[0] is None
    chosen = cls(2, "Invoice", 1, sku="000-a", color="blue", size="L", po="PO2", line="1")
    assert matching.resolve_line(chosen, index, [])[0] == rows[1]


def test_zero_unknown_currency_and_invoice_date_are_separate():
    cls = importers.Line
    order = cls(0, "A", 2, sku="001", qty=0, price=Decimal("1.23"), currency="USD", ship=date(2026, 1, 1))
    inv = cls(1, "B", 2, sku="001", qty=1, price=Decimal(200), currency="INR", invoice_date=date(2026, 1, 3))
    row = matching.commercial_row(order, [inv])
    assert row["qty_delta"] == 1 and row["qty_pct"] is None
    assert row["price_delta"] is None and row["delay"] is None
    assert {"quantity", "currency", "date_missing"} <= set(row["flags"])
    unknown = matching.commercial_row(order, [cls(1, "B", 4, sku="001")])
    assert unknown["qty_invoice"] is None and unknown["status"] == "invalid"


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("1 234,50", Decimal("1234.50")),
        ("1,234.50", Decimal("1234.50")),
        ("0", Decimal(0)),
        ("", None),
        ("-1", None),
        ("=SUM(A1)", None),
    ],
)
def test_numeric_inputs(value, expected):
    assert importers.decimal(value) == expected


def test_duplicate_file_requires_exclusion(documents):
    duplicate = SimpleNamespace(**vars(documents[1]))
    duplicate.original_name = "Renamed.xlsx"
    plan = matching.analyze(
        [*documents[:2], duplicate], ["order", "invoice", "invoice"], {"sheets:0": ["Clothing"]}
    )
    assert not plan["ready"] and any(q["id"] == "hash:2" for q in plan["questions"])
    assert plan["summary"]["invoice_qty"] == 8


def test_source_changes_invalidate_decisions(documents):
    documents[1].path.write_bytes(b"changed")
    with pytest.raises(InputError, match="изменилась"):
        service.verify_sources(documents)


def test_two_orders_and_two_invoices_preserve_unknown_formula_quantities(documents, tmp_path):
    order = make_book(
        tmp_path / "Second order.xlsx",
        {"Goods": [["Артикул", "Модель", "Количество", "PO"], ["0003-C", "M-C", 6, "P2"]]},
    )
    invoice = make_book(
        tmp_path / "Second invoice.xlsx",
        {
            "Commercial": [
                ["Commercial invoice", "INV-2"],
                ["SKU", "Quantity", "PO"],
                ["0001-A", 1, "P1"],
                ["0003-C", "=3+3", "P2"],
            ],
            "QR CODE": [["SKU", "Quantity"], ["DO-NOT-READ", 999]],
            "Empty": [["SKU", "Quantity"]],
        },
    )
    plan = matching.analyze(
        [documents[0], order, documents[1], invoice],
        ["order", "order", "invoice", "invoice"],
        {"sheets:0": ["Clothing"], "sheets:1": ["Goods"]},
    )
    assert plan["ready"] and plan["summary"]["matched"] == 3
    rows = {r["article"]: r for r in plan["rows"]}
    assert set(rows) == {"0001-A", "0002-B", "0003-C"}
    assert rows["0001-A"]["qty_invoice"] == 4
    assert rows["0003-C"]["qty_invoice"] is None and rows["0003-C"]["status"] == "invalid"
    assert plan["summary"]["invoice_qty"] is None
    assert any(issue["code"] == "fallback" for issue in plan["issues"])
    assert importers.parse_date(2_999_999, MAC_EPOCH) is None


def test_corrupt_book_is_an_input_error(tmp_path):
    path = tmp_path / "broken.xlsx"
    path.write_bytes(b"broken")
    with pytest.raises(InputError, match="структуру XLSX"):
        importers.read(path, 0, {}, "order")


def poll(client, job, status):
    until = monotonic() + 12
    while monotonic() < until:
        state = client.get(f"/api/jobs/{job}").json()
        if state["status"] == status:
            return state
        assert state["status"] != "failed", state
        sleep(0.06)
    pytest.fail(f"Job did not reach {status}")


def test_api_review_restart_idempotence_and_exports(documents, tmp_path):
    data = tmp_path / "storage"
    settings = Settings(data, f"sqlite:///{(data / 'database' / 'test.db').as_posix()}")
    uploads = [
        ("orders" if i == 0 else "invoices", (f.original_name, f.path.read_bytes()))
        for i, f in enumerate(documents)
    ]
    route = "/api/order-invoice-reconciliation/runs"
    with TestClient(create_app(settings)) as client:
        assert client.post(route, files=uploads[:1]).status_code == 422
        invalid = [("orders", ("broken.xlsx", b"broken")), uploads[1]]
        rejected = client.post(route, files=invalid)
        assert rejected.status_code == 422 and "корректным XLSX" in rejected.text
        assert client.post(route, files=[uploads[0], *([uploads[1]] * 13)]).status_code == 422
        response = client.post(route, files=uploads)
        assert response.status_code == 202, response.text
        job = response.json()["id"]
        url = f"{route}/{job}"
        draft = poll(client, job, "awaiting_review")["result"]
        assert not draft["ready"]
        assert client.post(f"{url}/confirm", json={"revision": 0}).status_code == 409
        question = next(q["id"] for q in draft["questions"] if q["id"].startswith("match:"))
    with TestClient(create_app(settings)) as client:
        response = client.post(
            f"{url}/review", json={"revision": 0, "answers": {"sheets:0": ["Clothing"], question: "defer"}}
        )
        assert response.json()["ready"]
        assert client.post(f"{url}/confirm", json={"revision": 1}).status_code == 202
        assert client.post(f"{url}/confirm", json={"revision": 1}).json()["id"] == job
        assert poll(client, job, "completed")["result"]["summary"]["deferred_qty"] == 1
    with TestClient(create_app(settings)) as client:
        assert client.get("/api/history").json()["items"][0]["id"] == job
        assert client.get(f"{url}/rows?limit=10").json()["total"] == 3
        for lang in ("ru", "en"):
            download = client.get(f"{url}/export/{lang}")
            assert download.status_code == 200 and download.content.startswith(b"PK")
        assert client.delete("/api/history").status_code == 200
        assert client.get("/api/history").json()["total"] == 0
        assert client.get(f"{url}/export/ru").status_code == 404


def test_upload_respects_platform_size_limit(documents, tmp_path):
    data = tmp_path / "limited"
    settings = Settings(data, f"sqlite:///{(data / 'database' / 'test.db').as_posix()}", max_upload_bytes=100)
    with TestClient(create_app(settings)) as client:
        response = client.post(
            "/api/order-invoice-reconciliation/runs",
            files=[
                ("orders", (documents[0].original_name, documents[0].path.read_bytes())),
                ("invoices", (documents[1].original_name, documents[1].path.read_bytes())),
            ],
        )
        assert response.status_code == 422 and "Размер файла" in response.text
        assert client.get("/api/history").json()["total"] == 0


def test_reports_are_safe_static_snapshots(documents, tmp_path):
    decisions = {"sheets:0": ["Clothing"], "match:2:Invoice:2": "defer"}
    result, sections, path, _, _ = service.run(
        documents,
        {
            "groups": ["order", "invoice", "invoice"],
            "stage": "final",
            "revision": 1,
            "started_at": now().isoformat(),
            "decisions": decisions,
        },
        tmp_path / "reports",
        lambda *_: None,
    )
    assert len(result["reports"]) == 2 and len(sections["rows"]) == 3
    book = load_workbook(path)
    assert len(book.sheetnames) == 4 and all(
        sheet.freeze_panes == "A2" and sheet.auto_filter.ref for sheet in book
    )
    assert all(cell.data_type != "f" for sheet in book for row in sheet for cell in row)
    book.close()
