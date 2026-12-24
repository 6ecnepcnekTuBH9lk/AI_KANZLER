import json
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal

from app.modules.product_matching.sources import Scope, code

from .domain import currency, decimal, moscow_day
from .ozon_currency import report_currency
from .wb_controls import SUMMARY_CONTROLS, SUMMARY_LABELS


@dataclass(frozen=True)
class Event:
    day: str
    kind: str
    key: str
    order: str
    scope: Scope
    units: int | None
    amount: Decimal | None
    currency: str
    identifiers: tuple
    article: str = ""
    name: str = ""
    brand: str = ""
    category: str = ""
    size: str = ""
    shop: str = ""
    status: str = ""
    original: str = ""
    sale_day: str = ""
    source_day: str = ""
    seller_unit_price: Decimal | None = None


WB_COMPONENTS = {
    "acquiringFee": "acquiring",
    "deliveryService": "logistics",
    "rebillLogisticCost": "logistics_rebill",
    "paidStorage": "storage",
    "paidAcceptance": "acceptance",
    "penalty": "penalties",
    "deduction": "withholdings",
    "additionalPayment": "compensations",
}


def obj(value):
    return value if isinstance(value, dict) else {}


def rows(value):
    if not isinstance(value, list) or any(not isinstance(row, dict) for row in value):
        raise ValueError("Unexpected analytical source schema")
    return value


def positive(value):
    return value if type(value) is int and value > 0 else None


def key(*values):
    parts = [code(value) for value in values]
    if not all(parts):
        raise ValueError("Missing source operation identifier")
    return json.dumps(parts, separators=(",", ":"))


def event_day(value):
    day = moscow_day(value)
    if day is None:
        raise ValueError("Missing source operation date")
    return day.isoformat()


def line_total(price, units):
    return price * units if price is not None and units is not None else None


def price_sample(event, before, after):
    if None in (before, after) or not event.units or before <= 0 or not 0 <= after <= before:
        return
    for type_, amount in (("before_discount", before), ("after_discount", after)):
        yield replace(event, kind="price_sample", key=key(event.key, type_), amount=amount, status=type_)


def wb_events(source, flow, body):
    scope = Scope("wb", code(source.options.get("_wb_revision")) or "legacy")
    if flow == "sales_funnel":
        if body == []:
            return
        for entry in rows(obj(obj(body).get("data")).get("products")):
            product, selected = entry["product"], entry["statistic"]["selected"]
            period = selected["period"]
            start, end = event_day(period["start"]), event_day(period["end"])
            for column, label in (
                ("openCount", "opens"),
                ("cartCount", "carts"),
                ("orderCount", "orders"),
                ("buyoutCount", "buyouts"),
                ("cancelCount", "cancellations"),
            ):
                value = selected.get(column)
                yield Event(
                    end,
                    "wb_funnel",
                    key(product["nmId"], start, end, label),
                    "",
                    scope,
                    value if type(value) is int and value >= 0 else None,
                    None,
                    "",
                    (("nmID", code(product["nmId"])),),
                    article=code(product.get("vendorCode")),
                    name=code(product.get("title")),
                    brand=code(product.get("brandName")),
                    category=code(product.get("subjectName")),
                    status=label,
                    sale_day=start,
                )
        return
    for row in rows(body):
        if flow == "settlement":
            start, end = event_day(row.get("dateFrom")), event_day(row.get("dateTo"))
            if start != end:
                raise ValueError("Daily settlement covers multiple dates")
            report = code(row.get("reportId"))
            for component, column in SUMMARY_CONTROLS.items():
                label = SUMMARY_LABELS.get(component, component)
                yield Event(
                    end,
                    "settlement" if label.startswith("reported_") else "wb_control",
                    key(report, label),
                    "",
                    scope,
                    None,
                    decimal(row.get(column)),
                    currency(row.get("currency")),
                    (),
                    status=label,
                    original=report,
                )
            continue
        reference = code(row.get("srid"))
        if flow == "orders":
            day = event_day(row.get("date"))
            amount = decimal(row.get("priceWithDisc"))
            denomination = currency(row.get("currency")) if "currency" in row else source.wb_order_currencies.get(day, "")
            yield Event(
                day,
                "order",
                key(reference),
                code(row.get("gNumber")),
                scope,
                1,
                amount if amount is not None and amount > 0 else None,
                denomination,
                (("barcode", code(row.get("barcode"))),),
                article=code(row.get("supplierArticle")),
                brand=code(row.get("brand")),
                category=code(row.get("subject")),
                size=code(row.get("techSize")),
                status="cancelled" if row.get("isCancel") is True else "",
            )
        elif flow == "sales":
            identifier = code(row.get("saleID"))
            kind = {"S": "operational_sale", "R": "operational_return"}.get(identifier[:1])
            if kind is None:
                raise ValueError("Unknown Wildberries operational sale type")
            yield Event(
                event_day(row.get("date")),
                kind,
                key(identifier),
                "",
                scope,
                1,
                decimal(row.get("finishedPrice")),
                currency(row.get("currency")),
                (("barcode", code(row.get("barcode"))),),
                article=code(row.get("supplierArticle")),
                brand=code(row.get("brand")),
                category=code(row.get("subject")),
                size=code(row.get("techSize")),
                original=reference,
            )
        else:
            operation = code(row.get("sellerOperName"))
            kind = {"Продажа": "report_sale", "Возврат": "report_return"}.get(operation, "report_other")
            units = positive(row.get("quantity"))
            price = decimal(row.get("retailPriceWithDisc"))
            amount = line_total(price, units) if kind != "report_other" else decimal(row.get("retailAmount"))
            if kind != "report_other" and (
                row.get("docTypeName") != operation or amount is not None and amount < 0
            ):
                amount = None
            sale_day = moscow_day(row.get("saleDt"))
            event = Event(
                event_day(row.get("rrDate")),
                kind,
                key(row.get("reportId"), row.get("rrdId")),
                "",
                scope,
                units,
                amount,
                currency(row.get("currency")),
                (("barcode", code(row.get("sku"))),),
                article=code(row.get("vendorCode")),
                name=code(row.get("title")),
                brand=code(row.get("brandName")),
                category=code(row.get("subjectName")),
                size=code(row.get("techSize")),
                status=operation,
                original=reference,
                sale_day=sale_day.isoformat() if sale_day else "",
            )
            yield event
            if kind == "report_sale":
                yield from price_sample(event, line_total(decimal(row.get("retailPrice")), units), amount)
            components = {label: decimal(row.get(field)) for field, label in WB_COMPONENTS.items()}
            doc_sign = {"Продажа": 1, "Возврат": -1}.get(row.get("docTypeName"))
            payout = decimal(row.get("forPay"))
            adjustment = components["compensations"]
            components["wb_fee_adjustment"] = adjustment
            components["compensations"] = -adjustment if adjustment is not None else None
            for label, column in (
                ("wb_cashback", "cashbackAmount"),
                ("wb_cashback_discount", "cashbackDiscount"),
                ("wb_cashback_fee", "cashbackCommissionChange"),
            ):
                if value := decimal(row.get(column)):
                    components[label] = (doc_sign or 1) * value
            if doc_sign is not None:
                for metric, value in (
                    ("payout_detail", payout),
                    ("buyer_detail", decimal(row.get("retailAmount"))),
                ):
                    if value is not None:
                        components[metric] = doc_sign * value
            if kind != "report_other":
                rewards = (decimal(row.get("vw")), decimal(row.get("vwNds")))
                sign = -1 if kind == "report_return" else 1
                components["commission"] = sign * sum(rewards) if None not in rewards else None
                for metric, field in (
                    ("goods_payout", "forPay"),
                    ("buyer_turnover", "retailAmount"),
                    ("acquiring", "acquiringFee"),
                ):
                    value = decimal(row.get(field))
                    components[metric] = sign * value if value is not None and value >= 0 else None
                pickup = decimal(row.get("ppvzReward"))
                buyer = decimal(row.get("retailAmount"))
                commission = components["commission"]
                acquiring = components["acquiring"]
                if None not in (amount, buyer, pickup, commission, acquiring, payout):
                    rounding = sign * (buyer - pickup - payout) - commission - acquiring
                    if abs(rounding) <= Decimal("0.005"):
                        components["wb_buyer_basis"] = sign * (amount - buyer)
                        components["wb_pickup_fee"] = sign * pickup
                        components["wb_rounding"] = rounding
                    else:
                        yield replace(event, kind="wb_cost_review", units=None, amount=None, identifiers=())
                else:
                    yield replace(event, kind="wb_cost_review", units=None, amount=None, identifiers=())
            elif (
                operation in {"Коррекция эквайринга", "Корректировка эквайринга"}
                and doc_sign
                and payout is not None
                and (components["acquiring"] == -payout)
            ):
                components["acquiring"] = -doc_sign * payout
            elif (
                operation in {"Добровольная компенсация при возврате", "Компенсация ущерба"}
                and doc_sign
                and payout is not None
                and (adjustment in (None, 0))
            ):
                components["compensations"] = doc_sign * payout
            elif (
                "коррекция продаж" in operation.casefold()
                or "корректировка продаж" in operation.casefold()
                or (payout or 0) != 0
            ):
                # This row may change seller revenue. Without a verified rule it prevents net sales and margin.
                yield replace(event, kind="finance_review", units=None, amount=None, identifiers=())
            for metric, component in components.items():
                if (
                    metric
                    not in {
                        "commission",
                        "goods_payout",
                        "buyer_turnover",
                        "acquiring",
                        "payout_detail",
                        "buyer_detail",
                    }
                    and not component
                ):
                    continue
                if component is None and kind == "report_other":
                    continue
                yield replace(
                    event,
                    kind="report_component",
                    key=key(event.key, metric),
                    units=None,
                    amount=component,
                    status=metric,
                    original=code(row.get("reportId")),
                )
                if metric == "withholdings":
                    yield replace(
                        event, kind="wb_withholding_detail", units=None, amount=component,
                        identifiers=(), status=code(row.get("bonusTypeName")) or "Назначение не указано",
                        original=code(row.get("reportId")),
                    )


def ozon_events(source, flow, body, parameters=None):
    scope = Scope("ozon", code(source.options.get("_account_ref")))
    if flow == "realization_daily":
        day = date(parameters["year"], parameters["month"], parameters["day"]).isoformat()
        for row in rows(obj(body).get("rows")):
            item = obj(row.get("item"))
            sku, offer = code(item.get("sku")), code(item.get("offer_id"))
            unit_price = decimal(row.get("seller_price_per_instance"))
            for field, kind in (
                ("delivery_commission", "report_sale"),
                ("return_commission", "report_return"),
            ):
                detail = obj(row.get(field))
                if detail.get("quantity") in (None, 0):
                    continue
                units = positive(detail.get("quantity"))
                yield Event(
                    day,
                    kind,
                    key(day, row.get("rowNumber"), field),
                    "",
                    scope,
                    units,
                    decimal(detail.get("amount")),
                    report_currency(body, row, detail, getattr(source, "ozon_realization_currency", "")),
                    (("sku", sku), ("fbo_sku", sku), ("fbs_sku", sku), ("offer_id", offer)),
                    article=offer,
                    name=code(item.get("name")),
                    status="buyer_amount" if "amount" in detail else "seller_reference",
                    seller_unit_price=unit_price,
                    sale_day=day if kind == "report_sale" else "",
                )
        return
    if flow == "finance":
        if "accruals" not in obj(body):
            if "accrual_types" not in obj(body):
                raise ValueError("Unexpected Ozon accrual schema")
            return
        categories = {"POSTING": "По отправлениям", "ITEM": "По товарам", "NON_ITEM": "Нетоварные начисления"}
        for row in rows(body["accruals"]):
            amount = obj(row.get("total_amount"))
            yield Event(
                event_day(row.get("date")),
                "accrual",
                key(row.get("accrual_id")),
                "",
                scope,
                None,
                decimal(amount.get("amount")),
                currency(amount.get("currency")),
                (),
                status=categories.get(row.get("accrued_category"), "Прочие начисления"),
                original=code(row.get("unit_number")) if row.get("accrued_category") == "POSTING" else "",
            )
        return
    if flow == "returns":
        for row in rows(obj(body).get("returns")):
            product = obj(row.get("product"))
            yield Event(
                event_day(obj(row.get("logistic")).get("return_date")),
                "return_flow",
                key(row.get("id")),
                "",
                scope,
                positive(product.get("quantity")),
                None,
                "",
                (("sku", code(product.get("sku"))), ("offer_id", code(product.get("offer_id")))),
                article=code(product.get("offer_id")),
                status=code(row.get("return_reason_name"))[:100],
                original=code(row.get("posting_number")),
            )
        return
    if flow not in {"fbo", "fbs"}:
        raise ValueError("Unsupported Ozon analytical source")
    for posting in rows(obj(body).get("postings")):
        processing_day = event_day(posting.get("in_process_at"))
        # FBO exposes creation time; FBS responses currently expose only processing time.
        order_day = event_day(posting["created_at"]) if posting.get("created_at") else processing_day
        seen = set()
        for product in rows(posting.get("products")):
            units = positive(product.get("quantity"))
            sku = code(product.get("sku"))
            if sku in seen:
                raise ValueError("Ambiguous repeated SKU in Ozon posting")
            seen.add(sku)
            raw_price = product.get("price")
            if isinstance(raw_price, dict):
                price, iso = decimal(raw_price.get("amount")), currency(raw_price.get("currency"))
            else:
                # Older saved responses can contain a scalar price and a separate ISO code.
                price, iso = decimal(raw_price), currency(product.get("currency_code"))
            posting_event = Event(
                processing_day,
                "posting",
                key(posting.get("posting_number"), sku),
                code(posting.get("order_id")),
                scope,
                units,
                line_total(price, units),
                iso,
                ((f"{flow}_sku", sku), ("sku", sku), ("offer_id", code(product.get("offer_id")))),
                article=code(product.get("offer_id")),
                name=code(product.get("name")),
                shop=flow.upper(),
                status=code(posting.get("status")),
                original=code(posting.get("posting_number")),
            )
            yield posting_event
            # An ordered line includes cancelled orders; the operational posting remains independent.
            yield replace(posting_event, day=order_day, kind="order", source_day=processing_day)


def yandex_events(source, context, body):
    scope = Scope("yandex", code(context.get("business_id")))
    allowed = {code(value) for value in context.get("campaign_ids", ())}
    shops = {code(shop["campaign_id"]): code(shop.get("name")) for shop in source.options.get("_shops", ())}
    for order in rows(obj(body).get("orders")):
        campaign = code(order.get("campaignId"))
        if order.get("fake") or campaign not in allowed:
            continue
        day = event_day(order.get("creationDate"))
        for item in rows(order.get("items")):
            units = positive(item.get("count"))
            prices = obj(item.get("prices"))
            price = obj(prices.get("payment"))
            cur = currency(price.get("currencyId"))
            amount = decimal(price.get("value"))
            if cashback := prices.get("cashback"):
                points = decimal(obj(cashback).get("value"))
                amount = (
                    amount + points
                    if (
                        amount is not None
                        and points is not None
                        and currency(obj(cashback).get("currencyId")) == cur
                    )
                    else None
                )
            offer = code(item.get("offerId"))
            yield Event(
                day,
                "order",
                key(campaign, order.get("orderId"), item.get("id")),
                key(campaign, order.get("orderId")),
                scope,
                units,
                amount,
                cur,
                (("offerId", offer),),
                article=offer,
                name=code(item.get("offerName")),
                shop=shops.get(campaign) or "Магазин Маркета",
                status=code(order.get("status")),
            )


def lamoda_events(model, context, body, *, flow="orders"):
    if context.get("model") != model:
        return
    scope = Scope("lamoda", code(context.get("seller_id")), model)
    if flow == "returns" and context.get("primary") is True:
        for item in rows(obj(body).get("data")):
            yield Event(
                event_day(item.get("returnDate")),
                "return_flow",
                key(item.get("id")),
                code(item.get("orderId")),
                scope,
                1,
                None,
                "",
                (("sku", code(item.get("sku"))),),
                article=code(item.get("externalSku")),
                name=code(item.get("itemName")),
                status=code(item.get("returnType")),
            )
        return
    if flow == "fbo_shipments" and context.get("primary") is True:
        for shipment in rows(obj(body).get("shipments")):
            operation, day = key(shipment.get("id")), event_day(shipment.get("createdAt"))
            yield Event(
                day, "shipment", operation, "", scope, None, None, "", (), status=code(shipment.get("status"))
            )
            for field, label in (
                ("plannedItems", "planned"),
                ("acceptedItems", "accepted"),
                ("receivedItems", "received"),
                ("missingItems", "missing"),
                ("surplusItems", "surplus"),
                ("damagedItems", "damaged"),
            ):
                units = obj(shipment.get("statistics")).get(field)
                yield Event(
                    day,
                    "shipment_measure",
                    key(operation, label),
                    "",
                    scope,
                    units if type(units) is int and units >= 0 else None,
                    None,
                    "",
                    (),
                    status=label,
                )
        return
    if flow in {"fbs_transport", "fbs_pickups"} and context.get("primary") is True:
        identifier = "id" if flow == "fbs_transport" else "requestId"
        for request in rows(obj(body).get("data")):
            yield Event(
                event_day(request["date"]),
                "shipment",
                key(flow, request[identifier]),
                "",
                scope,
                None,
                None,
                "",
                (),
                status=code(request.get("status")),
            )
        return
    if flow != "orders" or context.get("primary") is not False:
        return
    if not code(context.get("endpoint")).startswith("/v2/orders/"):
        return
    order = obj(body)
    day = event_day(order.get("createdAt"))
    for item in rows(order.get("items")):
        price = obj(item.get("salePrice"))
        equivalent = obj(item.get("salePriceRub"))
        if (currency(price.get("currency")) != "RUB" and currency(equivalent.get("currency")) == "RUB"
                and type(equivalent.get("amount")) is int and equivalent["amount"] > 0):
            price = equivalent
        cur, minor = currency(price.get("currency")), price.get("amount")
        amount = Decimal(minor).scaleb(-2) if type(minor) is int and cur in {"RUB", "KZT", "BYN"} else None
        event = Event(
            day,
            "order",
            key(order.get("id"), item.get("id")),
            code(order.get("id")),
            scope,
            1,
            amount,
            cur,
            (("sku", code(item.get("sku"))),),
            article=code(item.get("externalSku")),
            name=code(item.get("description")),
            size=code(item.get("size")),
            status=code(item.get("status")),
        )
        yield event
        before = obj(item.get("basePrice"))
        before_minor = before.get("amount")
        if amount is not None and type(before_minor) is int and currency(before.get("currency")) == cur:
            yield from price_sample(event, Decimal(before_minor).scaleb(-2), amount)
