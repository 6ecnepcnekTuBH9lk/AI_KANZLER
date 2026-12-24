from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from urllib.parse import quote

from app.shared.export_names import MOSCOW

from .client import LamodaError, fingerprint

LABELS = {
    "products": "Карточки товаров",
    "dictionaries": "Справочники и характеристики товаров",
    "prices": "Цены и скидки",
    "minimum_prices": "Минимальные цены",
    "promos": "Акции",
    "stocks_market": "Остатки на складах Lamoda",
    "stocks_seller": "Остатки на складах продавца",
    "stock_summary": "Сводка остатков",
    "blocked_stocks": "Заблокированные остатки",
    "orders": "Заказы",
    "order_statuses": "История статусов заказов и позиций",
    "returns": "Возвраты FBS",
    "fbo_shipments": "Поставки FBO",
    "fbs_shipments": "Отгрузки FBS",
    "fbs_warehouses": "Склады FBS",
    "fbs_transport": "Транспортные заявки FBS",
    "fbs_pickups": "Заявки на вывоз FBS",
}
ACTIVE_LABELS = {source: label for source, label in LABELS.items() if source != "promos"}
MODELS = {
    "dictionaries": (),
    "stocks_market": ("fbo",),
    "stocks_seller": ("fbs",),
    "stock_summary": ("fbo",),
    "blocked_stocks": ("fbo",),
    "returns": ("fbs",),
    "fbo_shipments": ("fbo",),
    "fbs_shipments": (),
    "fbs_warehouses": ("fbs",),
    "fbs_transport": ("fbs",),
    "fbs_pickups": ("fbs",),
}
DATED = {
    "orders",
    "order_statuses",
    "returns",
    "fbo_shipments",
    "fbs_shipments",
    "fbs_transport",
    "fbs_pickups",
}
CHECK_LABELS = {
    f"{model}_{kind}": f"{model.upper()} - {label}"
    for model in ("fbo", "fbs")
    for kind, label in (("auth", "Авторизация"), ("data", "Доступ к данным"))
}


@dataclass(frozen=True)
class Method:
    path: str
    key: str | None = None
    limit: int | None = None
    seller: bool = True


PRODUCTS = Method("/v2/nomenclatures", "nomenclatures", 25)
ORDERS = Method("/v2/orders", "orders", 100)
CATEGORIES = Method("/v2/nomenclature-categories", "data", 100, seller=False)
BASE = {
    "products": PRODUCTS,
    "prices": Method("/v2/nomenclatures-sell-values", "nomenclatures", 25),
    "minimum_prices": Method("/v2/minimal-prices", "minimalPrices", 25),
    "promos": Method("/v2/promotions", "promotions", 100),
    "stocks_market": Method("/v2/fbo/stocks", "stocks", 100),
    "stocks_seller": Method("/v2/fbs/stocks", "data", 100),
    "stock_summary": Method("/v2/stocks-summary"),
    "blocked_stocks": Method("/v2/stocks/illiquid", "stocks", 100),
    "orders": ORDERS,
    "order_statuses": ORDERS,
    "returns": Method("/v2/fbs/return-items", "data", 100),
    "fbo_shipments": Method("/v2/fbo/shipments", "shipments", 100),
    "fbs_shipments": Method("/v2/fbs/shipments", "items", 100),
    "fbs_warehouses": Method("/v2/fbs/warehouses", "data", 100),
    "fbs_transport": Method("/v2/fbs/transport-requests", "data", 100),
    "fbs_pickups": Method("/v2/fbs/pickup-requests", "data", 100),
}


def ident(value):
    if type(value) not in (str, int) or not str(value) or str(value) in {".", ".."}:
        raise LamodaError("schema", "Lamoda не вернула идентификатор связанной сущности.")
    return quote(str(value), safe="")


def bounds(start, end, *, trial):
    first, last = date.fromisoformat(start), date.fromisoformat(end)
    if trial:
        first = last
    exclusive = last + timedelta(days=1)

    def utc(day):
        return datetime.combine(day, time(), MOSCOW).astimezone(UTC).isoformat().replace("+00:00", "Z")

    return first.isoformat(), last.isoformat(), exclusive.isoformat(), utc(first), utc(exclusive)


def pages(fetch, method, parameters, *, trial, primary=True):
    previous = set()
    promotion_ids = set()
    promotion_id_bytes = 0
    expected = None
    total, number = 0, 1

    while True:
        query = {
            **parameters,
            **({"page": number, "limit": 1 if trial else method.limit} if method.limit else {}),
        }
        value, raw = fetch(method, query)
        if method.key == "":
            rows = value
        elif isinstance(value, dict):
            rows = value.get(method.key) if method.key else [value]
        else:
            rows = None
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise LamodaError("schema", "Lamoda вернула список в неожиданном формате.")
        if method.limit:
            meta = value.get("meta")
            if not isinstance(meta, dict) or any(
                type(meta.get(k)) is not int for k in ("page", "limit", "totalPages", "total")
            ):
                raise LamodaError("pagination", "Lamoda не вернула метаданные пагинации.")
            limit, last = meta["limit"], meta["totalPages"]
            total += len(rows)
            signature = (limit, last, meta["total"])
            if (
                meta["page"] != number
                or not 0 < limit <= query["limit"]
                or len(rows) > limit
                or last < 0
                or meta["total"] < total
                or (
                    last != (meta["total"] + limit - 1) // limit
                    and not (meta["total"] == 0 and last == 1 and not rows)
                )
                or (number > last and (last != 0 or number != 1))
                or (number < last and (not rows or (method.path != "/v2/promotions" and len(rows) != limit)))
                or (number >= last and total != meta["total"])
                or (expected is not None and signature != expected)
            ):
                raise LamodaError(
                    "pagination",
                    (
                        "Метаданные пагинации Lamoda противоречат полученным строкам. "
                        f"Метод: {method.path}. "
                        f"Запрошено: page={number}, limit={query['limit']}. "
                        f"Получено: page={meta['page']}, limit={limit}, "
                        f"totalPages={last}, total={meta['total']}. "
                        f"Строк на странице: {len(rows)}. "
                        f"Всего получено: {total}."
                    ),
                )
            stamp = fingerprint(rows)
            if stamp in previous:
                raise LamodaError("pagination", "Lamoda повторила уже полученную страницу.")
            previous.add(stamp)
            expected = signature
            if method.path == "/v2/promotions":
                for row in rows:
                    identifier = ident(row.get("id"))
                    if identifier in promotion_ids:
                        raise LamodaError("pagination", "Lamoda повторила идентификатор акции в списке.")
                    promotion_ids.add(identifier)
                    promotion_id_bytes += len(identifier)
                if promotion_id_bytes > 8 * 1024 * 1024 or len(promotion_ids) > 100000:
                    raise LamodaError("source_size", "Список идентификаторов акций превысил лимит памяти.")
        yield method, query, rows, raw, primary
        if trial or not method.limit or number >= last:
            return
        number += 1


def batches(fetch, source, options, child_failure):
    def linked(method, parameters, *, primary=False):
        try:
            yield from pages(fetch, method, parameters, trial=trial, primary=primary)
        except LamodaError as error:
            child_failure(error, method.path)

    trial = options["mode"] == "trial"
    if source in DATED:
        first, last, exclusive, lo, hi = bounds(options["start"], options["end"], trial=trial)
    if source == "dictionaries":
        yield from pages(fetch, Method("/v2/dictionaries"), {}, trial=trial)
        dictionaries = set()
        for category_page in pages(fetch, CATEGORIES, {}, trial=trial):
            yield category_page
            for item in category_page[2]:
                path = f"/v2/nomenclature-categories/{ident(item.get('categoryId'))}/attributes"
                for attribute_page in linked(Method(path, "data", 100), {}):
                    yield attribute_page
                    for attribute in attribute_page[2]:
                        dictionary = attribute.get("dictionary")
                        if isinstance(dictionary, str) and dictionary not in dictionaries:
                            dictionaries.add(dictionary)
                            query = {"attributeNames": [dictionary]}
                            yield from linked(Method("/v2/dictionaries/attributes", ""), query)
                yield from linked(Method(path + "-mappings"), {})
        parents = set()
        for product_page in pages(fetch, PRODUCTS, {"country": "RU"}, trial=trial, primary=False):
            yield product_page
            for item in product_page[2]:
                parent = ident(item.get("parentSku"))
                if parent not in parents:
                    parents.add(parent)
                    yield from linked(Method(f"/v2/nomenclatures/{parent}/attributes"), {})
        return

    filters = {}
    if source == "products":
        filters = {"country": "RU", "sort": "sku"}
    elif source in {"stocks_market", "stocks_seller"}:
        filters = {"withZeroQuantity": "true"}
    elif source in {"orders", "order_statuses"}:
        filters = {"createdAtFrom": lo, "createdAtTo": hi, "sort": "createdAt,orderId"}
    elif source == "returns":
        filters = {"returnDateFrom": first, "returnDateTo": exclusive}
    elif source in {"fbo_shipments", "fbs_shipments"}:
        filters = {"from": first, "to": last}
    elif source in {"fbs_transport", "fbs_pickups"}:
        filters = {"dateFrom": first, "dateTo": exclusive if source == "fbs_transport" else last}

    states = ({"finished": "false"}, {"finished": "true"}) if source == "promos" and not trial else ({},)
    for state in states:
        if source == "promos":
            promotion_ids = []
            for page in pages(fetch, BASE[source], {**filters, **state}, trial=trial):
                promotion_ids.extend(ident(item.get("id")) for item in page[2])
                yield page
            for identifier in promotion_ids:
                yield from linked(Method(f"/v2/promotions/{identifier}/products", "products", 100), {})
            continue
        for page in pages(
            fetch, BASE[source], {**filters, **state}, trial=trial, primary=source != "order_statuses"
        ):
            yield page
            for item in page[2]:
                try:
                    for method in related(source, item):
                        yield from linked(method, {}, primary=source == "order_statuses")
                except LamodaError as error:
                    child_failure(error, page[0].path)
    if source == "returns":
        query = {"createdFrom": lo, "createdTo": hi}
        for page in pages(
            fetch, Method("/v2/fbs/return-boxes", "data", 100), query, trial=trial, primary=False
        ):
            yield page
            for item in page[2]:
                path = f"/v2/fbs/return-boxes/{ident(item.get('id'))}"
                for method in (Method(path), Method(path + "/status-history", "data")):
                    yield from linked(method, {})
        yield from linked(
            Method("/v2/fbs/return-boxes-anomalies", "data", 100),
            query,
        )

        for box_type in ("RETURN", "ANOMALY"):
            yield from linked(
                Method("/v2/fbs/return-boxes-summary"),
                {"boxType": box_type},
            )

        yield from linked(
            Method("/v2/fbs/return-items-summary"),
            {},
        )


def related(source, row):
    if source == "promos":
        path = f"/v2/promotions/{ident(row.get('id'))}/products"
        yield Method(path, "products", 100)
    elif source == "orders":
        yield Method(f"/v2/orders/{ident(row.get('id'))}")
    elif source == "order_statuses":
        path = f"/v2/orders/{ident(row.get('id'))}"
        yield Method(path + "/status-history", "statuses", 100)
        yield Method(path + "/item-statuses", "statuses", 100)
    elif source == "returns":
        yield Method(f"/v2/fbs/return-items/{ident(row.get('itemId'))}/status-history", "data")
    elif source == "fbo_shipments":
        path = f"/v2/fbo/shipments/{ident(row.get('id'))}"
        yield Method(path)
        yield Method(path + "/items", "items", 25)
        yield Method(path + "/status-history", "events")
        yield Method(path + "/boxes", "boxes", 100)
    elif source == "fbs_shipments":
        path = f"/v2/fbs/shipments/{ident(row.get('shipmentId'))}"
        yield Method(path)
        yield Method(path + "/items", "data", 100)
    elif source == "fbs_transport":
        yield Method(f"/v2/fbs/transport-requests/{ident(row.get('id'))}")
