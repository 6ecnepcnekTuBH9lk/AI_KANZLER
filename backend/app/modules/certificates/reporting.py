"""Append the audit sheet and patch only certificate cells in the original package."""

import posixpath
from collections import defaultdict
from copy import deepcopy
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from app.core.exceptions import IntegrityError
from app.modules.certificates.matching import CONFLICT, MISSING, REVIEW
from app.shared.excel_styles import BLACK, ERROR, HEADER, SUCCESS, WARNING
from lxml import etree
from openpyxl.utils.cell import column_index_from_string, coordinate_from_string, get_column_letter

SHEET = "Проверка сертификатов"
NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"


def tag(name):
    return f"{{{NS}}}{name}"


def element(parent, local_name, **attrs):
    return etree.SubElement(parent, f"{{{etree.QName(parent).namespace}}}{local_name}", **attrs)


def parse(data):
    return etree.fromstring(data, parser=etree.XMLParser(resolve_entities=False, no_network=True))


def serialize(node):
    return etree.tostring(node, encoding="UTF-8", xml_declaration=True, standalone=True)


def value_to_cell(cell, value):
    for node in list(cell):
        if node.tag in {tag("v"), tag("is")}:
            cell.remove(node)
    if isinstance(value, int):
        cell.set("t", "n")
        element(cell, "v").text = str(value)
    else:
        cell.set("t", "inlineStr")
        text = element(element(cell, "is"), "t", **{XML_SPACE: "preserve"})
        text.text = str(value if value is not None else "")[:32767]


class Palette:
    def __init__(self, styles):
        self.xfs = styles.find(tag("cellXfs"))
        self.fills = styles.find(tag("fills"))
        self.fonts = styles.find(tag("fonts"))
        self.variants = {}
        self.fill_ids = {}

    def audit_styles(self):
        for bold in (False, True):
            font_id = str(len(self.fonts))
            font = element(self.fonts, "font")
            if bold:
                element(font, "b")
            element(font, "sz", val="11")
            element(font, "color", rgb=f"FF{BLACK}")
            element(font, "name", val="Calibri")
            xf_id = str(len(self.xfs))
            element(
                self.xfs,
                "xf",
                numFmtId="0",
                fontId=font_id,
                fillId="0",
                borderId="0",
                xfId="0",
                applyFont="1",
                applyFill="1",
            )
            if bold:
                xf_id = self.style(xf_id, f"FF{HEADER}")
                xf = self.xfs[int(xf_id)]
                xf.set("applyAlignment", "1")
                element(xf, "alignment", vertical="center", wrapText="1")
            yield xf_id
        self.fonts.set("count", str(len(self.fonts)))
        self.xfs.set("count", str(len(self.xfs)))

    def style(self, index, color):
        key = (index, color)
        if key not in self.variants:
            if color not in self.fill_ids:
                self.fill_ids[color] = str(len(self.fills))
                pattern = element(element(self.fills, "fill"), "patternFill", patternType="solid")
                element(pattern, "fgColor", rgb=color)
                self.fills.set("count", str(len(self.fills)))
            xf = deepcopy(self.xfs[int(index)])
            xf.set("fillId", self.fill_ids[color])
            xf.set("applyFill", "1")
            self.variants[key] = str(len(self.xfs))
            self.xfs.append(xf)
            self.xfs.set("count", str(len(self.xfs)))
        return self.variants[key]


def patch_cells(root, updates, palette):
    rows = {int(row.get("r")): row for row in root.find(tag("sheetData"))}
    for update in updates:
        coord = update["coordinate"]
        row = rows[update["row"]]
        cell = next((c for c in row if c.tag == tag("c") and c.get("r") == coord), None)
        if cell is None:
            index = column_index_from_string(coordinate_from_string(coord)[0])
            at = len(row)
            for i, neighbor in enumerate(row):
                if (
                    neighbor.tag != tag("c")
                    or column_index_from_string(coordinate_from_string(neighbor.get("r"))[0]) > index
                ):
                    at = i
                    break
            cell = etree.Element(tag("c"), r=coord)
            row.insert(at, cell)
        action, status = update["action"], update["status"]
        if action in {"Добавлен", "Исправлен"}:
            if cell.find(tag("f")) is not None:
                raise IntegrityError("Формула в колонке сертификата не может быть перезаписана.")
            value_to_cell(cell, str(update["final"]))
            color = f"FF{SUCCESS}"
        elif status in {REVIEW, MISSING, CONFLICT}:
            color = f"FF{ERROR if status == CONFLICT else WARNING}"
        else:
            continue
        cell.set("s", palette.style(cell.get("s", "0"), color))


HEADERS = (
    "Лист заказа",
    "Строка",
    "Артикул",
    "Поставщик",
    "Бренд",
    "Описание",
    "Исходное значение",
    "Итоговое значение",
    "Статус",
    "Действие",
    "Причина решения",
    "Строки реестра",
    "Другие кандидаты",
    "Ограничения и расхождения",
    "ТН ВЭД заказа",
    "Дата отгрузки",
    "Источник даты",
)
COUNTERS = {
    "total": "Обработано",
    "added": "Добавлены номера",
    "kept": "Подтверждены существующие",
    "corrected": "Исправлены номера",
    "limited": "Подтверждено с ограничениями",
    "review": "Требует проверки",
    "missing": "Не найдено",
    "conflict": "Конфликт",
}
DATE_LABELS = {
    "actual_date": "Фактическая",
    "supplier_date": "Поставщика",
    "commercial_date": "Коммерческого отдела",
}


def registry_refs(rows):
    return ", ".join(f"{r['sheet']}!{r['row']}" for r in rows)


def audit_refs(result):
    return "\n".join(
        f"{label}: {registry_refs(result[key])}"
        for key, label in (
            ("supporting_refs", "Подтверждают"),
            ("review_candidate_refs", "На проверку"),
            ("rejected_refs", "Отклонены"),
        )
        if result.get(key)
    )


def audit_sheet(rows, counts, palette):
    root = etree.Element(tag("worksheet"), nsmap={None: NS})
    views = element(root, "sheetViews")
    view = element(views, "sheetView", workbookViewId="0", showGridLines="1")
    element(view, "pane", ySplit="11", topLeftCell="A12", activePane="bottomLeft", state="frozen")
    cols = element(root, "cols")
    widths = (15, 10, 22, 16, 24, 28, 32, 32, 29, 31, 64, 26, 34, 48, 19, 17, 23)
    for i, width in enumerate(widths, 1):
        element(cols, "col", min=str(i), max=str(i), width=str(width), customWidth="1")
    data = element(root, "sheetData")

    body, header = palette.audit_styles()

    def append(ri, values, style=body):
        line = element(data, "row", r=str(ri))
        for ci, value in enumerate(values, 1):
            if value is not None:
                cell = element(line, "c", r=f"{get_column_letter(ci)}{ri}")
                cell.set("s", style)
                value_to_cell(cell, value)

    append(1, (SHEET,))
    for i, (key, label) in enumerate(COUNTERS.items(), 2):
        append(i, (label, None, None, counts[key]))
    append(10, ("Сверка по загруженному внутреннему реестру. Официальный статус документа не проверяется.",))
    append(11, HEADERS, header)
    data[-1].set("ht", "30")
    data[-1].set("customHeight", "1")
    for i, r in enumerate(rows, 12):
        append(
            i,
            (
                r["sheet"],
                r["row"],
                r.get("article"),
                r.get("supplier"),
                r.get("brand"),
                r.get("name"),
                r["initial"],
                r["final"],
                r["status"],
                r["action"],
                r["reason"],
                audit_refs(r),
                ", ".join(str(a) for a in r["alternatives"]),
                "; ".join(r["missing"] + r["conflicts"]),
                r.get("code"),
                r["shipment_date"],
                DATE_LABELS.get(r["shipment_source"]),
            ),
        )
    element(root, "autoFilter", ref=f"A11:Q{11 + len(rows)}")
    return root


def export(source, target, rows, counts):
    if Path(source).resolve() == Path(target).resolve():
        raise IntegrityError("Исходный Excel нельзя перезаписывать.")
    with ZipFile(source) as original:
        workbook = parse(original.read("xl/workbook.xml"))
        relationships = parse(original.read("xl/_rels/workbook.xml.rels"))
        content_types = parse(original.read("[Content_Types].xml"))
        styles = parse(original.read("xl/styles.xml"))
        palette = Palette(styles)
        sheets = workbook.find(tag("sheets"))
        if any(s.get("name").casefold() == SHEET.casefold() for s in sheets):
            raise IntegrityError(
                "В заказах уже есть лист «Проверка сертификатов». Загрузите исходную книгу заказов."
            )
        rels = {r.get("Id"): r.get("Target") for r in relationships}
        sheet_ids = {s.get("name"): s.get(f"{{{REL}}}id") for s in sheets}
        updates = defaultdict(list)
        for r in rows:
            if r["action"] in {"Добавлен", "Исправлен"} or r["status"] in {REVIEW, MISSING, CONFLICT}:
                updates[r["sheet"]].append(r)
        parts = {}
        for sheet, changes in updates.items():
            part = rels[sheet_ids[sheet]]
            part = (
                part.lstrip("/") if part.startswith("/") else posixpath.normpath(posixpath.join("xl", part))
            )
            root = parse(original.read(part))
            patch_cells(root, changes, palette)
            parts[part] = serialize(root)
        suffix = 1
        names = set(original.namelist())
        while f"xl/worksheets/certificates-audit-{suffix}.xml" in names or f"rIdCertificates{suffix}" in rels:
            suffix += 1
        sheet_rel = f"rIdCertificates{suffix}"
        sheet_part = f"worksheets/certificates-audit-{suffix}.xml"
        element(
            sheets,
            "sheet",
            name=SHEET,
            sheetId=str(1 + max(int(s.get("sheetId")) for s in sheets)),
            **{f"{{{REL}}}id": sheet_rel},
        )
        element(relationships, "Relationship", Id=sheet_rel, Target=sheet_part, Type=f"{REL}/worksheet")
        element(
            content_types,
            "Override",
            PartName=f"/xl/{sheet_part}",
            ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml",
        )
        parts[f"xl/{sheet_part}"] = serialize(audit_sheet(rows, counts, palette))
        parts["xl/workbook.xml"] = serialize(workbook)
        parts["xl/_rels/workbook.xml.rels"] = serialize(relationships)
        parts["[Content_Types].xml"] = serialize(content_types)
        parts["xl/styles.xml"] = serialize(styles)
        with ZipFile(target, "w", compression=ZIP_DEFLATED) as output:
            output.comment = original.comment
            for entry in original.infolist():
                output.writestr(
                    entry, parts.pop(entry.filename) if entry.filename in parts else original.read(entry)
                )
            for name, content in parts.items():
                output.writestr(name, content)
