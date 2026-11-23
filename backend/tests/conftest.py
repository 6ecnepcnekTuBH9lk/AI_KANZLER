import io
from datetime import date, timedelta
from types import SimpleNamespace
from zipfile import ZipFile

import pytest
from app.modules.merchandise import history, references
from openpyxl import Workbook


@pytest.fixture
def commercial_files(tmp_path, monkeypatch):
    """Explicit synthetic test fixture; never a production resource."""
    specs = [
        (
            "Поартикульный план ОЗ26.xlsx",
            [
                "Артикул",
                "Код",
                "Категория",
                "Тип сезонности",
                "Дата входа",
                "% продаж к дате",
                "Сен",
                "Окт",
                "Ноя",
                "Дек",
                "Янв",
                "Фев",
                "1-я партия",
                "Дата 2-й поставки",
                "2-я партия",
            ],
            [
                "6A-TEST",
                "001",
                "Брюки",
                "сезонный",
                date(2026, 8, 1),
                0.7,
                10,
                15,
                20,
                25,
                20,
                10,
                999999,
                date(2026, 12, 1),
                100,
            ],
        ),
        (
            "Категорийный план ОЗ26.xlsx",
            [
                "Вид номенклатуры",
                "Вид ассортимента",
                "Целевой процент реализации сезона",
                "Сен",
                "Окт",
                "Ноя",
                "Дек",
                "Янв",
                "Фев",
            ],
            ["Брюки", "Брюки", 0.7, 10, 15, 20, 25, 20, 10],
        ),
    ]
    files = []
    for name, headers, values in specs:
        wb = Workbook()
        ws = wb.active
        ws.append(headers)
        ws.append(values)
        path = tmp_path / name
        wb.save(path)
        files.append(SimpleNamespace(path=path, original_name=name))
    wb = Workbook()
    ws = wb.active
    starts = [date(2026, 8, 3) + timedelta(days=7 * i) for i in range(9)]
    headers = [
        "Артикул",
        "Код",
        "Вид номенклатуры",
        "Вид ассортимента",
        "Начальный остаток",
        "Конечный остаток",
        "Дата поступления в магазины",
        "Текущая цена",
        "Скидка",
        "Наценка",
        "Маржа",
        "Количество размеров",
        "Среднее размеров",
        "Количество магазинов с остатком",
        "Представленность достаточна",
        "Ходовые размеры доступны",
        "Распределение корректно",
    ]
    headers += [f"Продажи неделя {d.isoformat()}" for d in starts]
    ws.append(headers)
    ws.append(
        [
            "6A-TEST",
            "001",
            "Брюки",
            "Брюки",
            1000,
            750,
            date(2026, 8, 1),
            10000,
            0,
            3,
            0.67,
            6,
            6,
            20,
            "Да",
            "Да",
            "Да",
        ]
        + [10, 20, 30, 40, 70, 40, 35, 30, 25]
    )
    name = "Анализ продаж 2026-10-04.xlsx"
    path = tmp_path / name
    wb.save(path)
    files.append(SimpleNamespace(path=path, original_name=name))

    historical_directory = tmp_path / "history"
    historical_directory.mkdir()
    for role, filename in history.WEEKLY_FILES.items():
        book = Workbook()
        book.active.append(
            [
                "Служебное поле",
                "Вид номенклатуры",
                "Вид ассортимента",
                "Артикул" if role == "articles" else None,
                date(2025, 9, 1),
            ]
        )
        book.active.append(["Сводная строка"])
        book.active.append([None, "Брюки", "Брюки", "5A-SYNTHETIC", 10])
        book.save(historical_directory / filename)
        book.close()
    book = Workbook()
    book.active.append(
        ["Артикул", "Вид номенклатуры", "Вид ассортимента", "Начальный остаток", "Продано за 12 мес"]
    )
    book.active.append(["5A-SYNTHETIC", "Брюки", "Брюки", 100, 10])
    book.save(historical_directory / history.FINAL_FILE)
    book.close()
    monkeypatch.setenv(history.DIRECTORY_ENV, str(historical_directory))
    return files


@pytest.fixture
def merchandise_fact():
    return {
        "article": "6A-TEST",
        "code": "001",
        "category": "Брюки",
        "kind": "Брюки",
        "assortment": "Брюки",
        "base": 1000,
        "stock": 600,
        "weekly": {date(2026, 9, 7): 40, date(2026, 9, 14): 50, date(2026, 9, 21): 60, date(2026, 9, 28): 70},
        "daily": {},
        "store_date": date(2026, 8, 1),
        "sales_date": None,
        "warehouse_date": None,
        "sales_total": 300,
        "warehouse": 100,
        "price": 10000,
        "discount": 0.1,
        "margin": 0.6,
        "markup": 3,
        "first_batch_sales": None,
        "second_actual": None,
    }


@pytest.fixture
def article_plan():
    return {
        "article": "6A-TEST",
        "code": "001",
        "category": "Брюки",
        "months": {9: 10, 10: 20, 11: 30, 12: 20, 1: 10, 2: 10},
        "month_mode": "units",
        "target": 0.7,
        "entry": date(2026, 8, 1),
        "deadline": None,
        "term": "",
        "type": "сезонный",
        "second_date": None,
        "second_qty": None,
        "weekly_plan": {},
    }


def sample_workbook(folder):
    workbook = Workbook()
    workbook.remove(workbook.active)
    sheets = [name if name != "Контроль" else "Контроль W36" for name in references.REPORT_SHEETS]
    headers = [
        ("Показатель", "Значение", "Комментарий"),
        ("Артикул", "Код", *[f"Поле {i}" for i in range(3, 34)]),
        tuple(f"Поле {i}" for i in range(1, 15)),
        (
            "Категория",
            "Артикул",
            "Тип",
            "Дата входа",
            "База",
            "Target ST",
            "Базовый PLAN сезона",
            "Исправленный PLAN сезона",
            "До 31.08 / pre-season",
            "Сен",
            "Окт",
            "Ноя",
            "Дек",
            "Янв",
            "Фев",
            "Окно до",
            "Дата 2-й",
            "2-я партия",
            "PLAN ST",
            "Источник",
        ),
        (
            "Артикул",
            "Категория",
            "Тип",
            "Дата входа",
            "База",
            "Target ST",
            "PLAN сезона",
            "W36\n31.08–06.09",
            "Итого",
        ),
        ("Категория", "Артикул", *[f"Поле {i}" for i in range(3, 19)]),
        ("Артикул", *[f"Поле {i}" for i in range(2, 23)]),
        (
            "Артикул",
            "Категория",
            "Дата входа",
            "База",
            "Target ST",
            "PLAN сезона",
            "W36\n31.08–06.09",
            "Итого",
        ),
        ("Блок", "Правило", "Как применено", "Комментарий"),
        ("Проверка", "Результат", "Влияние", "Действие"),
    ]
    for name, top, columns in zip(sheets, (4, 4, 3, 4, 4, 4, 4, 3, 3, 3), headers, strict=True):
        sheet = workbook.create_sheet(name)
        sheet.cell(1, 1, name)
        for col, field in enumerate(columns, 1):
            sheet.cell(top, col, field)
        for col in range(1, len(columns) + 1):
            sheet.cell(top + 1, col).number_format = "General"
    workbook["План по месяцам"]["B5"] = "6A-TEST"
    workbook["План по месяцам"]["H5"] = 700
    for index in range(9, 16):
        workbook["План по месяцам"].cell(5, index, 100)
    target = folder / "report.xlsx"
    workbook.save(target)
    workbook.close()
    return target


@pytest.fixture
def updated_merchandise_files(commercial_files, tmp_path):
    directory = tmp_path / "history"
    report = sample_workbook(directory)
    rules = io.BytesIO()
    with ZipFile(rules, "w") as z:
        z.writestr("word/document.xml", "<document>Управление ассортиментом и поставками</document>")
    archive = tmp_path / "references.zip"
    with ZipFile(archive, "w") as z:
        for path in [report, *(directory / name for name in history.REQUIRED_FILES)]:
            z.write(path, path.name)
        z.writestr("rules.docx", rules.getvalue())
    wb_path = tmp_path / "WB.xlsx"
    wb = Workbook()
    wb.active.append(["ОЗ26 — WB"])
    wb.active.append(["Артикул", "Категория", "Target ST", "Тип сезонности", "Целевой срок реализации"])
    wb.active.append(["6A-TESTWB", "Брюки", 0.8, "сезонный", "6 месяцев"])
    wb.save(wb_path)
    wb.close()
    return commercial_files, wb_path, archive
