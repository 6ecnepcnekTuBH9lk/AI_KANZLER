from datetime import datetime
from decimal import Decimal

from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.workbook.properties import CalcProperties

from .analytics import KINDS, _format
from .metrics import HORIZONS

HEAD = "305496"
HIGHLIGHT = "FFF2CC"
DELIVERY_HEADERS = (
    "Тип",
    "Поставщик",
    "Поставка",
    "Первое поступление",
    "Поступило, ед.",
    "Возраст, дней",
    "Точек",
    "Выручка, тыс. руб.",
    "Себестоимость, тыс. руб.",
    "Валовая прибыль, тыс. руб.",
    "Маржа",
    "Средний запас, тыс. руб.",
    "Остаток, ед.",
    "Остаток, тыс. руб.",
    "Продано, ед.",
    "Реализация",
    "GMROI 90",
    "GMROI 180",
    "GMROI 270",
    "GMROI на дату",
    "Код поставщика",
    "Ключ",
    "Группа поставщика",
)
DATA_HEADERS = (
    "Ключ",
    "Тип",
    "Поставщик",
    "Код поставщика",
    "Поставка",
    "Шаг",
    "Дата точки",
    "Дней от начала",
    "Запас, тыс. руб.",
    "Запас, ед.",
    "Выручка за шаг, тыс. руб.",
    "Себестоимость за шаг, тыс. руб.",
    "Прибыль за шаг, тыс. руб.",
    "Продано за шаг, ед.",
    "Поступило нарастающим, ед.",
    "Выручка накопленная, тыс. руб.",
    "Себестоимость накопленная, тыс. руб.",
    "Прибыль накопленная, тыс. руб.",
    "Средний запас, тыс. руб.",
    "GMROI",
    "Продано накопленно, ед.",
    "Маржа накопленная",
    "Маржа за шаг",
)


def formula_ratio(numerator, denominator):
    return f'=IF({denominator}=0,"",{numerator}/{denominator})'


def write_row(sheet, row, values, *, source=False, highlights=(), percents=()):
    for column, value in enumerate(values, 1):
        cell = sheet.cell(row, column)
        if value is None:
            continue
        cell.value = value
        if isinstance(value, str) and (source or not value.startswith("=")):
            # A source string is never an executable spreadsheet formula.
            cell.data_type = "s"
        color = "008000" if cell.data_type == "f" and "!" in value else "0000FF" if source else "000000"
        cell.font = Font(name="Arial", size=10, color=color)
        if column in highlights:
            cell.fill = PatternFill("solid", fgColor=HIGHLIGHT)
        if column in percents:
            cell.number_format = "0.00%"
        elif isinstance(value, datetime):
            cell.number_format = "dd.mm.yyyy"
        elif isinstance(value, Decimal) or cell.data_type == "f":
            cell.number_format = "#,##0.00"


def setup_sheet(sheet, row, headers, *, freeze="A"):
    write_row(sheet, row, headers)
    sheet.row_dimensions[row].height = 30
    for cell in sheet[row]:
        cell.font = Font(name="Arial", size=10, bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor=HEAD)
        cell.alignment = Alignment(vertical="center", wrap_text=True)
        sheet.column_dimensions[cell.column_letter].width = min(35, max(14, len(cell.value) * 0.8))
    sheet.freeze_panes = f"{freeze}{row + 1}"


def write_data(sheet, deliveries):
    setup_sheet(sheet, 1, DATA_HEADERS, freeze="F")
    row = 2
    references = {}
    for delivery in deliveries:
        first = row
        horizons = {}
        for point in delivery.points:
            raw = point.raw
            source_values = (
                delivery.id,
                KINDS["nos" if raw.nos else "seasonal"],
                raw.supplier,
                raw.supplier_code,
                raw.number,
                raw.step,
                raw.point_date,
                raw.days,
                raw.inventory,
                raw.units,
                raw.revenue,
                raw.cost,
            )
            write_row(sheet, row, source_values, source=True)
            write_row(
                sheet,
                row,
                [None] * 12
                + [
                    f"=K{row}-L{row}",
                    raw.sold,
                    raw.received,
                    f"=SUM(K{first}:K{row})",
                    f"=SUM(L{first}:L{row})",
                    f"=P{row}-Q{row}",
                    f"=AVERAGE(I{first}:I{row})",
                    None if raw.step == 0 else formula_ratio(f"R{row}", f"S{row}"),
                    f"=SUM(N{first}:N{row})",
                    formula_ratio(f"R{row}", f"P{row}"),
                    formula_ratio(f"M{row}", f"K{row}"),
                ],
                highlights=(20,),
                percents=(22, 23),
            )
            for column in (14, 15):
                sheet.cell(row, column).font = Font(name="Arial", size=10, color="0000FF")
            if point.full:
                horizons[raw.days] = row
            row += 1
        references[delivery.id] = (first, row - 1, horizons)
    sheet.auto_filter.ref = f"A1:W{max(1, row - 1)}"
    return references


def _link(column, row):
    return f"='Данные'!{column}{row}"


def _horizon(row):
    return f"=IF(COUNT('Данные'!T{row})=0,\"\",'Данные'!T{row})" if row else None


def totals(row, kind, first, last):
    def sum_column(column):
        return f'=SUMIF(A{first}:A{last},"{KINDS[kind]}",{column}{first}:{column}{last})'

    return [
        sum_column("E"),
        None,
        None,
        sum_column("H"),
        sum_column("I"),
        f"=H{row}-I{row}",
        formula_ratio(f"J{row}", f"H{row}"),
        sum_column("L"),
        sum_column("M"),
        sum_column("N"),
        sum_column("O"),
        formula_ratio(f"O{row}", f"E{row}"),
        None,
        None,
        None,
        formula_ratio(f"J{row}", f"L{row}"),
    ]


def workbook(path, report, deliveries):
    book = Workbook()
    book.calculation = CalcProperties(calcMode="auto", fullCalcOnLoad=True, forceFullCalc=True)
    overview = book.active
    overview.title = "Поставки"
    source = book.create_sheet("Данные")
    dynamic = book.create_sheet("Динамика")
    suppliers = book.create_sheet("По поставщикам")
    season = report["season"]
    context = [
        f"GMROI поставок · {season['season']}",
        f"Расчёт на {season['calculated']:%d.%m.%Y} · выгрузка {season['exported']:%d.%m.%Y %H:%M}",
        *report["method"],
        " ".join(report["limits"][:1]),
    ]
    for row, line in enumerate(context, 1):
        overview.merge_cells(start_row=row, start_column=1, end_row=row, end_column=12)
        write_row(overview, row, [line], source=True)
    header = len(context) + 1
    setup_sheet(overview, header, DELIVERY_HEADERS, freeze="D")
    index = write_data(source, deliveries)
    supplier_groups = {
        identifier: group
        for group, supplier in enumerate(report["suppliers"], 1)
        for identifier in supplier["delivery_ids"]
    }
    types = report["summaries"]
    for row, delivery in enumerate(deliveries, header + 1):
        last = delivery.last.raw
        first_row, last_row, horizons = index[delivery.id]
        kind = "nos" if last.nos else "seasonal"
        write_row(
            overview,
            row,
            [KINDS[kind], last.supplier, last.number, last.first_receipt, last.quantity],
            source=True,
        )
        write_row(
            overview,
            row,
            [None] * 5
            + [
                _link("H", last_row),
                f"=ROWS('Данные'!A{first_row}:A{last_row})",
                _link("P", last_row),
                _link("Q", last_row),
                _link("R", last_row),
                formula_ratio(f"J{row}", f"H{row}"),
                _link("S", last_row),
                _link("J", last_row),
                _link("I", last_row),
                _link("U", last_row),
                formula_ratio(f"O{row}", f"E{row}"),
                *(_horizon(horizons.get(day)) for day in HORIZONS),
                _horizon(last_row),
            ],
            highlights=(17, 18, 19, 20),
            percents=(11, 16),
        )
        write_row(
            overview,
            row,
            [None] * 20 + [last.supplier_code, delivery.id, supplier_groups[delivery.id]],
            source=True,
        )
    last_row = header + len(deliveries)
    overview.auto_filter.ref = f"A{header}:V{last_row}"
    overview.column_dimensions["W"].hidden = True
    for row, kind in enumerate(types, last_row + 1):
        write_row(
            overview,
            row,
            [
                f"Итого {KINDS[kind]}",
                None,
                None,
                None,
                *totals(row, kind, header + 1, max(header + 1, last_row)),
            ]
            if deliveries
            else [f"Итого {KINDS[kind]}", None, None, None, 0],
            highlights=(20,),
            percents=(11, 16),
        )
    for row, warning in enumerate(report["warnings"], last_row + len(types) + 2):
        write_row(overview, row, [warning["number"], warning["step"], warning["message"]], source=True)
    write_dynamic(dynamic, source.max_row, types)
    write_suppliers(suppliers, report["suppliers"], header + 1, max(header + 1, last_row))
    book.save(path)


def write_dynamic(sheet, source_end, types):
    setup_sheet(
        sheet,
        1,
        (
            "Тип",
            "Дней",
            "Поставок",
            "Прибыль, тыс. руб.",
            "Средний запас, тыс. руб.",
            "GMROI",
            "Выручка, тыс. руб.",
            "Маржа накопленная",
            "Выручка за шаг, тыс. руб.",
            "Прибыль за шаг, тыс. руб.",
            "Маржа за шаг",
        ),
    )
    last = max(2, source_end)

    def source(column):
        return f"'Данные'!${column}$2:${column}${last}"

    row = 2
    for day in range(30, 361, 30):
        for kind in types:
            conditions = f"{source('B')},A{row},{source('H')},B{row},{source('F')},B{row}/30"

            def total(column, conditions=conditions):
                return f"=SUMIFS({source(column)},{conditions})"

            write_row(
                sheet,
                row,
                [
                    KINDS[kind],
                    day,
                    f"=COUNTIFS({conditions})",
                    total("R"),
                    total("S"),
                    formula_ratio(f"D{row}", f"E{row}"),
                    total("P"),
                    formula_ratio(f"D{row}", f"G{row}"),
                    total("K"),
                    total("M"),
                    formula_ratio(f"J{row}", f"I{row}"),
                ],
                highlights=(6,),
                percents=(8, 11),
            )
            row += 1
    sheet.auto_filter.ref = f"A1:K{row - 1}"


def write_suppliers(sheet, suppliers, first, last):
    setup_sheet(
        sheet,
        1,
        (
            "Тип",
            "Поставщик",
            "Код",
            "Поставок",
            "Поступило, ед.",
            "Выручка, тыс. руб.",
            "Прибыль, тыс. руб.",
            "Маржа",
            "Средний запас, тыс. руб.",
            "Остаток, тыс. руб.",
            "GMROI",
        ),
    )
    for row, supplier in enumerate(suppliers, 2):
        write_row(sheet, row, [KINDS[supplier["kind"]], supplier["name"], supplier["code"]], source=True)

        def total(column, group=row - 1):
            return f"=SUMIF('Поставки'!W{first}:W{last},{group},'Поставки'!{column}{first}:{column}{last})"

        write_row(
            sheet,
            row,
            [
                None,
                None,
                None,
                supplier["deliveries"],
                total("E"),
                total("H"),
                total("J"),
                formula_ratio(f"G{row}", f"F{row}"),
                total("L"),
                total("N"),
                formula_ratio(f"G{row}", f"I{row}"),
            ],
            highlights=(11,),
            percents=(8,),
        )
    sheet.auto_filter.ref = f"A1:K{sheet.max_row}"


def _document_table(document, headers, rows):
    table = document.add_table(rows=1, cols=len(headers))
    table.style = "Table Grid"
    properties = table.rows[0]._tr.get_or_add_trPr()
    properties.append(OxmlElement("w:tblHeader"))
    for cell, title in zip(table.rows[0].cells, headers, strict=True):
        shading = OxmlElement("w:shd")
        shading.set(qn("w:fill"), HEAD)
        cell._tc.get_or_add_tcPr().append(shading)
        run = cell.paragraphs[0].add_run(title)
        run.bold, run.font.color.rgb = True, RGBColor.from_string("FFFFFF")
    for values in rows:
        row = table.add_row()
        row._tr.get_or_add_trPr().append(OxmlElement("w:cantSplit"))
        for cell, text in zip(row.cells, values, strict=True):
            cell.text = text


def word(path, report, excel_name=None):
    document = Document()
    section = document.sections[0]
    section.page_width, section.page_height = Cm(21), Cm(29.7)
    section.left_margin = section.right_margin = Cm(1.7)
    section.top_margin = section.bottom_margin = Cm(1.7)
    for name in ("Normal", "Title", "Heading 1", "Heading 2", "List Bullet"):
        document.styles[name].font.name = "Arial"
    document.styles["Normal"].font.size = Pt(10)
    document.styles["Normal"].paragraph_format.space_after = Pt(5)
    document.styles["Heading 1"].paragraph_format.space_before = Pt(14)
    document.styles["Heading 2"].paragraph_format.space_before = Pt(8)
    title_style = document.styles["Title"].element
    for border in title_style.xpath("./w:pPr/w:pBdr"):
        border.getparent().remove(border)
    season = report["season"]
    document.core_properties.title = "GMROI поставок и партий"
    document.add_heading("GMROI поставок и партий", 0)
    document.add_paragraph(
        f"{season['season']} · расчёт на {season['calculated']:%d.%m.%Y} · "
        f"выгрузка {season['exported']:%d.%m.%Y %H:%M}"
    )
    document.add_paragraph(
        "Поставщики в выборке - "
        + (", ".join(sorted({supplier["name"] for supplier in report["suppliers"]})) or "нет")
    )
    document.add_heading("Итоги по типам поставок", 1)
    document.add_paragraph("Выручка, валовая прибыль и средний запас - в млн руб.")
    _document_table(
        document,
        (
            "Тип",
            "Поставок",
            "Поступило, ед.",
            "Выручка с НДС",
            "Валовая прибыль",
            "Маржа, %",
            "Средний запас",
            "Остаток, ед.",
            "GMROI",
        ),
        [
            (
                KINDS[kind],
                str(item["deliveries"]),
                _format(item["received"], 0),
                _format(item["revenue"] / 1000),
                _format(item["profit"] / 1000),
                _format(None if item["margin"] is None else item["margin"] * 100),
                _format(item["average_inventory"] / 1000),
                _format(item["units"], 0),
                _format(item["gmroi"]),
            )
            for kind, item in report["summaries"].items()
        ],
    )
    document.add_heading("Динамика по полным горизонтам", 1)
    _document_table(
        document,
        ("Тип", "Дней", "Поставок", "ВП, тыс. руб.", "GMROI", "Маржа накопл., %"),
        [
            (
                KINDS[item["kind"]],
                str(item["days"]),
                str(item["deliveries"]),
                _format(item["profit"]),
                _format(item["gmroi"]),
                _format(None if item["margin"] is None else item["margin"] * 100),
            )
            for item in report["dynamics"]
            if item["days"] <= 360
        ],
    )
    document.add_heading("Поставщики по валовой прибыли", 1)
    for kind in report["summaries"]:
        document.add_heading(KINDS[kind], 2)
        _document_table(
            document,
            ("Поставщик", "Поставок", "ВП, тыс. руб.", "Запас, тыс. руб.", "GMROI"),
            [
                (
                    item["name"],
                    str(item["deliveries"]),
                    _format(item["profit"]),
                    _format(item["inventory"]),
                    _format(item["gmroi"]),
                )
                for item in report["suppliers"]
                if item["kind"] == kind
            ],
        )
    for title, lines in (
        ("Аналитические выводы", report["conclusions"]),
        ("Методика", report["method"]),
        ("Ограничения", report["limits"]),
    ):
        document.add_heading(title, 1)
        for line in lines:
            document.add_paragraph(line, style="List Bullet")
    if excel_name:
        document.add_paragraph(f"Excel - {excel_name}")
    document.save(path)
