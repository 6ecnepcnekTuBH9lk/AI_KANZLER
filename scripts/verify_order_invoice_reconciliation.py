"""Replay the supplied orders, disputed invoice and both reference reports."""

import argparse
import json
import sys
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace

from openpyxl import load_workbook

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.modules.order_invoice_reconciliation import service
from app.shared.models import now


def verify(source, output):
    paths = [source / name for name in ("Заказ поставщику.xlsx", "Инвойс 1.xlsx", "Инвойс 2.xlsx")]
    hash_before = [sha256(path.read_bytes()).hexdigest() for path in paths]
    files = [
        SimpleNamespace(path=path, original_name=path.name, sha256=digest)
        for path, digest in zip(paths, hash_before, strict=True)
    ]
    options = {
        "groups": ["order", "invoice", "invoice"],
        "stage": "preview",
        "revision": 0,
        "started_at": now().isoformat(),
        "decisions": {"sheets:0": ["Pants", "denim jacket"]},
    }
    plan = service.preview(files, options)
    assert not plan["ready"] and len(plan["questions"]) == 1
    conflict = plan["questions"][0]
    comparison = conflict["comparison"]
    choices = {candidate["basis"]: key for key, candidate in comparison["candidates"].items()}
    assert comparison["conflict"] and comparison["supporting"]
    assert choices.keys() == {"invoice_sku", "model_packing"}
    references = {}
    for lang, marker in (("ru", "RU"), ("en", "ENG")):
        book = load_workbook(next(source.glob(f"Сверка_заказов_и_инвойсов_{marker}_*.xlsx")), data_only=True)
        try:
            rows = list(book.worksheets[2].values)[1:]
            references[lang] = (
                {
                    sku: (ordered, allocated)
                    for sku, _, _, ordered, allocated, *_ in rows
                    if sku and ordered is not None
                },
                [row[5] for row in rows if row[5] is not None],
            )
        finally:
            book.close()
    assert references["ru"] == references["en"]
    baseline, unallocated = references["ru"]
    assert baseline and len(unallocated) == 1
    disputed = unallocated[0]
    assert disputed > 0 and comparison["primary"]["quantity"] == disputed
    assert any(item["quantity"] == disputed for item in comparison["supporting"])
    assert any(issue["code"] == "aux_qty" for issue in plan["issues"])
    order_qty = sum(
        sheet["quantity"]
        for file in plan["sources"]
        if file["role"] == "order"
        for sheet in file["sheets"]
        if sheet["selected"]
    )
    invoice_qty = sum(allocated for _, allocated in baseline.values()) + disputed
    assert plan["summary"]["order_qty"] == order_qty and plan["summary"]["invoice_qty"] == invoice_qty
    scenario = {}
    for selection, prefix, article in (
        (
            choices["invoice_sku"],
            "invoice-sku",
            comparison["candidates"][choices["invoice_sku"]]["target"]["article"],
        ),
        (
            choices["model_packing"],
            "model-packing",
            comparison["candidates"][choices["model_packing"]]["target"]["article"],
        ),
        ("defer", "deferred", None),
    ):
        decisions = {**options["decisions"], conflict["id"]: selection}
        final, sections, _, _, _ = service.run(
            files, {**options, "stage": "final", "decisions": decisions}, output / prefix, lambda *_: None
        )
        lines = {row["article"]: row for row in sections["rows"] if row["qty_order"] is not None}
        if article is not None:
            assert article in baseline
        expected = {
            sku: (ordered, allocated + (disputed if sku == article else 0))
            for sku, (ordered, allocated) in baseline.items()
        }
        assert {sku: (lines[sku]["qty_order"], lines[sku]["qty_invoice"]) for sku in baseline} == expected
        assert final["summary"]["quantity_delta"] == sum(
            allocated - ordered for ordered, allocated in expected.values()
        )
        assert final["summary"]["deferred_qty"] == (disputed if article is None else 0)
        assert final["summary"]["unconfirmed_count"] == len(lines) - len(baseline)
        assert final["summary"]["overall_delta"] == invoice_qty - order_qty
        assert all(row["price_delta"] is None and row["delay"] is None for row in lines.values())
        sheets = []
        for lang in ("ru", "en"):
            book = load_workbook(output / prefix / final["reports"][lang], data_only=True)
            headers = next(book.worksheets[2].values)
            table = list(book.worksheets[2].values)[1:]
            assert all(
                "file" not in str(label).casefold() and "файл" not in str(label).casefold()
                for label in headers
            )
            assert len(table) == len(sections["rows"])
            sheets.append([[value for k, value in enumerate(row) if k < len(row) - 2] for row in table])
            book.close()
        assert sheets[0] == sheets[1]
        scenario[prefix] = {
            "summary": final["summary"],
            "lines": list(lines.values()),
            "reports": final["reports"],
        }

    reference_checks = {lang: len(values[0]) for lang, values in references.items()}
    assert [sha256(path.read_bytes()).hexdigest() for path in paths] == hash_before
    (output / "regression.json").write_text(
        json.dumps(
            {"scenarios": scenario, "reference_rows": reference_checks, "source_sha256": hash_before},
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print(json.dumps({key: value["summary"] for key, value in scenario.items()}, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--input-dir", type=Path, default=ROOT / "data/reference/order_invoice_reconciliation"
    )
    parser.add_argument(
        "--output-dir", type=Path, default=ROOT / "test-results/order-invoice-reconciliation/regression"
    )
    args = parser.parse_args()
    verify(args.input_dir, args.output_dir)
