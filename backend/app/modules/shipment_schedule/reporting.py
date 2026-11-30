"""Apply a checked transfer to the original OOXML package without shifting existing rows."""

import posixpath
import re
from copy import deepcopy
from datetime import date, datetime
from zipfile import ZipFile

from app.core.exceptions import InputError, IntegrityError
from app.modules.shipment_schedule.importers import DATES, number, open_book
from app.modules.shipment_schedule.review import amount
from lxml import etree
from openpyxl.formula.translate import Translator, TranslatorError
from openpyxl.utils.cell import absolute_coordinate, get_column_letter, range_boundaries
from openpyxl.utils.datetime import to_excel

NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"


def tag(name):
    return f"{{{NS}}}{name}"


def parse(content):
    return etree.fromstring(content, parser=etree.XMLParser(resolve_entities=False, no_network=True))


def serialize(node):
    return etree.tostring(node, encoding="UTF-8", xml_declaration=True, standalone=True)


def relationship_path(relationship, base):
    target = relationship.get("Target")
    return target.lstrip("/") if target.startswith("/") else posixpath.normpath(posixpath.join(base, target))


def extend_range(value, last, new_last):
    left, first, right, end = range_boundaries(value)
    if first is None or end is None or first > last or end < last or end >= new_last:
        return value
    return f"{get_column_letter(left)}{first}:{get_column_letter(right)}{new_last}"


def fill_cell(cell, value):
    for child in list(cell):
        if child.tag in {tag("v"), tag("is")}:
            cell.remove(child)
    if type(value) in (int, float):
        cell.set("t", "n")
        etree.SubElement(cell, tag("v")).text = str(value)
    else:
        cell.set("t", "inlineStr")
        etree.SubElement(etree.SubElement(cell, tag("is")), tag("t"), {XML_SPACE: "preserve"}).text = str(
            value
        )


def actual_cell(cell):
    return any(cell.find(tag(field)) is not None for field in ("f", "v", "is"))


def formula_into(cell, expression, destination):
    if not isinstance(expression, str) or "#REF!" in expression:
        raise InputError(f"Невозможно безопасно продолжить формулу {destination}.")
    cell.set("t", "n")
    etree.SubElement(cell, tag("f")).text = expression[1:]


def translated_formula(cell, coordinate):
    if not isinstance(cell.value, str) or cell.data_type != "f":
        raise InputError(f"В {coordinate} нет подтверждённой формулы шаблона.")
    try:
        return Translator(cell.value, origin=cell.coordinate).translate_formula(coordinate)
    except (TypeError, TranslatorError) as exc:
        raise InputError(f"Не удалось продолжить формулу {cell.coordinate}.") from exc


def quantity_price_formula(expression, quantity, price, row):
    normalized = re.sub(r"[\s$]", "", expression).upper()
    q, p = f"{quantity}{row}", f"{price}{row}"
    return normalized in {f"={q}*{p}", f"={p}*{q}", f"=ROUND({q}*{p},2)", f"=ROUND({p}*{q},2)"}


def fit_date_columns(xml, mapping):
    """Keep transferred dates readable while preserving surrounding column definitions."""
    date_columns = sorted(mapping[field] for field in DATES & mapping.keys())
    if not date_columns:
        return
    minimum = 13
    settings = xml.find(tag("sheetFormatPr"))
    default = float(settings.get("defaultColWidth", "8.43")) if settings is not None else 8.43
    columns = xml.find(tag("cols"))
    for index in date_columns:
        existing = (
            next(
                (node for node in columns if int(node.get("min")) <= index <= int(node.get("max"))),
                None,
            )
            if columns is not None
            else None
        )
        width = float(existing.get("width", default)) if existing is not None else default
        if width >= minimum or (existing is not None and existing.get("hidden") in {"1", "true"}):
            continue
        if columns is None:
            columns = etree.Element(tag("cols"))
            xml.insert(xml.index(xml.find(tag("sheetData"))), columns)
        updated = deepcopy(existing) if existing is not None else etree.Element(tag("col"))
        for key, value in {"min": index, "max": index, "width": minimum, "customWidth": 1}.items():
            updated.set(key, str(value))
        if existing is not None:
            first, last = int(existing.get("min")), int(existing.get("max"))
            for beginning, end in ((first, index - 1), (index + 1, last)):
                if beginning <= end:
                    part = deepcopy(existing)
                    part.set("min", str(beginning))
                    part.set("max", str(end))
                    columns.append(part)
            columns.remove(existing)
        columns.append(updated)
    if columns is not None:
        columns[:] = sorted(columns, key=lambda node: int(node.get("min")))


def prepare_patch(source, plan):
    destination = plan["destination"]
    table = plan["table"]
    if table is None or not table["records"]:
        raise InputError("Для переноса нужна хотя бы одна товарная строка графика как образец оформления.")
    mapping = table["columns"]
    last = table["records"][-1]["row"]
    insertions = [r for r in plan["rows"] if r["action"] == "add"]
    length = len(insertions)
    new_last = last + length
    changes = {}
    expected = {}
    assigned = {}
    new_formulas = []
    with ZipFile(source) as original, open_book(source, data_only=False) as workbook:
        workbook_xml = parse(original.read("xl/workbook.xml"))
        relations = parse(original.read("xl/_rels/workbook.xml.rels"))
        entry = next(s for s in workbook_xml.find(tag("sheets")) if s.get("name") == destination)
        relationship = next(r for r in relations if r.get("Id") == entry.get(f"{{{REL}}}id"))
        sheet_part = relationship_path(relationship, "xl")
        xml = parse(original.read(sheet_part))
        sheet = workbook[destination]
        data = xml.find(tag("sheetData"))
        rows = {int(row.get("r")): row for row in data}
        template = rows[last]
        template_cells = {re.match(r"[A-Z]+", c.get("r"))[0]: c for c in template if c.tag == tag("c")}
        if length and any(sheet.row_dimensions[r].hidden for r in rows if last < r <= new_last):
            raise InputError("После товарной таблицы есть скрытая строка. Проверьте область добавления.")
        if length and any(area.min_row <= new_last and area.max_row > last for area in sheet.merged_cells):
            raise InputError(
                "Область добавления пересекает объединённые ячейки. Подготовьте свободные строки."
            )
        if length and any(area for area in sheet.tables.values() if range_boundaries(area.ref)[3] >= last):
            raise InputError(
                "Товарная область оформлена структурированной таблицей Excel. Безопасное расширение не поддерживается."
            )

        for row in plan["rows"]:
            if row["action"] != "update":
                continue
            row_number = row["target"]
            dest = rows[row_number]
            cells = {cell.get("r"): cell for cell in dest if cell.tag == tag("c")}
            editable = set(row["fields"])
            previous = next(c["values"] for c in row["candidates"] if c["row"] == row_number)
            values = previous | row["fields"]
            for field in (key for key in editable if key.startswith("amount")):
                qty, price = number(values.get("quantity")), number(values.get("price" + field[6:]))
                total = number(values[field])
                if qty is None or price is None or total != amount(qty, price):
                    raise InputError(
                        f"Строка {row_number}: выбранная сумма не соответствует итоговым количеству и цене."
                    )
            for field in editable:
                if field != "quantity" and not field.startswith("price"):
                    continue
                amount_fields = [
                    name
                    for name in mapping
                    if name.startswith("amount") and (field == "quantity" or name[6:] == field[5:])
                ]
                for amount_field in amount_fields:
                    old_amount = sheet.cell(row_number, mapping[amount_field])
                    if (
                        old_amount.value is not None
                        and old_amount.data_type != "f"
                        and amount_field not in editable
                    ):
                        raise InputError(
                            f"Строка {row_number}: выберите обновление фиксированной суммы вместе с количеством или ценой."
                        )
            write_fields(sheet, dest, cells, row_number, row["fields"], mapping, workbook.epoch, expected)
            assigned[row["id"]] = row_number

        for row_number, record in enumerate(insertions, last + 1):
            row = rows.get(row_number)
            if row is None:
                row = etree.Element(tag("row"), r=str(row_number))
                data.append(row)
            cells = {cell.get("r"): cell for cell in row if cell.tag == tag("c")}
            if any(actual_cell(c) and c.find(tag("f")) is None for c in cells.values()):
                raise InputError(
                    f"Строка {row_number} после товарной таблицы содержит служебные данные. Подготовьте свободную непрерывную область."
                )
            for coordinate, cell in cells.items():
                if cell.find(tag("f")) is None:
                    continue
                column = re.match(r"[A-Z]+", coordinate)[0]
                original_formula = sheet[coordinate]
                if original_formula.value != translated_formula(sheet[f"{column}{last}"], coordinate):
                    raise InputError(
                        f"Ячейка {coordinate} содержит служебную формулу. Подготовьте область переноса."
                    )
            for prop in ("ht", "customHeight", "s", "customFormat"):
                if prop in template.attrib:
                    row.set(prop, template.get(prop))
            for column, cell_template in template_cells.items():
                coord = f"{column}{row_number}"
                cell = cells.get(coord)
                if cell is None:
                    cell = cells[coord] = etree.SubElement(row, tag("c"), r=coord)
                if cell.find(tag("f")) is None and "s" in cell_template.attrib:
                    cell.set("s", cell_template.get("s"))
            fields = dict(record["fields"])
            money = record["currency"]
            total_field = f"amount_{money}" if f"amount_{money}" in fields else "amount"
            for column, cell_template in template_cells.items():
                coord = f"{column}{row_number}"
                cell = cells[coord]
                field = next((k for k, c in plan["mapping"].items() if c == column), None)
                old_formula = sheet[cell_template.get("r")]
                if cell.find(tag("f")) is not None or old_formula.data_type != "f":
                    continue
                if field == total_field and field in fields:
                    price = plan["mapping"].get(f"price_{money}") or plan["mapping"].get("price")
                    quantity = plan["mapping"]["quantity"]
                    translated = translated_formula(old_formula, coord)
                    if not quantity_price_formula(translated, quantity, price, row_number):
                        other_amounts = [
                            f"{c}{row_number}"
                            for name, c in plan["mapping"].items()
                            if name.startswith("amount_") and name != field
                        ]
                        normalized = re.sub(r"[\s$]", "", translated).upper()
                        if not any(
                            re.fullmatch(rf"={reference}[/*]\d+(?:\.\d+)?", normalized)
                            for reference in other_amounts
                        ):
                            raise InputError(f"В {coord} нельзя безопасно продолжить формулу стоимости.")
                    formula_into(cell, f"=ROUND({quantity}{row_number}*{price}{row_number},2)", coord)
                    etree.SubElement(cell, tag("v")).text = str(fields.pop(field))
                elif field not in fields:
                    translated = translated_formula(old_formula, coord)
                    if field and field.startswith("amount"):
                        price_column = plan["mapping"].get("price" + field[6:])
                        quantity = plan["mapping"]["quantity"]
                        if not quantity_price_formula(translated, quantity, price_column, row_number):
                            continue
                    formula_into(cell, translated, coord)
                if cell.find(tag("f")) is not None:
                    new_formulas.append(coord)
                    expected[coord] = "=" + cell.find(tag("f")).text
            write_fields(
                sheet, row, cells, row_number, fields, mapping, workbook.epoch, expected, template_row=last
            )
            assigned[record["id"]] = row_number
        if length:
            data[:] = sorted(data, key=lambda node: int(node.get("r")))
            worksheet_filter = xml.find(tag("autoFilter"))
            old_filter = worksheet_filter.get("ref") if worksheet_filter is not None else None
            for node in xml.iter():
                if node.tag in {tag("autoFilter"), tag("sortState"), tag("sortCondition")} and node.get(
                    "ref"
                ):
                    node.set("ref", extend_range(node.get("ref"), last, new_last))
                if node.tag in {tag("conditionalFormatting"), tag("dataValidation")} and node.get("sqref"):
                    node.set(
                        "sqref",
                        " ".join(extend_range(ref, last, new_last) for ref in node.get("sqref").split()),
                    )
            if old_filter and worksheet_filter.get("ref") != old_filter:
                ordinal = str(list(workbook_xml.find(tag("sheets"))).index(entry))
                for defined in workbook_xml.iter(tag("definedName")):
                    if (
                        defined.get("name") == "_xlnm._FilterDatabase"
                        and defined.get("localSheetId") == ordinal
                    ):
                        prefix, separator, reference = (defined.text or "").rpartition("!")
                        if separator and reference.replace("$", "") == old_filter:
                            defined.text = f"{prefix}!{absolute_coordinate(worksheet_filter.get('ref'))}"
                            changes["xl/workbook.xml"] = serialize(workbook_xml)
            dim = xml.find(tag("dimension"))
            if dim is not None:
                left, first, right, end = range_boundaries(dim.get("ref"))
                dim.set(
                    "ref", f"{get_column_letter(left)}{first}:{get_column_letter(right)}{max(end, new_last)}"
                )
        if new_formulas:
            chain = next((rel for rel in relations if rel.get("Type", "").endswith("/calcChain")), None)
            if chain is not None:
                chain_part = relationship_path(chain, "xl")
                cxml = parse(original.read(chain_part))
                for coordinate in new_formulas:
                    etree.SubElement(cxml, tag("c"), r=coordinate, i=entry.get("sheetId"))
                changes[chain_part] = serialize(cxml)
        if expected:
            calc = workbook_xml.find(tag("calcPr"))
            if calc is not None and calc.get("fullCalcOnLoad") != "1":
                calc.set("fullCalcOnLoad", "1")
                changes["xl/workbook.xml"] = serialize(workbook_xml)
        if expected:
            fit_date_columns(xml, mapping)
        changes[sheet_part] = serialize(xml)
    return changes, expected, assigned, sheet_part


def write_fields(sheet, row, cells, number, fields, mapping, epoch, expected, template_row=None):
    for field, value in fields.items():
        column = mapping[field]
        coord = f"{get_column_letter(column)}{number}"
        if coord not in cells:
            cells[coord] = etree.SubElement(row, tag("c"), r=coord)
        cell = cells[coord]
        if cell.find(tag("f")) is not None:
            raise InputError(
                f"Ячейка {coord} уже содержит формулу. Измените выбор полей или область добавления."
            )
        if any(coord in area for area in sheet.merged_cells):
            raise InputError(f"Ячейка {coord} принадлежит объединённой области.")
        expected[coord] = value
        if field in DATES:
            if not sheet.cell(template_row or number, column).is_date and not any(
                sheet.cell(i, column).is_date for i in range(max(1, number - 12), number)
            ):
                raise InputError(f"Для даты {coord} в графике не найден формат даты.")
            if not sheet.cell(template_row or number, column).is_date:
                sample = next(
                    sheet.cell(i, column)
                    for i in range(max(1, number - 12), number)
                    if sheet.cell(i, column).is_date
                )
                cell.set("s", str(sample.style_id))
            value = to_excel(date.fromisoformat(value), epoch)
        fill_cell(cell, value)
    row[:] = sorted(row, key=lambda cell: (len(re.match(r"[A-Z]+", cell.get("r"))[0]), cell.get("r")))


def export(source, target, plan):
    changes, expected, assigned, sheet_part = prepare_patch(source, plan)
    try:
        with ZipFile(source) as original, ZipFile(target, "w") as final:
            for info in original.infolist():
                final.writestr(info, changes.get(info.filename, original.read(info)))
        verify(source, target, changes, expected, sheet_part, plan)
    except Exception:
        target.unlink(missing_ok=True)
        raise
    return assigned


def verify(source, target, changes, expected, sheet_part, plan):
    with ZipFile(source) as original, ZipFile(target) as final:
        if final.testzip() or original.namelist() != final.namelist():
            raise IntegrityError("Результат содержит повреждённые или отсутствующие части XLSX.")
        for name in original.namelist():
            if name not in changes and original.read(name) != final.read(name):
                raise IntegrityError(f"Изменилась исходная часть XLSX: {name}.")
        old = parse(original.read(sheet_part))
        new = parse(final.read(sheet_part))
        got = {c.get("r"): c for c in new.iter(tag("c"))}
        for cell in old.iter(tag("c")):
            coordinate = cell.get("r")
            if (
                actual_cell(cell)
                and coordinate not in expected
                and etree.tostring(cell) != etree.tostring(got[coordinate])
            ):
                raise IntegrityError(f"Исходная ячейка {coordinate} изменилась вне решения пользователя.")
        if expected:
            fit_date_columns(old, plan["table"]["columns"])
        for key in (
            "sheetViews",
            "mergeCells",
            "printOptions",
            "pageMargins",
            "pageSetup",
            "headerFooter",
            "cols",
        ):
            if [etree.tostring(n) for n in old.findall(tag(key))] != [
                etree.tostring(n) for n in new.findall(tag(key))
            ]:
                raise IntegrityError(f"Не сохранён исходный элемент структуры {key}.")
    with open_book(target, data_only=False) as workbook:
        destination = plan["destination"]
        for coordinate, value in expected.items():
            current = workbook[destination][coordinate].value
            if isinstance(current, datetime):
                current = current.date().isoformat()
            if current != value:
                raise IntegrityError(f"Не удалось проверить итоговое значение {coordinate}.")
