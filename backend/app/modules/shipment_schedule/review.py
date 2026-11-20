"""Build a deterministic, auditable transfer plan from inputs and explicit decisions."""

from collections import Counter
from decimal import ROUND_HALF_UP, Decimal, localcontext

from app.core.exceptions import InputError
from app.modules.shipment_schedule import importers as read
from openpyxl.utils import get_column_letter
from pydantic import BaseModel, Field

FIELDS = {
    "article": "Артикул",
    "collection": "Коллекция",
    "supplier": "Код поставщика",
    "country": "Страна производитель",
    "manager": "Ответственный менеджер",
    "supplier_name": "Полное наименование поставщика",
    "brand": "Бренд",
    "name": "Описание",
    "color": "Цвет",
    "shell": "Состав верха",
    "lining": "Состав подклада",
    "sizes": "Размерная сетка",
    "fit": "Посадка",
    "quantity": "Количество",
    "order_number": "Номер заказа",
    "shipment_date": "Дата отгрузки поставщика",
    "planned_date": "Плановая дата отгрузки",
    "actual_date": "Фактическая дата отгрузки",
    "etd": "ETD",
}
IDENTITY = {"supplier", "article", "collection"}
OMIT = {"skip", "defer"}


class Resolution(BaseModel):
    action: str = ""
    destination: str | None = None
    article: str | None = None
    target: int | None = None
    fields: list[str] = Field(default_factory=list)


class Decisions(BaseModel):
    selected: list[str] = Field(default_factory=list)
    collections: dict[str, list[str]] = Field(default_factory=dict)
    destination: str | None = None
    supplier_record: str | None = None
    answers: dict[str, str] = Field(default_factory=dict)
    rows: dict[str, Resolution] = Field(default_factory=dict)


def question(issues, item, field, message, options=None):
    identifier = f"{item['id']}:{field}"
    issue = {
        "id": identifier,
        "sheet": item["sheet"],
        "row": item["row"],
        "article": item["values"]["article"],
        "message": message,
    }
    if options is not None:
        issue["options"] = options
    issues.append(issue)


def amount(quantity, price):
    with localcontext() as context:
        context.prec = 34
        return (quantity * price).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def sizes_text(sizes):
    if len(sizes) >= 2 and all(s.isdecimal() for s in sizes):
        ordered = sorted(map(int, sizes))
        step = ordered[1] - ordered[0]
        if step in (1, 2) and ordered == list(range(ordered[0], ordered[-1] + 1, step)):
            return f"{ordered[0]}-{ordered[-1]}"
    return ", ".join(sizes)


def source_values(item, answers, issues, today, target_columns):
    values = dict(item["values"])
    warnings = []

    def read_answer(field):
        return read.clean(answers.get(f"{item['id']}:{field}", ""))

    collection = read_answer("collection") or values.get("collection")
    if not collection:
        question(issues, item, "collection", "Укажите коллекцию товара.")
    values["collection"] = collection
    po = read_answer("order_number") or values.get("order_number")
    values["order_number"] = po
    if not po:
        warnings.append("Номер заказа отсутствует.")

    base, adjusted = (read.number(values.get(field)) for field in ("quantity", "new_quantity"))
    quantity_answer = read_answer("quantity")
    qty = read.number(quantity_answer)
    adjusted_invalid = values.get("new_quantity") not in (None, "") and adjusted is None
    if (
        not quantity_answer
        and not adjusted_invalid
        and not (base is not None and adjusted is not None and base != adjusted)
    ):
        qty = adjusted if adjusted is not None else base
    if qty is None or qty != qty.to_integral_value():
        question(
            issues,
            item,
            "quantity",
            f"Укажите целое количество. Quantity: {base} · New Quantity: {adjusted}.",
        )
        qty = None
    values["quantity"] = int(qty) if qty is not None else None
    values.pop("new_quantity", None)
    distribution = {
        label: read.number(value) for label, value in item["size_values"].items() if value not in (None, "")
    }
    if any(n is None or n != n.to_integral_value() for n in distribution.values()):
        if read_answer("size_check") != "accept":
            question(
                issues,
                item,
                "size_check",
                "Некорректные числа в основном размерном блоке.",
                {"accept": "Сохранить подтверждённое количество без расчёта сетки"},
            )
        distribution = {}
        warnings.append("Некорректный размерный блок не использован для расчёта.")
    if distribution and qty is not None and sum(distribution.values()) != qty:
        if read_answer("size_check") != "accept":
            question(
                issues,
                item,
                "size_check",
                f"Основной размерный блок: {sum(distribution.values())}, количество: {qty}.",
                {"accept": "Перенести указанное количество с предупреждением"},
            )
        warnings.append("Сумма размеров отличается от количества заказа.")
    values["sizes"] = values.get("sizes") or sizes_text([size for size, n in distribution.items() if n > 0])
    prices = {
        k: v for k, v in values.items() if (k == "price" or k.startswith("price_")) and v not in (None, "")
    }
    for field in tuple(values):
        if field in ("price", "amount") or field.startswith(("price_", "amount_")):
            values.pop(field)
    price, currency = None, None
    if prices:
        choice = read_answer("price_field")
        price_field = next(iter(prices)) if len(prices) == 1 else choice
        if price_field not in prices:
            question(
                issues,
                item,
                "price_field",
                "Выберите цену из заказа.",
                {k: f"{k} · {v}" for k, v in prices.items()},
            )
        else:
            price, value_currency = read.money(prices[price_field])
            header_currency = price_field.removeprefix("price_") if price_field != "price" else None
            currency = header_currency or value_currency or read_answer("currency")
            if header_currency and value_currency and header_currency != value_currency:
                currency = read_answer("currency")
                if currency not in {header_currency, value_currency}:
                    question(
                        issues,
                        item,
                        "currency",
                        "Валюта заголовка отличается от валюты значения. Подтвердите валюту.",
                        {c: c for c in (header_currency, value_currency)},
                    )
            if currency not in read.CURRENCIES:
                if not (header_currency and value_currency and header_currency != value_currency):
                    question(
                        issues, item, "currency", "Укажите валюту цены.", {k: k for k in read.CURRENCIES}
                    )
            elif f"price_{currency}" not in target_columns and "price" not in target_columns:
                question(
                    issues,
                    item,
                    f"target_price_{currency}",
                    f"В графике не найдена колонка цены {currency}. Проверьте исходный файл.",
                    {},
                )
            if price is None and (price := read.number(read_answer("price_value"))) is None:
                question(
                    issues,
                    item,
                    "price_value",
                    "Цена в заказе не является неотрицательным числом. Уточните значение.",
                )
    else:
        warnings.append("Цена в заказе отсутствует.")
    if price is not None and currency in read.CURRENCIES:
        price_field = f"price_{currency}" if f"price_{currency}" in target_columns else "price"
        values[price_field] = float(price)
        if price_field == "price" and read_answer("target_currency") != currency:
            question(
                issues,
                item,
                "target_currency",
                "Колонка цены графика без валюты. Подтвердите её валюту.",
                {currency: currency},
            )
        if qty is not None:
            total = amount(qty, price)
            stated = read.number(item["values"].get(f"amount_{currency}", item["values"].get("amount")))
            if stated is not None and abs(stated - total) > Decimal("0.01"):
                if read_answer("amount_check") != "accept":
                    question(
                        issues,
                        item,
                        "amount_check",
                        f"Сумма заказа {stated}, расчёт {total} {currency}.",
                        {"accept": "Подтвердить расчёт по количеству и цене"},
                    )
                warnings.append("Исходная сумма отличается от расчётной.")
            values[f"amount_{currency}" if f"amount_{currency}" in target_columns else "amount"] = float(
                total
            )
    for field in item["invalid_dates"]:
        value = read_answer(field)
        if value == "omit":
            warnings.append(f"Дата «{FIELDS[field]}» оставлена пустой по решению пользователя.")
        elif parsed := read.excel_date(value, None):
            values[field] = parsed
        else:
            question(
                issues,
                item,
                field,
                f"Уточните «{FIELDS[field]}» в формате ГГГГ-ММ-ДД или введите omit, чтобы оставить поле пустым.",
            )
    if values.get("shipment_date") and values["shipment_date"] < today:
        warnings.append("Дата отгрузки уже прошла. Проверьте актуальность данных заказа.")
    if not values.get("shipment_date"):
        warnings.append("Дата отгрузки поставщика отсутствует.")
    for field, value in values.items():
        if field not in target_columns and value not in (None, ""):
            if field == "order_number" or field in read.DATES:
                if read_answer(f"omit_{field}") != "accept":
                    question(
                        issues,
                        item,
                        f"omit_{field}",
                        f"В графике нет колонки «{FIELDS[field]}».",
                        {"accept": "Оставить значение только в контрольном отчёте"},
                    )
            elif field not in IDENTITY and field != "quantity":
                warnings.append(f"Поле «{FIELDS.get(field, field)}» отсутствует в графике.")
    return values, warnings, currency, float(price) if price is not None else None


def comparable(existing, values):
    return read.key(existing.get("article")) == read.key(values["article"]) and all(
        not read.key(existing.get(field)) or read.key(existing[field]) == read.key(values.get(field))
        for field in ("supplier", "collection")
    )


def build(files, code, decisions, today):
    issues = []
    suppliers = [s for s in read.supplier_records(files[2].path) if read.key(s["supplier"]) == read.key(code)]
    supplier = (
        suppliers[0]
        if len(suppliers) == 1
        else next((s for s in suppliers if s["id"] == decisions.supplier_record), None)
    )
    if not supplier:
        issues.append(
            {
                "message": "Уточните запись поставщика в справочнике."
                if suppliers
                else f"Код поставщика «{code}» не найден."
            }
        )
    elif not all(supplier[key].strip() for key in read.SUPPLIER):
        issues.append({"message": "В выбранной записи справочника отсутствуют обязательные реквизиты."})
    for issue in issues:
        issue["file"] = files[2].original_name
    before_schedule = len(issues)
    destinations, destination, table = read.schedules(
        files[0].path, decisions.destination, decisions.answers, issues
    )
    if not destination:
        issues.append({"message": "Выберите рабочий лист графика."})
    for issue in issues[before_schedule:]:
        issue["file"] = files[0].original_name
    groups, items, ignored = read.orders(files[1].path, decisions.selected, decisions.answers, issues)
    selected = set(decisions.selected)
    if not selected or not selected <= {g["sheet"] for g in groups}:
        issues.append({"message": "Подтвердите, какие листы заказа переносить."})
    for group in groups:
        sheet = group["sheet"]
        if any(item["sheet"] == sheet and not item["values"]["collection"] for item in items):
            group["collections"].append("")
        chosen = decisions.collections.get(sheet, [])
        if (
            sheet in selected
            and len(group["collections"]) > 1
            and (not chosen or not set(chosen) <= set(group["collections"]))
        ):
            issues.append(
                {"sheet": sheet, "message": "Выберите коллекции, которые нужно перенести с этого листа."}
            )
        order_key = f"orders:{sheet}"
        if sheet in selected and len(group["orders"]) > 1 and decisions.answers.get(order_key) != "accept":
            issues.append(
                {
                    "id": order_key,
                    "sheet": sheet,
                    "message": "На листе несколько заказов. Проверьте состав переноса. Ненужные позиции можно пропустить.",
                    "options": {"accept": "Подтвердить перечень заказов"},
                }
            )

    def includes(item):
        sheet = item["sheet"]
        chosen = decisions.collections.get(sheet)
        return sheet in selected and (not chosen or (item["values"]["collection"] or "") in chosen)

    columns = table["columns"] if table else {}
    incumbents = table["records"] if table else []
    rows = []
    incoming = Counter()
    for item in items:
        if includes(item):
            current = item["values"]
            collection = decisions.answers.get(f"{item['id']}:collection", current.get("collection"))
            incoming[(read.key(current["article"]), read.key(collection))] += 1
    claimed = set()
    for item in items:
        included = includes(item)
        resolution = decisions.rows.get(item["id"], Resolution())
        action = resolution.action
        item_issues = []
        values, warnings, currency, price = source_values(
            item, decisions.answers, item_issues, today, columns
        )
        if supplier:
            values.update({k: supplier[k] for k in read.SUPPLIER})
        options = []
        for entry in incumbents:
            if not comparable(entry["values"], values):
                continue
            changes = {
                k: {"from": entry["values"].get(k), "to": v, "label": FIELDS.get(k, k)}
                for k, v in values.items()
                if k in columns and k not in IDENTITY and v not in (None, "") and entry["values"].get(k) != v
            }
            differences = [
                FIELDS[k]
                for k in ("order_number", "color", "shipment_date", "quantity")
                if read.key(entry["values"].get(k)) != read.key(values.get(k))
            ]
            options.append({**entry, "changes": changes, "differences": differences})
        duplicate = bool(options) or incoming[read.key(values["article"]), read.key(values["collection"])] > 1
        fields = {}
        if included and action not in OMIT:
            issues.extend(item_issues)
            if duplicate and action not in {"add", "update"}:
                issues.append(
                    {
                        "sheet": item["sheet"],
                        "row": item["row"],
                        "message": "Выберите действие для возможного повтора.",
                        "article": values["article"],
                    }
                )
            elif (
                action in {"add", "update"}
                and (duplicate or action == "update")
                and (resolution.destination != destination or resolution.article != values["article"])
            ):
                issues.append(
                    {
                        "sheet": item["sheet"],
                        "row": item["row"],
                        "message": "Подтвердите действие заново для текущего артикула и листа графика.",
                    }
                )
            elif action == "update":
                target = next((option for option in options if option["row"] == resolution.target), None)
                if (
                    not target
                    or not resolution.fields
                    or not set(resolution.fields) <= target["changes"].keys()
                    or resolution.target in claimed
                ):
                    issues.append(
                        {
                            "sheet": item["sheet"],
                            "row": item["row"],
                            "message": "Выберите одну свободную строку графика и подтверждаемые поля обновления.",
                        }
                    )
                else:
                    claimed.add(resolution.target)
                    fields = {k: values[k] for k in resolution.fields}
            elif action in ("", "add"):
                action = "add"
                fields = {k: v for k, v in values.items() if k in columns and v not in (None, "")}
            else:
                issues.append(
                    {"sheet": item["sheet"], "row": item["row"], "message": "Неизвестное действие."}
                )
        rows.append(
            {
                "id": item["id"],
                "sheet": item["sheet"],
                "row": item["row"],
                "article": values["article"],
                "collection": values["collection"],
                "supplier": supplier["supplier"] if supplier else code,
                "included": included,
                "duplicate": duplicate,
                "candidates": options,
                "warnings": warnings,
                "values": values,
                "price": price,
                "currency": currency,
                "action": action if included else "excluded",
                "target": resolution.target if action == "update" else None,
                "fields": fields,
            }
        )
    if selected and not any(row["included"] for row in rows):
        issues.append({"message": "На выбранных листах нет товарных строк."})
    for issue in issues:
        issue.setdefault("file", files[1].original_name)
    return {
        "master": files[0].original_name,
        "supplier": supplier,
        "supplier_options": suppliers,
        "destinations": destinations,
        "destination": destination,
        "groups": groups,
        "ignored_sheets": ignored,
        "rows": rows,
        "issues": issues,
        "ready": not issues,
        "decisions": decisions.model_dump(),
        "mapping": {k: get_column_letter(c) for k, c in columns.items()},
        "table": table,
    }


def require_ready(plan):
    if not plan["ready"]:
        raise InputError("Сначала разрешите вопросы предварительной проверки.", {"issues": plan["issues"]})
