from hashlib import sha256
from pathlib import Path
from time import monotonic, sleep
from types import SimpleNamespace

import pytest
from app.core.config import Settings
from app.core.exceptions import InputError
from app.main import create_app
from app.modules.shipment_documents import importers, reconciliation, reporting, service
from fastapi.testclient import TestClient
from openpyxl import Workbook, load_workbook


@pytest.fixture
def books(tmp_path):
    payloads = (
        (
            "component.xlsx",
            [
                ["Заголовок"],
                ["Size", "Артикул", "Наименование", "DataMatrix"],
                ["M", " A-001 ", "Свитер", "private-marker"],
                ["L", "a-001", "Свитер"],
                ["M", "B-002", "Джемпер"],
                ["M", "B-002", "Джемпер"],
            ],
        ),
        (
            "quantities.xlsx",
            [
                ["Quantity", "Descriptions", "Style No."],
                [2, "Sweater", "A-001"],
                [2, "Jumper", "B-002"],
                [4, "Total"],
            ],
        ),
        (
            "cartons.xlsx",
            [
                ["Carton", "Style No", "KANZLER STYLE NO", "M", "L", "Row total", "Carton total"],
                [8, "SUP-A", "A-001", 1, 1, 2, 4],
                [None, "SUP-B", "B-002", 2, None, 2],
                ["Total", None, None, 3, 1, 4, 4],
            ],
        ),
    )
    paths = []
    for name, rows in payloads:
        book = Workbook()
        sheet = book.active
        sheet.title = f"Strona {len(paths) + 1}"
        for row in rows:
            sheet.append(row)
        if name == "cartons.xlsx":
            sheet.merge_cells("A2:A3")
            sheet.merge_cells("G2:G3")
        path = tmp_path / name
        book.save(path)
        book.close()
        paths.append(path)
    return paths


def modify(path, callback):
    book = load_workbook(path)
    callback(book)
    book.save(path)
    book.close()


def records(paths):
    return [
        SimpleNamespace(path=path, original_name=path.name, sha256=sha256(path.read_bytes()).hexdigest())
        for path in paths
    ]


def check(paths):
    mapping, questions = importers.compile_mapping(records(paths), {})
    assert not questions, questions
    return reconciliation.reconcile(reconciliation.read_documents(mapping))


def test_mixed_carton_reordered_files_and_real_zeros(books):
    result, sections = check(books[::-1])
    assert result["verdict"] == "match"
    assert result["totals"] == {"items": 4, "invoice": 4, "packing": 4}
    assert (result["articles"], result["size_pairs"], result["packing_rows"], result["boxes"]) == (2, 3, 2, 1)
    assert not sections["deviations"]


@pytest.mark.parametrize(
    ("changes", "article_differences"),
    [({"A2": 3, "A4": 5}, 1), ({"A2": 3, "A3": 1}, 2), ({"A2": 0, "A4": 2}, 1)],
)
def test_total_and_article_mismatches_and_zero_presence(books, changes, article_differences):
    def edit(book):
        for key, value in changes.items():
            book.active[key] = value

    modify(books[1], edit)
    result, sections = check(books)
    assert result["verdict"] == "mismatch"
    assert result["article_differences"] == article_differences
    assert sections["articles"][0]["invoice_difference"] == 2 - changes["A2"]
    assert not sections["articles"][0]["missing"]


def test_size_distribution_mismatch_and_missing_size(books):
    def edit(book):
        sheet = book.active
        sheet["D2"] = 2
        sheet["E2"] = None
        sheet["D4"] = 4
        sheet["E4"] = 0

    modify(books[2], edit)
    result, sections = check(books)
    assert result["verdict"] == "mismatch"
    assert result["article_differences"] == 0 and result["size_differences"] == 2
    assert any(r["code"] == "missing_size_source" and r["size"] == "L" for r in sections["deviations"])


def test_union_retains_missing_in_multiple_documents(books):
    modify(books[1], lambda book: book.active.delete_rows(3))
    modify(books[2], lambda book: setattr(book.active["C3"], "value", "C-003"))
    result, sections = check(books)
    assert result["articles"] == 3
    assert next(row for row in sections["articles"] if row["article"] == "B-002")["missing"] == [
        "invoice",
        "packing",
    ]


def test_unavailable_sizes_are_incomplete_not_zero(books):
    modify(books[0], lambda book: book.active.delete_cols(1))
    result, sections = check(books)
    assert result["verdict"] == "incomplete" and result["size_differences"] == 0
    assert all(row["items"] is None and row["status"] == "incomplete" for row in sections["sizes"])


@pytest.mark.parametrize("value", [None, "-", 0.5, -1, "=1+1"])
def test_bad_required_quantity_is_not_zero(books, value):
    modify(books[1], lambda book: setattr(book.active["A2"], "value", value))
    result, sections = check(books)
    assert result["verdict"] == "incomplete"
    row = sections["articles"][0]
    assert row["invoice"] is None and row["invoice_difference"] is None
    assert any(d["code"] == "invalid_quantity" and d["row"] == 2 for d in sections["deviations"])


def test_packing_internal_errors_are_explained_in_both_reports(books, tmp_path):
    def edit(book):
        book.active["F2"] = 3
        book.active["G2"] = 6

    modify(books[2], edit)
    result, sections, path, _, _ = service.run(records(books), {"revision": 0}, tmp_path / "out", print)
    assert result["verdict"] == "mismatch" and result["packing_errors"] >= 2
    assert {"row_total", "box_total"} <= {d["code"] for d in sections["deviations"]}
    for language, text in (
        ("ru", "Итог товарной строки отличается"),
        ("en", "The product row total differs"),
    ):
        book = load_workbook(path.with_name(reporting.FILENAMES[language]))
        assert len(book.sheetnames) == 3
        assert all(sheet.auto_filter.ref and sheet.freeze_panes for sheet in book)
        assert book.worksheets[0]["C8"].number_format.startswith("#,##0")
        assert any(str(row[6]).startswith(text) for row in book.worksheets[2].values)
        assert not any("private-marker" in str(row) for sheet in book for row in sheet.values)
        book.close()


def test_multiple_sheets_and_ambiguous_article_require_explicit_answers(books):
    def edit(book):
        book.active["B2"] = "B-002"
        book.active["B3"] = "A-001"
        book.copy_worksheet(book.active).title = "Другая партия"

    modify(books[2], edit)
    mapping, questions = importers.compile_mapping(records(books), {})
    assert not mapping and questions[0]["multiple"]
    decisions = {questions[0]["id"]: ["Strona 3"]}
    _, questions = importers.compile_mapping(records(books), decisions)
    assert questions[0]["field"] == "Артикул"
    decisions[questions[0]["id"]] = "3"
    mapping, questions = importers.compile_mapping(records(books), decisions)
    assert not questions
    assert reconciliation.reconcile(reconciliation.read_documents(mapping))[0]["verdict"] == "match"


@pytest.mark.parametrize("content", ["empty", "unknown", "header_only"])
def test_missing_or_wrong_structure_does_not_pass(books, content):
    def edit(book):
        book.active.delete_rows(2 if content == "header_only" else 1, 20)
        if content == "unknown":
            book.active.append(["Metadata only", 2])

    modify(books[1], edit)
    with pytest.raises(InputError):
        check(books)


def wait_for(client, job_id, desired):
    deadline = monotonic() + 10
    while monotonic() < deadline:
        job = client.get(f"/api/jobs/{job_id}").json()
        if job["status"] == desired:
            return job
        assert job["status"] != "failed", job
        sleep(0.05)
    pytest.fail(f"Job {job_id} did not reach {desired}")


def test_api_review_two_reports_restart_and_history(books, tmp_path):
    app_dir = tmp_path / "data"
    settings = Settings(app_dir, f"sqlite:///{(app_dir / 'database' / 'test.db').as_posix()}")
    modify(books[2], lambda book: setattr(book.copy_worksheet(book.active), "title", "Archive"))
    route = "/api/shipment-documents/runs"
    uploads = {
        role: (path.name, path.read_bytes()) for role, path in zip(importers.ROLES, books, strict=True)
    }
    with TestClient(create_app(settings)) as client:
        assert client.post(route, files={"items": uploads["items"]}).status_code == 422
        assert client.post(route, files={**uploads, "items": ("broken.xlsx", b"zip")}).status_code == 422
        response = client.post(route, files=uploads)
        assert response.status_code == 202
        job_id = response.json()["id"]
        job = wait_for(client, job_id, "awaiting_review")
        question = job["result"]["questions"][0]["id"]
        url = f"{route}/{job_id}"
        assert client.get(f"{url}/export/ru").status_code == 409
    with TestClient(create_app(settings)) as client:
        assert (
            client.post(
                f"{url}/review", json={"revision": 1, "answers": {question: ["Strona 3"]}}
            ).status_code
            == 409
        )
        assert (
            client.post(f"{url}/review", json={"revision": 0, "answers": {question: ["fake"]}}).status_code
            == 422
        )
        assert (
            client.post(
                f"{url}/review", json={"revision": 0, "answers": {question: ["Strona 3"]}}
            ).status_code
            == 202
        )
        job = wait_for(client, job_id, "completed")
        assert job["result"]["decisions"] == {question: ["Strona 3"]}
        assert job["result"]["verdict"] == "match"
        assert client.get(f"{url}/articles").json()["total"] == 2
    with TestClient(create_app(settings)) as client:
        assert client.get("/api/history").json()["items"][0]["id"] == job_id
        assert all(
            client.get(f"{url}/export/{lang}").content.startswith(b"PK") for lang in reporting.FILENAMES
        )
        assert client.delete("/api/history").status_code == 200
        assert client.get(f"{url}/export/en").status_code == 404
    assert all(
        Path(path).read_bytes() == uploads[role][1] for role, path in zip(importers.ROLES, books, strict=True)
    )
