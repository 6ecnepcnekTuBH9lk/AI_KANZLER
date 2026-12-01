from app.shared.excel_styles import WARNING, conditional_fill, heading, text_font
from app.shared.word_styles import style_document
from docx import Document
from openpyxl import Workbook
from openpyxl.formatting.rule import FormulaRule
from openpyxl.styles import Alignment
from openpyxl.utils import get_column_letter
from openpyxl.workbook.properties import CalcProperties

from ..corporate_gmroi.analytics import fmt, percent
from ..corporate_gmroi.reporting import DATE, PERCENT, RUBLES, tabular, word_table
from .analytics import pp
from .metrics import MATRIX_LABELS, old_arrival, old_collection
from .models import AGE_LABELS, TOTAL

TITLE = "Доля старого запаса"
QUANTITY = "#,##0.###"
METRICS = {
    "share_collection": "Доля старого запаса по коллекции",
    "share_arrival": "Доля старого запаса по поступлению",
    "old_collection": "Стоимость старого запаса по коллекции, млн руб.",
    "old_arrival": "Стоимость старого запаса по поступлению, млн руб.",
    "cost": "Общая стоимость запаса, млн руб.",
}
DATA = (
    ("date", "Расчётная дата", DATE),
    ("group", "Товарная группа", None),
    ("collection", "Коллекция", None),
    ("age", "Последнее внешнее поступление", None),
    ("positions", "Позиций номенклатуры", "0"),
    ("warehouse_quantity", "Количество на складах, шт.", QUANTITY),
    ("warehouse_cost", "Стоимость на складах, руб.", RUBLES),
    ("consignment_quantity", "Количество у комиссионеров, шт.", QUANTITY),
    ("consignment_cost", "Стоимость у комиссионеров, руб.", RUBLES),
    ("quantity", "Общее количество запаса, шт.", QUANTITY),
    ("cost", "Общая стоимость запаса, руб.", RUBLES),
    ("classification", "Классификация по коллекции", None),
    ("arrival", "Классификация по поступлению", None),
    ("missing_positions", "Позиций без себестоимости", "0"),
    ("warehouse_missing", "На складах без себестоимости, шт.", QUANTITY),
    ("consignment_missing", "У комиссионеров без себестоимости, шт.", QUANTITY),
)
FACTORS = (
    ("first", "Начало", DATE),
    ("last", "Конец", DATE),
    ("initial", "Доля на начало", PERCENT),
    ("stock", "Изменение запаса", PERCENT),
    ("classification", "Изменение классификации", PERCENT),
    ("delta", "Общее изменение", PERCENT),
    ("final", "Доля на конец", PERCENT),
    ("money_stock", "Вклад запаса, руб.", RUBLES),
    ("money_classification", "Вклад классификации, руб.", RUBLES),
    ("money_delta", "Общее изменение, руб.", RUBLES),
)


def status(old):
    return "Старый" if old else "Новый"


def mode(classification):
    return "Пользовательский" if classification["manual"] else "Календарный"


def apply_rows(source, data):
    for point in data["points"]:
        names = set(point["classification"]["names"])
        for r in source.rows[point["date"]]:
            yield [
                getattr(r, key)
                if key not in {"age", "classification", "arrival"}
                else AGE_LABELS[r.age]
                if key == "age"
                else status(old_collection(r, names))
                if key == "classification"
                else status(old_arrival(r))
                for key, _, _ in DATA
            ]


def ranges(end):
    return {
        key: f"'Данные'!${col}$2:${col}${end}"
        for i, (key, _, _) in enumerate(DATA, 1)
        for col in [get_column_letter(i)]
    }


def total(columns, key, criteria, *, collection=None):
    if collection is not None:
        masks = [f"--({columns[field]}={test})" for field, test in criteria]
        exact = f"--EXACT({columns['collection']},{collection})"
        return "SUMPRODUCT(" + ",".join([*masks, exact, columns[key]]) + ")"
    arguments = [columns[key], *(v for field, test in criteria for v in (columns[field], test))]
    return "SUMIFS(" + ",".join(arguments) + ")"


def group_criteria(when, group=None):
    criteria = [("date", when)]
    return criteria + [("group", group)] if group else criteria


def ratio(top, bottom):
    return f'=IF(({bottom})<=0,"-",({top})/({bottom}))'


def append(sheet, values, *, header=False, formats=None, row_index=None):
    sheet.append(values)
    index = sheet.max_row if row_index is None else row_index
    cells = next(sheet.iter_rows(min_row=index, max_row=index, max_col=len(values)))
    for i, cell in enumerate(cells):
        if header:
            heading(cell)
            cell.alignment = Alignment(wrap_text=True, vertical="center")
            if cell.data_type == "f":
                cell.data_type = "s"
        else:
            cell.font = text_font()
        if formats and i in formats:
            cell.number_format = formats[i]
    if header:
        sheet.row_dimensions[index].height = 32


def note(sheet, line, width=6):
    append(sheet, [line])
    cell = sheet.cell(sheet.max_row, 1)
    if cell.data_type == "f":
        cell.data_type = "s"
    sheet.merge_cells(start_row=cell.row, start_column=1, end_row=cell.row, end_column=width)
    cell.alignment = Alignment(wrap_text=True, vertical="center")
    sheet.row_dimensions[cell.row].height = min(115, 18 * (1 + len(line) // 95))


def parameters(data):
    p, s = data["period"], data["source"]
    return [
        f"Период выгрузки: {s['first']:%d.%m.%Y} - {s['last']:%d.%m.%Y}.",
        f"Период анализа: {p['first']:%d.%m.%Y} - {p['last']:%d.%m.%Y}.",
        f"Актуальность данных: {s['exported']:%d.%m.%Y %H:%M}.",
        "NOS всегда относится к новому запасу по обоим способам.",
    ]


def overview(sheet, data, columns):
    append(sheet, [TITLE], header=True)
    for line in parameters(data):
        note(sheet, line)
    point = data["points"][-1]
    selected = ", ".join(point["classification"]["names"]) or "только NOS"
    note(sheet, f"{mode(point['classification'])} перечень на {point['date']:%d.%m.%Y}: {selected}.")
    append(sheet, ["Расчётная дата", point["date"]], formats={1: DATE})
    date_cell = f"$B${sheet.max_row}"
    append(
        sheet,
        [
            "Группа",
            "Запас, млн руб.",
            "Старый по коллекции, млн руб.",
            "Доля",
            "Старый по поступлению, млн руб.",
            "Доля",
        ],
        header=True,
    )
    for group in point["groups"]:
        row = sheet.max_row + 1
        criteria = group_criteria(date_cell, None if group["name"] == TOTAL else f"A{row}")
        values = [
            group["name"],
            "=" + total(columns, "cost", criteria) + "/1000000",
            "=" + total(columns, "cost", criteria + [("classification", '"Старый"')]) + "/1000000",
            ratio(f"C{row}", f"B{row}"),
            "=" + total(columns, "cost", criteria + [("arrival", '"Старый"')]) + "/1000000",
            ratio(f"E{row}", f"B{row}"),
        ]
        append(sheet, values, formats={1: RUBLES, 2: RUBLES, 3: PERCENT, 4: RUBLES, 5: PERCENT})
        if group["name"] == TOTAL:
            for cell in sheet[row]:
                heading(cell)
    company = sheet.max_row
    append(
        sheet,
        ["Разница способов", f"=E{company}-C{company}", ratio(f"B{sheet.max_row + 1}", f"B{company}")],
        formats={1: RUBLES, 2: PERCENT},
    )
    append(
        sheet,
        ["Возрастная структура", "Позиций", "Запас, шт.", "Стоимость, руб.", "Доля", "Из них NOS, руб."],
        header=True,
    )
    for age in AGE_LABELS.values():
        row = sheet.max_row + 1
        criteria = group_criteria(date_cell) + [("age", f"A{row}")]
        append(
            sheet,
            [
                age,
                *("=" + total(columns, key, criteria) for key in ("positions", "quantity", "cost")),
                ratio(f"D{row}", f"B{company}*1000000"),
                "=" + total(columns, "cost", criteria, collection='"NOS"'),
            ],
            formats={2: QUANTITY, 3: RUBLES, 4: PERCENT, 5: RUBLES},
        )
    append(sheet, ["Сравнение способов", "Стоимость, руб.", "Запас, шт.", "Позиций", "Доля"], header=True)
    for i, label in enumerate(MATRIX_LABELS):
        row = sheet.max_row + 1
        criteria = group_criteria(date_cell) + [
            ("classification", f'"{status(i >= 2)}"'),
            ("arrival", f'"{status(bool(i % 2))}"'),
        ]
        append(
            sheet,
            [
                label,
                *("=" + total(columns, key, criteria) for key in ("cost", "quantity", "positions")),
                ratio(f"B{row}", f"B{company}*1000000"),
            ],
            formats={1: RUBLES, 2: QUANTITY, 4: PERCENT},
        )
    group = point["groups"][-1]
    append(
        sheet,
        ["NOS", "Всего, руб.", "До 6 месяцев, руб.", "Старше 6 месяцев, руб.", "Без поступления, руб."],
        header=True,
    )
    append(
        sheet,
        ["Стоимость", *(group[k] for k in ("nos", "nos_recent", "nos_older", "nos_unknown"))],
        formats={i: RUBLES for i in range(1, 5)},
    )
    append(sheet, ["Факторное сравнение"], header=True)
    if factors := data["factors"]:
        note(
            sheet,
            f"Доля {percent(factors['initial'])} - {percent(factors['final'])}. Вклад запаса {pp(factors['stock'])}. Вклад классификации {pp(factors['classification'])}.",
        )
        append(
            sheet,
            [
                "Изменение стоимости, руб.",
                factors["money_delta"],
                factors["money_stock"],
                factors["money_classification"],
            ],
            formats={1: RUBLES, 2: RUBLES, 3: RUBLES},
        )
    else:
        note(sheet, "Для факторного сравнения нужны две даты.")
    for title, lines in (("Аналитические выводы", data["conclusions"]), ("Методика расчёта", data["method"])):
        append(sheet, [title], header=True)
        for line in lines:
            note(sheet, line)
    layout(sheet, (46, 22, 24, 24, 24, 24))
    sheet.freeze_panes = "B9"


def dynamics(sheet, data, columns):
    groups = [g["name"] for g in data["points"][0]["groups"]]
    for metric, label in METRICS.items():
        share = metric.startswith("share")
        method = "classification" if metric.endswith("collection") else "arrival"
        append(sheet, [label], header=True)
        append(
            sheet,
            ["Товарная группа", *(p["date"] for p in data["points"])],
            header=True,
            formats={i: DATE for i in range(1, len(data["points"]) + 1)},
        )
        header = sheet.max_row
        for group in groups:
            row = sheet.max_row + 1
            values = []
            for index in range(2, len(data["points"]) + 2):
                col = get_column_letter(index)
                criteria = group_criteria(f"{col}${header}", None if group == TOTAL else f"A{row}")
                base = total(columns, "cost", criteria)
                old = total(columns, "cost", criteria + [(method, '"Старый"')])
                values.append(
                    ratio(old, base) if share else "=" + (base if metric == "cost" else old) + "/1000000"
                )
            append(
                sheet,
                [group, *values],
                formats={i: PERCENT if share else RUBLES for i in range(1, len(values) + 1)},
            )
    append(sheet, ["Дата", "Способ", "Новые коллекции"], header=True)
    for p in data["points"]:
        cls = p["classification"]
        append(sheet, [p["date"], mode(cls), ", ".join(cls["names"]) or "Только NOS"], formats={0: DATE})
        sheet.cell(sheet.max_row, 3).data_type = "s"
        if cls["names"]:
            sheet.merge_cells(start_row=sheet.max_row, start_column=3, end_row=sheet.max_row, end_column=10)
            sheet.cell(sheet.max_row, 3).alignment = Alignment(wrap_text=True)
            sheet.row_dimensions[sheet.max_row].height = 30
    append(sheet, ["Изменения между соседними датами"], header=True)
    append(sheet, [*(label for _, label, _ in FACTORS), "Перечень"], header=True)
    for row in data["monthly"]:
        append(
            sheet,
            [
                *(row[key] for key, _, _ in FACTORS),
                "Пользовательский"
                if row["manual"]
                else "Календарная смена"
                if row["changed"]
                else "Без изменений",
            ],
            formats={i: style for i, (_, _, style) in enumerate(FACTORS)},
        )
    layout(sheet, (52, *([21] * (sheet.max_column - 1))))
    sheet.freeze_panes = "B3"


def collections(sheet, data, columns):
    headers = (
        "Расчётная дата",
        "Группа",
        "Коллекция",
        "Классификация",
        *AGE_LABELS.values(),
        "Общий запас, руб.",
        "Старый по коллекции, руб.",
        "Старый по поступлению, руб.",
        "Доля по поступлению",
    )
    append(sheet, headers, header=True)
    entries = (
        (point["date"], item)
        for point in data["points"]
        for item in point["collections"]
        if item["group"] != TOTAL
    )
    for r, (day, item) in enumerate(entries, 2):
        criteria = group_criteria(f"A{r}", f"B{r}")
        append(
            sheet,
            [
                day,
                item["group"],
                item["collection"],
                status(item["old"]),
                *(
                    "="
                    + total(
                        columns,
                        "cost",
                        criteria + [("age", f"${get_column_letter(i)}$1")],
                        collection=f"C{r}",
                    )
                    for i in range(5, 10)
                ),
                f"=SUM(E{r}:I{r})",
                "=" + total(columns, "cost", criteria + [("classification", '"Старый"')], collection=f"C{r}"),
                "=" + total(columns, "cost", criteria + [("arrival", '"Старый"')], collection=f"C{r}"),
                ratio(f"L{r}", f"J{r}"),
            ],
            row_index=r,
            formats={0: DATE, **{i: RUBLES for i in range(4, 12)}, 12: PERCENT},
        )
        sheet.cell(r, 3).data_type = "s"
    layout(sheet, (18, 35, 42, 18, *([21] * 9)))
    sheet.freeze_panes = "D2"
    sheet.auto_filter.ref = sheet.dimensions


def layout(sheet, widths):
    sheet.sheet_view.showGridLines = True
    for i, width in enumerate(widths, 1):
        sheet.column_dimensions[get_column_letter(i)].width = width


def workbook(path, source, data):
    book = Workbook()
    book.calculation = CalcProperties(calcMode="auto", fullCalcOnLoad=True, forceFullCalc=True)
    sheet = book.active
    sheet.title = "Итог"
    trend, details, collections_sheet = (
        book.create_sheet(name) for name in ("Динамика", "Данные", "По коллекциям")
    )
    tabular(details, DATA, apply_rows(source, data))
    details.row_dimensions[1].height = 54
    details.column_dimensions["C"].width = 38
    details.column_dimensions["D"].width = 30
    for row in range(2, details.max_row + 1):
        details.cell(row, 3).data_type = "s"
    details.conditional_formatting.add(
        f"A2:P{details.max_row}",
        FormulaRule(
            formula=['OR(MIN($F2:$K2)<0,$N2>0,$D2="Нет внешнего поступления",$C2="Коллекция не указана")'],
            fill=conditional_fill(WARNING),
        ),
    )
    columns = ranges(details.max_row)
    overview(sheet, data, columns)
    dynamics(trend, data, columns)
    collections(collections_sheet, data, columns)
    book.save(path)


def millions(value):
    return fmt(value / 1000000)


def word(path, data, excel_name):
    document = Document()
    style_document(document)
    document.add_heading(TITLE, 0)
    for line in parameters(data):
        document.add_paragraph(line)
    point = data["points"][-1]
    company = point["groups"][-1]
    cls = point["classification"]
    document.add_paragraph(
        f"{mode(cls)} перечень на {point['date']:%d.%m.%Y}: "
        + (", ".join(cls["names"]) or "только NOS")
        + "."
    )
    document.add_heading("Итоговые показатели", 1)
    word_table(
        document,
        ["Группа", "Запас, млн руб.", "По коллекции, млн руб.", "Доля", "По поступлению, млн руб.", "Доля"],
        [
            [
                g["name"],
                millions(g["cost"]),
                millions(g["old_collection"]),
                percent(g["share_collection"]),
                millions(g["old_arrival"]),
                percent(g["share_arrival"]),
            ]
            for g in point["groups"]
        ],
        widths=[4.4, 2.3, 3.2, 1.8, 3.5, 1.8],
    )
    document.add_heading("Динамика", 1)
    word_table(
        document,
        ["Месяц", "Запас, млн руб.", "По коллекции", "По поступлению"],
        [
            [
                p["date"].strftime("%m.%Y"),
                millions(p["groups"][-1]["cost"]),
                percent(p["groups"][-1]["share_collection"]),
                percent(p["groups"][-1]["share_arrival"]),
            ]
            for p in data["points"]
        ],
    )
    document.add_heading("Возрастная структура", 1)
    word_table(
        document,
        ["Поступление", "Запас, млн руб.", "Доля", "Из них NOS, млн руб."],
        [[a["age"], millions(a["cost"]), percent(a["share"]), millions(a["nos"])] for a in company["ages"]],
    )
    document.add_heading("Сравнение способов", 1)
    word_table(
        document,
        ["Классификация", "Запас, млн руб.", "Доля"],
        [[r["label"], millions(r["cost"]), percent(r["share"])] for r in company["matrix"]],
        widths=[9, 4, 4],
    )
    if data["seasons"]:
        document.add_heading("Крупнейшие старые сезоны и коллекции", 1)
        word_table(
            document,
            ["Сезон или коллекция", "Запас, млн руб.", "Доля в старом запасе"],
            [[r["name"], millions(r["cost"]), percent(r["share"])] for r in data["seasons"][:5]],
            widths=[8, 4, 5],
        )
    document.add_heading("Факторный анализ", 1)
    if factor := data["factors"]:
        word_table(
            document,
            ["Показатель", "Доля или вклад", "Вклад, млн руб."],
            [
                ["Доля на начало", percent(factor["initial"]), "-"],
                ["Изменение структуры и оценки", pp(factor["stock"]), millions(factor["money_stock"])],
                [
                    "Изменение классификации",
                    pp(factor["classification"]),
                    millions(factor["money_classification"]),
                ],
                ["Общее изменение", pp(factor["delta"]), millions(factor["money_delta"])],
                ["Доля на конец", percent(factor["final"]), "-"],
            ],
            widths=[8, 4, 5],
        )
    else:
        document.add_paragraph("Для сравнения нужны две расчётные даты.")
    document.add_heading("NOS", 1)
    document.add_paragraph(
        f"Доля NOS {percent(company['nos_share'])}. Стоимость {millions(company['nos'])} млн руб. Без найденного поступления {millions(company['nos_unknown'])} млн руб."
    )
    for title, lines in (("Аналитические выводы", data["conclusions"]), ("Методика расчёта", data["method"])):
        document.add_heading(title, 1)
        for line in lines:
            document.add_paragraph(line, style="List Bullet")
    document.add_paragraph(f"Файл Excel: {excel_name}")
    document.save(path)
