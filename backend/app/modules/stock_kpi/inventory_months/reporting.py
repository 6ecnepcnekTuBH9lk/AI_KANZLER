from app.shared.excel_styles import ERROR, NEUTRAL, SUCCESS, WARNING, conditional_fill, heading
from app.shared.word_styles import style_document
from docx import Document
from openpyxl import Workbook
from openpyxl.formatting.rule import FormulaRule
from openpyxl.utils import get_column_letter as letter
from openpyxl.workbook.properties import CalcProperties

from ..corporate_gmroi.analytics import fmt, money, percent
from ..corporate_gmroi.importers import add_months
from ..corporate_gmroi.models import GROUPS
from ..corporate_gmroi.reporting import DATE, PERCENT, QUANTITY, RATE, RUBLES, headers, tabular, word_table
from .metrics import BASE, BEFORE_BASE, BELOW, MET, MISSED, TOTAL, UNDEFINED
from .models import CHANNELS, NUMERIC, PERIODS
from .operations import TITLE

NAMES = (*GROUPS, TOTAL)
EXTRA = {
    "monthly3": "Среднемесячная себестоимость продаж за 3 месяца, руб.",
    "tim3": "TIM3",
    "monthly6": "Среднемесячная себестоимость продаж за 6 месяцев, руб.",
    "tim6": "TIM6",
}
VALUES = (*NUMERIC, *EXTRA)
RAW = ("date", "group", "name", *VALUES)
GROUP = ("date", "group", *VALUES)
WINDOW_LABELS = {3: "за 3 месяца", 6: "за 6 месяцев"}
DATA_LABELS = {
    "date": "Расчётная дата",
    "group": "Товарная группа",
    "name": "Вид номенклатуры",
    "warehouse_quantity": "Количество на складах, шт.",
    "warehouse_cost": "Стоимость на складах, руб.",
    "commission_quantity": "Количество у комиссионеров, шт.",
    "commission_cost": "Стоимость у комиссионеров, руб.",
    "quantity": "Общее количество запаса, шт.",
    "stock": "Общая стоимость запаса, руб.",
    "missing_stock_count": "Позиций запаса без себестоимости",
    "missing_warehouse": "Запас на складах без себестоимости, шт.",
    "missing_commission": "Запас у комиссионеров без себестоимости, шт.",
    **{
        f"{key}_{channel}{w}": f"{name}: {label} {WINDOW_LABELS[w]}, {unit}"
        for channel, (_, name) in CHANNELS.items()
        for w in PERIODS
        for key, label, unit in (
            ("q", "продано", "шт."),
            ("c", "себестоимость продаж", "руб."),
        )
    },
    **{
        f"{key}{w}": f"{label} {WINDOW_LABELS[w]}{unit}"
        for w in PERIODS
        for key, label, unit in (
            ("sold", "Общее количество продаж", ", шт."),
            ("sales", "Себестоимость продаж", ", руб."),
            ("missing_sales_count", "Позиций продаж без себестоимости", ""),
            ("missing_sold", "Продано без себестоимости", ", шт."),
            ("unknown_count", "Движений по неопределённому каналу", ""),
        )
    },
    **EXTRA,
}


def data_columns(keys):
    return [
        (
            key,
            DATA_LABELS[key],
            DATE
            if key == "date"
            else RATE
            if key.startswith("tim")
            else RUBLES
            if DATA_LABELS[key].endswith(", руб.")
            else QUANTITY
            if key in NUMERIC
            else None,
        )
        for key in keys
    ]


def addr(keys, field, row):
    return f"{letter(keys.index(field) + 1)}{row}"


def fixed(col, row):
    return "$" + col + "$" + str(row)


def interval(col, end):
    return fixed(col, 2) + ":" + fixed(col, end)


def ref(sheet, cell):
    return f"'{sheet}'!{cell}"


def formulas(row, keys):
    def cell(key):
        return addr(keys, key, row)

    result = {}
    for w in PERIODS:
        monthly = cell(f"monthly{w}")
        stock = cell("stock")
        result[f"monthly{w}"] = f"={cell(f'sales{w}')}/{w}"
        result[f"tim{w}"] = f'=IF(OR({stock}<0,{monthly}<=0),"",{stock}/{monthly})'
    return result


def source_sheets(source, data, raw, groups):
    base = data["source"]["base"]
    dates = sorted({p["date"] for p in data["points"]} | {base})
    raw_rows, group_rows = [], []
    index = {}
    for date in dates:
        for row in sorted(source.rows[date], key=lambda row: (GROUPS.index(row.group), str(row.id))):
            raw_rows.append(
                [
                    date,
                    row.group,
                    row.name.strip(),
                    *(getattr(row, key) for key in NUMERIC),
                    *formulas(len(raw_rows) + 2, RAW).values(),
                ]
            )
    tabular(raw, data_columns(RAW), raw_rows)
    last_raw = len(raw_rows) + 1
    raw.row_dimensions[1].height = 60
    raw.column_dimensions["C"].width = 34
    # Source names may begin with a formula marker. Export them as text.
    for row in range(2, last_raw + 1):
        raw[addr(RAW, "name", row)].data_type = "s"
    for date in dates:
        for name in NAMES:
            row = len(group_rows) + 2
            index[date, name] = row
            values = []
            for key in NUMERIC:
                if name == TOTAL:
                    values.append(f"=SUM({addr(GROUP, key, row - 3)}:{addr(GROUP, key, row - 1)})")
                else:
                    col = letter(RAW.index(key) + 1)
                    date_range, group_range = (
                        ref(raw.title, interval(letter(RAW.index(field) + 1), last_raw))
                        for field in ("date", "group")
                    )
                    values.append(
                        f"=SUMIFS({ref(raw.title, interval(col, last_raw))},"
                        f"{date_range},{addr(GROUP, 'date', row)},{group_range},{addr(GROUP, 'group', row)})"
                    )
            group_rows.append(
                [
                    date,
                    name,
                    *values,
                    *formulas(row, GROUP).values(),
                ]
            )
    tabular(groups, data_columns(GROUP), group_rows)
    groups.row_dimensions[1].height = 60
    return index


def status_formula(value, base_point, low, high, *, before=None, baseline=None):
    base_test = base_point if baseline is None else f"AND({base_point},ISNUMBER({baseline}),{baseline}>0)"
    evaluation = (
        f'IF(NOT(ISNUMBER({value})),"{UNDEFINED}",IF({base_test},"{BASE}",'
        f'IF(NOT(ISNUMBER({low})),"{UNDEFINED}",IF({value}>{high},"{MISSED}",'
        f'IF({value}<{low},"{BELOW}","{MET}")))))'
    )
    return "=" + (f'IF({before},"{BEFORE_BASE}",{evaluation})' if before else evaluation)


def colors(sheet, cells, status):
    for label, color in ((BASE, NEUTRAL), (MISSED, ERROR), (BELOW, WARNING), (MET, SUCCESS)):
        sheet.conditional_formatting.add(
            cells, FormulaRule(formula=[f'{status}="{label}"'], fill=conditional_fill(color))
        )


def goals(sheet, data, index):
    source = data["source"]
    legacy = source["schema_version"] == 1
    base = source["base"]
    sheet.append(
        [
            "Базовая дата",
            base,
            "Снижение от",
            source["min_reduction"] / 100,
            "Снижение до",
            source["max_reduction"] / 100,
            "Период выгрузки",
            report_period(source),
            "Период анализа",
            report_period(data["period"]),
        ]
    )
    sheet["B1"].number_format = DATE
    sheet["D1"].number_format = sheet["F1"].number_format = PERCENT
    headers(sheet)
    goal_index = {}
    for w in PERIODS:
        sheet.append([f"TIM{w}"])
        headers(sheet, sheet.max_row)
        names = [
            "Дата",
            "Группа",
            "Базовый TIM",
            "Нижняя граница",
            "Верхняя граница",
            "Фактический TIM",
            "К базе",
            "Статус",
        ]
        sheet.append(names)
        headers(sheet, sheet.max_row)
        start = sheet.max_row + 1
        for point in data["points"]:
            for name in NAMES:
                row = sheet.max_row + 1
                date = point["date"]
                goal_index[w, date, name] = row
                b = ref("Данные по группам", addr(GROUP, f"tim{w}", index[base, name]))
                v = ref("Данные по группам", addr(GROUP, f"tim{w}", index[date, name]))
                after = "" if legacy else f"A{row}>=$B$1,"
                sheet.append(
                    [
                        date,
                        name,
                        f"={b}",
                        f'=IF(AND({after}ISNUMBER(C{row}),C{row}>0),C{row}*(1-$F$1),"")',
                        f'=IF(AND({after}ISNUMBER(C{row}),C{row}>0),C{row}*(1-$D$1),"")',
                        f"={v}",
                        f'=IF(AND({after}ISNUMBER(F{row}),ISNUMBER(C{row}),C{row}>0),F{row}/C{row}-1,"")',
                        status_formula(
                            f"F{row}",
                            f"A{row}=$B$1",
                            f"D{row}",
                            f"E{row}",
                            before=None if legacy else f"A{row}<$B$1",
                            baseline=None if legacy else f"C{row}",
                        ),
                    ]
                )
                sheet[f"A{row}"].number_format = DATE
                sheet[f"G{row}"].number_format = PERCENT
                for col in "CDEF":
                    sheet[f"{col}{row}"].number_format = RATE
        colors(sheet, f"F{start}:H{sheet.max_row}", "$H" + str(start))
    scenario_table(sheet, data, index, goal_index)
    for col in "ABCDEFGHIJ":
        sheet.column_dimensions[col].width = 37 if col in "ABHJ" else 24
    sheet.freeze_panes = "C4"
    return goal_index


def scenario_table(sheet, data, index, goals):
    first, last = data["period"]["first"], data["period"]["last"]
    for w in PERIODS:
        fst, lst = (index[date, TOTAL] for date in (first, last))
        goal = goals[w, last, TOTAL]
        stock0, stock1 = (ref("Данные по группам", addr(GROUP, "stock", ri)) for ri in (fst, lst))
        v0, v1 = (ref("Данные по группам", addr(GROUP, f"monthly{w}", ri)) for ri in (fst, lst))
        t0 = ref("Данные по группам", addr(GROUP, f"tim{w}", fst))
        t1 = f"F{goal}"
        low, high = f"D{goal}", f"E{goal}"
        valid = f"AND(ISNUMBER({low}),{low}>0,{stock1}>0,{v1}>0)"
        missed = f'AND({valid},H{goal}="{MISSED}")'
        sheet.append([f"Сценарии TIM{w} - альтернативные, денежные значения в рублях"])
        headers(sheet, sheet.max_row)
        sheet.append(["Показатель", "Нижняя оценка", "Верхняя оценка"])
        headers(sheet, sheet.max_row)

        def pair(label, left, right, condition, form=RUBLES):
            sheet.append([label, f'=IF({condition},{left},"")', f'=IF({condition},{right},"")'])
            for c in sheet[sheet.max_row][1:3]:
                c.number_format = form

        pair(
            "Целевой запас",
            f"{v1}*{low}",
            f"{v1}*{high}",
            f"AND(ISNUMBER({low}),{low}>0,{stock1}>=0,{v1}>0)",
        )
        pair("Целевые продажи в месяц", f"{stock1}/{high}", f"{stock1}/{low}", valid)
        pair("Снижение запаса", f"{stock1}-{v1}*{high}", f"{stock1}-{v1}*{low}", missed)
        pair("Снижение запаса, %", f"1-{v1}*{high}/{stock1}", f"1-{v1}*{low}/{stock1}", missed, PERCENT)
        pair("Рост продаж в месяц", f"{stock1}/{high}-{v1}", f"{stock1}/{low}-{v1}", missed)
        pair("Рост продаж, %", f"{stock1}/{high}/{v1}-1", f"{stock1}/{low}/{v1}-1", missed, PERCENT)
        sheet.append([data["scenarios"][w]["message"]])
        sheet.append([f"Факторный анализ TIM{w}"])
        headers(sheet, sheet.max_row)
        if first == last:
            sheet.append(["Для сравнения нужны две даты."])
            continue
        for label, expr, form in (
            ("Общее изменение TIM", f"{t1}-{t0}", "0.0000"),
            ("Вклад запаса", f"({stock1}-{stock0})/{v0}", "0.0000"),
            ("Вклад продаж", f"{stock1}/{v1}-{stock1}/{v0}", "0.0000"),
            ("Изменение запаса", f"{stock1}-{stock0}", RUBLES),
            ("Изменение продаж в месяц", f"{v1}-{v0}", RUBLES),
            ("Изменение запаса, %", f'IF({stock0}>0,{stock1}/{stock0}-1,"")', PERCENT),
            ("Изменение продаж, %", f"{v1}/{v0}-1", PERCENT),
        ):
            sheet.append([label, f'=IF(AND(ISNUMBER({t0}),ISNUMBER({t1})),{expr},"")'])
            sheet[f"B{sheet.max_row}"].number_format = form


def dynamics(sheet, data, groups, goals):
    size = len(data["points"])
    for w in PERIODS:
        offset = sheet.max_row + 2 if sheet["A1"].value else 1
        sheet.cell(offset, 1, f"TIM{w}")
        sheet.cell(offset + 1, 1, "Товарная группа")
        for b, title in enumerate(
            ("Запас в месяцах", "Стоимость запаса, руб.", "Среднемесячные продажи, руб./мес.")
        ):
            left = 2 + b * size
            if size > 1:
                sheet.merge_cells(
                    start_row=offset, start_column=left, end_row=offset, end_column=left + size - 1
                )
            sheet.cell(offset, left, title)
        for i, name in enumerate(
            (*NAMES, "Изменение к базе", "Нижняя граница цели", "Верхняя граница цели", "Статус к цели"),
            offset + 2,
        ):
            sheet.cell(i, 1, name)
        for i, point in enumerate(data["points"], 2):
            date = point["date"]
            for j, key in enumerate((f"tim{w}", "stock", f"monthly{w}")):
                col = i + j * size
                label = date if j < 2 else f"{add_months(date, -w):%m.%Y} - {add_months(date, -1):%m.%Y}"
                cell = sheet.cell(offset + 1, col, label)
                if j < 2:
                    cell.number_format = DATE
                for k, name in enumerate(NAMES, offset + 2):
                    row = groups[date, name]
                    cell = sheet.cell(k, col, "=" + ref("Данные по группам", addr(GROUP, key, row)))
                    cell.number_format = RATE if j == 0 else RUBLES
                    if j == 0:
                        status = ref("Цель", f"H{goals[w, date, name]}")
                        # Excel conditional formatting requires a same-sheet reference or INDIRECT.
                        colors(sheet, cell.coordinate, f'INDIRECT("{status}")')
                sheet.column_dimensions[letter(col)].width = 22
            t = goals[w, date, TOTAL]
            sheet.cell(offset + 6, i, "=" + ref("Цель", f"G{t}")).number_format = PERCENT
            for line, column in ((7, "D"), (8, "E")):
                sheet.cell(offset + line, i, "=" + ref("Цель", f"{column}{t}")).number_format = RATE
            sheet.cell(offset + 9, i, "=" + ref("Цель", f"H{t}"))
        headers(sheet, offset)
        headers(sheet, offset + 1)
        for cell in sheet[offset + 5]:
            heading(cell)
    sheet.freeze_panes = "B3"
    sheet.column_dimensions["A"].width = 39


def workbook(path, source, report):
    book = Workbook()
    book.calculation = CalcProperties(calcMode="auto", fullCalcOnLoad=True, forceFullCalc=True)
    dyn = book.active
    dyn.title = "Динамика TIM"
    target, findings, group, raw = (
        book.create_sheet(name) for name in ("Цель", "Выводы", "Данные по группам", "TIM по видам")
    )
    index = source_sheets(source, report, raw, group)
    goal_index = goals(target, report, index)
    dynamics(dyn, report, index, goal_index)
    findings.append(["Аналитические выводы"])
    headers(findings)
    from openpyxl.styles import Alignment

    for line in report["conclusions"]:
        findings.append([line])
        findings.cell(findings.max_row, 1).alignment = Alignment(wrap_text=True, vertical="center")
        findings.row_dimensions[findings.max_row].height = 54
    findings.column_dimensions["A"].width = 115
    findings.freeze_panes = "A2"
    for sheet in book:
        sheet.sheet_view.showGridLines = True
    book.save(path)


def bounds(low, high, renderer=fmt):
    return "-" if low is None else f"{renderer(low)} - {renderer(high)}"


def span(value, renderer):
    return bounds(*value, renderer) if value is not None else "-"


def report_period(period):
    return f"{period['first']:%d.%m.%Y} - {period['last']:%d.%m.%Y}"


def word(path, report, excel_name):
    doc = Document()
    style_document(doc)
    doc.add_heading(TITLE, 0)
    source = report["source"]
    doc.add_paragraph(f"Период выгрузки: {report_period(source)}.")
    doc.add_paragraph(
        f"Период анализа: {report_period(report['period'])}. Базовая дата: {source['base']:%d.%m.%Y}."
    )
    doc.add_paragraph(
        f"Цель - снижение TIM на {fmt(source['min_reduction'])}-{fmt(source['max_reduction'])}% относительно базы."
    )
    points = report["points"]
    for w in PERIODS:
        doc.add_heading(f"TIM{w} - выполнение цели", 1)
        rows = []
        for g in points[-1]["groups"]:
            goal = g["goals"][w]
            rows.append(
                [
                    g["name"],
                    fmt(goal["base"]),
                    bounds(goal["low"], goal["high"]),
                    fmt(g[f"tim{w}"]),
                    percent(goal["change"]),
                    goal["status"],
                ]
            )
        word_table(
            doc,
            ["Группа", "База", "Цель, мес.", "Факт, мес.", "К базе", "Статус"],
            rows,
            widths=[4.3, 1.4, 2.7, 1.5, 1.7, 5.4],
        )
        doc.add_heading(f"Динамика TIM{w}", 1)
        for i in range(0, len(points), 5):
            batch = points[i : i + 5]
            for key, label, render in (
                (f"tim{w}", "Запас в месяцах", fmt),
                ("stock", "Запас, млн руб.", fmt_millions),
                (f"monthly{w}", "Продажи, млн руб./мес.", fmt_millions),
            ):
                doc.add_heading(label, 2)
                values = [
                    [name, *(render(p["groups"][gi][key]) for p in batch)] for gi, name in enumerate(NAMES)
                ]
                if key == f"tim{w}":
                    gs = [p["groups"][-1]["goals"][w] for p in batch]
                    values += [
                        ["Изменение к базе", *(percent(x["change"]) for x in gs)],
                        ["Целевой диапазон", *(bounds(x["low"], x["high"]) for x in gs)],
                        ["Статус", *(x["status"] for x in gs)],
                    ]
                labels = [
                    f"{add_months(p['date'], -w):%m.%Y} - {add_months(p['date'], -1):%m.%Y}"
                    if key == f"monthly{w}"
                    else f"{p['date']:%m.%Y}"
                    for p in batch
                ]
                word_table(
                    doc, ["Группа", *labels], values, widths=[4.5, *([12.5 / len(batch)] * len(batch))]
                )
        doc.add_heading(f"Сценарии TIM{w}", 2)
        sc = report["scenarios"][w]
        doc.add_paragraph("Сценарии альтернативны. Каждый предполагает изменение одного показателя.")
        for label, key, render in (
            ("Целевой запас", "stock_range", money),
            ("Снижение запаса", "stock_change", money),
            ("Снижение запаса, %", "stock_rate", percent),
            ("Целевые месячные продажи", "sales_range", money),
            ("Рост месячных продаж", "sales_change", money),
            ("Рост месячных продаж, %", "sales_rate", percent),
        ):
            doc.add_paragraph(f"{label}: {span(sc[key], render).rstrip('.')}.")
        if sc["message"]:
            doc.add_paragraph(sc["message"])
        doc.add_heading(f"Факторный анализ TIM{w}", 2)
        f = report["factors"][w]
        if f:
            doc.add_paragraph(
                f"Изменение {fmt(f['total'], 4, signed=True)} мес. Вклад запаса {fmt(f['stock'], 4, signed=True)}, вклад продаж {fmt(f['sales'], 4, signed=True)}."
            )
            doc.add_paragraph(
                f"Запас изменился на {money(f['stock_change'])} ({percent(f['stock_rate'])}), месячные продажи - на {money(f['sales_change'])} ({percent(f['sales_rate'])})."
            )
        else:
            doc.add_paragraph("Для разложения нужны две даты с определённым TIM.")
    if any(report["structure"].values()):
        doc.add_heading("Изменение товарного запаса", 1)
        for key, label in (("up", "Крупнейшие увеличения"), ("down", "Крупнейшие уменьшения")):
            if entries := report["structure"][key]:
                doc.add_heading(label, 2)
                word_table(
                    doc,
                    [
                        "Вид",
                        "Группа",
                        "Было, млн руб.",
                        "Стало, млн руб.",
                        "Изменение, млн руб.",
                        "Изменение, %",
                    ],
                    [
                        [
                            r["name"],
                            r["group"],
                            fmt_millions(r["first"]),
                            fmt_millions(r["last"]),
                            fmt_millions(r["change"]),
                            percent(r["rate"]),
                        ]
                        for r in entries
                    ],
                    widths=[4.1, 3.8, 2.2, 2.2, 2.5, 2.2],
                )
    for title, lines in (
        ("Аналитические выводы", report["conclusions"]),
        ("Методика и ограничения", [*report["method"], *report["limits"]]),
    ):
        doc.add_heading(title, 1)
        for line in lines:
            doc.add_paragraph(line, style="List Bullet")
    doc.add_paragraph(f"Файл Excel: {excel_name}")
    doc.save(path)


def fmt_millions(value):
    return money(value).removesuffix(" млн руб.")
