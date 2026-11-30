"""Populate the approved workbook template for the current reporting contract."""

import re
from collections import defaultdict
from copy import copy
from datetime import date, timedelta
from itertools import chain
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from app.core.exceptions import IntegrityError
from app.modules.merchandise.metrics import ratio
from app.shared.excel_styles import (
    BLACK,
    ERROR,
    HEADER,
    NEUTRAL,
    SUCCESS,
    WARNING,
    conditional_fill,
    heading,
    mark,
    plain_number_format,
)
from openpyxl import load_workbook
from openpyxl.styles import PatternFill
from openpyxl.styles.colors import Color
from openpyxl.utils import column_index_from_string, get_column_letter
from openpyxl.worksheet.cell_range import CellRange

CONTROL = [
    "article",
    "code",
    "category",
    "type",
    "entry",
    "age",
    "base",
    "target",
    "season_plan",
    "plan_week",
    "current_week",
    "week_gap",
    "week_ratio",
    "plan_units",
    "season_fact",
    "execution",
    "previous_week",
    "st_week",
    "avg2",
    "avg4",
    "wow",
    "tempo_signal",
    "required",
    "pace_ratio",
    "forecast_st",
    "status",
    "cause",
    "price_decision",
    "recommendation",
    "second_date",
    "second_qty",
    "size_availability",
    "cover",
]
WB = [
    "article",
    "code",
    "category",
    "entry",
    "base",
    "target",
    "season_plan",
    "plan_week",
    "current_week",
    "week_ratio",
    "plan_units",
    "season_fact",
    "execution",
    "st_week",
    "tempo_signal",
    "required",
    "forecast_st",
    "status",
    "cause",
    "price_decision",
    "recommendation",
    "size_availability",
    "cover",
]
DATE_FIELDS = {"entry", "deadline", "second_date", "review_date"}


def value(row, key):
    data = row.get(key)
    return date.fromisoformat(data) if data and key in DATE_FIELDS else data


def set_cell(cell, data):
    cell.value = data
    if isinstance(data, str):
        cell.data_type = "s"


def replace_layout(sheet, header, columns, data, mapping, code_style, *, week_styles=None):
    last = sheet.max_row
    widths = {
        col: dim
        for key, dim in sheet.column_dimensions.items()
        for col in range(
            dim.min or column_index_from_string(key), (dim.max or column_index_from_string(key)) + 1
        )
    }
    rules = [
        (list(rule.sqref.ranges), list(sheet.conditional_formatting[rule]))
        for rule in sheet.conditional_formatting
    ]
    titles = [(sheet.cell(i, 1).value, sheet.row_dimensions[i].height) for i in range(1, header)]
    merged = [copy(rng) for rng in sheet.merged_cells.ranges]
    for area in list(sheet.merged_cells.ranges):
        sheet.unmerge_cells(str(area))
    max_col = sheet.max_column
    source_to_dest = {src: dst for dst, src in enumerate(mapping, 1) if src is not None}
    styles = [
        (
            sheet.cell(header, src)._style if src else code_style[0],
            sheet.cell(header + 1, src)._style if src else code_style[1],
        )
        for src in mapping
    ]
    for row in sheet.iter_rows(min_row=header, max_row=last, max_col=max_col):
        for cell in row:
            cell.value = None
            cell._style = None
    if last > header + len(data):
        sheet.delete_rows(header + len(data) + 1, last - header - len(data))
    sheet.column_dimensions.clear()
    for dest, src in enumerate(mapping, 1):
        if src:
            dimension = widths.get(src)
        else:
            dimension = code_style[2]
        if dimension:
            key = get_column_letter(dest)
            sheet.column_dimensions[key] = copy(dimension)
            sheet.column_dimensions[key].min = sheet.column_dimensions[key].max = dest
            sheet.column_dimensions[key].index = key
    for rng in merged:
        sheet.merge_cells(
            start_row=rng.min_row,
            end_row=rng.max_row,
            start_column=rng.min_col,
            end_column=len(columns) if rng.max_col == max_col else rng.max_col,
        )
    for i, (title, height) in enumerate(titles, 1):
        set_cell(sheet.cell(i, 1), title)
        if height is not None:
            sheet.row_dimensions[i].height = height
    for col, label in enumerate(columns, 1):
        cell = sheet.cell(header, col)
        set_cell(cell, label)
        cell._style = (week_styles or {}).get(col, styles[col - 1])[0]
    for i, row in enumerate(data, header + 1):
        for col, item in enumerate(row, 1):
            cell = sheet.cell(i, col)
            set_cell(cell, item)
            cell._style = (week_styles or {}).get(col, styles[col - 1])[1]
            if columns[col - 1] == "Код":
                cell.number_format = "@"
        if i > last:
            sheet.row_dimensions[i].height = sheet.row_dimensions[header + 1].height
    for key in list(sheet.conditional_formatting):
        del sheet.conditional_formatting[str(key.sqref)]
    for ranges, original in rules:
        if not data:
            continue
        for rng in ranges:
            left, right = source_to_dest.get(rng.min_col), source_to_dest.get(rng.max_col)
            if not left or not right:
                continue
            new = CellRange(min_col=left, max_col=right, min_row=rng.min_row, max_row=header + len(data))
            for rule in original:
                replacement = copy(rule)
                if rule.type == "expression":
                    replacement.formula = [
                        re.sub(
                            rf"(?<![A-Z]){get_column_letter(rng.min_col)}(?=\$?\d)",
                            get_column_letter(left),
                            formula,
                        )
                        for formula in rule.formula
                    ]
                sheet.conditional_formatting.add(str(new), replacement)


def comparable(rows, plan, fact):
    pairs = [(row[plan], row[fact]) for row in rows if row[plan] is not None and row[fact] is not None]
    if not pairs:
        return None, None, None
    planned, actual = (sum(items) for items in zip(*pairs, strict=True))
    return planned, actual, ratio(actual, planned)


def counts(rows):
    return [
        sum(row["status"] == status for row in rows)
        for status in (
            "ХИТ",
            "В ПЛАНЕ",
            "РИСК",
            "АУТСАЙДЕР",
            "НЕДОСТАТОЧНО ДАННЫХ",
        )
    ]


def week_date(label, start_year):
    match = re.match(r"W(\d{2})\s+(\d{2})\.(\d{2})", str(label or ""))
    if not match:
        return None
    month = int(match[3])
    return date(start_year + (month < 6), month, int(match[2]))


def weekly_table(sheet, row, data, fixed_keys, control, season_year, original_week, code_style):
    fixed = len(fixed_keys) - 1
    wanted = {}
    for col in range(fixed + 1, sheet.max_column):
        if day := week_date(sheet.cell(row, col).value, season_year):
            wanted[day] = col
    normal = next(
        (col for day, col in wanted.items() if f"W{day.isocalendar().week:02d}" != original_week), fixed + 1
    )
    highlighted = next(
        (col for day, col in wanted.items() if f"W{day.isocalendar().week:02d}" == original_week),
        normal,
    )
    by_sku = [
        {date.fromisoformat(point["week_start"]): point["units"] for point in item["weekly_plan"]}
        for item in data
    ]
    weeks = sorted(set(wanted).union(*by_sku))
    fields = [sheet.cell(row, col).value for col in range(1, fixed + 1)]
    fields.insert(1, "Код")
    headers = fields + [
        f"W{day.isocalendar().week:02d}\n{day:%d.%m}–{day + timedelta(days=6):%d.%m}" for day in weeks
    ]
    headers += [sheet.cell(row, sheet.max_column).value]
    mapping = [1, None, *range(2, fixed + 1), *(wanted.get(day, normal) for day in weeks), sheet.max_column]
    values = [
        [
            *(value(item, key) for key in fixed_keys),
            *(units.get(day, 0) if units else None for day in weeks),
            sum(units.values()) if units else None,
        ]
        for item, units in zip(data, by_sku, strict=True)
    ]
    week_styles = {}
    for idx, day in enumerate(weeks, len(fixed_keys) + 1):
        reference = highlighted if day + timedelta(days=6) == control else normal
        week_styles[idx] = (sheet.cell(row, reference)._style, sheet.cell(row + 1, reference)._style)
    replace_layout(sheet, row, headers, values, mapping, code_style, week_styles=week_styles)


# Colors in the approved report template. The yellow static fill marks the
# control week, while yellow in a conditional rule marks an actual warning.
_TEMPLATE_HIGHLIGHTS = {
    "17365D": HEADER,
    "2F5597": HEADER,
    "D9EAF7": NEUTRAL,
    "FFF2CC": NEUTRAL,
}
_CONDITIONAL_COLORS = {
    "F8696B": ERROR,
    "FFEB84": WARNING,
    "63BE7B": SUCCESS,
    "C6EFCE": SUCCESS,
    "E2F0D9": SUCCESS,
    "FFF2CC": WARNING,
    "F4CCCC": ERROR,
    "E7E6E6": NEUTRAL,
}


def _conditional_color(color):
    if color.type == "rgb":
        shade = _CONDITIONAL_COLORS.get(color.rgb[-6:])
        if shade:
            return Color(rgb=f"FF{shade}")
    return color


def style_report_sheet(sheet):
    sheet.sheet_view.showGridLines = True
    fonts = {}
    # Include styled blank cells without expanding sparse worksheets.
    for cell in sheet._cells.values():
        font_id = cell._style.fontId if cell._style else 0
        if font_id not in fonts:
            font = copy(cell.font)
            font.color = f"FF{BLACK}"
            fonts[font_id] = font
        cell.font = fonts[font_id]
        cell.number_format = plain_number_format(cell.number_format)
        if cell.fill.patternType == "solid" and cell.fill.fgColor.type == "rgb":
            original = cell.fill.fgColor.rgb[-6:]
            if original == "FFFFFF":
                cell.fill = PatternFill()
            elif original in _TEMPLATE_HIGHLIGHTS:
                shade = _TEMPLATE_HIGHLIGHTS[original]
                if shade == HEADER:
                    heading(cell, size=cell.font.sz)
                else:
                    mark(cell, shade)

    for formatting in sheet.conditional_formatting:
        for rule in sheet.conditional_formatting[formatting]:
            if rule.colorScale:
                rule.colorScale.color = [_conditional_color(color) for color in rule.colorScale.color]
            if rule.dxf:
                # A differential style can be shared by several rules.
                dxf = copy(rule.dxf)
                if dxf.numFmt:
                    dxf.numFmt.formatCode = plain_number_format(dxf.numFmt.formatCode)
                if dxf.font and dxf.font.color is not None:
                    dxf.font.color = f"FF{BLACK}"
                if dxf.fill and dxf.fill.patternType in (None, "solid"):
                    color = dxf.fill.fgColor if dxf.fill.patternType == "solid" else dxf.fill.bgColor
                    if color.type == "rgb" and color.rgb[-6:] not in {"000000", "FFFFFF"}:
                        dxf.fill = conditional_fill(_conditional_color(color).rgb[-6:])
                    else:
                        dxf.fill.bgColor = _conditional_color(dxf.fill.bgColor)
                rule.dxf = dxf


def export(template, result, sections, path):
    book = load_workbook(template, keep_links=False)
    try:
        week = result["control_week"]
        control = date.fromisoformat(result["control_date"])
        cutoff = date.fromisoformat(result["fact_cutoff"])
        excluded = f"W{cutoff.isocalendar().week:02d}"
        description = f"Срез FACT {cutoff:%d.%m.%Y}; контроль {week} по {control:%d.%m.%Y}; неделя среза {excluded} исключена."
        old_week = book.sheetnames[1].split()[-1]
        current = book.worksheets[1]
        code_style = current["B4"]._style, current["B5"]._style, current.column_dimensions["B"]
        current.title = "Контроль " + week
        regular, wb = [], []
        for item in sections["articles"]:
            row = {
                **item,
                "cause": " ".join(
                    filter(
                        None,
                        (
                            item.get("status_reason"),
                            item.get("operational_signal"),
                            item.get("primary_cause"),
                        ),
                    )
                ),
                "price_decision": item["pricing"]["decision"],
                "week_gap": item["current_week"] - item["plan_week"]
                if item["current_week"] is not None and item["plan_week"] is not None
                else None,
                "week_ratio": ratio(item["current_week"], item["plan_week"]),
            }
            (regular if item["channel"] == "regular" else wb).append(row)
        summary = book["Сводка"]
        weekly = comparable(regular, "plan_week", "current_week")
        cumulative = comparable(regular, "plan_units", "season_fact")
        values = [
            len(regular),
            *weekly,
            *cumulative,
            *counts(regular),
            sum((row["st_week"] or 0) >= 0.05 for row in regular),
            sum((row["st_week"] or 0) >= 0.06 for row in regular),
            len(sections["second-wave"]),
            sum(row["risk"] for row in sections["second-wave"]),
        ]
        set_cell(summary["A2"], description)
        for i, data in enumerate(values, 5):
            set_cell(summary.cell(i, 2), data)
            label = summary.cell(i, 1)
            if isinstance(label.value, str):
                set_cell(label, label.value.replace(old_week, week))
            if i <= 8:
                set_cell(summary.cell(i, 3), "По сопоставимым SKU завершённой контрольной недели.")
            elif i <= 11:
                set_cell(summary.cell(i, 3), "По сопоставимым SKU накопительно с даты входа.")
        for chart in summary._charts:
            for series in chart.series:
                reference = series.val.numRef if series.val else None
                if reference and reference.f.endswith("!$B$12:$B$16") and reference.numCache:
                    for point in reference.numCache.pt:
                        point.v = summary.cell(12 + point.idx, 2).value
        prefixed = {0, 1, 6}  # Sheet titles with a separate method line.
        for index in prefixed:
            set_cell(
                book.worksheets[index]["A2"],
                description if index != 6 else description + " WB рассчитан отдельно.",
            )

        def render(index, header, rows, code=False):
            sheet = book.worksheets[index]
            headers = [sheet.cell(header, col).value for col in range(1, sheet.max_column + 1)]
            if index == 1:
                headers[16] = f"W{(control - timedelta(days=7)).isocalendar().week:02d}"
            headers = [
                val.replace(old_week, week)
                if isinstance(val, str) and not (index == 1 and col == 16)
                else val
                for col, val in enumerate(headers)
            ]
            mapping = list(range(1, len(headers) + 1))
            if code and "Код" not in headers:
                location = headers.index("Артикул") + 1
                headers.insert(location, "Код")
                mapping.insert(location, None)
            replace_layout(sheet, header, headers, rows, mapping, code_style)

        render(1, 4, [[value(row, key) for key in CONTROL] for row in regular])
        caches = {}
        for i, row in enumerate(regular, 5):
            for col, formula, key in (
                ("L", f'IF(COUNT(J{i}:K{i})=2,K{i}-J{i},"")', "week_gap"),
                ("M", f'IF(COUNT(J{i}:K{i})=2,IFERROR(K{i}/J{i},""),"")', "week_ratio"),
                ("P", f'IF(COUNT(N{i}:O{i})=2,IFERROR(O{i}/N{i},""),"")', "execution"),
                ("R", f'IF(COUNT(K{i},G{i})=2,IFERROR(K{i}/G{i},""),"")', "st_week"),
                ("U", f'IF(COUNT(K{i},Q{i})=2,IFERROR(K{i}/Q{i}-1,""),"")', "wow"),
                ("X", f'IF(COUNT(S{i}:T{i},W{i})=3,IFERROR((0.6*S{i}+0.4*T{i})/W{i},""),"")', "pace_ratio"),
            ):
                cell = current[f"{col}{i}"]
                cell.value = "=" + formula
                caches[cell.coordinate] = row[key]

        categories = defaultdict(list)
        for row in regular:
            categories[row["category"]].append(row)
        render(
            2,
            3,
            [
                [
                    name,
                    len(rows),
                    *comparable(rows, "plan_week", "current_week"),
                    *comparable(rows, "plan_units", "season_fact"),
                    *counts(rows),
                    "Проверить позиции с риском и диагностикой."
                    if counts(rows)[2:] != [0, 0, 0]
                    else "Контроль по актуальному плану.",
                ]
                for name, rows in categories.items()
            ],
        )
        month_values = defaultdict(dict)
        for row in sections["monthly-plan"]:
            month_values[row["article"]][row["month"]] = row["monthly_units"]
        month_rows = []
        for row in regular:
            profile = month_values[row["article"]]
            months = [(date.fromisoformat(k + "-01"), v) for k, v in profile.items()]
            season_start = date.fromisoformat(result["season_start"])
            by_month = {d.month: v for d, v in months if d >= season_start}
            pre = sum(v for d, v in months if d < season_start) if profile else None
            month_rows.append(
                [
                    row["category"],
                    row["article"],
                    row["code"],
                    value(row, "type"),
                    value(row, "entry"),
                    row["base"],
                    row["target"],
                    row["original_plan"],
                    row["season_plan"],
                    pre,
                    *(by_month.get(m, 0) if profile else None for m in (9, 10, 11, 12, 1, 2)),
                    value(row, "deadline"),
                    value(row, "second_date"),
                    row["second_qty"],
                    row["gate_plan_st"],
                    row["trajectory_source"],
                ]
            )
        render(3, 4, month_rows, code=True)
        weekly_table(
            book.worksheets[4],
            4,
            regular,
            ["article", "code", "category", "type", "entry", "base", "target", "season_plan"],
            control,
            cutoff.year if cutoff.month >= 6 else cutoff.year - 1,
            old_week,
            code_style,
        )
        wave = []
        for row in regular:
            if second := row["second_wave"]:
                wave.append(
                    [
                        row["category"],
                        row["article"],
                        row["code"],
                        row["type"],
                        row["base"],
                        row["season_fact"],
                        second["first_st"],
                        value(row, "second_date"),
                        row["second_qty"],
                        second["target70"],
                        row["gate_plan_st"],
                        second["weeks"],
                        second["pace"],
                        second["required"],
                        second["forecast_st"],
                        second["gap"],
                        second["decision"],
                        second["comment"],
                        value(row, "review_date"),
                    ]
                )
        render(5, 4, wave, code=True)
        render(6, 4, [[value(row, key) for key in WB] for row in wb], code=True)
        weekly_table(
            book.worksheets[7],
            3,
            wb,
            ["article", "code", "category", "entry", "base", "target", "season_plan"],
            control,
            cutoff.year if cutoff.month >= 6 else cutoff.year - 1,
            old_week,
            code_style,
        )

        methodology = [
            ["Контроль", "Только завершённые ISO-недели", description, ""],
            [
                "Снимок FACT",
                f"Остаток, цена, размеры и распределение на {cutoff:%d.%m.%Y}",
                "Stock Cover, ограничение прогноза и операционные рекомендации используют этот снимок",
                "Состояние этих показателей на дату контроля не подтверждено",
            ],
            ["База", "Начальный остаток FACT", "PLAN сезона = ROUND(база × Target ST)", ""],
            [
                "Regular",
                "Эталонный План по месяцам",
                "Новые SKU: точный CATEGORY PLAN с QA",
                "С даты входа, включая pre-season",
            ],
            ["Недели", "Активные календарные дни", "Пересечения месяцев сложены", ""],
            [
                "Вторая волна",
                "Минимум из 70% и Target ST",
                "Gate с сохранением сезонной суммы",
                "Без автоматического подтверждения",
            ],
            [
                "WB",
                "Эталонный WB план недельный + WB PLAN",
                "Новые SKU: точный CATEGORY PLAN с QA",
                "Отдельный контур",
            ],
            [
                "Темп",
                "60% среднего WNN/W−1 + 40% среднего W−2/W−3",
                "Прогноз ограничен наличием",
                "ST недели 5/6% — только сигнал",
            ],
            [
                "Статус",
                "Выполнение PLAN, Target ST, прогноз, темп",
                "Операционные признаки отдельно",
                "Цена после проверки операционных причин",
            ],
            ["История", "Контекст предыдущего сезона", "Индикаторы сезонности", "Не источник PLAN"],
        ]
        render(8, 3, methodology)
        codes = {row["article"]: row["code"] for row in chain(regular, wb)}
        quality = [
            [
                item["message"],
                item["affected_articles"] or item["occurrences"],
                item["severity"],
                item["source"],
            ]
            for item in result["quality_summary"]
        ]
        sku_quality = [
            [item["article"], codes.get(item["article"]), item["message"], item["source"]]
            for item in sections["data-quality"]
            if item.get("article")
            and (
                item["severity"] == "Ошибка"
                or item["message"].startswith(("Новый", "Код FACT", "Нет строки"))
            )
        ]
        if sku_quality:
            quality += [[None] * 4, ["Артикул", "Код", "Проверка", "Источник"], *sku_quality]
        render(9, 3, quality)
        if sku_quality:
            qa_sheet = book.worksheets[9]
            top = 3 + len(quality) - len(sku_quality)
            for col in range(1, 5):
                qa_sheet.cell(top, col)._style = qa_sheet.cell(3, col)._style
            for row in range(top + 1, qa_sheet.max_row + 1):
                qa_sheet.cell(row, 2).number_format = "@"
        for sheet in book:
            for cell in (sheet["A1"],):
                if isinstance(cell.value, str):
                    set_cell(cell, cell.value.replace(old_week, week))
            style_report_sheet(sheet)
        book.save(path)
    finally:
        book.close()
    cache_formula_results(path, caches)
    validate(path, week)


def cache_formula_results(path, values):
    namespace = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    temporary = path.with_suffix(".tmp")
    try:
        with ZipFile(path) as source, ZipFile(temporary, "w") as output:
            for item in source.infolist():
                contents = source.read(item)
                if item.filename == "xl/worksheets/sheet2.xml":
                    root = ET.fromstring(contents)
                    for cell in root.iter(namespace + "c"):
                        if cell.get("r") in values:
                            result = values[cell.get("r")]
                            node = cell.find(namespace + "v")
                            if node is None:
                                node = ET.SubElement(cell, namespace + "v")
                            if result is None:
                                cell.set("t", "str")
                                node.text = ""
                            else:
                                node.text = str(result)
                    contents = ET.tostring(root, encoding="utf-8")
                output.writestr(item, contents)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def validate(path, week):
    book = load_workbook(path, read_only=True, data_only=True)
    try:
        if len(book.sheetnames) != 10 or book.sheetnames[1] != "Контроль " + week:
            raise IntegrityError("Excel не соответствует структуре отчёта WNN.")
        for sheet in book:
            for row in sheet.iter_rows():
                if any(cell.data_type == "e" for cell in row):
                    raise IntegrityError(f"В Excel обнаружена ошибка на листе «{sheet.title}».")
    finally:
        book.close()
