from datetime import date
from types import SimpleNamespace

import pytest
from app.core.exceptions import InputError
from app.modules.certificates import importers, reporting, service
from app.modules.certificates.matching import CONFIRMED, CONFLICT, LIMITED, MISSING, REVIEW, Matcher
from app.modules.certificates.normalization import brands, codes, identifiers
from openpyxl import Workbook, load_workbook
from openpyxl.styles import PatternFill


def order(**changes):
    return {
        "sheet": "SS",
        "row": 3,
        "coordinate": "B3",
        "article": "SKU-01",
        "number": None,
        "supplier": "AMF",
        "brand": "Limited Edition",
        "name": "Сорочка муж.",
        "manufacturer": "Made Here Ltd.",
        "country": "КНР",
        "code": "6205200000",
        "knit": "нет",
        "composition": "70% cotton 30% PES",
        "layer": "второй",
        "actual_date": "2026-12-25",
        **changes,
    }


def record(**changes):
    return {
        "sheet": "Реестр",
        "row": 2,
        "supplier": "AMF/SRA",
        "brand": "KANZLER, KANZLER LIMITED EDITION",
        "name": "Сорочки мужские для взрослых",
        "number": "ЕАЭС N RU DS-01/26",
        "manufacturer": "MADE HERE LTD",
        "country": "Китай",
        "knit": "не трикотаж",
        "code": "6205; 6203",
        "layer": "2-й",
        "composition": "из хлопчатобумажных, синтетических тканей и их смесей",
        "issued": "2025-12-25",
        "expires": "2026-12-25",
        **changes,
    }


def test_exact_tokens_brands_and_codes():
    assert identifiers("AMF/SRA; BZ\nCD") == {"amf", "sra", "bz", "cd"}
    assert brands("«KАNZLER WEEKEND»") == {"kanzler weekend"}
    assert brands("«INSTITUTE OF FORM KANZLER», «KANZLER»") == {"institute of form kanzler", "kanzler"}
    assert codes("0123 45 678 9; 6203; 61051000.00") == ({"0123456789", "6203", "6105100000"}, set())


def test_supported_prefix_supplier_list_and_date_inclusive():
    result = Matcher([record()]).decide(order(number="НУЖЕН"))
    assert (result["action"], result["status"], result["final"]) == (
        "Добавлен",
        CONFIRMED,
        record()["number"],
    )
    assert result["registry_rows"] == [{"sheet": "Реестр", "row": 2}]
    assert result["candidates"][0]["criteria"]["code"]["verdict"] == "COMPATIBLE"


@pytest.mark.parametrize(
    ("data", "criterion"),
    [
        ({"code": "6105"}, "code"),
        ({"knit": "да"}, "knit"),
        ({"brand": "KANZLER WEEKEND"}, "brand"),
        ({"composition": "100% wool"}, "shell"),
        ({"manufacturer": "Made Elsewhere"}, "manufacturer"),
        ({"country": "Турция"}, "country"),
        ({"layer": "первый"}, "layer"),
        ({"actual_date": "2026-12-26"}, "date"),
        ({"supplier": "AM"}, "supplier"),
    ],
)
def test_conflicts_never_change_original(data, criterion):
    existing = record()["number"]
    result = Matcher([record()]).decide(order(number=existing, **data))
    assert result["final"] == existing
    assert result["status"] == CONFLICT
    assert result["candidates"][0]["criteria"][criterion]["verdict"] == "CONFLICT"


def test_no_date_and_invalid_prioritized_date_are_unknown():
    matcher = Matcher([record()])
    for data in (
        {"actual_date": None},
        {"actual_date": None, "supplier_date": "2026-12-25", "invalid": ["actual_date"]},
    ):
        result = matcher.decide(order(**data))
        assert result["status"] == REVIEW and result["final"] is None


def test_inline_layer_and_distinct_components():
    result = Matcher(
        [
            record(
                composition="из хлопчатобумажных, синтетических тканей и их смесей, на подкладке из шелковых тканей"
            )
        ]
    ).decide(order(lining="100% хлопок", number=record()["number"]))
    assert result["status"] == CONFLICT
    assert result["candidates"][0]["criteria"]["lining"]["verdict"] == "CONFLICT"


def test_mandatory_mixture_and_exclusion():
    assert (
        Matcher([record(composition="из хлопчатобумажной ткани с добавлением синтетических нитей")]).decide(
            order(composition="100% Baumwolle")
        )["status"]
        == REVIEW
    )
    assert (
        Matcher([record(name="Сорочки мужские, кроме изделий для работы")]).decide(order())["status"]
        == REVIEW
    )
    assert Matcher([record(name="Футболки мужские")]).decide(order())["status"] == MISSING


def test_document_rows_not_pooled_ambiguity_and_keep_old():
    separate = Matcher([record(code="6105"), record(row=3, brand="KANZLER ONE")])
    assert separate.decide(order())["final"] is None
    matcher = Matcher([record(), record(row=3, number="RU DS-02/26")])
    assert matcher.decide(order())["status"] == REVIEW
    kept = matcher.decide(order(number=record()["number"]))
    assert kept["status"] == CONFIRMED and kept["alternatives"] == ["RU DS-02/26"]
    identical_number = Matcher([record(), record(row=5)])
    assert len(identical_number.decide(order())["registry_rows"]) == 2


def test_limited_only_with_independent_proof_and_formula_locked():
    limited = Matcher([record(composition=None)]).decide(order())
    assert limited["status"] == LIMITED
    assert Matcher([record(composition=None)]).decide(order(code=None))["status"] == REVIEW
    assert Matcher([record()]).decide(order(locked=True))["status"] == REVIEW


@pytest.mark.parametrize(
    ("actual", "scope", "expected"),
    [
        ("ULAS", "ULASH", "CONFLICT"),
        ("AMF", "AMF/SRA", "COMPATIBLE"),
        ("SRA", "AMF/SRA", "COMPATIBLE"),
    ],
)
def test_supplier_codes_are_exact_tokens(actual, scope, expected):
    candidate = Matcher([record(supplier=scope)]).decide(order(supplier=actual, number=record()["number"]))[
        "candidates"
    ][0]
    assert candidate["criteria"]["supplier"]["verdict"] == expected


@pytest.mark.parametrize(
    ("actual", "scope", "expected"),
    [
        ("6203423500", "6203429000", "CONFLICT"),
        ("6203423500", "6203", "COMPATIBLE"),
        ("6103430001", "6103330000; 61034300001", "UNKNOWN"),
        ("6103330000", "6103330000; 61034300001", "MATCH"),
    ],
)
def test_code_evidence_keeps_invalid_tokens_separate(actual, scope, expected):
    candidate = Matcher([record(code=scope)]).decide(order(code=actual, number=record()["number"]))[
        "candidates"
    ][0]
    evidence = candidate["criteria"]["code"]
    assert evidence["outcome"] == expected
    if "61034300001" in scope:
        assert evidence["issues"] == [{"code": "INVALID_REGISTRY_CODE", "value": "61034300001"}]


@pytest.mark.parametrize(
    ("name", "code", "category", "scope", "expected"),
    [
        ("Брюки муж.", "6203423500", "Брюки", "второй", "SUPPORTED_BY_CONTEXT"),
        ("Пиджак муж.", "6203339000", "Пиджаки", "второй", "UNKNOWN"),
        ("Сорочка муж.", "6205200000", "Сорочки", "первый", "UNKNOWN"),
        ("Брюки муж. спортивные", "6203423500", "Брюки спортивные", "второй", "UNKNOWN"),
        ("Платок-паше муж.", "6213900000", "Платки-паше", None, "NOT_APPLICABLE"),
    ],
)
def test_layer_context_is_narrow(name, code, category, scope, expected):
    candidate = Matcher([record(name=category, layer=scope, code=code)]).decide(
        order(name=name, code=code, layer=None)
    )["candidates"][0]
    assert candidate["criteria"]["layer"]["verdict"] == expected


def test_replacement_requires_evidence_beyond_refuting_old_document():
    original = record(code="6205300000")
    alternative = record(row=5, number="RU DS-02/26", code="6205", composition=None)
    item = order(number=original["number"], manufacturer=None, supplier_name="Made Here Ltd.", layer=None)
    result = Matcher([original, alternative]).decide(item)
    assert result["final"] == item["number"] and result["status"] == CONFLICT
    assert result["supporting_refs"] == []
    assert [r["row"] for r in result["review_candidate_refs"]] == [5]
    assert [r["row"] for r in result["rejected_refs"]] == [2]
    validated = {**alternative, "composition": "из хлопчатобумажных и синтетических тканей и их смесей"}
    fixed = Matcher([original, validated]).decide({**item, "composition": "98% хлопок, 2% спандекс"})
    assert fixed["status"] == CONFIRMED and fixed["final"] == alternative["number"]
    assert [r["row"] for r in fixed["supporting_refs"]] == [5]
    assert fixed["candidates"][1]["criteria"]["date"]["date_basis"] == "actual_date"


def test_invalid_old_code_does_not_prove_replacement():
    old = record(code="62052000001")
    new = record(row=5, number="RU DS-02/26", code="6205")
    result = Matcher([old, new]).decide(order(number=old["number"]))
    assert result["status"] == REVIEW and result["final"] == old["number"]
    assert [r["row"] for r in result["review_candidate_refs"]] == [2, 5]


def test_supplier_company_name_is_only_context_for_manufacturing():
    scope = record(manufacturer="OTHER CO LTD\nHYM TEXTILE SANAYI VE TICARI LIMITED SIRKETI")
    result = Matcher([scope]).decide(order(manufacturer=None, supplier_name="HYM TEXTILE SAN.TIC.LTD.STI."))
    assert result["candidates"][0]["criteria"]["manufacturer"]["outcome"] == "SUPPORTED_BY_CONTEXT"
    different = Matcher([scope]).decide(order(manufacturer=None, supplier_name="HYM OTHER TEXTILE"))
    assert different["status"] == LIMITED
    assert different["candidates"][0]["criteria"]["manufacturer"]["outcome"] == "UNKNOWN"


def make_files(directory):
    path, reg_path = directory / "orders.xlsx", directory / "registry.xlsx"
    wb = Workbook()
    for i in range(2):
        ws = wb.active if i == 0 else wb.create_sheet()
        ws.title = f"Season {i + 1}"
        ws.append(["Заказы"])
        ws.append(
            [
                "Артикул",
                "серт образец",
                "Описание",
                "ТН ВЭД",
                "Трикотаж",
                "ТМ",
                "Поставщик",
                "Состав",
                "Фактическая дата отгрузки",
                "Страна производства",
                "Производитель",
                "Слой",
                "Формула",
            ]
        )
        ws.append(
            [
                "SKU-01",
                None,
                "Сорочка муж.",
                123456789,
                "нет",
                "Limited Edition",
                "AMF",
                "100% хлопок",
                date(2026, 1, 1),
                "КНР",
                "Made Here Ltd.",
                "2",
                "=1+1",
            ]
        )
        ws.append(
            [
                "SKU-02",
                '="Не изменять"',
                "Сорочка муж.",
                123456789,
                "нет",
                "Limited Edition",
                "AMF",
                "100% хлопок",
                "01.01.2026",
                "КНР",
                "Made Here Ltd.",
                "2",
            ]
        )
        for cell in ("D3", "D4"):
            ws[cell].number_format = "0000000000"
        ws["B3"].fill = PatternFill("solid", fgColor="FFBBCCDD")
        ws.column_dimensions["D"].width = 24
        ws.row_dimensions[3].height = 28
        ws.freeze_panes = "B3"
        ws.auto_filter.ref = "A2:M4"
        ws.merge_cells("A1:C1")
    wb.save(path)

    wb = Workbook()
    ws = wb.active
    ws.append(
        [
            "Поставщик",
            "ТМ",
            "ТНВЭД",
            "Наименование",
            "Трикотажность",
            "Состав",
            "Дата выдачи",
            "Срок действия",
            "номер сертификата",
            "Страна",
            "Производитель",
            "Слой",
        ]
    )
    ws.append(
        [
            "AMF",
            "KANZLER LIMITED EDITION",
            "0123",
            "Сорочки мужские",
            "нетрикотаж",
            "из хлопчатобумажных тканей",
            "01.01.2025",
            date(2026, 1, 1),
            "RU DS-03",
            "Китай",
            "Made Here Ltd.",
            "2",
        ]
    )
    ws.append(
        [
            "AMF",
            "KANZLER LIMITED EDITION",
            "0123",
            "Сорочки мужские",
            "нетрикотаж",
            "из хлопчатобумажных тканей",
            "01.01.2025",
            date(2026, 1, 1),
            None,
            "Китай",
            "Made Here Ltd.",
            "2",
        ]
    )
    wb.save(reg_path)
    return path, reg_path


def test_header_validation(tmp_path):
    path = tmp_path / "bad.xlsx"
    wp = Workbook()
    wp.active.append(["Артикул", "серт образец"])
    wp.active.append(["SKU", None])
    wp.save(path)
    with pytest.raises(InputError, match="отсутствуют колонки"):
        importers.read(path, "orders")


def test_multisheet_import_export_preserves_source(tmp_path):
    a, b = make_files(tmp_path)
    before = a.read_bytes()
    files = [SimpleNamespace(path=p) for p in (a, b)]
    summary, sections, target, _, _ = service.run(files, {}, tmp_path / "result", lambda *_: None)
    assert summary["registry_count"] == 1
    assert summary["counts"]["added"] == 2
    assert summary["counts"]["review"] == 2
    assert sections["items"][0]["code"] == "0123456789"
    assert a.read_bytes() == before
    original, result = load_workbook(a), load_workbook(target)
    assert result.sheetnames == [*original.sheetnames, reporting.SHEET]
    for ws in original:
        out = result[ws.title]
        assert (out.freeze_panes, out.auto_filter.ref, out.merged_cells) == (
            ws.freeze_panes,
            ws.auto_filter.ref,
            ws.merged_cells,
        )
        assert out.row_dimensions[3].height == 28 and out.column_dimensions["D"].width == 24
        assert out["B3"].value == "RU DS-03"
        assert out["B3"].fill.fgColor.rgb == "FFD9EAD3"
        assert out["B4"].fill.fgColor.rgb == "FFFFF2CC"
        for row in ws:
            for cell in row:
                if cell.coordinate != "B3":
                    assert cell.value == out[cell.coordinate].value
    assert result[reporting.SHEET].max_row == 15
    original.close()
    result.close()


def test_certificate_upload_history_and_restart(tmp_path):
    from time import monotonic, sleep

    from app.core.config import Settings
    from app.main import create_app
    from fastapi.testclient import TestClient

    a, b = make_files(tmp_path)
    settings = Settings(
        tmp_path / "data", f"sqlite:///{(tmp_path / 'data' / 'database' / 'test.db').as_posix()}"
    )
    with TestClient(create_app(settings)) as client:
        assert (
            client.post("/api/certificates/runs", files={"orders": (a.name, a.read_bytes())}).status_code
            == 422
        )
        assert client.get("/api/history").json()["total"] == 0
        response = client.post(
            "/api/certificates/runs",
            files={
                "orders": (a.name, a.read_bytes()),
                "registry": (b.name, b.read_bytes()),
            },
        )
        assert response.status_code == 202, response.text
        prefix = f"/api/certificates/runs/{response.json()['id']}"
        deadline = monotonic() + 12
        while True:
            job = client.get(prefix).json()
            if job["status"] in {"completed", "failed"} or monotonic() > deadline:
                break
            sleep(0.05)
        assert job["status"] == "completed", job
        assert job["result"]["counts"]["added"] == 2
        assert client.get(prefix + "/items").json()["total"] == 4
        assert "candidates" not in client.get(prefix + "/items").json()["items"][0]
        decision = client.get(prefix + "/items/3", params={"sheet": "Season 2"}).json()
        assert decision["final"] == "RU DS-03"
        assert decision["supporting_refs"][0]["number"] == "RU DS-03"
        assert client.get(prefix + "/items/3", params={"sheet": "unknown"}).status_code == 404
        assert client.get(prefix + "/export").content.startswith(b"PK")
    with TestClient(create_app(settings)) as client:
        assert client.get("/api/history").json()["items"][0]["id"] == response.json()["id"]
        assert client.get(prefix + "/items/3", params={"sheet": "Season 1"}).json()["action"] == "Добавлен"


def test_index_serves_latest_bytes_with_stale_validator(tmp_path, monkeypatch):
    import os

    from app import main
    from fastapi.testclient import TestClient

    dist = tmp_path / "frontend" / "dist"
    assets = dist / "assets"
    assets.mkdir(parents=True)
    index = dist / "index.html"
    index.write_bytes(b'<title>Old</title><script src="/assets/index-old.js"></script>')
    (assets / "index-old.js").write_bytes(b"old")
    monkeypatch.setattr(main, "ROOT", tmp_path)
    # No lifespan or database is needed for static requests.
    client = TestClient(main.create_app())
    first = client.get("/")
    assert first.headers["cache-control"] == "no-store"
    prior = index.stat()
    index.write_bytes(b'<title>New</title><script src="/assets/index-new.js"></script>')
    (assets / "index-new.js").write_bytes(b"new")
    os.utime(index, ns=(prior.st_atime_ns, prior.st_mtime_ns))
    regular = client.get("/", headers={"If-None-Match": first.headers["etag"]})
    assert regular.status_code == 200 and b"<title>New</title>" in regular.content
    assert regular.headers["etag"] != first.headers["etag"]
    assert client.get("/?v=kanzler-ai").content == regular.content
    assert client.get("/assets/index-new.js").content == b"new"
