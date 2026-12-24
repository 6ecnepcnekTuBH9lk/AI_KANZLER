import json
from dataclasses import dataclass
from datetime import datetime, timedelta
from hashlib import sha256

from app.shared.export_names import MOSCOW, report_day
from app.shared.marketplaces.wildberries.client import ApiResponse, WildberriesError

LABELS = {
    "products": "Карточки товаров",
    "prices": "Цены и скидки",
    "orders": "Заказы",
    "sales": "Продажи и возвраты",
    "stocks_wb": "Остатки на складах Wildberries",
    "stocks_seller": "Остатки на складах продавца",
    "finance": "Финансовые отчеты",
    "settlement": "Сводки реализации и суммы к оплате",
    "sales_funnel": "Воронка продаж",
}
STATISTICS = {"orders", "sales"}
STATISTICS_HISTORY_DAYS = 90
DATED = STATISTICS | {"finance", "settlement", "sales_funnel"}
FINANCE_PAGE_SIZE = 5000
FINANCE_MIN_PAGE_SIZE = 100
FULL_PAGE_SIZE = {
    "products": 100,
    "prices": 1000,
    "stocks_wb": 20000,
    "stocks_seller": 20000,
    "sales_funnel": 1000,
}
MAX_PAGES = 1000
TRIAL_PAGE_SIZE = 10


@dataclass(frozen=True)
class Page:
    parameters: dict
    response: ApiResponse
    records: list
    day_complete: bool = True
    last_rrd_id: int | None = None


def statistics_days(start, end, trial):
    first = end if trial else start
    return [first + timedelta(days=index) for index in range((end - first).days + 1)]


def statistics_history_floor(today=None):
    return (today or report_day()) - timedelta(days=STATISTICS_HISTORY_DAYS)


def records_at(response, *keys, empty_array=False):
    current = response.body
    if current == [] and empty_array:
        return current
    for key in keys:
        current = current.get(key) if isinstance(current, dict) else None
    if not isinstance(current, list) or any(not isinstance(row, dict) for row in current):
        raise WildberriesError("invalid_response", response.status)
    return current


def finance_pages(
    client,
    start,
    end,
    trial,
    period,
    deadline,
    on_wait,
    max_pages,
    on_resize,
    *,
    fields=(),
    page_size=FINANCE_PAGE_SIZE,
):
    limit = TRIAL_PAGE_SIZE if trial else page_size
    cursor = 0
    for _ in range(max_pages):
        while True:
            parameters = {
                "dateFrom": start.isoformat(),
                "dateTo": end.isoformat(),
                "period": period,
                "limit": limit,
                "rrdId": cursor,
            }
            if fields:
                parameters["fields"] = list(fields)
            try:
                response = client.read("finance", parameters, deadline, on_wait)
            except WildberriesError as error:
                if trial or error.code != "response_size":
                    raise
                if limit <= FINANCE_MIN_PAGE_SIZE:
                    raise WildberriesError(
                        "page_resize_limit",
                        error.status,
                        message=f"{error} Достигнут минимальный размер страницы ({limit} строк).",
                        **error.details,
                    ) from None
                smaller = max(FINANCE_MIN_PAGE_SIZE, limit // 2)
                if on_resize:
                    on_resize({"rrdId": cursor, "from_limit": limit, "to_limit": smaller, **error.details})
                limit = smaller
            else:
                break
        rows = records_at(response)
        if response.status == 204:
            yield Page(parameters, response, rows)
            return "trial" if trial else "complete"
        if not rows and not trial:
            raise WildberriesError(
                "finance_missing_end",
                response.status,
                message="WB вернул пустой массив HTTP 200 без признака окончания HTTP 204.",
            )
        for row in rows:
            identifier = row.get("rrdId")
            if type(identifier) is not int:
                raise WildberriesError("invalid_response", response.status)
            if identifier <= cursor:
                raise WildberriesError("repeated_page", response.status)
            cursor = identifier
        yield Page(parameters, response, rows, last_rrd_id=cursor if rows else None)
        if trial:
            return "trial"
        del response, rows
    raise WildberriesError(
        "page_limit",
        message=f"Достигнут лимит финансовых страниц ({max_pages}), включая завершающий ответ HTTP 204.",
        page_limit=max_pages,
    )


def pages(
    client, source, start, end, trial, finance_period, deadline, on_wait, *, finance_limit=240, on_resize=None
):
    """Yield accepted pages. The generator's return value describes completeness."""
    if source in STATISTICS:
        for requested in statistics_days(start, end, trial):
            if requested < statistics_history_floor():
                raise WildberriesError("date_out_of_history")
            day = requested.isoformat()
            parameters = {"dateFrom": day, "flag": 1}
            response = client.read(source, parameters, deadline, on_wait)
            rows = records_at(response)
            selected = [row for row in rows if matches_day(row.get("date"), day)]
            in_history = requested >= statistics_history_floor()
            yield Page(parameters, response, selected, day_complete=in_history and len(selected) == len(rows))
            if not in_history:
                raise WildberriesError("date_out_of_history", response.status)
            if len(selected) != len(rows):
                raise WildberriesError("date_mismatch", response.status)
            del response, rows, selected
        return "trial" if trial else "complete"

    if source == "finance":
        return (
            yield from finance_pages(
                client, start, end, trial, finance_period, deadline, on_wait, finance_limit, on_resize
            )
        )

    if source == "settlement":
        seen = set()
        offset = 0
        for _ in range(min(MAX_PAGES, finance_limit)):
            parameters = {
                "dateFrom": start.isoformat(),
                "dateTo": end.isoformat(),
                "period": finance_period,
                "limit": TRIAL_PAGE_SIZE if trial else 1000,
                "offset": offset,
            }
            response = client.read(source, parameters, deadline, on_wait)
            records = records_at(response)
            if response.status == 204:
                yield Page(parameters, response, records)
                return "trial" if trial else "complete"
            identifiers = [row.get("reportId") for row in records]
            if not identifiers or any(type(value) is not int or value <= 0 for value in identifiers):
                raise WildberriesError("invalid_response", response.status)
            if len(identifiers) != len(set(identifiers)) or seen.intersection(identifiers):
                raise WildberriesError("repeated_page", response.status)
            seen.update(identifiers)
            yield Page(parameters, response, records)
            if trial:
                return "trial"
            offset += len(records)
        raise WildberriesError("page_limit", message="Достигнут лимит страниц сводок реализации.")

    limit = TRIAL_PAGE_SIZE if trial else FULL_PAGE_SIZE[source]
    cursor = {}
    fingerprints = set()
    offset = 0
    encoder = json.JSONEncoder(sort_keys=True, separators=(",", ":"), default=str)
    for _ in range(MAX_PAGES):
        if source == "products":
            parameters = {"settings": {"cursor": {"limit": limit, **cursor}, "filter": {"withPhoto": -1}}}
        else:
            parameters = {"limit": limit, "offset": offset}
            if source == "sales_funnel":
                parameters["selectedPeriod"] = {"start": start.isoformat(), "end": end.isoformat()}

        response = client.read(source, parameters, deadline, on_wait)
        path = {
            "products": ("cards",),
            "prices": ("data", "listGoods"),
            "stocks_wb": ("data", "items"),
            "stocks_seller": ("data", "items"),
            "sales_funnel": ("data", "products"),
        }[source]
        rows = records_at(response, *path, empty_array=response.status == 204 or source == "sales_funnel")
        if rows:
            digest = sha256()
            for row in rows:
                digest.update(encoder.encode(row).encode())
            fingerprint = digest.digest()
            if fingerprint in fingerprints:
                raise WildberriesError("repeated_page", response.status)
            fingerprints.add(fingerprint)
        yield Page(parameters, response, rows)
        if trial:
            return "trial"
        if source == "products":
            next_cursor = response.body.get("cursor")
            total = next_cursor.get("total") if isinstance(next_cursor, dict) else None
            if type(total) is not int or total != len(rows):
                raise WildberriesError("invalid_response", response.status)
            if total < limit:
                return "complete"
            updated, nm_id = next_cursor.get("updatedAt"), next_cursor.get("nmID")
            if not isinstance(updated, str) or not updated or type(nm_id) is not int:
                raise WildberriesError("invalid_response", response.status)
            new_cursor = {"updatedAt": updated, "nmID": nm_id}
            if new_cursor == cursor:
                raise WildberriesError("repeated_page", response.status)
            cursor = new_cursor
        elif not rows or (source != "prices" and len(rows) < limit):
            return "complete"
        else:
            offset += limit
        del response, rows
    raise WildberriesError(
        "page_limit", message=f"Достигнут лимит числа страниц ({MAX_PAGES}).", page_limit=MAX_PAGES
    )


def matches_day(value, day):
    if not isinstance(value, str):
        return False
    try:
        instant = datetime.fromisoformat(value)
        if instant.tzinfo is not None:
            instant = instant.astimezone(MOSCOW)
    except (ValueError, OverflowError):
        return False
    return instant.date().isoformat() == day
