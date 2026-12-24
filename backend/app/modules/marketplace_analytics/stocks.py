from app.modules.product_matching.sources import Scope, code

from .adapters import Event, key, obj, rows


def count(value):
    return value if type(value) is int and value >= 0 else None


def wb_stocks(source, flow, page):
    body = page["response"]
    scope = Scope("wb", code(source.options.get("_wb_revision")) or "legacy")
    if body == []:
        return
    for row in rows(obj(obj(body).get("data")).get("items")):
        card, variant = code(row.get("nmId")), code(row.get("chrtId"))
        yield Event(
            source.observed,
            "stock",
            key(flow, source.observed, row.get("warehouseId"), card, variant),
            "",
            scope,
            count(row.get("quantity")),
            None,
            "",
            (("nm_chrt", f"{card}:{variant}"),),
            article=code(row.get("vendorCode")),
            status="Количество по складам WB" if flow == "stocks_wb" else "Количество продавца",
        )


def ozon_stocks(source, page):
    scope = Scope("ozon", code(source.options.get("_account_ref")))
    for item in rows(obj(page["response"]).get("items")):
        for row in rows(item.get("stocks")):
            sku = code(row.get("sku"))
            kind = code(row.get("type")).upper()
            shipment = code(row.get("shipment_type"))
            channel = kind if kind in {"FBO", "FBS", "RFBS"} else "Прочие схемы"
            identifiers = (("product_id", code(item.get("product_id"))), ("sku", sku))
            for metric, label in (("present", "Наличие"), ("reserved", "Резерв")):
                yield Event(
                    source.observed,
                    "stock",
                    key(source.observed, item.get("product_id"), sku, kind, shipment or "all", metric),
                    "",
                    scope,
                    count(row.get(metric)),
                    None,
                    "",
                    identifiers,
                    article=code(item.get("offer_id")),
                    status=f"{label} · {channel}",
                )


def lamoda_stocks(source, model, page):
    context = page["scope"]
    if context.get("model") != model or context.get("primary") is False:
        return
    scope = Scope("lamoda", code(context.get("seller_id")), model)
    field = "stocks" if model == "FBO" else "data"
    for row in rows(obj(page["response"]).get(field)):
        sku = code(row.get("sku" if model == "FBO" else "lamodaSku"))
        yield Event(
            source.observed,
            "stock",
            key(source.observed, row.get("warehouseCode") or "all", sku),
            "",
            scope,
            count(row.get("quantity")),
            None,
            "",
            (("sku", sku),),
            article=code(row.get("externalSku")),
            status="Количество по API",
        )


def yandex_stocks(source, page):
    context = page["scope"]
    scope = Scope("yandex", code(context.get("business_id")))
    result = obj(obj(page["response"]).get("result"))
    if "warehouses" in result:
        known = {code(value) for value in context.get("seller_warehouse_ids", ())}
        offers = (
            (code(entry.get("warehouseId")), row)
            for entry in rows(result["warehouses"])
            if code(entry.get("warehouseId")) in known
            for row in rows(entry["offers"])
        )
    else:
        offers = ((code(context.get("warehouse_id")), row) for row in rows(result.get("offers")))
    for warehouse, offer in offers:
        sku = code(offer.get("offerId"))
        for stock in rows(offer.get("stocks")):
            label = {"FIT": "Годные", "FREEZE": "Зарезервированные"}.get(stock.get("type"))
            if label:
                yield Event(
                    source.observed,
                    "stock",
                    key(source.observed, warehouse, sku, stock["type"]),
                    "",
                    scope,
                    count(stock.get("count")),
                    None,
                    "",
                    (("offerId", sku),),
                    article=sku,
                    status=label,
                )
