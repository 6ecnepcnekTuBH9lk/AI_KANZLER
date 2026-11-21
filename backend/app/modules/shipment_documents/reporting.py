"""Localize a single reconciliation result into two independently downloadable XLSX files."""

from pathlib import Path

from app.core.exceptions import IntegrityError
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

FILENAMES = {lang: f"Проверка_документов_{lang.upper()}.xlsx" for lang in ("ru", "en")}
SOURCES = {
    "items": ("Перечень товара", "Item List"),
    "invoice": ("Инвойс", "Invoice"),
    "packing": ("Упаковочный лист", "Packing List"),
}
VERDICTS = {
    "match": (
        "Количество товара во всех трёх документах совпадает, расхождений не обнаружено.",
        "Product quantities match across all three documents. No discrepancies were found.",
    ),
    "mismatch": (
        "Обнаружены расхождения в количестве товаров.",
        "Product quantity discrepancies were found.",
    ),
    "incomplete": (
        "Проверка неполная: часть обязательных данных недоступна.",
        "The check is incomplete because some required data is unavailable.",
    ),
}
STATUS = {
    "match": ("Совпадает", "Match"),
    "mismatch": ("Расхождение", "Mismatch"),
    "incomplete": ("Данные неполные", "Incomplete data"),
}
MISSING = {
    "items": ("Нет в перечне товара", "Missing in Item List"),
    "invoice": ("Нет в инвойсе", "Missing in Invoice"),
    "packing": ("Нет в упаковочном листе", "Missing in Packing List"),
}
MESSAGES = {
    "missing_article": ("В товарной строке отсутствует артикул.", "The product row has no style number."),
    "missing_size": ("В товарной строке отсутствует размер.", "The product row has no size."),
    "missing_size_block": ("Отсутствуют колонки для сверки по размерам.", "Size columns are unavailable."),
    "invalid_quantity": (
        "Нужно целое неотрицательное количество.",
        "A non-negative whole quantity is required.",
    ),
    "invalid_size_quantity": ("Некорректное количество по размеру.", "The size quantity is invalid."),
    "invalid_row_total": (
        "Некорректный или отсутствующий итог товарной строки.",
        "The product row total is invalid or missing.",
    ),
    "invalid_box_total": (
        "Итог коробки не читается или не связан с товарными строками.",
        "The carton total cannot be read or linked to product rows.",
    ),
    "invalid_document_total": (
        "Указанный итог документа не читается.",
        "The stated document total cannot be read.",
    ),
    "row_total": (
        "Итог товарной строки отличается от суммы размеров.",
        "The product row total differs from the sum of its sizes.",
    ),
    "box_total": (
        "Итог коробки отличается от суммы её товарных строк или размеров.",
        "The carton total differs from the sum of its product rows or sizes.",
    ),
    "document_total": (
        "Указанный итог документа отличается от рассчитанного.",
        "The stated document total differs from the calculated total.",
    ),
    "missing_article_source": (
        "Артикул отсутствует в указанном документе.",
        "The style is absent from the specified document.",
    ),
    "missing_size_source": (
        "Размер отсутствует в указанном документе.",
        "The size is absent from the specified document.",
    ),
    "article_difference": (
        "Количество артикула отличается от перечня товара.",
        "The style quantity differs from the Item List.",
    ),
    "size_difference": (
        "Количество размера отличается от перечня товара.",
        "The size quantity differs from the Item List.",
    ),
    "grand_difference": (
        "Общее количество отличается от перечня товара.",
        "The grand quantity differs from the Item List.",
    ),
}


def status_label(row, lang):
    missing = row.get("missing")
    if missing:
        return " / ".join(MISSING[role][lang] for role in missing)
    return STATUS[row["status"]][lang]


def display_sections(sections):
    for name in ("articles", "sizes"):
        for row in sections[name]:
            row["status_label"] = status_label(row, 0)
    for row in sections["deviations"]:
        row["message"] = MESSAGES[row["code"]][0]
        row["source_label"] = SOURCES[row["source"]][0]
        row["type_label"] = deviation_type(row, 0)


def deviation_type(row, lang):
    code = row["code"]
    if code.startswith("invalid_") or code in {"missing_article", "missing_size", "missing_size_block"}:
        return ("Неполные данные", "Incomplete data")[lang]
    if code.endswith("_source"):
        return ("Отсутствует позиция", "Missing entry")[lang]
    if code.endswith("_total"):
        return ("Внутренний итог", "Internal total")[lang]
    return ("Расхождение", "Mismatch")[lang]


def table(sheet, header, rows, widths, *, numeric=(), statuses=()):
    start = sheet.max_row + 1 if sheet["A1"].value is not None else 1
    columns = len(header)
    for row_number, values in enumerate([header, *rows], start):
        for col, value in enumerate(values, 1):
            cell = sheet.cell(row_number, col, value)
            if isinstance(value, str):
                cell.data_type = "s"
            cell.alignment = Alignment(vertical="center", wrap_text=row_number == start or col not in numeric)
            if row_number == start:
                cell.font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
                cell.fill = PatternFill("solid", fgColor="37342E")
            elif col in numeric:
                cell.number_format = "#,##0;[Red]-#,##0;0"
        if row_number > start and statuses:
            kind = statuses[row_number - start - 1]
            cell = sheet.cell(row_number, columns)
            cell.fill = PatternFill(
                "solid",
                fgColor={
                    "match": "E8F1E7",
                    "mismatch": "F8E3DF",
                    "incomplete": "FFF1C9",
                    "missing": "FFF1C9",
                }[kind],
            )
    sheet.row_dimensions[start].height = 32
    sheet.freeze_panes = f"A{start + 1}"
    sheet.auto_filter.ref = f"A{start}:{get_column_letter(columns)}{start + len(rows)}"
    sheet.sheet_view.showGridLines = False
    for col, width in enumerate(widths, 1):
        sheet.column_dimensions[get_column_letter(col)].width = width
    return start


def article_rows(sections, lang):
    name = "name_en" if lang else "name"
    articles = [
        (
            r["article"],
            r[name],
            r["items"],
            r["invoice"],
            r["packing"],
            r["invoice_difference"],
            r["packing_difference"],
            status_label(r, lang),
        )
        for r in sections["articles"]
    ]
    sizes = [
        (r["article"], r[name], r["size"], r["items"], r["packing"], r["difference"], status_label(r, lang))
        for r in sections["sizes"]
    ]
    return articles, sizes


def export_one(path, lang, summary, sections, sources, checked_at):
    russian = not lang
    book = Workbook()
    first = book.active
    first.title = "Сводка" if russian else "Summary"
    by_size = book.create_sheet("По размерам" if russian else "By Size")
    issues = book.create_sheet("Отклонения" if russian else "Discrepancies")
    first.append(["Проверка отгрузочных документов" if russian else "Shipment documents check"])
    first["A1"].font = Font(name="Calibri", size=15, bold=True)
    first.merge_cells("A1:H1")
    first.append(["Дата и время" if russian else "Date and time", checked_at.isoformat(timespec="seconds")])
    for role, file in sources.items():
        first.append([SOURCES[role][lang], file])
        first.cell(first.max_row, 2).data_type = "s"
    first.append([VERDICTS[summary["verdict"]][lang]])
    first.merge_cells(start_row=first.max_row, end_row=first.max_row, start_column=1, end_column=8)
    articles, sizes = article_rows(sections, lang)
    start = table(
        first,
        (
            "Артикул",
            "Наименование",
            "Перечень товара, шт.",
            "Инвойс, шт.",
            "Упаковочный лист, шт.",
            "Разница: перечень − инвойс",
            "Разница: перечень − упаковочный лист",
            "Статус",
        )
        if russian
        else (
            "Style No.",
            "Description",
            "Item List Qty",
            "Invoice Qty",
            "Packing List Qty",
            "Item List vs Invoice Difference",
            "Item List vs Packing List Difference",
            "Status",
        ),
        articles,
        (26, 36, 20, 15, 23, 25, 29, 36),
        numeric=range(3, 8),
        statuses=[r["status"] for r in sections["articles"]],
    )
    a, b, c = (summary["totals"][role] for role in SOURCES)
    first.append(["Итого" if russian else "Total", None, a, b, c, a - b, a - c])
    for col in range(1, 9):
        first.cell(first.max_row, col).font = Font(bold=True)
        if 3 <= col <= 7:
            first.cell(first.max_row, col).number_format = "#,##0;[Red]-#,##0;0"
    metrics = (
        ("articles", "Проверено артикулов", "Styles checked"),
        ("size_pairs", "Проверено сочетаний размеров", "Style and size pairs checked"),
        ("article_differences", "Артикулы с отклонениями", "Styles with discrepancies"),
        ("size_differences", "Расхождения по размерам", "Size discrepancies"),
        ("packing_errors", "Внутренние ошибки упаковочного листа", "Internal Packing List errors"),
    )
    for key, ru, en in metrics:
        first.append([ru if russian else en, summary[key]])
        first.cell(first.max_row, 1).alignment = Alignment(wrap_text=True, vertical="center")
        first.row_dimensions[first.max_row].height = 29
        first.cell(first.max_row, 2).number_format = "#,##0"
    table(
        by_size,
        (
            "Артикул",
            "Наименование",
            "Размер",
            "Перечень товара, шт.",
            "Упаковочный лист, шт.",
            "Разница",
            "Статус",
        )
        if russian
        else (
            "Style No.",
            "Description",
            "Size",
            "Item List Qty",
            "Packing List Qty",
            "Difference",
            "Status",
        ),
        sizes,
        (26, 36, 15, 22, 24, 17, 23),
        numeric=(4, 5, 6),
        statuses=[r["status"] for r in sections["sizes"]],
    )
    deviations = [
        (
            deviation_type(r, lang),
            r["article"],
            r["size"],
            SOURCES[r["source"]][lang],
            r["expected"],
            r["actual"],
            MESSAGES[r["code"]][lang],
            r["sheet"],
            r["row"],
            r["box"],
        )
        for r in sections["deviations"]
    ]
    table(
        issues,
        (
            "Тип",
            "Артикул",
            "Размер",
            "Документ",
            "Рассчитано",
            "Указано",
            "Описание отклонения",
            "Лист",
            "Строка",
            "Коробка",
        )
        if russian
        else (
            "Type",
            "Style No.",
            "Size",
            "Document",
            "Expected",
            "Actual",
            "Description",
            "Sheet",
            "Row",
            "Carton",
        ),
        deviations,
        (25, 25, 12, 22, 15, 15, 75, 22, 12, 14),
        numeric=(5, 6, 9),
    )
    if not deviations:
        issues.append(
            [
                "Расхождений не обнаружено. Количество товара во всех документах соответствует."
                if russian
                else "No discrepancies found. Product quantities match across all documents."
            ]
        )
        issues.merge_cells("A2:J2")
    book.save(path)
    book.close()
    export_check(path, start, (articles, sizes, deviations))


def export_check(path, start, expected):
    book = load_workbook(path, data_only=True)
    try:
        if len(book.worksheets) != 3:
            raise IntegrityError("В Excel-отчёте должны быть три листа.")
        for sheet, header, rows in zip(book, (start, 1, 1), expected, strict=True):
            column = get_column_letter(sheet.max_column)
            if (
                sheet.freeze_panes != f"A{header + 1}"
                or sheet.auto_filter.ref != f"A{header}:{column}{header + len(rows)}"
            ):
                raise IntegrityError("Не удалось проверить фильтры и закрепление в отчёте.")
            for position, row in enumerate(rows, header + 1):
                actual = tuple(sheet.cell(position, i).value for i in range(1, len(row) + 1))
                if actual != tuple(None if value == "" else value for value in row):
                    raise IntegrityError("Контрольные значения Excel-отчёта не совпадают.")
    finally:
        book.close()


def export_reports(output: Path, summary, sections, sources, checked_at):
    output.mkdir(parents=True, exist_ok=True)
    for index, name in enumerate(FILENAMES):
        export_one(output / FILENAMES[name], index, summary, sections, sources, checked_at)
    return output / FILENAMES["ru"]
