"""Excel and Word exports from the same validated window series."""

from app.shared.excel_styles import ERROR, SUCCESS, WARNING, conditional_fill, heading, mark, text_font
from app.shared.word_styles import style_document, style_table
from docx import Document
from docx.enum.section import WD_ORIENT, WD_SECTION_START
from docx.shared import Cm
from openpyxl import Workbook
from openpyxl.formatting.rule import FormulaRule
from openpyxl.styles import Alignment
from openpyxl.utils import get_column_letter
from openpyxl.workbook.properties import CalcProperties

from .analytics import fmt, money, percent
from .importers import add_months
from .metrics import source_rows
from .models import CHANNELS, GROUPS

DATE, RUBLES, QUANTITY, RATE, PERCENT = "dd.mm.yyyy", "#,##0.00", "#,##0", "0.00", "0.00%"
SALES = (
    ("month", "Месяц", DATE),
    ("group", "Товарная группа", None),
    ("channel_name", "Канал", None),
    ("quantity", "Количество", QUANTITY),
    ("revenue", "Выручка с НДС", RUBLES),
    ("net_revenue", "Выручка без НДС", RUBLES),
    ("returns", "Возвраты без НДС", RUBLES),
    ("cost", "Плановая себестоимость", RUBLES),
    ("profit", "Валовая прибыль", RUBLES),
    ("missing_rows", "Позиций без себестоимости", QUANTITY),
    ("missing_quantity", "Продано без себестоимости", QUANTITY),
    ("missing_revenue", "Выручка с НДС без себестоимости", RUBLES),
    ("missing_net_revenue", "Выручка без НДС без себестоимости", RUBLES),
)
STOCK = (
    ("date", "Дата", DATE),
    ("group", "Товарная группа", None),
    ("warehouse_quantity", "Количество на складах", QUANTITY),
    ("warehouse_cost", "Стоимость на складах", RUBLES),
    ("consignment_quantity", "Количество у комиссионеров", QUANTITY),
    ("consignment_cost", "Стоимость у комиссионеров", RUBLES),
    ("quantity", "Общее количество", QUANTITY),
    ("cost", "Общая стоимость", RUBLES),
    ("missing_positions", "Позиций без себестоимости", QUANTITY),
    ("warehouse_missing", "На складах без себестоимости", QUANTITY),
    ("consignment_missing", "У комиссионеров без себестоимости", QUANTITY),
)


def headers(sheet, index=1):
    for cell in sheet[index]:
        heading(cell)
        cell.alignment = Alignment(vertical="center", wrap_text=True)
    sheet.row_dimensions[index].height = 36


def tabular(sheet, columns, rows):
    sheet.append([label for _, label, _ in columns])
    for index, values in enumerate(rows, sheet.max_row + 1):
        sheet.append(values)
        cells = next(sheet.iter_rows(min_row=index, max_row=index, max_col=len(columns)))
        for cell, (_, _, style) in zip(cells, columns, strict=True):
            cell.font = text_font()
            if style:
                cell.number_format = style
    headers(sheet)
    for index, (key, label, _) in enumerate(columns, 1):
        sheet.column_dimensions[get_column_letter(index)].width = (
            35 if key in {"group", "channel_name"} else max(16, min(25, len(label) // 2 + 7))
        )
    sheet.freeze_panes = "C2"
    sheet.auto_filter.ref = sheet.dimensions


def source_table(sheet, columns, models):
    tabular(
        sheet,
        columns,
        (
            [CHANNELS[row.channel] if key == "channel_name" else getattr(row, key) for key, _, _ in columns]
            for row in models
        ),
    )


def color_target(sheet, cells, cell, target):
    for operator, color in (("<", ERROR), (">=", SUCCESS)):
        sheet.conditional_formatting.add(
            cells,
            FormulaRule(
                formula=[f"AND(ISNUMBER({cell}),{cell}{operator}{target})"],
                fill=conditional_fill(color),
            ),
        )


def columns(index, size):
    return [get_column_letter(index + offset * size) for offset in range(3)]


def column_range(sheet, col, end):
    return f"'{sheet}'!${col}$2:${col}$" + str(end)


def source_column(fields, key):
    column = next(i for i, (field, _, _) in enumerate(fields, 1) if field == key)
    return get_column_letter(column)


def source_range(sheet, fields, key, end):
    return column_range(sheet, source_column(fields, key), end)


def dynamics(sheet, analysis, sale_end, stock_end):
    points = analysis["points"]
    size = len(points)
    sheet["A1"] = "Показатели"
    sheet["A2"] = "Товарная группа"
    sheet.column_dimensions["A"].width = 37
    for i, label in enumerate(("GMROI", "Валовая прибыль, руб.", "Средний запас, руб.")):
        start, end = 2 + i * size, 1 + (i + 1) * size
        if end > start:
            sheet.merge_cells(start_row=1, start_column=start, end_row=1, end_column=end)
        sheet.cell(1, start, label)
    for ri, label in enumerate((*GROUPS, "Итого", "Цель компании", "Отклонение итога", "Начало окна"), 3):
        sheet.cell(ri, 1, label)
    sales_month, sales_groups, sales_profit = (
        source_range("Продажи", SALES, key, sale_end) for key in ("month", "group", "profit")
    )
    stock_dates, stock_groups, stock_value = (
        source_range("Запас", STOCK, key, stock_end) for key in ("date", "group", "cost")
    )
    for index, point in enumerate(points, 2):
        g, p, s = columns(index, size)
        start, day = point["start"], point["date"]
        sheet[f"{g}2"] = day
        sheet[f"{g}2"].number_format = DATE
        sheet[f"{p}2"] = f"{start:%m.%Y} - {add_months(day, -1):%m.%Y}"
        sheet[f"{s}2"] = f"{start:%m.%Y} - {day:%m.%Y}"
        sheet[f"{g}9"] = start
        sheet[f"{g}9"].number_format = DATE
        for row in range(3, 6):
            sheet[f"{p}{row}"] = (
                f'=SUMIFS({sales_profit},{sales_groups},$A{row},{sales_month},">="&{g}$9,'
                f'{sales_month},"<"&{g}$2)'
            )
            sheet[f"{s}{row}"] = (
                f'=AVERAGEIFS({stock_value},{stock_groups},$A{row},{stock_dates},">="&{g}$9,'
                f'{stock_dates},"<="&{g}$2)'
            )
        sheet[f"{p}6"] = f"=SUM({p}3:{p}5)"
        sheet[f"{s}6"] = f"=SUM({s}3:{s}5)"
        for row in range(3, 7):
            sheet[f"{g}{row}"] = f'=IF({s}{row}=0,"",{p}{row}/{s}{row})'
            sheet[f"{g}{row}"].number_format = RATE
            for key in (p, s):
                sheet[f"{key}{row}"].number_format = RUBLES
        sheet[f"{g}7"] = analysis["source"]["target"]
        sheet[f"{g}8"] = f'=IF(ISNUMBER({g}6),{g}6-{g}7,"")'
        sheet[f"{g}7"].number_format = sheet[f"{g}8"].number_format = RATE
        for col in (g, p, s):
            sheet.column_dimensions[col].width = 23
    headers(sheet)
    headers(sheet, 2)
    for cell in sheet[6]:
        heading(cell)
    color_target(sheet, f"B3:{get_column_letter(1 + size)}6", "B3", "B$7")
    sheet.freeze_panes = "B3"
    sheet.auto_filter.ref = f"A2:{get_column_letter(1 + 3 * size)}6"
    for line in (*analysis["method"], *analysis["limits"], *analysis["warnings"]):
        sheet.append([line])
        ri = sheet.max_row
        sheet.merge_cells(start_row=ri, start_column=1, end_row=ri, end_column=max(4, 1 + size))
        cell = sheet.cell(ri, 1)
        cell.alignment = Alignment(wrap_text=True, vertical="center")
        cell.font = text_font()
        sheet.row_dimensions[ri].height = 38
        if line in analysis["warnings"]:
            mark(cell, WARNING)


def goal_sheet(sheet, points):
    names = (
        "Дата",
        "Валовая прибыль",
        "Средний запас",
        "GMROI",
        "Цель",
        "Отклонение",
        "Необходимая прибыль",
        "Недостаток прибыли",
        "Допустимый средний запас",
        "Избыток среднего запаса",
        "Выполнение цели",
        "Требуемый рост прибыли",
        "Требуемое снижение запаса",
    )
    formats = (
        DATE,
        RUBLES,
        RUBLES,
        RATE,
        RATE,
        RATE,
        RUBLES,
        RUBLES,
        RUBLES,
        RUBLES,
        PERCENT,
        PERCENT,
        PERCENT,
    )
    rows = []
    for i, point in enumerate(points, 2):
        g, p, s = columns(i, len(points))
        summary = "'Динамика GMROI'!"
        rows.append(
            (
                point["date"],
                f"={summary}{p}6",
                f"={summary}{s}6",
                f"={summary}{g}6",
                f"={summary}{g}7",
                f"={summary}{g}8",
                f'=IF(C{i}>0,E{i}*C{i},"")',
                f'=IF(ISNUMBER(G{i}),MAX(0,G{i}-B{i}),"")',
                f'=IF(AND(B{i}>0,C{i}>0),B{i}/E{i},"")',
                f'=IF(ISNUMBER(I{i}),MAX(0,C{i}-I{i}),"")',
                f'=IF(ISNUMBER(D{i}),D{i}/E{i},"")',
                f'=IF(AND(B{i}>0,ISNUMBER(H{i})),H{i}/B{i},"")',
                f'=IF(ISNUMBER(J{i}),J{i}/C{i},"")',
            )
        )
    tabular(
        sheet,
        [(str(i), name, style) for i, (name, style) in enumerate(zip(names, formats, strict=True))],
        rows,
    )
    color_target(sheet, f"D2:D{sheet.max_row}", "D2", "$E2")


def workbook(path, source, analysis):
    book = Workbook()
    book.calculation = CalcProperties(calcMode="auto", fullCalcOnLoad=True, forceFullCalc=True)
    summary = book.active
    summary.title = "Динамика GMROI"
    sales_sheet, stock_sheet, goal = (book.create_sheet(name) for name in ("Продажи", "Запас", "К цели"))
    sales, stocks = source_rows(source.data, **analysis["period"])
    source_table(sales_sheet, SALES, sales)
    source_table(stock_sheet, STOCK, stocks)
    profit, revenue, cost = (source_column(SALES, key) for key in ("profit", "revenue", "cost"))
    for row in range(2, sales_sheet.max_row + 1):
        sales_sheet[f"{profit}{row}"] = f"={revenue}{row}-{cost}{row}"
    for row in range(2, stock_sheet.max_row + 1):
        stock_sheet[f"G{row}"] = f"=C{row}+E{row}"
        stock_sheet[f"H{row}"] = f"=D{row}+F{row}"
    dynamics(summary, analysis, sales_sheet.max_row, stock_sheet.max_row)
    goal_sheet(goal, analysis["points"])
    for sheet in book:
        sheet.sheet_view.showGridLines = True
    book.save(path)


def word_table(document, labels, rows, *, widths=None):
    table = document.add_table(rows=1, cols=len(labels))
    for cell, label in zip(table.rows[0].cells, labels, strict=True):
        cell.text = label
    for values in rows:
        for cell, value in zip(table.add_row().cells, values, strict=True):
            cell.text = value
    style_table(table, widths=widths)


def word_series(document, points, analysis):
    landscape = len(points) > 7
    if landscape:
        section = document.sections[0]
        section.orientation = WD_ORIENT.LANDSCAPE
        section.page_width, section.page_height = Cm(29.7), Cm(21)
    width, batch_size = (25.7, 10) if landscape else (17, 7)
    target = analysis["source"]["target"]
    for key, title, render in (
        ("gmroi", "Динамика GMROI", fmt),
        ("profit", "Валовая прибыль за 12 месяцев, млн руб.", fmt_millions),
        ("average_inventory", "Средний товарный запас, млн руб.", fmt_millions),
    ):
        document.add_heading(title, 1)
        for offset in range(0, len(points), batch_size):
            batch = points[offset : offset + batch_size]
            rows = [
                [name, *(render(row["groups"][i][key]) for row in batch)] for i, name in enumerate(GROUPS)
            ]
            rows.append(["Итого", *(render(row["company"][key]) for row in batch)])
            if key == "gmroi":
                rows.append(["Цель компании", *(fmt(target) for _ in batch)])
            word_table(
                document,
                ["Группа", *(row["date"].strftime("%m.%Y") for row in batch)],
                rows,
                widths=[4.5, *[(width - 4.5) / len(batch)] * len(batch)],
            )
    if landscape:
        section = document.add_section(WD_SECTION_START.NEW_PAGE)
        section.orientation = WD_ORIENT.PORTRAIT
        section.page_width, section.page_height = Cm(21), Cm(29.7)


def fmt_millions(value):
    return money(value).removesuffix(" млн руб.")


def word(path, analysis, excel_name):
    document = Document()
    style_document(document)
    document.core_properties.title = "Корпоративный GMROI"
    document.add_heading("Корпоративный GMROI", 0)
    start, end = analysis["period"]["first"], analysis["period"]["last"]
    document.add_paragraph(f"Период {start:%d.%m.%Y} - {end:%d.%m.%Y}")
    document.add_paragraph(analysis["conclusions"][0])
    points = analysis["points"]
    word_series(document, points, analysis)
    document.add_heading("Расстояние до цели", 1)
    word_table(
        document,
        ["Дата", "GMROI", "Отклонение", "Недостаток прибыли, млн руб.", "Избыток запаса, млн руб."],
        (
            [
                row["date"].strftime("%m.%Y"),
                fmt(row["company"]["gmroi"]),
                fmt(row["goal"]["deviation"], signed=True),
                fmt_millions(row["goal"]["profit_shortfall"]),
                fmt_millions(row["goal"]["inventory_excess"]),
            ]
            for row in points
        ),
    )
    latest = points[-1]["goal"]
    document.add_paragraph(
        "При неизменном среднем запасе необходима прибыль "
        + money(latest["required_profit"])
        + ", требуемый рост "
        + percent(latest["profit_growth"])
        + "."
    )
    document.add_paragraph(
        "При неизменной прибыли допустимый средний запас "
        + money(latest["allowed_inventory"])
        + ", требуемое снижение "
        + percent(latest["inventory_reduction"])
        + "."
    )
    document.add_paragraph("Это альтернативные способы расчёта при фиксированных исходных условиях.")
    for title, items in (
        ("Аналитические выводы", analysis["conclusions"]),
        ("Что влияет на достижение цели", analysis["sensitivities"]),
        ("Методика и ограничения", [*analysis["method"], *analysis["limits"]]),
    ):
        if items:
            document.add_heading(title, 1)
            for item in items:
                document.add_paragraph(item, style="List Bullet")
    document.add_paragraph(f"Файл Excel: {excel_name}")
    document.save(path)
