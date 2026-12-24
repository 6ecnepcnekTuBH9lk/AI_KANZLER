from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from itertools import batched

from app.shared.export_names import MOSCOW
from app.shared.marketplaces.ozon.client import METHODS, SERVER_RETRIES, OzonError, Response

LABELS = {
    "products": "Карточки товаров",
    "prices": "Цены и скидки",
    "stocks": "Остатки товаров",
    "stocks_ozon": "Остатки на складах Ozon",
    "stocks_seller": "Остатки на складах продавца",
    "fbo": "Отправления FBO",
    "fbs": "Отправления FBS",
    "returns": "Возвраты",
    "finance": "Финансовые начисления",
    "realization_daily": "Отчет о реализации за день",
    "realization_postings": "Позаказный отчет о реализации",
    "analytics": "Аналитика продаж",
}
ACTIVE_LABELS = {source: label for source, label in LABELS.items() if source not in {"stocks_ozon", "analytics"}}
DATED = {"fbo", "fbs", "returns", "finance", "realization_daily", "realization_postings", "analytics"}
VISIBILITY = {"visibility": "ALL"}
METRICS = {"ordered_units": "шт.", "revenue": "валюта кабинета"}
ANALYTICS_DIMENSIONS = ("sku",)
UNREQUESTED_METRICS = ["Выкупы", "Возвраты", "Отмены", "Просмотры", "Добавления в корзину", "Конверсии"]
METHOD_GROUPS = {
    "products": ("catalog", "detail", "attributes"),
    "prices": ("prices",),
    "stocks": ("stocks",),
    "fbo": ("fbo",),
    "fbs": ("fbs",),
    "returns": ("returns",),
    "finance": ("accruals", "accrual_types"),
    "realization_postings": ("realization_numbers", "realization_posting", "report_info"),
    "analytics": ("analytics",),
}
MAX_RESIZES = 5
MAX_STOCK_SPLITS = 12
MAX_STOCK_SPLIT_DEPTH = 7
SELLER_SKU_BATCH = 1000
SELLER_PAGE_LIMIT = 1000


def schema_error():
    return OzonError("schema", "Ответ Ozon не соответствует ожидаемой схеме.", 200)


def incomplete(message):
    return OzonError("pagination", message, 200)


def field(obj, key, kind):
    value = obj.get(key)
    if type(value) is not kind:
        raise schema_error()
    return value


def rows(obj, key):
    found = field(obj, key, list)
    if not all(isinstance(row, dict) for row in found):
        raise schema_error()
    return found


def identifier(obj, key):
    value = obj.get(key)
    if type(value) not in (str, int) or not str(value).isascii() or not str(value).isdecimal():
        raise schema_error()
    return str(value)


@dataclass(frozen=True)
class Page:
    method: str
    params: dict
    response: Response
    records: list
    primary: bool = True
    terminal: bool = True


def sized(read, method, params, resize, allowed=True):
    for attempt in range(MAX_RESIZES + 1):
        try:
            return read(method, params), params
        except OzonError as error:
            limit = params["limit"]
            retry_smaller = error.code == "response_limit" or (
                method == "stocks_seller" and error.code == "page_limit"
            )
            if not retry_smaller or not allowed or limit <= 1 or attempt == MAX_RESIZES:
                raise
            new_limit = 100 if error.code == "page_limit" and limit > 100 else max(1, limit // 2)
            resize(method, limit, new_limit)
            params = {**params, "limit": new_limit}
    raise AssertionError("Ozon page resize attempts exhausted")


def cursor_pages(
    read,
    method,
    params,
    resize,
    trial,
    *,
    key="cursor",
    page_key="items",
    container=None,
    flag=False,
    primary=True,
    use_total=False,
    expected_count=None,
):
    seen = set()
    count = 0
    while True:
        response, params = sized(read, method, params, resize)
        data = field(response.body, container, dict) if container else response.body
        records = rows(data, page_key)
        count += len(records)
        pending = field(data, "has_next", bool) if flag else None
        # Some services omit empty fields from the terminal response.
        cursor = data.get(key, "")
        if not isinstance(cursor, str):
            raise schema_error()
        total = data.get("total") if use_total else None
        if isinstance(total, str) and total.isascii() and total.isdecimal() and len(total) <= 20:
            total = int(total)
        if total is not None and (type(total) is not int or total < 0):
            raise schema_error()
        if pending is None:
            known_count = total if total is not None else expected_count
            pending = bool(cursor) and (known_count is None or count < known_count)
        if not trial:
            if pending and (not records or not cursor or cursor in seen or cursor == params[key]):
                raise incomplete("Ozon вернул пустую страницу или повторный курсор при продолжении.")
            if not pending and total is not None and count != total:
                raise incomplete("Число полученных записей не совпало с объявленным итогом Ozon.")
        yield Page(method, params, response, records, primary, not pending)
        if trial or not pending:
            return
        seen.add(cursor)
        params = {**params, key: cursor}


def split_batch(read, method, key, identifiers, resize, read_pages, depth=0, stock_splits=None):
    try:
        yield from read_pages({key: list(identifiers)})
    except OzonError as error:
        # Only unpaged methods can be restarted as two batches. Paged methods
        # shrink their page size while preserving the current batch and cursor.
        can_split = error.code == "response_limit" or (
            method == "stocks_ozon" and error.code == "server" and error.status in SERVER_RETRIES
        )
        capped = stock_splits is not None and stock_splits[0] >= MAX_STOCK_SPLITS
        if not can_split:
            raise
        depth_limit = MAX_STOCK_SPLIT_DEPTH if stock_splits is not None else MAX_RESIZES
        if len(identifiers) < 2 or depth >= depth_limit or capped:
            if stock_splits is not None:
                error.details.update(unprocessed_skus=list(identifiers), split_budget_exhausted=capped)
            raise
        if stock_splits is not None:
            stock_splits[0] += 1
        middle = len(identifiers) // 2
        resize(method, len(identifiers), middle)
        for batch in (identifiers[:middle], identifiers[middle:]):
            yield from split_batch(read, method, key, batch, resize, read_pages, depth + 1, stock_splits)


def one_page(read, method, params, page_key, primary=True):
    response = read(method, params)
    yield Page(method, params, response, rows(response.body, page_key), primary)


def check_ids(pages, expected, key, *, unique=True):
    remaining = set(expected)
    for page in pages:
        for item in page.records:
            value = identifier(item, key)
            if value not in expected or (unique and value not in remaining):
                raise incomplete("Ozon вернул лишний или повторный идентификатор в пакете.")
            remaining.discard(value)
        yield page
    if remaining:
        raise incomplete("Ozon не вернул часть запрошенных идентификаторов.")


def catalog_data(read, source, resize, trial):
    limit = 10 if trial else SELLER_SKU_BATCH if source in {"stocks_ozon", "stocks_seller"} else 100
    seller_page_limit = 10 if trial else SELLER_PAGE_LIMIT
    seen_skus = set()
    stock_splits = [0]
    catalog = cursor_pages(
        read,
        "catalog",
        {"filter": VISIBILITY, "last_id": "", "limit": limit},
        resize,
        trial,
        key="last_id",
        container="result",
        primary=source == "products",
        use_total=True,
    )
    for listing in catalog:
        ids = [identifier(item, "product_id") for item in listing.records]
        if len(ids) != len(set(ids)):
            raise incomplete("Список карточек Ozon содержит повторный идентификатор.")
        yield listing
        if not ids:
            continue
        skus = set()
        details = split_batch(
            read,
            "detail",
            "product_id",
            ids,
            resize,
            lambda params: one_page(read, "detail", params, "items", primary=False),
        )
        for detail in check_ids(details, set(ids), "id"):
            if source in {"stocks_ozon", "stocks_seller"}:
                for item in detail.records:
                    for stock_source in rows(item, "sources"):
                        sku = identifier(stock_source, "sku")
                        if int(sku) > 0:
                            skus.add(sku)
                    if item.get("sku"):
                        skus.add(identifier(item, "sku"))
            yield detail
        if source in {"stocks_ozon", "stocks_seller"}:
            available = sorted(skus - seen_skus)
            if trial:
                available = available[:limit]
            stock_batch = min(limit, 100) if source == "stocks_ozon" else limit
            for batch in batched(available, stock_batch):
                if source == "stocks_ozon":
                    yield from split_batch(
                        read,
                        source,
                        "skus",
                        batch,
                        resize,
                        lambda params: one_page(read, source, params, "items"),
                        stock_splits=stock_splits,
                    )
                else:
                    for page in cursor_pages(
                        read,
                        source,
                        {"sku": list(batch), "cursor": "", "limit": seller_page_limit},
                        resize,
                        trial,
                        flag=True,
                        page_key="products",
                    ):
                        seller_page_limit = page.params["limit"]
                        yield page
                seen_skus.update(batch)
            continue
        attributes = cursor_pages(
            read,
            "attributes",
            {"filter": {**VISIBILITY, "product_id": ids}, "last_id": "", "limit": limit},
            resize,
            False,
            key="last_id",
            page_key="result",
            primary=False,
            use_total=True,
            expected_count=len(ids),
        )
        yield from check_ids(attributes, set(ids), "id")


def intervals(start, end, size):
    while start <= end:
        last = min(end, start + timedelta(days=size - 1))
        yield start, last
        start = last + timedelta(days=1)


def utc_interval(start, end):
    lower = datetime.combine(start, time.min, MOSCOW)
    upper = datetime.combine(end + timedelta(days=1), time.min, MOSCOW) - timedelta(microseconds=1)
    return tuple(value.astimezone(UTC).isoformat().replace("+00:00", "Z") for value in (lower, upper))


def return_pages(read, start, end, trial, resize, record_ids):
    lower, upper = utc_interval(start, end)
    params = {
        "filter": {"logistic_return_date": {"time_from": lower, "time_to": upper}},
        "last_id": 0,
        "limit": 10 if trial else 100,
    }
    seen_cursors = {0}
    while True:
        response, params = sized(read, "returns", params, resize)
        data = response.body
        records = rows(data, "returns")
        pending = field(data, "has_next", bool)
        current = [field(row, "id", int) for row in records]
        next_id = current[-1] if pending and current else None
        if pending and (next_id is None or next_id in seen_cursors):
            raise incomplete("Ozon не вернул новый курсор при продолжении списка возвратов.")
        if len(set(current)) != len(current) or record_ids.intersection(current):
            raise incomplete("Ozon вернул повторные идентификаторы возвратов.")
        record_ids.update(current)
        yield Page("returns", params, response, records, terminal=not pending)
        if trial or not pending:
            return
        seen_cursors.add(next_id)
        params = {**params, "last_id": next_id}


def finance_pages(read, start, end, trial, max_pages):
    for first, _ in intervals(start, end, 1):
        cursor, seen = "", set()
        for _ in range(max_pages):
            params = {"date": first.isoformat(), "last_id": cursor}
            response = read("accruals", params)
            records = rows(response.body, "accruals")
            next_cursor = response.body.get("last_id", "")
            if not isinstance(next_cursor, str):
                raise schema_error()
            if next_cursor and (not records or cursor == next_cursor or next_cursor in seen):
                raise incomplete("Ozon вернул повторный курсор или пустую страницу начислений.")
            yield Page("accruals", params, response, records, terminal=not next_cursor)
            if trial or not next_cursor:
                break
            seen.add(next_cursor)
            cursor = next_cursor
        else:
            raise incomplete("Достигнут лимит страниц начислений за день.")
    yield from one_page(read, "accrual_types", {}, "accrual_types", primary=False)


def analytics_pages(read, start, end, trial, resize):
    yield from analytics_by_dimension(read, start, end, trial, resize, ANALYTICS_DIMENSIONS)


def analytics_by_dimension(read, start, end, trial, resize, grouping):
    params = {
        "date_from": start.isoformat(),
        "date_to": end.isoformat(),
        "metrics": list(METRICS),
        "dimension": list(grouping),
        "filters": [],
        "limit": 10 if trial else 1000,
        "offset": 0,
    }
    seen = set()
    while True:
        response, params = sized(read, "analytics", params, resize)
        records = rows(field(response.body, "result", dict), "data")
        if any(len(field(record, "metrics", list)) != len(METRICS) for record in records):
            raise schema_error()
        current = set()
        for record in records:
            dimensions = rows(record, "dimensions")
            if len(dimensions) != len(grouping):
                raise schema_error()
            sku = identifier(dimensions[0], "id").lstrip("0")
            if not sku:
                raise schema_error()
            key = (sku,)
            if "day" in grouping:
                try:
                    day = date.fromisoformat(dimensions[1]["id"])
                except (KeyError, TypeError, ValueError):
                    raise schema_error() from None
                if not start <= day <= end:
                    raise schema_error()
                key += (day,)
            if key in seen or key in current:
                raise incomplete("Ozon вернул повторную строку аналитики для одного SKU и периода.")
            current.add(key)
        seen.update(current)
        terminal = len(records) < params["limit"]
        yield Page("analytics", params, response, records, terminal=terminal)
        if trial or terminal:
            return
        params = {**params, "offset": params["offset"] + len(records)}


def pages(read, source, parameters, resize, max_pages):
    trial = parameters["mode"] == "trial"
    if source in {"products", "stocks_ozon", "stocks_seller"}:
        yield from catalog_data(read, source, resize, trial)
    elif source in {"prices", "stocks"}:
        yield from cursor_pages(
            read,
            source,
            {"cursor": "", "filter": VISIBILITY, "limit": 10 if trial else 100},
            resize,
            trial,
            use_total=True,
        )
    else:
        start, end = (date.fromisoformat(parameters[key]) for key in ("start", "end"))
        if trial and source != "analytics":
            start = end
        if source == "finance":
            yield from finance_pages(read, start, end, trial, max_pages)
        elif source == "realization_daily":
            for day, _ in intervals(start, end, 1):
                yield from one_page(
                    read, source, {"year": day.year, "month": day.month, "day": day.day}, "rows"
                )
        elif source == "analytics":
            grouping = (
                (*ANALYTICS_DIMENSIONS, "day") if parameters.get("analytics_daily") else ANALYTICS_DIMENSIONS
            )
            if (
                parameters.get("trigger") in {"automatic", "control"}
                and not trial
                and parameters.get("analytics_daily")
            ):
                for day, _ in intervals(start, end, 1):
                    yield from analytics_by_dimension(read, day, day, False, resize, grouping)
            else:
                yield from analytics_by_dimension(read, start, end, trial, resize, grouping)
        elif source == "returns":
            record_ids = set()
            for first, last in intervals(start, end, 31):
                yield from return_pages(read, first, last, trial, resize, record_ids)
        else:
            for first, last in intervals(start, end, 31):
                lower, upper = utc_interval(first, last)
                options = {"analytics_data": False, "financial_data": True, "legal_info": False}
                yield from cursor_pages(
                    read,
                    source,
                    {
                        "filter": {"since": lower, "to": upper},
                        "with": options,
                        "cursor": "",
                        "sort_dir": "ASC",
                        "limit": 10 if trial else 100,
                    },
                    resize,
                    trial,
                    flag=True,
                    page_key="postings",
                )


def method_paths(source):
    return [METHODS[method] for method in METHOD_GROUPS.get(source, ("catalog", "detail", source))]
