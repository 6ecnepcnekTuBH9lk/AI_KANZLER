from datetime import date

from app.core.exceptions import IntegrityError
from app.modules.order_invoice_reconciliation.matching import LABELS
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

SHEETS = (
    ("Сводка", "Отклонения", "Полная сверка", "Проблемы сопоставления"),
    ("Summary", "Deviations", "Full Reconciliation", "Matching Issues"),
)
COLUMNS = (
    ("article", "Артикул", "SKU", 23),
    ("model", "Модель", "Model", 23),
    ("name", "Наименование", "Description", 28),
    ("color", "Цвет", "Colour", 16),
    ("size", "Размер", "Size", 12),
    ("qty_order", "Заказ, шт.", "Ordered units", 15),
    ("qty_invoice", "Инвойсы, шт.", "Invoiced units", 15),
    ("unallocated", "Без привязки, шт.", "Unallocated units", 16),
    ("qty_delta", "Δ количества", "Quantity variance", 16),
    ("qty_pct", "Δ количества, %", "Quantity variance, %", 18),
    ("price_order", "Цена заказа", "Order price", 16),
    ("currency_order", "Валюта заказа", "Order currency", 16),
    ("price_invoice", "Цена инвойса", "Invoice price", 16),
    ("currency_invoice", "Валюта инвойса", "Invoice currency", 16),
    ("price_delta", "Δ цены", "Price variance", 15),
    ("price_pct", "Δ цены, %", "Price variance, %", 17),
    ("ship_order", "Отгрузка по заказу", "Ordered shipment date", 20),
    ("ship_invoice", "Отгрузка по инвойсу", "Invoiced shipment date", 20),
    ("ship_delta", "Δ отгрузки, дней", "Shipment variance, days", 18),
    ("ready_order", "Готовность по заказу", "Ordered ready date", 20),
    ("ready_invoice", "Готовность по инвойсу", "Invoiced ready date", 20),
    ("ready_delta", "Δ готовности, дней", "Ready date variance, days", 20),
    ("status", "Статус", "Status", 30),
    ("description", "Описание отклонения", "Deviation details", 52),
)
DATE_FIELDS = {"ship_order", "ship_invoice", "ready_order", "ready_invoice"}


def filename(lang, day):
    return f"Сверка_заказов_и_инвойсов_{'RU' if lang == 'ru' else 'ENG'}_{day}.xlsx"


def labels(row, lang):
    return ". ".join(LABELS[flag][lang] for flag in row["flags"])


def table(sheet, fields, rows):
    sheet.append([title for _, title, _ in fields])
    for values in rows:
        sheet.append(values)
        for col, (key, _, _) in enumerate(fields, 1):
            cell = sheet.cell(sheet.max_row, col)
            if isinstance(cell.value, str):
                cell.data_type = "s"
                cell.alignment = Alignment(vertical="center", wrap_text=True)
            elif key in DATE_FIELDS:
                cell.number_format = "yyyy-mm-dd"
            elif key.endswith("_pct"):
                cell.number_format = "0.00%"
            elif isinstance(cell.value, int):
                cell.number_format = "#,##0"
            elif isinstance(cell.value, float):
                cell.number_format = "#,##0.00##"
            adverse = (
                key == "qty_delta"
                and isinstance(cell.value, int)
                and cell.value < 0
                or key in {"price_delta", "ship_delta", "ready_delta"}
                and isinstance(cell.value, int | float)
                and cell.value > 0
            )
            if adverse:
                cell.fill = PatternFill("solid", fgColor="F8E3DF")
            elif key == "status":
                cell.fill = PatternFill(
                    "solid", fgColor="E8F1E7" if cell.value in LABELS["match"] else "FFF1C9"
                )
    for cell in sheet[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="37342E")
        cell.alignment = Alignment(wrap_text=True, vertical="center")
    for col, (_, _, width) in enumerate(fields, 1):
        sheet.column_dimensions[get_column_letter(col)].width = width
    sheet.row_dimensions[1].height = 33
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = f"A1:{get_column_letter(len(fields))}{sheet.max_row}"
    sheet.sheet_view.showGridLines = False


def export(folder, plan, day):
    folder.mkdir(parents=True, exist_ok=True)
    used = [
        col
        for col in COLUMNS
        if col[0] in {"article", "status", "description", "qty_order", "qty_invoice"}
        or any(row.get(col[0]) not in (None, "") for row in plan["rows"])
    ]
    paths = {}
    for lang, variant in enumerate(("ru", "en")):
        book = Workbook()
        book.remove(book.active)
        summary, deviations, full, issues = [book.create_sheet(name) for name in SHEETS[lang]]
        table(
            summary,
            [("metric", ("Показатель", "Metric")[lang], 72), ("value", ("Значение", "Value")[lang], 30)],
            [
                (LABELS[key][lang], value if value is not None else ("Нет данных", "Unavailable")[lang])
                for key, value in plan["summary"].items()
            ]
            + [(LABELS["matched_scope"][lang], "")],
        )
        fields = [(col[0], col[lang + 1], col[3]) for col in used]
        all_rows, problem_rows = [], []
        for row in plan["rows"]:
            item = []
            for key, _, _ in fields:
                value = row.get(key)
                if key == "status":
                    value = LABELS[value][lang]
                elif key == "description":
                    value = labels(row, lang)
                elif key in DATE_FIELDS and value:
                    value = date.fromisoformat(value)
                item.append(value)
            all_rows.append(item)
            if row["status"] != "match":
                problem_rows.append(item)
        table(deviations, fields, problem_rows)
        table(full, fields, all_rows)
        table(
            issues,
            [
                ("type", ("Проверка", "Check")[lang], 56),
                ("source", ("Источник", "Source")[lang], 70),
                ("details", ("Подробности", "Details")[lang], 49),
            ],
            [(LABELS[row["code"]][lang], row["source"], row["details"]) for row in plan["issues"]],
        )
        path = folder / filename(variant, day)
        book.save(path)
        book.close()
        verify(
            path,
            SHEETS[lang],
            [len(plan["summary"]) + 1, len(problem_rows), len(all_rows), len(plan["issues"])],
        )
        paths[variant] = path
    return paths


def verify(path, tabs, counts):
    book = load_workbook(path)
    try:
        if book.sheetnames != list(tabs):
            raise IntegrityError("Листы Excel-отчёта не прошли контроль.")
        for sheet, count in zip(book, counts, strict=True):
            expected = f"A1:{get_column_letter(sheet.max_column)}{count + 1}"
            if sheet.auto_filter.ref != expected or sheet.freeze_panes != "A2" or sheet.max_row != count + 1:
                raise IntegrityError("Размеры, автофильтры или закрепление Excel-отчёта не прошли контроль.")
            if any(cell.data_type in {"f", "e"} for row in sheet.iter_rows() for cell in row):
                raise IntegrityError("В Excel-отчёте найдено неожиданное вычисляемое или ошибочное значение.")
    finally:
        book.close()
