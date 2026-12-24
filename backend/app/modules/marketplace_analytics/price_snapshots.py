from decimal import Decimal

from app.modules.product_matching.sources import Scope, code

from .adapters import Event, key, obj, rows
from .domain import currency, decimal


def observations(source, connector, model, page):
    body, day = page["response"], source.observed
    context = page.get("scope", {})
    if connector == "yandex" and source.key == "yandex-promos":
        if context.get("type") != "promos":
            return
        scope = Scope("yandex", code(context["business_id"]))
        for row in rows(obj(body["result"]).get("promos", [])):
            if row.get("participating") is True:
                yield Event(
                    day,
                    "promotion",
                    key(day, row["id"]),
                    "",
                    scope,
                    None,
                    None,
                    "",
                    (),
                    status=code(obj(row.get("mechanicsInfo")).get("type")),
                )
        return
    for scope, identifier, article, size, shop, amount, cur, before in _price_rows(
        source, connector, model, context, body
    ):
        if not cur or amount is None or amount <= 0:
            continue
        operation = key(day, identifier[0], identifier[1], shop or "all")
        yield Event(
            day,
            "listed_price",
            operation,
            "",
            scope,
            1,
            amount,
            cur,
            (identifier,),
            article=article,
            size=size,
            shop=shop,
        )
        if before is not None and before >= amount:
            yield Event(
                day,
                "listed_base_price",
                operation,
                "",
                scope,
                1,
                before,
                cur,
                (identifier,),
                article=article,
                size=size,
                shop=shop,
            )


def _price_rows(source, connector, model, context, body):
    if connector == "wb":
        scope = Scope("wb", code(source.options.get("_wb_revision")) or "legacy")
        for row in rows(obj(body.get("data")).get("listGoods", [])):
            for size in rows(row["sizes"]):
                yield (
                    scope,
                    ("nm_chrt", f"{row['nmID']}:{size['sizeID']}"),
                    code(row.get("vendorCode")),
                    code(size.get("techSizeName")),
                    "",
                    decimal(size.get("discountedPrice")),
                    currency(row.get("currencyIsoCode4217")),
                    decimal(size.get("price")),
                )
    elif connector == "ozon":
        scope = Scope("ozon", code(source.options.get("_account_ref")))
        for row in rows(body["items"]):
            price, article = row["price"], code(row["offer_id"])
            yield (
                scope,
                ("offer_id", article),
                article,
                "",
                "",
                decimal(price.get("price")),
                currency(price.get("currency_code")),
                decimal(price.get("old_price")),
            )
    elif connector == "yandex":
        scope = Scope("yandex", code(context["business_id"]))
        shop = code(context.get("name") or context.get("campaign_id"))
        if not shop and context.get("scope") != "business":
            return
        for row in rows(body["result"]["offers"]):
            price, article = row["price"], code(row["offerId"])
            yield (
                scope,
                ("offerId", article),
                article,
                "",
                shop,
                decimal(price.get("value")),
                currency(price.get("currencyId")),
                decimal(price.get("discountBase")),
            )
    elif context.get("model") == model and context.get("primary") is True:
        scope = Scope("lamoda", code(context["seller_id"]), model)
        for row in rows(body["nomenclatures"]):
            sku = code(row["sku"])
            for sale in rows(row["sellValues"]):
                price = obj(sale.get("price"))
                cur, minor = currency(price.get("currency")), price.get("amount")
                if type(minor) is int and cur in {"RUB", "KZT", "BYN"}:
                    yield (
                        scope,
                        ("sku", sku),
                        code(row.get("externalSku")),
                        "",
                        code(sale.get("country")),
                        Decimal(minor).scaleb(-2),
                        cur,
                        None,
                    )
