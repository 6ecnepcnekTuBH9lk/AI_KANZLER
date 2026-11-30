"""Replay the supplied three workbooks and compare business fields against the Skill export."""

import argparse
import json
import sys
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile

from openpyxl import load_workbook

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from app.modules.shipment_schedule import importers, service
from app.shared.export_names import report_day

NAMES = (
    "График отгрузок.xlsx",
    "Заказ поставщику.xlsx",
    "Список поставщиков.xlsx",
    "График отгрузок 20／08／2026.xlsx",
)


def verify(input_dir, output_dir):
    case = json.loads((input_dir / "regression-case.json").read_text(encoding="utf-8-sig"))
    paths = [input_dir / name for name in NAMES]
    hashes = [sha256(path.read_bytes()).hexdigest() for path in paths]
    files = [
        SimpleNamespace(path=path, original_name=path.name, module=service.MODULE, sha256=digest)
        for path, digest in zip(paths[:3], hashes[:3], strict=True)
    ]
    options = {
        "stage": "final",
        "hashes": hashes[:3],
        "supplier": case["supplier"],
        "decisions": {"selected": case["selected"], "destination": case["destination"]},
        "date": report_day().isoformat(),
    }
    result, sections, output, _, _ = service.run(files, options, output_dir, lambda *_: None)
    assert result["counts"] == case["counts"]
    assert result["quantity_added"] == case["quantity_added"]
    assert result["amounts_added"] == case["amounts_added"]
    assert [sha256(p.read_bytes()).hexdigest() for p in paths] == hashes
    with ZipFile(paths[0]) as original, ZipFile(output) as updated:
        for name in original.namelist():
            if name not in {"xl/calcChain.xml", "xl/workbook.xml", "xl/worksheets/sheet1.xml"}:
                assert original.read(name) == updated.read(name), name
        assert updated.testzip() is None
    source = load_workbook(paths[0], data_only=False)
    expected = load_workbook(paths[3], data_only=True)
    expected_formulas = load_workbook(paths[3], data_only=False)
    actual = load_workbook(output, data_only=True)
    actual_formulas = load_workbook(output, data_only=False)
    sheet = result["destination"]
    changes = []
    try:
        index = 0
        for row in sections["items"]:
            if row["action"] != "add":
                continue
            index += 1
            initial_position = case["first_skill_row"] + index - 1
            position = row["schedule_row"]
            assert position == initial_position, row["article"]
            a, e = actual[sheet], expected[sheet]
            fields = []
            table = importers.find_table(a, "schedule")
            for name in row["fields"]:
                column = table[2][name][0]
                expected_value, actual_value = (
                    e.cell(initial_position, column).value,
                    a.cell(position, column).value,
                )
                if isinstance(expected_value, int | float) and isinstance(actual_value, int | float):
                    assert abs(Decimal(str(expected_value)) - Decimal(str(actual_value))) < Decimal(
                        "0.000001"
                    ), name
                else:
                    assert expected_value == actual_value, (
                        row["article"],
                        name,
                        expected_value,
                        actual_value,
                    )
                fields.append(name)
            amounts_col = table[2]["amount_USD"][0]
            changes.append(
                {
                    "article": row["article"],
                    "skill_row": initial_position,
                    "new_row": position,
                    "collection": row["collection"],
                    "supplier": row["supplier"],
                    "quantity": row["values"]["quantity"],
                    "sizes": row["values"]["sizes"],
                    "price": row["price"],
                    "total": row["values"]["amount_USD"],
                    "date": row["values"]["shipment_date"],
                    "matched_fields": fields,
                    "skill_formula": expected_formulas[sheet].cell(initial_position, amounts_col).value,
                    "new_formula": actual_formulas[sheet].cell(position, amounts_col).value,
                }
            )
        assert source[sheet].freeze_panes == actual[sheet].freeze_panes == "A3"
        assert actual[sheet].auto_filter.ref == case["autofilter"]
        assert str(source[sheet].page_setup) == str(actual[sheet].page_setup)
        assert str(source[sheet].page_margins) == str(actual[sheet].page_margins)
        assert str(source[sheet].merged_cells) == str(actual[sheet].merged_cells)
        preserved_formulas = {
            c.coordinate: c.value for cells in source[sheet] for c in cells if c.data_type == "f"
        }
        assert all(
            actual_formulas[sheet][address].value == formula
            for address, formula in preserved_formulas.items()
        )
        baseline = {
            "auto_filter": expected[sheet].auto_filter.ref,
            "freeze_panes": expected[sheet].freeze_panes,
        }
    finally:
        for workbook in (source, expected, expected_formulas, actual, actual_formulas):
            workbook.close()
    report = {
        "output": output.name,
        "result": result,
        "skill_structure": baseline,
        "preserved_formulas": len(preserved_formulas),
        "rows": changes,
        "source_hashes": dict(zip(NAMES, hashes, strict=True)),
    }
    (output_dir / "regression.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    lines = [
        "# Сверка графика отгрузок с результатом Skill",
        "",
        f"Все товарные поля совпали по {len(changes)} позициям. Суммы сопоставлены с учётом точности Excel.",
        "",
        "| Артикул | Строка Skill / модуль | Коллекция | Сетка | Штук | Цена USD | Сумма USD | Дата | Формула Skill / модуль |",
        "| --- | --- | --- | --- | ---: | ---: | ---: | --- | --- |",
    ]
    for row in changes:
        lines.append(
            "| {article} | {skill_row} / {new_row} | {collection} | {sizes} | {quantity} | {price} | {total} | {date} | `{skill_formula}` / `{new_formula}` |".format(
                **row
            )
        )
    lines.extend(
        [
            "",
            (
                f"Сохранены все {len(preserved_formulas)} исходных формул. "
                f"Фильтр расширен до {case['autofilter']}, закрепление A3 и печать сохранены."
            ),
        ]
    )
    (output_dir / "regression.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(json.dumps({k: v for k, v in report.items() if k != "rows"}, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--input-dir", type=Path, default=ROOT / "data/reference/shipment_schedule")
    parser.add_argument("--output-dir", type=Path, default=ROOT / "test-results/shipment-schedule/regression")
    args = parser.parse_args()
    verify(args.input_dir, args.output_dir)
