"""Read the three workbook roles and resolve column names without positional assumptions."""

import re
from contextlib import contextmanager
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation

from app.core.exceptions import InputError
from openpyxl import load_workbook
from openpyxl.utils.datetime import from_excel
from openpyxl.utils.exceptions import InvalidFileException

COMMON = {
    "article": "артикул|артикул товара|article kanzler|article nr|article no|article|sku",
    "collection": "коллекция|сезон|collection|season",
    "brand": "бренд|линия|brand|line|collection line",
    "name": "описание|наименование|assortment|description|article description|article descripton",
    "color": "номер цвет модели|цвет модели|цвет|color|colour|color name|colour name",
    "shell": "состав ткань верха наполнитель|состав|состав верха|composition|shell composition|compesition shell fabric",
    "lining": "состав подклада|состав подкладки|lining composition|linning composition|compesition lining",
    "sizes": "размерная сетка|size range|size run",
    "fit": "посадка|fit|fitting",
    "quantity": "кол во шт|кол во|количество|quantity|total quantity",
    "new_quantity": "new quantity|новое количество|скорректированное количество",
    "shipment_date": "дата отгрузки поставщика|shipment date|shipping date|supplier shipment date",
    "planned_date": "дата отгрузки коммерция|плановая дата отгрузки|planned shipment date",
    "actual_date": "фактическая дата отгрузки|actual shipment date",
    "etd": "etd|etd date",
    "order_number": "заказ|номер заказа|order number|order no|po|purchase order",
}
SUPPLIER = {
    "supplier": "поставщик|код поставщика|supplier|supplier code|vendor code",
    "supplier_name": "полное наименование поставщика|наименование поставщика|supplier name|vendor name",
    "manager": "ответственный менеджер|менеджер|manager|account manager",
    "country": "страна производитель|страна производства|страна|country|country of origin",
}
DATES = {"shipment_date", "planned_date", "actual_date", "etd"}
CURRENCIES = {
    "USD": ("USD", "US$", "$"),
    "CNY": ("CNY", "RMB", "¥", "￥"),
    "RUB": ("RUB", "₽"),
    "EUR": ("EUR", "€"),
    "INR": ("INR", "₹"),
    "GBP": ("GBP", "£"),
}
COLLECTION = re.compile(r"(?<!\w)(?:AW|FW|SS)\s*[- ]?\d{2}(?:\d{2})?(?!\w)", re.IGNORECASE)
ORDER_NUMBER = re.compile(
    r"^\s*(?:order\s*(?:number|no\.?)|purchase order|номер заказа|po)\s*[:#]\s*(\S.*?)\s*$", re.IGNORECASE
)
NON_PRODUCTS = re.compile(
    r"^(?:total|subtotal|grand total|итого|всего|примечание|комментарий)(?:\s|:|$)", re.IGNORECASE
)


def key(value):
    return (
        re.sub(r"[\u200b-\u200f\u2060\ufeff]", "", str(value if value is not None else "")).strip().casefold()
    )


def header(value):
    return " ".join(re.findall(r"\w+", key(value).replace("ё", "е")))


LABELS = {alias: field for field, aliases in (COMMON | SUPPLIER).items() for alias in aliases.split("|")}


def currency_in(value):
    text = str(value).upper()
    found = {
        c
        for c, tokens in CURRENCIES.items()
        if any(re.search(rf"(?<![A-Z]){re.escape(token)}(?![A-Z])", text) for token in tokens)
    }
    return next(iter(found)) if len(found) == 1 else None


def field_for(value):
    text = header(value)
    if label := LABELS.get(text):
        return label
    if re.match(r"^(?:общая цена|общая стоимость|amount|total (?:price|amount))\b", text):
        field = "amount"
    elif re.match(r"^(?:цена|price|unit price)\b", text):
        field = "price"
    else:
        return None
    currency = currency_in(value)
    return f"{field}_{currency}" if currency else field


@contextmanager
def open_book(path, *, data_only=True):
    try:
        workbook = load_workbook(path, data_only=data_only, read_only=False, keep_links=False)
    except (ValueError, KeyError, OSError, SyntaxError, InvalidFileException) as exc:
        raise InputError("Не удалось прочитать структуру Excel-книги.") from exc
    try:
        yield workbook
    finally:
        workbook.close()


def find_table(sheet, role):
    if sheet.max_row * sheet.max_column > 2_000_000:
        raise InputError(f"Лист «{sheet.title}» слишком велик для предварительной проверки.")
    best = None
    for row_number, row in enumerate(sheet.iter_rows(values_only=True), 1):
        columns = {}
        for column, value in enumerate(row, 1):
            if field := field_for(value):
                columns.setdefault(field, []).append(column)
        keys = columns.keys()
        if role == "suppliers":
            candidate = set(SUPPLIER) <= keys
        elif role == "schedule":
            candidate = bool(keys & {"collection", "supplier", "article"}) and len(keys) >= 4
        else:
            candidate = ("article" in keys and len(keys) >= 2) or (
                "name" in keys and bool(keys & {"quantity", "new_quantity"}) and len(keys) >= 3
            )
        if candidate and (best is None or len(columns) > len(best[2])):
            best = (row_number, row, columns)
    return best


def assign_columns(sheet, table, choices, prefix, issues, required=()):
    _, headings, matches = table
    columns = {}
    for field in dict.fromkeys([*matches, *required]):
        found = matches.get(field, [])
        if len(found) == 1:
            columns[field] = found[0]
            continue
        candidates = found or [i for i, value in enumerate(headings, 1) if value is not None]
        issue = f"{prefix}:{sheet}:{field}"
        selected = choices.get(issue)
        values = {str(i): f"{i} · {headings[i - 1]}" for i in candidates}
        if selected in values:
            columns[field] = int(selected)
        else:
            issues.append(
                {"id": issue, "sheet": sheet, "message": f"Уточните столбец «{field}».", "options": values}
            )
    if len(set(columns.values())) != len(columns):
        issues.append(
            {"sheet": sheet, "message": "Один столбец назначен нескольким полям. Уточните разметку таблицы."}
        )
    return columns


def supplier_records(path):
    records = []
    with open_book(path) as workbook:
        for sheet in workbook:
            table = find_table(sheet, "suppliers")
            if not table:
                continue
            start, _, columns = table
            if any(len(columns[k]) != 1 for k in SUPPLIER):
                raise InputError(f"В справочнике неоднозначные заголовки на листе «{sheet.title}».")
            for number, row in enumerate(sheet.iter_rows(min_row=start + 1, values_only=True), start + 1):
                values = {field: row[columns[field][0] - 1] for field in SUPPLIER}
                if key(values["supplier"]) and not NON_PRODUCTS.match(str(values["supplier"])):
                    item = {field: str(value) if value is not None else "" for field, value in values.items()}
                    if not any(all(key(r[field]) == key(item[field]) for field in SUPPLIER) for r in records):
                        records.append({**item, "id": f"{sheet.title}!{number}"})
    if not records:
        raise InputError("В справочнике не найдены строки с кодами и реквизитами поставщиков.")
    return records


def number(value):
    try:
        result = Decimal(str(value).replace("\xa0", "").replace(" ", "").replace(",", "."))
        return result if result.is_finite() and 0 <= result <= Decimal("1e14") else None
    except InvalidOperation:
        return None


def money(value):
    currency = currency_in(value)
    if not currency:
        return number(value), None
    text = str(value).strip().upper()
    for token in sorted(CURRENCIES[currency], key=len, reverse=True):
        if text.startswith(token):
            return number(text.removeprefix(token).strip()), currency
        if text.endswith(token):
            return number(text.removesuffix(token).strip()), currency
    return None, currency


def excel_date(value, epoch):
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if 10000 <= value <= 100000:
            return from_excel(value, epoch).date().isoformat()
        return None
    raw = str(value).strip()
    slash = re.fullmatch(r"(\d{1,2})/(\d{1,2})/\d{4}", raw)
    if slash and int(slash[1]) != int(slash[2]) and max(int(slash[1]), int(slash[2])) <= 12:
        return None
    for pattern in ("%Y-%m-%d", "%d.%m.%Y", "%d/%m/%Y"):
        try:
            return datetime.strptime(raw, pattern).replace(tzinfo=UTC).date().isoformat()
        except ValueError:
            continue
    return None


def clean(value):
    if isinstance(value, str):
        return re.sub(r"[ \t]*\r?\n[ \t]*", " ", value).strip()
    return value.isoformat() if isinstance(value, datetime | date) else value


def item_identifier(value):
    return (
        value is not None
        and bool(key(value))
        and not NON_PRODUCTS.match(str(value).strip())
        and not field_for(value)
    )


def size_blocks(sheet, row, headings):
    blocks = []
    last = -10
    for column, name in enumerate(headings, 1):
        if not re.fullmatch(r"(?:[2-9]\d|1\d\d|XS|S|M|L|XL|XXL|XXXL|[2-6]XL)", str(name).strip().upper()):
            continue
        new_block = column != last + 1 or str(name).strip().upper() in {n for _, n in blocks[-1]["columns"]}
        if new_block:
            group = sheet.cell(row - 1, column).value if row > 1 else None
            blocks.append(
                {
                    "id": str(column),
                    "label": clean(group) or f"Размеры со столбца {column}",
                    "regional": bool(group) and not re.search(r"(?:main|total|size|общ|размер)", key(group)),
                    "columns": [],
                }
            )
        blocks[-1]["columns"].append((column, str(name).strip().upper()))
        last = column
    return blocks


def item_text(cell):
    value = cell.value
    if isinstance(value, int) and re.fullmatch(r"0+", cell.number_format):
        return str(value).zfill(len(cell.number_format))
    return str(value)


def orders(path, selected, choices, issues):
    groups, items, ignored = [], [], []
    with open_book(path) as workbook:
        for sheet in workbook:
            table = find_table(sheet, "order")
            if not table:
                ignored.append(sheet.title)
                continue
            local_issues = []
            row, headings, _ = table
            cols = assign_columns(sheet.title, table, choices, "order", local_issues, ("article",))
            if not cols.keys() & {"quantity", "new_quantity"}:
                cols.update(
                    assign_columns(
                        sheet.title, (row, headings, {}), choices, "order", local_issues, ("quantity",)
                    )
                )
            metadata = (
                [
                    str(value)
                    for r in sheet.iter_rows(max_row=max(1, row - 1), values_only=True)
                    for value in r
                    if value is not None
                ]
                if row > 1
                else []
            )
            metadata_collections = sorted(
                {
                    m.group().upper().replace(" ", "").replace("-", "")
                    for value in metadata
                    for m in COLLECTION.finditer(value)
                }
            )
            collections = list(metadata_collections)
            purchase_orders = {match[1] for v in metadata if (match := ORDER_NUMBER.match(v))}
            blocks = size_blocks(sheet, row, headings)
            possible = [block for block in blocks if not block["regional"]]
            size_id = f"sizes:{sheet.title}"
            size_choice = choices.get(size_id)
            if (
                blocks
                and len(possible) != 1
                and "sizes" not in cols
                and size_choice not in {b["id"] for b in possible} | {"omit"}
            ):
                local_issues.append(
                    {
                        "id": size_id,
                        "sheet": sheet.title,
                        "message": "Выберите основной размерный блок.",
                        "options": {
                            **{b["id"]: b["label"] for b in possible},
                            "omit": "Не использовать размерные блоки",
                        },
                    }
                )
            block = (
                possible[0]
                if len(possible) == 1
                else next((b for b in possible if b["id"] == size_choice), None)
            )
            if len(set(cols.values())) != len(cols):
                local_issues.append(
                    {"sheet": sheet.title, "message": "Разные поля заказа используют один столбец."}
                )
            count = 0
            for index, cells in enumerate(sheet.iter_rows(min_row=row + 1, values_only=True), row + 1):
                fields = {k: clean(cells[c - 1]) for k, c in cols.items()}
                if not item_identifier(fields.get("article")):
                    continue
                if not any(v not in (None, "") for k, v in fields.items() if k != "article"):
                    continue
                count += 1
                fields["article"] = item_text(sheet.cell(index, cols["article"]))
                fields["collection"] = fields.get("collection") or (
                    metadata_collections[0] if len(metadata_collections) == 1 else None
                )
                if fields["collection"] is not None:
                    fields["collection"] = str(fields["collection"])
                if fields["collection"] and fields["collection"] not in collections:
                    collections = sorted({*collections, fields["collection"]}, key=str)
                fields["order_number"] = fields.get("order_number") or (
                    next(iter(purchase_orders)) if len(purchase_orders) == 1 else None
                )
                bad_dates = []
                for field in DATES & cols.keys():
                    raw = cells[cols[field] - 1]
                    fields[field] = excel_date(raw, workbook.epoch)
                    if raw not in (None, "") and fields[field] is None:
                        bad_dates.append(field)
                sizes = {name: clean(cells[c - 1]) for c, name in block["columns"]} if block else {}
                items.append(
                    {
                        "id": f"{sheet.title}!{index}",
                        "sheet": sheet.title,
                        "row": index,
                        "values": fields,
                        "size_values": sizes,
                        "invalid_dates": bad_dates,
                    }
                )
            groups.append(
                {
                    "sheet": sheet.title,
                    "header_row": row,
                    "collections": collections,
                    "count": count,
                    "orders": sorted(
                        purchase_orders
                        | {
                            str(x["values"]["order_number"])
                            for x in items
                            if x["sheet"] == sheet.title and x["values"]["order_number"]
                        }
                    ),
                    "size_blocks": blocks,
                }
            )
            if sheet.title in selected:
                issues.extend(local_issues)
    if not groups:
        raise InputError("В заказе не найдены товарные таблицы с распознаваемыми заголовками.")
    return groups, items, ignored


def schedules(path, selected, choices, issues):
    with open_book(path) as workbook:
        tables = {sheet.title: table for sheet in workbook if (table := find_table(sheet, "schedule"))}
        if not tables:
            raise InputError("В графике не найден рабочий лист с товарной таблицей.")
        destination = selected or (next(iter(tables)) if len(tables) == 1 else None)
        if destination not in tables:
            return list(tables), None, None
        sheet, table = workbook[destination], tables[destination]
        columns = assign_columns(
            destination, table, choices, "schedule", issues, ("article", "collection", "quantity", *SUPPLIER)
        )
        start = table[0]
        records = []
        for i, row in enumerate(sheet.iter_rows(min_row=start + 1, values_only=True), start + 1):
            if "article" not in columns or not item_identifier(row[columns["article"] - 1]):
                continue
            values = {
                field: (excel_date(row[c - 1], workbook.epoch) if field in DATES else clean(row[c - 1]))
                for field, c in columns.items()
            }
            values["article"] = item_text(sheet.cell(i, columns["article"]))
            records.append({"row": i, "values": values})
        return list(tables), destination, {"header": start, "columns": columns, "records": records}
