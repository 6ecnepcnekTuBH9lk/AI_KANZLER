from collections import Counter
from datetime import date, datetime

from app.shared.excel_styles import heading, text_font
from app.shared.word_styles import style_document, style_table
from docx import Document
from openpyxl import Workbook
from openpyxl.styles import Alignment
from openpyxl.utils import get_column_letter
from openpyxl.workbook.properties import CalcProperties

from .analytics import fmt

MONEY = "#,##0.##;-#,##0.##;0"
UNITS = "#,##0;-#,##0;0"
PERCENT = "0.##%;-0.##%;0%"
DATE = "dd.mm.yyyy"
DATETIME = "dd.mm.yyyy hh:mm"
SEASONS = {"A": "Осень-Зима", "S": "Весна-Лето"}

STOCK = (
    "Код коллекции",
    "Коллекция",
    "Шаг",
    "Дата точки",
    "Группа",
    "На складах, ед.",
    "На складах, руб.",
    "У комиссионеров, ед.",
    "У комиссионеров, руб.",
    "Запас, ед.",
    "Запас, руб.",
    "Позиций без себестоимости",
    "На складах без себестоимости, ед.",
    "У комиссионеров без себестоимости, ед.",
)
SALES = (
    "Код коллекции",
    "Коллекция",
    "Шаг",
    "Начало",
    "Конец",
    "Группа",
    "Канал",
    "Продано, ед.",
    "Выручка с НДС, руб.",
    "Себестоимость, руб.",
    "Прибыль, руб.",
    "Строк без себестоимости",
    "Продано без себестоимости, ед.",
    "Выручка без себестоимости, руб.",
)
SUMMARY = (
    "Коллекция",
    "Начало расчёта",
    "Последняя точка",
    "Дней",
    "Закупка, ед.",
    "Закупка, руб.",
    "Продано, ед.",
    "Выручка, руб.",
    "Себестоимость, руб.",
    "Валовая прибыль, руб.",
    "GMROI",
    "Маржинальность",
    "Средний запас, руб.",
    "Остаток, ед.",
    "Остаток, руб.",
    "Реализация закупки",
    "Доля остатка",
)
STEPS = (
    "Коллекция",
    "Шаг",
    "Начало шага",
    "Конец шага",
    "Дата точки",
    "Дней",
    "Длительность, дней",
    "Неполный шаг",
    "Запас, ед.",
    "Запас, руб.",
    "Средний запас, руб.",
    "Продано за шаг, ед.",
    "Выручка за шаг, руб.",
    "Себестоимость за шаг, руб.",
    "Прибыль за шаг, руб.",
    "Маржа шага",
    "Продано накопл., ед.",
    "Выручка накопл., руб.",
    "Себестоимость накопл., руб.",
    "Прибыль накопл., руб.",
    "Маржа накопл.",
    "GMROI",
    "Реализация закупки",
    "Доля остатка",
)


def row(sheet, values, *, header=False, formats=None, formulas=False):
    sheet.append(values)
    for cell in sheet[sheet.max_row][: len(values)]:
        if cell.data_type == "f" and (not formulas or cell.column == 1):
            cell.data_type = "s"
        cell.font = text_font()
        if header:
            heading(cell)
            cell.alignment = Alignment(vertical="center", wrap_text=True)
        elif isinstance(cell.value, (date, datetime)):
            cell.number_format = DATETIME if isinstance(cell.value, datetime) else DATE
        elif formats and cell.column in formats:
            cell.number_format = formats[cell.column]
    if header:
        sheet.row_dimensions[sheet.max_row].height = 35
    return sheet.max_row


def sheet_style(sheet, *, filters=False):
    sheet.freeze_panes = "C2" if filters else "B5"
    sheet.sheet_view.showGridLines = True
    if filters:
        sheet.auto_filter.ref = sheet.dimensions
    for i in range(1, sheet.max_column + 1):
        sheet.column_dimensions[get_column_letter(i)].width = 22 if i > 1 else 29


def workbook(path, report, collections):
    book = Workbook()
    book.calculation = CalcProperties(calcMode="auto", fullCalcOnLoad=True, forceFullCalc=True)
    main = book.active
    main.title = "Сезонный GMROI"
    stocks = book.create_sheet("Запас")
    sales = book.create_sheet("Продажи")
    diagnostics = book.create_sheet("Диагностика")
    row(stocks, STOCK, header=True)
    row(sales, SALES, header=True)
    row(diagnostics, ("Коллекция", "Показатель", "Значение"), header=True)
    names = Counter(item.data.name for item in collections)
    reserved = set(names)
    labels = {}
    for item in collections:
        data = item.data
        dates = {point.date: point.step for point in data.points}
        label = data.name
        if names[label] > 1:
            sequence = 1
            while (candidate := f"{label} ({sequence})") in reserved:
                sequence += 1
            label = candidate
            reserved.add(label)
        labels[str(data.id)] = label
        prefix = (data.code, label)
        for s in sorted(data.stocks, key=lambda s: (s.date, s.group)):
            row(
                stocks,
                (
                    *prefix,
                    dates[s.date],
                    s.date,
                    s.group,
                    s.warehouse_units,
                    s.warehouse_cost,
                    s.consignment_units,
                    s.consignment_cost,
                    s.units,
                    s.cost,
                    s.missing_positions,
                    s.warehouse_missing,
                    s.consignment_missing,
                ),
                formats={6: UNITS, 7: MONEY, 8: UNITS, 9: MONEY, 10: UNITS, 11: MONEY, 13: UNITS, 14: UNITS},
            )
        for s in sorted(data.sales, key=lambda s: (s.step, s.group, s.channel)):
            row(
                sales,
                (
                    *prefix,
                    s.step,
                    s.start,
                    s.end,
                    s.group,
                    s.channel_name,
                    s.units,
                    s.revenue,
                    s.cost,
                    s.profit,
                    s.missing_rows,
                    s.missing_units,
                    s.missing_revenue,
                ),
                formats={8: UNITS, 9: MONEY, 10: MONEY, 11: MONEY, 13: UNITS, 14: MONEY},
            )
    source_ends = {source.title: source.max_row for source in (stocks, sales)}
    for source in (stocks, sales):
        sheet_style(source, filters=True)
    for entry in report["collections"]:
        diagnostic(diagnostics, entry)
    for note in [*report["warnings"], *report["method"], *report["limits"]]:
        row(diagnostics, ("Все", "Методика или ограничение", note))
    for issue in report.get("source_issues", []):
        row(diagnostics, ("Источник", "Не удалось прочитать выгрузку", issue["message"]))
    sheet_style(diagnostics)
    diagnostics.column_dimensions["B"].width = 50
    diagnostics.column_dimensions["C"].width = 105
    for cells in diagnostics.iter_rows(min_row=2):
        cells[2].alignment = Alignment(vertical="center", wrap_text=True)
        if isinstance(cells[2].value, str) and len(cells[2].value) > 105:
            diagnostics.row_dimensions[cells[2].row].height = 34

    row(main, ("Сезонный (коллекционный) GMROI",), header=True)
    row(main, ("Рубли, штуки. Источники и даты расчёта на листе «Диагностика».",))
    row(main, ("Итоги по коллекциям",))
    row(main, SUMMARY, header=True)
    summaries = {}
    money = {
        5: UNITS,
        6: MONEY,
        7: UNITS,
        8: MONEY,
        9: MONEY,
        10: MONEY,
        11: MONEY,
        12: PERCENT,
        13: MONEY,
        14: UNITS,
        15: MONEY,
        16: PERCENT,
        17: PERCENT,
    }
    for entry in report["collections"]:
        m, p = entry["metadata"], entry["purchase"]
        summaries[m["id"]] = row(
            main, (labels[m["id"]], m["start"], None, None, p["quantity"], p["cost"]), formats=money
        )
    compare_cells = {}
    for kind, rows in report["comparison"].items():
        chosen = [entry for entry in report["collections"] if entry["metadata"]["kind"] == kind]
        if not chosen:
            continue
        row(main, (None,))
        row(main, (f"Сравнение GMROI. {SEASONS[kind]}",), header=True)
        row(main, ("Дней", *(labels[entry["metadata"]["id"]] for entry in chosen)), header=True)
        for point in rows:
            index = row(main, (point["days"], *("-" for _ in chosen)))
            for column, entry in enumerate(chosen, 2):
                compare_cells[entry["metadata"]["id"], point["days"]] = (index, column)
        for entry in chosen:
            m = entry["metadata"]
            n = summaries[m["id"]]
            index = row(
                main,
                (f"Итог: {labels[m['id']]}", f'=IF(K{n}="","-",K{n})', f'=IF(D{n}="","-",D{n})', "дней"),
                formulas=True,
            )
            main.cell(index, 2).number_format = MONEY
    for entry in report["collections"]:
        m = entry["metadata"]
        if not entry["points"]:
            continue
        row(main, (None,))
        row(main, (labels[m["id"]], m["status"]), header=True)
        row(main, STEPS, header=True)
        first = main.max_row + 1
        n = summaries[m["id"]]
        for point in entry["points"]:
            i = main.max_row + 1
            step_row(main, labels[m["id"]], point, n, first, source_ends)
            target = compare_cells.get((m["id"], point["days"])) if not point["partial"] else None
            if target:
                cell = main.cell(*target, value=f'=IF(V{i}="","-",V{i})')
                cell.number_format = MONEY
        for col, (key, letter) in enumerate(
            (
                ("date", "E"),
                ("days", "F"),
                ("units", "Q"),
                ("revenue", "R"),
                ("cost", "S"),
                ("profit", "T"),
                ("gmroi", "V"),
                ("margin", "U"),
                ("average_inventory", "K"),
                ("inventory_units", "I"),
                ("inventory", "J"),
                ("realization", "W"),
                ("remaining", "X"),
            )
        ):
            column = [3, 4, *range(7, 18)][col]
            cell = main.cell(n, column, f"={letter}{main.max_row}")
            cell.number_format = DATETIME if key == "date" else money.get(column, UNITS)
            heading(cell)
    sheet_style(main)
    book.save(path)


def step_row(main, name, point, summary_row, first, source_ends):
    i = main.max_row + 1

    def total(sheet, column):
        end = source_ends[sheet]
        if end < 2:
            return "0"
        source = f"'{sheet}'!"
        return (
            f"SUMPRODUCT(--EXACT({source}$B$2:$B${end},$A{i}),"
            f"--({source}$C$2:$C${end}=$B{i}),{source}${column}$2:${column}${end})"
        )

    def divide(numerator, denominator):
        return f'=IF({denominator}=0,"",{numerator}/{denominator})'

    stock = [f"={total('Запас', a)}+{total('Запас', b)}" for a, b in (("F", "H"), ("G", "I"))]
    sold = [f"={total('Продажи', column)}" for column in "HIJ"]
    cumulative = [f"=SUM({column}${first}:{column}{i})" for column in "LMN"]
    purchase = f"$F${summary_row}"
    row(
        main,
        (
            name,
            point["step"],
            point["start"],
            point["end"],
            point["date"],
            point["days"],
            point["duration"],
            "Да" if point["partial"] else "-",
            *stock,
            f"=AVERAGE(J${first}:J{i})",
            *sold,
            f"=M{i}-N{i}",
            divide(f"O{i}", f"M{i}"),
            *cumulative,
            f"=R{i}-S{i}",
            divide(f"T{i}", f"R{i}"),
            divide(f"T{i}", f"K{i}") if point["step"] else '=""',
            divide(f"S{i}", purchase),
            divide(f"J{i}", purchase),
        ),
        formats={
            9: UNITS,
            10: MONEY,
            11: MONEY,
            12: UNITS,
            13: MONEY,
            14: MONEY,
            15: MONEY,
            16: PERCENT,
            17: UNITS,
            18: MONEY,
            19: MONEY,
            20: MONEY,
            21: PERCENT,
            22: MONEY,
            23: PERCENT,
            24: PERCENT,
        },
        formulas=True,
    )


def diagnostic(sheet, entry):
    m, p, d = entry["metadata"], entry["purchase"], entry["diagnostics"]
    rows = [
        ("Код коллекции", m["code"]),
        ("Дата расчёта", m["calculated"]),
        ("Дата выгрузки", m["exported"]),
        ("Окончание сезона", m["season_end"]),
        ("Начало расчёта", m["start"]),
        ("Последняя допустимая точка", m["limit"]),
        ("Статус", m["status"]),
        ("Причина", m["reason"]),
        ("Закупка, ед.", p["quantity"]),
        ("Закупка, руб.", p["cost"]),
        ("Порог 15%, руб.", p["threshold"]),
        ("Дата достижения порога", m["threshold_date"]),
        ("Запас при достижении порога, руб.", m["threshold_stock"]),
        ("Граница плановой себестоимости", m["cost_boundary"]),
        ("Позиций закупки без себестоимости", p["missing_positions"]),
        ("Строк движений без себестоимости", d["missing_movements"]),
        ("Позиций запаса без себестоимости по всем точкам", d["missing_stock_positions"]),
        ("Исходных строк продаж без себестоимости", d["missing_sale_rows"]),
        ("Строк продаж по неопределённому каналу", d["unknown_channel_rows"]),
    ]
    for label, value in [*rows, *(("Предупреждение", warning) for warning in entry["warnings"])]:
        row(sheet, (m["name"], label, value), formats={3: UNITS if label.endswith("ед.") else MONEY})


def table(document, headers, rows):
    output = document.add_table(rows=1, cols=len(headers))
    for cell, value in zip(output.rows[0].cells, headers, strict=True):
        cell.text = value
    for values in rows:
        for cell, value in zip(output.add_row().cells, values, strict=True):
            cell.text = str(value)
    style_table(output)


def word(path, report, excel_name):
    document = Document()
    style_document(document)
    document.add_heading("Сезонный (коллекционный) GMROI", level=0)
    for entry in report["collections"]:
        m, s = entry["metadata"], entry["summary"]
        details = f"GMROI {fmt(s.get('gmroi'))}, {s['days']} дней." if s["days"] is not None else m["reason"]
        document.add_paragraph(f"{m['name']}: {details}")
    document.add_heading("Сравнение на полных шагах", level=1)
    if not any(
        value.get("gmroi") is not None
        for points in report["comparison"].values()
        for point in points
        for value in point["values"].values()
    ):
        document.add_paragraph("Нет полных шагов с рассчитанным GMROI.")
    for kind, points in report["comparison"].items():
        items = [row for row in report["collections"] if row["metadata"]["kind"] == kind]
        for offset in range(0, len(items), 4):
            batch = items[offset : offset + 4]
            ids = [r["metadata"]["id"] for r in batch]
            document.add_heading(SEASONS[kind], level=2)
            data_rows = [
                (point["days"], *(fmt(point["values"].get(i, {}).get("gmroi")) for i in ids))
                for point in points
            ]
            data_rows.append(
                (
                    "Итог, факт. дни",
                    *(
                        f"{r['summary']['days']} дн. / {fmt(r['summary'].get('gmroi'))}"
                        if r["summary"]["days"] is not None
                        else "-"
                        for r in batch
                    ),
                )
            )
            table(document, ("Дней", *(r["metadata"]["name"] for r in batch)), data_rows)
    document.add_heading("Итоги коллекций", level=1)
    for entry in report["collections"]:
        m, s, p = entry["metadata"], entry["summary"], entry["purchase"]
        document.add_heading(m["name"], level=2)
        table(
            document,
            ("Показатель", "Значение"),
            [
                (
                    "Срез / начало расчёта",
                    f"{m['calculated']:%d.%m.%Y} / {m['start']:%d.%m.%Y}"
                    if m["start"]
                    else f"{m['calculated']:%d.%m.%Y} / -",
                ),
                ("Закупка, руб.", fmt(p["cost"])),
                ("Выручка, руб.", fmt(s.get("revenue"))),
                ("Валовая прибыль, руб.", fmt(s.get("profit"))),
                ("Маржинальность", fmt(s.get("margin"), 100, " %")),
                ("Средний запас, руб.", fmt(s.get("average_inventory"))),
                ("Остаток, руб.", fmt(s.get("inventory"))),
                ("Реализация закупки", fmt(s.get("realization"), 100, " %")),
                ("GMROI", fmt(s.get("gmroi"))),
            ],
        )
    for title, lines in (
        ("Аналитические выводы", report["conclusions"]),
        ("Методика расчёта", report["method"]),
        (
            "Предупреждения и ограничения",
            [
                *report["warnings"],
                *report["limits"],
                *(
                    f"{r['metadata']['name']}: {note}"
                    for r in report["collections"]
                    for note in r["warnings"]
                ),
                *(issue["message"] for issue in report.get("source_issues", [])),
            ],
        ),
    ):
        document.add_heading(title, level=1)
        for line in lines:
            document.add_paragraph(line, style="List Bullet")
    document.add_paragraph(f"Файл Excel: {excel_name}")
    document.save(path)
