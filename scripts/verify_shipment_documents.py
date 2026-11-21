"""Run the module against the local reference set and verify every report row."""

import argparse
import json
import sys
from hashlib import sha256
from itertools import takewhile
from pathlib import Path
from types import SimpleNamespace

from openpyxl import load_workbook
from openpyxl.utils.cell import range_boundaries

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.modules.shipment_documents import reporting, service

INPUTS = ("Перечень.xlsx", "Инвойс.xlsx", "Упаковочный лист.xlsx")


def compare(reference, result):
    old = load_workbook(reference, data_only=True)
    new = load_workbook(result, data_only=True)
    try:
        sheets = []
        for index, name in enumerate(old.sheetnames[:2]):
            _, from_row, _, to_row = range_boundaries(new[name].auto_filter.ref)
            previous = list(
                takewhile(lambda row: bool(row[0]), old[name].iter_rows(min_row=2, values_only=True))
            )
            current = list(new[name].iter_rows(min_row=from_row + 1, max_row=to_row, values_only=True))
            make_key = (lambda row: (row[0],)) if index == 0 else (lambda row: (row[0], row[2]))
            old_rows = {make_key(row): row for row in previous}
            new_rows = {make_key(row): row for row in current}
            assert len(old_rows) == len(previous) == len(current) == len(new_rows)
            assert old_rows.keys() == new_rows.keys()
            for key, row in old_rows.items():
                assert row == new_rows[key], (name, key, row, new_rows[key])
            assert new[name].freeze_panes == f"A{from_row + 1}"
            sheets.append(
                {
                    "sheet": name,
                    "matched": len(old_rows),
                    "rows": previous,
                    "filter": new[name].auto_filter.ref,
                    "freeze": new[name].freeze_panes,
                }
            )
        summary_sheet = new.worksheets[0]
        total_row = sheets[0]["matched"] + 8
        assert [summary_sheet.cell(total_row, col).value for col in (6, 7)] == [0, 0]
        original_summary = old.worksheets[0]
        assert [original_summary.cell(i, 2).value for i in range(12, 15)] == [
            summary_sheet.cell(total_row, col).value for col in (3, 4, 5)
        ]
        for old_row, new_offset in ((15, 1), (16, 3), (17, 4), (18, 5)):
            assert (
                original_summary.cell(old_row, 2).value == summary_sheet.cell(total_row + new_offset, 2).value
            )
        discrepancies = new.worksheets[2]
        assert old.worksheets[2]["A1"].value == discrepancies["A2"].value
        assert discrepancies.auto_filter.ref == "A1:J1" and discrepancies.freeze_panes == "A2"
        return sheets
    finally:
        old.close()
        new.close()


def verify(source, output, inputs=INPUTS):
    paths = [source / name for name in (*inputs, *reporting.FILENAMES.values())]
    fingerprints = {path.name: sha256(path.read_bytes()).hexdigest() for path in paths}
    files = [SimpleNamespace(path=p, original_name=p.name, sha256=fingerprints[p.name]) for p in paths[:3]]
    result, sections, _, _, _ = service.run(files, {"revision": 0}, output, lambda *_: None)
    assert result["verdict"] == "match"
    assert len(set(result["totals"].values())) == 1
    assert result["articles"] == len(sections["articles"])
    assert result["size_pairs"] == len(sections["sizes"])
    assert 0 < result["boxes"] <= result["packing_rows"]
    assert result["packing_errors"] == 0 and not sections["deviations"]
    comparison = {
        lang: compare(source / filename, output / filename) for lang, filename in reporting.FILENAMES.items()
    }
    assert fingerprints == {path.name: sha256(path.read_bytes()).hexdigest() for path in paths}
    (output / "regression.json").write_text(
        json.dumps(
            {"result": result, "sheets": comparison, "input_sha256": fingerprints},
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    rows = [
        "# Сверка с результатами оригинального навыка",
        "",
        (
            f"Совпадают значения, наименования и статусы всех {result['articles']} строк сводки "
            f"и {result['size_pairs']} строк по размерам в каждом языке."
        ),
        "Исходные книги и эталоны проверены по SHA-256 до и после запуска.",
        "",
        "| Артикул | Размер | Перечень | Инвойс | Упаковочный лист |",
        "| --- | --- | ---: | ---: | ---: |",
        *(
            f"| {r['article']} | — | {r['items']} | {r['invoice']} | {r['packing']} |"
            for r in sections["articles"]
        ),
        *(f"| {r['article']} | {r['size']} | {r['items']} | — | {r['packing']} |" for r in sections["sizes"]),
    ]
    (output / "regression.md").write_text("\n".join(rows) + "\n", encoding="utf-8")
    print(
        json.dumps(
            {
                k: result[k]
                for k in (
                    "verdict",
                    "totals",
                    "articles",
                    "size_pairs",
                    "packing_errors",
                    "packing_rows",
                    "boxes",
                )
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--input-dir", type=Path, default=ROOT / "data/reference/pre_shipment_check")
    parser.add_argument(
        "--output-dir", type=Path, default=ROOT / "test-results/shipment-documents/regression"
    )
    parser.add_argument("--items", default=INPUTS[0])
    parser.add_argument("--invoice", default=INPUTS[1])
    parser.add_argument("--packing", default=INPUTS[2])
    args = parser.parse_args()
    verify(args.input_dir, args.output_dir, (args.items, args.invoice, args.packing))
