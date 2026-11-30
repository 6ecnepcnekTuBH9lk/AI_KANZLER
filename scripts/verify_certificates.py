"""Run local certificate acceptance against the 19 November 2026 Skill export."""

import argparse
import json
import sys
from collections import Counter
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile

from lxml import etree
from openpyxl import load_workbook

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from app.modules.certificates import importers, reporting, service
from app.modules.certificates.matching import CONFIRMED, LIMITED, STRONG, check, prepare
from app.modules.certificates.normalization import codes, number_key

INPUTS = ("Заказы.xlsx", "!реестр сертификатов (1).xlsx", "Заказы_с_сертификатами_2026-11-19.xlsx")
REF_GROUPS = ("supporting_refs", "review_candidate_refs", "rejected_refs")


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def validate_package(source, target, rows):
    tag, parse = reporting.tag, reporting.parse
    with ZipFile(source) as original, ZipFile(target) as result:
        assert result.testzip() is None
        allowed = {
            "[Content_Types].xml",
            "xl/workbook.xml",
            "xl/_rels/workbook.xml.rels",
            "xl/styles.xml",
            "xl/worksheets/sheet1.xml",
        }
        assert len(set(result.namelist()) - set(original.namelist())) == 1
        for name in original.namelist():
            if name not in allowed:
                assert original.read(name) == result.read(name), name
        for name, appendable in (
            ("xl/styles.xml", {"fonts", "fills", "cellXfs"}),
            ("xl/workbook.xml", {"sheets"}),
        ):
            before, after = (parse(package.read(name)) for package in (original, result))
            assert tuple(node.tag for node in before) == tuple(node.tag for node in after)
            for prior, current in zip(before, after, strict=True):
                if etree.QName(prior).localname in appendable:
                    assert len(current) >= len(prior)
                    assert [etree.tostring(node) for node in prior] == [
                        etree.tostring(node) for node in current[: len(prior)]
                    ]
                else:
                    assert etree.tostring(prior) == etree.tostring(current)
        sheet = "xl/worksheets/sheet1.xml"
        old, new = parse(original.read(sheet)), parse(result.read(sheet))
        old_data, new_data = old.find(tag("sheetData")), new.find(tag("sheetData"))
        assert [r.attrib for r in old_data] == [r.attrib for r in new_data]
        assert [etree.tostring(x) for x in old if x is not old_data] == [
            etree.tostring(x) for x in new if x is not new_data
        ]
        targets = {r["coordinate"] for r in rows}
        old_cells = {c.get("r"): c for c in old_data.iter(tag("c"))}
        new_cells = {c.get("r"): c for c in new_data.iter(tag("c"))}
        assert set(old_cells) - targets == set(new_cells) - targets
        assert all(
            etree.tostring(c) == etree.tostring(new_cells[key])
            for key, c in old_cells.items()
            if key not in targets
        )
        old_formulas = {
            key: etree.tostring(c.find(tag("f")))
            for key, c in old_cells.items()
            if c.find(tag("f")) is not None
        }
        new_formulas = {
            key: etree.tostring(c.find(tag("f")))
            for key, c in new_cells.items()
            if c.find(tag("f")) is not None
        }
        assert old_formulas == new_formulas
        return len(old_cells) - len(set(old_cells) & targets), len(old_formulas)


def cell_text(value):
    return str(value if value is not None else "—").replace("|", "\\|").replace("\n", " ")


def verify_written_number(row, registry):
    """Check the actual write against raw registry records, date basis and alternative evidence."""
    evidence = [candidate for candidate in row["candidates"] if candidate["disposition"] == "SUPPORTING"]
    assert evidence and row["status"] in {CONFIRMED, LIMITED} and not row["locked"]
    assert row["shipment_source"] in {"actual_date", "supplier_date", "commercial_date"}
    day = row[row["shipment_source"]]
    for candidate in evidence:
        record = registry[candidate["sheet"], candidate["row"]]
        assert record["number"] == row["final"] and record["issued"] <= day <= record["expires"]
        criteria = candidate["criteria"]
        assert all(entry["verdict"] != "CONFLICT" for entry in criteria.values())
        assert all(criteria[key]["verdict"] in STRONG for key in ("supplier", "brand", "product", "knit"))
        if criteria["code"]["verdict"] in {"MATCH", "COMPATIBLE"}:
            actual, invalid = codes(row.get("code"))
            prefixes, _ = codes(record.get("code"))
            assert (
                not invalid and actual and all(any(value.startswith(p) for p in prefixes) for value in actual)
            )
        if row["action"] == "Исправлен":
            assert criteria["code"]["verdict"] in STRONG and criteria["shell"]["verdict"] in STRONG
    if row["action"] == "Исправлен":
        for candidate in row["candidates"]:
            if number_key(candidate["number"]) == number_key(row["initial"]):
                assert candidate["disposition"] == "REJECTED" and candidate["conflicts"]


def write_delta(output_dir, baseline, result, comparisons):
    before = {(row["sheet"], row["row"]): row for row in baseline["rows"]}
    transitions = Counter()
    recovered_refs = recovered_support = recovered_actions = resolved_limited = 0
    missing = []
    priority = {6, 87, 88, 90, 91, 92, 123, 124, 125, 155, 156}
    lines = ["# Регрессия сертификатов. Вторая итерация", "", "| Метрика | До | После |", "|---|---:|---:|"]
    for key, label in reporting.COUNTERS.items():
        lines.append(f"| {label} | {baseline['counts'][key]} | {result['counts'][key]} |")
    full_before = sum(row["actual_status"] == CONFIRMED for row in baseline["rows"])
    full_after = sum(row["actual_status"] == CONFIRMED for row in comparisons)
    lines.append(f"| Подтверждено полностью | {full_before} | {full_after} |")
    for key, label in (
        ("number", "номеру"),
        ("action", "действию"),
        ("status", "статусу"),
        ("registry_refs", "подтверждающим ссылкам"),
    ):
        lines.append(f"| Совпадение по {label} | {baseline['matches'][key]} | {result['matches'][key]} |")
    cases = []
    for row in comparisons:
        old = before[(row["sheet"], row["row"])]
        row["before"] = {
            key: old[key]
            for key in ("actual_number", "actual_action", "actual_status", "actual_refs", "actual_reason")
        }
        all_refs = {str(ref["row"]) for key in REF_GROUPS for ref in row[key]}
        if old["expected_refs"] and not old["actual_refs"]:
            recovered_refs += bool(set(old["expected_refs"]) & all_refs)
            recovered_support += bool(
                set(old["expected_refs"]) & {str(ref["row"]) for ref in row["supporting_refs"]}
            )
        recovered_actions += (
            old["expected_action"] == "Подтверждён существующий"
            and old["actual_action"] != old["expected_action"] == row["actual_action"]
        )
        resolved_limited += (
            old["expected_status"] == CONFIRMED
            and old["actual_status"] == LIMITED
            and row["actual_status"] == CONFIRMED
        )
        transitions[old["actual_status"], row["actual_status"]] += 1
        if (
            row["row"] in priority
            or old["actual_number"] != row["actual_number"]
            or not row["matches"]["number"]
        ):
            cases.append(row)
        if old["expected_refs"] and not all_refs.intersection(old["expected_refs"]):
            missing.append(f"{row['sheet']}!{row['row']}")
    lines.extend(
        [
            "",
            f"Из прежних 205 случаев без ссылки восстановлено пересечение с реестром в {recovered_refs}, из них подтверждающая ссылка появилась в {recovered_support}.",
            f"Восстановлено {recovered_actions} из 62 подтверждений существующего номера. Из 101 прежнего понижения до ограниченного статуса {resolved_limited} стали полными подтверждениями.",
            f"Строк без пересечения с указанными Skill записями: {len(missing)}.",
            "",
            "## Переходы статусов",
            "",
            "| До | После | Строк |",
            "|---|---|---:|",
        ]
    )
    lines.extend(f"| {old} | {new} | {cnt} |" for (old, new), cnt in transitions.most_common())
    lines.extend(
        [
            "",
            "## Приоритетные строки и изменения номеров",
            "",
            "| Строка | Номер и статус до | Номер и статус после | Эталон | Основание после |",
            "|---|---|---|---|---|",
        ]
    )
    for row in cases:
        old = row["before"]
        values = (
            f"{row['sheet']}:{row['row']}",
            f"{cell_text(old['actual_number'])} / {old['actual_status']} / {old['actual_action']}",
            f"{cell_text(row['actual_number'])} / {row['actual_status']} / {row['actual_action']}",
            f"{cell_text(row['expected_number'])} / {row['expected_status']} / {row['expected_action']}",
            row["actual_reason"],
        )
        lines.append("| " + " | ".join(map(cell_text, values)) + " |")
    (output_dir / "regression_delta.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    (output_dir / "regression_after.json").write_text(
        json.dumps({**result, "rows": comparisons}, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--input-dir", type=Path, default=ROOT / "data/reference/certificates")
    parser.add_argument("--output-dir", type=Path, default=ROOT / "test-results/certificates-fix")
    parser.add_argument("--baseline", type=Path)
    args = parser.parse_args()
    source, registry_path, reference = [args.input_dir / name for name in INPUTS]
    for p in (source, registry_path, reference):
        if not p.is_file():
            parser.error(f"Файл не найден: {p}")
    hashes = {p.name: digest(p) for p in (source, registry_path, reference)}
    baseline = json.loads(args.baseline.read_text(encoding="utf-8")) if args.baseline else None
    if baseline:
        assert baseline["input_hashes"] == hashes
        assert args.baseline.resolve().parent != args.output_dir.resolve()
    args.output_dir.mkdir(parents=True, exist_ok=True)
    files = [SimpleNamespace(path=p) for p in (source, registry_path)]
    summary, sections, target, *_ = service.run(files, {}, args.output_dir, lambda *_: None)
    rows = sections["items"]
    assert len(rows) == 385
    untouched, formulas = validate_package(source, target, rows)
    registry = {(r["sheet"], r["row"]): prepare(r) for r in importers.read(registry_path, "registry")}
    expected = load_workbook(reference, read_only=True, data_only=True)
    audit = expected[reporting.SHEET]
    expected_audit = {r[0]: r for r in audit.iter_rows(min_row=11, max_col=15, values_only=True)}
    expected_numbers = dict(
        enumerate(
            (r[0] for r in expected["SS27"].iter_rows(min_row=3, min_col=6, max_col=6, values_only=True)), 3
        )
    )
    obtained = load_workbook(target, read_only=True, data_only=True)
    obtained_numbers = dict(
        enumerate(
            (r[0] for r in obtained["SS27"].iter_rows(min_row=3, min_col=6, max_col=6, values_only=True)), 3
        )
    )
    assert obtained[reporting.SHEET].title == reporting.SHEET
    obtained_audit = {
        (r[0], r[1]): r[11]
        for r in obtained[reporting.SHEET].iter_rows(min_row=12, max_col=12, values_only=True)
    }
    assert len(expected_audit) == 385
    different, comparisons, basis = [], [], Counter()
    for row in rows:
        idx = row["row"]
        e = expected_audit[idx]
        assert e[1] == row["article"]
        assert expected_numbers[idx] == e[6] or (expected_numbers[idx] is None and e[6] == "")
        assert obtained_numbers[idx] == row["final"]
        assert (obtained_audit[row["sheet"], idx] or "") == reporting.audit_refs(row)
        if row["action"] in ("Добавлен", "Исправлен", "Подтверждён существующий"):
            sources = [registry[(ref["sheet"], ref["row"])] for ref in row["registry_rows"]]
            assert sources and all(check(prepare(row), record)["eligible"] for record in sources)
            if row["action"] != "Подтверждён существующий":
                verify_written_number(row, registry)
        else:
            assert row["initial"] == row["final"]
        expected_refs = {part.strip() for part in str(e[10] or "").split(",") if part.strip()}
        got_refs = {str(ref["row"]) for ref in row["registry_rows"]}
        fields = {
            "number": expected_numbers[idx] == row["final"],
            "status": e[7] == row["status"],
            "action": e[8] == row["action"],
            "reason_text": e[9] == row["reason"],
            "registry_refs": expected_refs == got_refs,
        }
        basis.update(key for key, equal in fields.items() if equal)
        rules = row["conflicts"] or row["missing"] or ["единственность и независимость подтверждений"]
        item = {
            "sheet": row["sheet"],
            "row": idx,
            "article": row["article"],
            "expected_number": expected_numbers[idx],
            "actual_number": row["final"],
            "expected_status": e[7],
            "actual_status": row["status"],
            "expected_action": e[8],
            "actual_action": row["action"],
            "expected_reason": e[9],
            "actual_reason": row["reason"],
            "expected_refs": sorted(expected_refs),
            "actual_refs": row["registry_rows"],
            "rule_to_review": ", ".join(rules),
            "matches": fields,
        }
        comparisons.append(item)
        if baseline:
            item.update({key: row[key] for key in REF_GROUPS})
            item["input"] = {
                key: value
                for key, value in row.items()
                if key
                not in {
                    *REF_GROUPS,
                    "candidates",
                    "registry_rows",
                    "alternatives",
                    "status",
                    "action",
                    "reason",
                }
            }
            item["candidates"] = row["candidates"]
            candidates = {(c["sheet"], c["row"]) for c in row["candidates"]}
            refs = [(ref["sheet"], ref["row"]) for key in REF_GROUPS for ref in row[key]]
            assert len(refs) == len(candidates) and set(refs) == candidates <= registry.keys()
        if not all(fields[key] for key in ("number", "status", "action", "registry_refs")):
            different.append(item)
    expected.close()
    obtained.close()
    assert hashes == {p.name: digest(p) for p in (source, registry_path, reference)}
    result = {
        "counts": summary["counts"],
        "matches": dict(basis),
        "significant_differences": len(different),
        "untouched_cells": untouched,
        "unchanged_formulas": formulas,
        "input_hashes": hashes,
    }
    lines = [
        "# Сверка сертификатов с эталоном от 19.11.2026",
        "",
        "Все 385 строк сопоставлены по исходной строке и артикулу. Проверены фактические значения F, статусы, действия, основания и номера строк реестра.",
        f"Сохранены {formulas} формул и {untouched} исходных ячеек вне целевого столбца.",
        "",
        f"Совпадения: номер {basis['number']}, статус {basis['status']}, действие {basis['action']}, ссылки на строки {basis['registry_refs']}.",
        "Текст оснований формируется независимо. Оба основания доступны построчно в JSON.",
        "",
        "| Лист:строка | Артикул | Номер в эталоне | Номер модуля | Статус и действие в эталоне | Статус и действие модуля | Основание модуля | Правило для проверки |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for r in different:
        values = (
            f"{r['sheet']}:{r['row']}",
            r["article"],
            r["expected_number"],
            r["actual_number"],
            f"{r['expected_status']} / {r['expected_action']}",
            f"{r['actual_status']} / {r['actual_action']}",
            r["actual_reason"],
            r["rule_to_review"],
        )
        lines.append("| " + " | ".join(map(cell_text, values)) + " |")
    (args.output_dir / "regression.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    if baseline:
        write_delta(args.output_dir, baseline, result, comparisons)
    else:
        (args.output_dir / "regression.json").write_text(
            json.dumps({**result, "rows": comparisons}, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
