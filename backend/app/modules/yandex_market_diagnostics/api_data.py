import json
from datetime import date, timedelta
from hashlib import sha256
from time import monotonic

from app.shared.marketplaces.yandex_market.client import MarketError
from app.shared.marketplaces.yandex_market.sources import businesses, intervals, period_for
from app.shared.models import now

OFFERS = "OFFERS_AND_CARDS_MANAGEMENT"
INVENTORY = "INVENTORY_AND_ORDER_PROCESSING"
FINANCE = "FINANCE_AND_ACCOUNTING"
PROMOTION = "PROMOTION"
SOURCE_SCOPES = {
    "products": (OFFERS,),
    "prices": ("PRICING",),
    "promos": (PROMOTION,),
    "stocks_market": (OFFERS,),
    "stocks_seller": (OFFERS,),
    "orders": (INVENTORY,),
    "orders_report": (INVENTORY, PROMOTION, FINANCE),
    "returns": (INVENTORY, FINANCE),
    "realization": (FINANCE,),
    "services": (FINANCE,),
    "payments": (FINANCE,),
    "analytics": (FINANCE,),
    "boost": (PROMOTION, FINANCE),
    "movement": (INVENTORY, OFFERS),
    "turnover": (OFFERS, FINANCE),
}


def scope_granted(scopes, groups):
    return bool(scopes & {"ALL_METHODS", "ALL_METHODS_READ_ONLY"}) or any(
        group in scopes or f"{group}_READ_ONLY" in scopes for group in groups
    )


def schema(field, expected, value):
    actual = type(value[field]).__name__ if field in value else "отсутствует"
    error = MarketError("schema", f"Поле {field}: ожидается {expected}, получено {actual}.", 200)
    error.details.update(field=field, expected=expected, actual=actual)
    return error


def object_value(value, field):
    if not isinstance(value.get(field), dict):
        raise schema(field, "объект", value)
    return value[field]


def rows_value(value, field):
    records = value.get(field)
    if not isinstance(records, list):
        raise schema(field, "массив объектов", value)
    for row in records:
        if not isinstance(row, dict):
            raise schema(field + "[]", "объект", {field + "[]": row})
    return records


def integer_value(value, field, *, minimum=1):
    identifier = value.get(field)
    if type(identifier) is not int or identifier < minimum:
        raise schema(field, f"целое число ≥ {minimum}", value)
    return identifier


def pages(
    client,
    key,
    method,
    path,
    field,
    deadline,
    *,
    limit=100,
    body=None,
    nested=True,
    trial=False,
    raw=False,
    validate=None,
):
    params, tokens, signatures = {"limit": limit}, set(), set()
    for _ in range(10000):
        payload, original = client.api(key, method, path, deadline, params=params, body=body, raw=True)
        try:
            result = object_value(payload, "result") if nested else payload
            rows = rows_value(result, field)
            paging = object_value(result, "paging") if result.get("paging") is not None else {}
            token = paging.get("nextPageToken")
            if validate is not None:
                rows = validate(result, rows)
        except MarketError as error:
            endpoint = f"{method} {path}"
            status = "OK" if payload.get("status") == "OK" else "без поля status"
            error.message = f"{endpoint} - разбор ответа ({status}). {error.message}"
            error.details.update(endpoint=endpoint, stage="parse", api_status=status)
            raise
        if result[field]:
            signature = sha256(
                json.dumps(result[field], sort_keys=True, ensure_ascii=True, default=str).encode()
            ).digest()
            if signature in signatures:
                raise MarketError("pagination", "API повторил содержимое страницы.", 200)
            signatures.add(signature)
        yield (rows, original) if raw else rows
        if trial or token is None or token == "":
            return
        if not isinstance(token, str) or token in tokens:
            raise MarketError("pagination", "API вернул повторный или некорректный токен страницы.", 200)
        tokens.add(token)
        params["pageToken"] = token
    raise MarketError("pagination", "Достигнут защитный предел числа страниц.")


def check_connection(client, key, progress):
    categories, shops, deadline = {}, [], monotonic() + 90

    def checked(name, status, http=None, diagnostic=None):
        categories[name] = {"status": status, "http_status": http, "checked_at": now().isoformat()}
        if diagnostic:
            categories[name]["diagnostic"] = diagnostic

    scopes = set()
    progress(0, "Проверка авторизации Яндекс Маркета.")
    try:
        result = object_value(client.api(key, "POST", "/v2/auth/token", deadline), "result")
        values = object_value(result, "apiKey").get("authScopes")
        if not isinstance(values, list) or not all(isinstance(scope, str) for scope in values):
            raise schema("authScopes", "массив строк", {"authScopes": values})
        scopes = set(values)
        checked("auth", "ok", 200)
    except MarketError as error:
        checked(
            "auth", "forbidden" if error.status in (401, 403) else "failed", error.status, error.diagnostic()
        )

    if scopes or categories["auth"]["status"] == "ok":
        progress(0, "Получение списка магазинов Яндекс Маркета.")
        try:
            seen = set()
            for batch in pages(client, key, "GET", "/v2/campaigns", "campaigns", deadline, nested=False):
                for row in batch:
                    business, model = object_value(row, "business"), row.get("placementType")
                    integer_value(row, "id")
                    integer_value(business, "id")
                    if row["id"] in seen:
                        raise MarketError("duplicate_shop", "API повторил идентификатор магазина.", 200)
                    seen.add(row["id"])
                    shops.append(
                        {
                            "campaign_id": row["id"],
                            "business_id": business["id"],
                            "name": str(row.get("domain") or "")[:200],
                            "model": str(model or "")[:24].upper(),
                            "availability": str(row.get("apiAvailability") or "")[:40],
                        }
                    )
            checked("shops", "ok", 200)
        except MarketError as error:
            shops.clear()
            checked("shops", "failed", error.status, error.diagnostic())
    else:
        checked("shops", "not_tested")

    allowed = {
        "products": ("OFFERS_AND_CARDS_MANAGEMENT",),
        "prices": ("PRICING",),
        "promos": ("PROMOTION",),
        "stocks": (OFFERS,),
        "orders": ("INVENTORY_AND_ORDER_PROCESSING",),
        "returns": ("INVENTORY_AND_ORDER_PROCESSING", "FINANCE_AND_ACCOUNTING"),
        "finance": ("FINANCE_AND_ACCOUNTING",),
        "analytics": ("FINANCE_AND_ACCOUNTING",),
    }
    for name, groups in allowed.items():
        granted = scope_granted(scopes, groups)
        checked(name, "declared" if granted else "not_tested")
    usable = categories["shops"]["status"] == "ok"
    return {
        "kind": "connection",
        "outcome": "complete" if usable else "failed",
        "categories": categories,
        "shops": shops,
        **(
            {
                "permitted_sources": [
                    source for source, groups in SOURCE_SCOPES.items() if scope_granted(scopes, groups)
                ]
            }
            if categories["auth"]["status"] == "ok"
            else {}
        ),
        "checked_at": now().isoformat(),
        "message": "Проверка подключения Яндекс Маркета завершена."
        if usable
        else "Не удалось подтвердить подключение к Яндекс Маркету.",
    }


def batches(client, key, source, shops, options, deadline, *, known_shops=None):
    trial = options["mode"] == "trial"
    limit = 10 if trial else 100

    def read(path, field, context, body=None, *, nested=True, maximum=100, validate=None):
        for rows, original in pages(
            client,
            key,
            "POST",
            path,
            field,
            deadline,
            limit=limit if trial else maximum,
            body=body,
            nested=nested,
            trial=trial,
            raw=True,
            validate=validate,
        ):
            scope = {**context, "method": f"POST {path}", "parameters": body}
            if "seller_warehouse_ids" in context:
                known = context["seller_warehouse_ids"]
                scope["response_warehouses"] = [
                    {
                        "warehouse_id": row["warehouseId"],
                        "kind": "seller" if row["warehouseId"] in known else "unconfirmed",
                    }
                    for row in rows
                ]
                rows = [
                    {**offer, "warehouseId": row["warehouseId"]}
                    for row in rows
                    if row["warehouseId"] in known
                    for offer in row["offers"]
                ]
            yield scope, rows, original

    for business, campaigns in businesses(shops).items():
        context = {"business_id": business}
        prefix = f"/v2/businesses/{business}"
        if source == "products":
            for archived in [False] if trial else [False, True]:
                yield from read(
                    prefix + "/offer-mappings",
                    "offerMappings",
                    {
                        **context,
                        "archived": archived,
                        "scope": "business",
                    },
                    {"archived": archived},
                )
            if not trial:
                yield from read(
                    prefix + "/offer-cards",
                    "offerCards",
                    {**context, "scope": "business", "type": "content_status"},
                    {"withRecommendations": False},
                    maximum=200,
                )
        elif source == "prices":
            yield from read(
                prefix + "/offer-prices",
                "offers",
                {
                    **context,
                    "scope": "business",
                },
                {"archived": False},
                maximum=500,
            )
            if not trial:
                for campaign in campaigns:
                    yield from read(
                        f"/v2/campaigns/{campaign}/offer-prices",
                        "offers",
                        {
                            **context,
                            "campaign_id": campaign,
                            "scope": "campaign",
                        },
                        {},
                        maximum=500,
                    )
        elif source == "promos":
            payload, original = client.api(key, "POST", prefix + "/promos", deadline, body={}, raw=True)
            result = object_value(payload, "result")
            promotions = rows_value(result, "promos")
            yield (
                {**context, "scope": "business", "type": "promos", "method": f"POST {prefix}/promos"},
                promotions,
                original,
            )
            for promo in promotions[:1] if trial else promotions:
                promo_id = promo.get("id")
                if not isinstance(promo_id, str) or not promo_id:
                    raise schema("id", "непустая строка", promo)
                yield from read(
                    prefix + "/promos/offers",
                    "offers",
                    {
                        **context,
                        "scope": "business",
                        "type": "promo_offers",
                        "promo_id": promo_id,
                    },
                    {"promoId": promo_id},
                    maximum=500,
                )
        elif source == "orders":
            for start, end in intervals(period_for(source, options), 30):
                end_exclusive = (date.fromisoformat(end) + timedelta(days=1)).isoformat()
                yield from read(
                    f"/v1/businesses/{business}/orders",
                    "orders",
                    {
                        **context,
                        "campaign_ids": campaigns,
                        "start": start,
                        "end": end,
                    },
                    {
                        "campaignIds": campaigns,
                        "dates": {"creationDateFrom": start, "creationDateTo": end_exclusive},
                    },
                    nested=False,
                )
        elif source == "stocks_seller":
            known = businesses(known_shops or shops)[business]
            yield from seller_stocks(client, key, business, campaigns, known, deadline, read, trial)


def stock_offers(offers):
    for offer in offers:
        if not isinstance(offer.get("offerId"), str) or not offer["offerId"]:
            raise schema("offerId", "непустая строка", offer)
        for stock in rows_value(offer, "stocks"):
            if not isinstance(stock.get("type"), str):
                raise schema("type", "строка", stock)
            integer_value(stock, "count", minimum=0)
    return offers


def seller_rows(result, offers, warehouse_id):
    if integer_value(result, "partnerWarehouseId") != warehouse_id:
        raise MarketError("schema", "API вернул остатки другого склада.", 200)
    return stock_offers(offers)


def group_rows(_result, warehouses):
    for warehouse in warehouses:
        integer_value(warehouse, "warehouseId", minimum=0)
        stock_offers(rows_value(warehouse, "offers"))
    return warehouses


def seller_stocks(client, key, business, campaigns, known, deadline, read, trial):
    context = {"business_id": business}
    lookup = f"/v2/businesses/{business}/warehouses"
    business_info = object_value(
        client.api(key, "POST", f"/v2/businesses/{business}/settings", deadline), "result"
    )
    settings = object_value(business_info, "settings")
    model = settings.get("warehouseModel")
    if model not in ("CAMPAIGN", "WAREHOUSE"):
        raise schema("warehouseModel", "CAMPAIGN или WAREHOUSE", settings)

    def warehouse_details(_result, rows):
        for row in rows:
            integer_value(row, "campaignId")
            integer_value(row, "id", minimum=0)
            if row.get("groupInfo") is not None:
                integer_value(object_value(row, "groupInfo"), "id", minimum=0)
        return rows

    legacy = [
        row
        for offset in range(0, len(known), 25)
        if model == "CAMPAIGN"
        for page in pages(
            client,
            key,
            "POST",
            lookup,
            "warehouses",
            deadline,
            limit=30,
            body={"campaignIds": known[offset : offset + 25]},
            validate=warehouse_details,
        )
        for row in page
    ]
    covered, queries = set(), []
    archived_modes = (False,) if trial else (False, True)
    if any(row.get("groupInfo") is not None for row in legacy):
        targets = {}
        for row in legacy:
            group = row.get("groupInfo")
            target = ("group", group["id"]) if group is not None else ("warehouse", row["id"])
            targets.setdefault(target, []).append(row)
        for (kind, identifier), members in targets.items():
            linked = sorted({row["campaignId"] for row in members})
            selected = [campaign for campaign in linked if campaign in campaigns]
            if not selected:
                continue
            covered.update(selected)
            seller_ids = sorted({row["id"] for row in members})
            campaign = selected[0]
            metadata = {
                **context,
                "campaign_id": campaign,
                "campaign_ids": linked,
                "scope": "warehouse_group" if kind == "group" else "warehouse",
                "seller_warehouse_ids": seller_ids,
                **({"warehouse_group_id": identifier} if kind == "group" else {"warehouse_id": identifier}),
            }
            path = f"/v2/campaigns/{campaign}/offers/stocks"
            for archived in archived_modes:
                queries.append((path, "warehouses", metadata, {"archived": archived}, group_rows))
    else:

        def partner_warehouses(_result, rows):
            for row in rows:
                integer_value(row, "id")
                rows_value(row, "models")
            return rows

        independent = {}
        for page in pages(
            client,
            key,
            "POST",
            f"/v3/businesses/{business}/warehouses",
            "warehouses",
            deadline,
            limit=30,
            body={},
            validate=partner_warehouses,
        ):
            for warehouse in page:
                linked = {
                    model["campaignId"]
                    for model in warehouse["models"]
                    if model.get("campaignId") in campaigns
                }
                if linked:
                    independent.setdefault(warehouse["id"], set()).update(linked)
        for identifier, linked in independent.items():
            covered.update(linked)
            metadata = {
                **context,
                "warehouse_id": identifier,
                "campaign_ids": sorted(linked),
                "scope": "warehouse",
            }
            for archived in archived_modes:
                queries.append(
                    (
                        f"/v3/businesses/{business}/offers/stocks",
                        "offers",
                        metadata,
                        {"partnerWarehouseId": identifier, "archived": archived},
                        lambda result, rows, warehouse=identifier: seller_rows(result, rows, warehouse),
                    )
                )
    failure = None
    for path, field, metadata, parameters, validate in queries:
        try:
            yield from read(path, field, metadata, parameters, validate=validate)
        except MarketError as error:
            if error.code == "timeout":
                raise
            error.details.update(warehouse_scope=metadata, archived=parameters["archived"])
            failure = failure or error
    if failure:
        raise failure
    if missing := set(campaigns) - covered:
        ids = ", ".join(map(str, sorted(missing)))
        raise MarketError("no_warehouses", f"API не подтвердил склады продавца для Campaign ID {ids}.")
