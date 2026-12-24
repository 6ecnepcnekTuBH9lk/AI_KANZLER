"""Operational events derived exclusively from already collected marketplace reports."""

import json
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, localcontext

from app.modules.product_matching.sources import Scope, code

from .adapters import Event, event_day, key
from .domain import HistoricalCosts, currency, decimal
from .market_reports import money, quantity, realization, report_day, sheets
from .ozon_costs import pages

YANDEX_KINDS = ("operational_report_sale", "operational_report_return")
LAMODA_KINDS = ("lamoda_buyout", "lamoda_claim_return")


@dataclass
class OperationalInput:
    key: str
    records: list[Event]

    def events(self):
        yield from self.records


def yandex_currency_evidence(sources):
    currencies = defaultdict(set)
    for source in sources:
        if source.key == "yandex-orders":
            revision = source.options.get("_key_revision")
            for event in source.events():
                currencies[revision, event.scope.account].add(event.currency)
    return {key: next(iter(values)) for key, values in currencies.items() if key[0] and len(values) == 1 and "" not in values}


def yandex_operational(sources):
    evidence = yandex_currency_evidence(sources)
    result = defaultdict(list)
    for source in sources:
        if source.key not in {"yandex-orders_report", "yandex-payments"}:
            continue
        revision = source.options.get("_key_revision")
        shops = {code(shop["campaign_id"]): code(shop.get("name")) for shop in source.options.get("_shops", ())}
        for report in source.reports:
            if report.get("state") != "saved":
                continue
            for sheet, table in sheets(source.path, report):
                if sheet not in {"orders_and_offers_transactions", "transaction_date"}:
                    continue
                for ordinal, row in enumerate(table, 1):
                    partner, business = code(row["PARTNER_ID"]), code(row["BUSINESS_ID"])
                    campaign = source.market_partners.get((revision, partner), partner)
                    order, sku = code(row["ORDER_ID"]), code(row["SHOP_SKU"])
                    if not all((business, partner, order, sku)):
                        continue
                    scope = Scope("yandex", business)
                    denomination = currency(row.get("CURRENCY")) or evidence.get((revision, business), "")
                    if source.key == "yandex-orders_report":
                        state = row["OFFER_STATUS"]
                        if state != "Доставлен покупателю" and not state.startswith("Возврат"):
                            continue
                        original_day = day = report_day(row["DELIVERY_DATE"])
                        units, amount = quantity(row["DELIVERED_OR_RETURNED"]), money(row["BUYER_PAYMENT_AMOUNT"])
                        price = money(row["BILLING_PRICE"])
                        discounts = [money(row.get(field)) or Decimal(0) for field in (
                            "COFINANCE_SUBSIDY", "MARKETPLACE_SUBSIDY", "SPASIBO", "YANDEX_PLUS"
                        )]
                        if price is None or units is None or amount is None or (price - sum(discounts)) * units != amount:
                            amount = None
                        kind = YANDEX_KINDS[0]
                        operation = key("operational-sale", partner, order, sku, day) if day else ""
                    else:
                        if row["TRANSACTION_SOURCE"] != "Возврат платежа покупателя" or row["PAYMENT_STATUS"] not in {
                            "Будет удержан из платежей покупателей", "Удержан из платежей покупателей",
                        }:
                            continue
                        day = report_day(row["TRANSACTION_DATE"])
                        original_day = report_day(row["ORDER_DELIVERY_DATE"])
                        units, amount = quantity(row["COUNT"]), money(row["TRANSACTION_SUM"])
                        amount = -amount if amount is not None and amount <= 0 else None
                        kind = YANDEX_KINDS[1]
                        transaction = code(row.get("TRANSACTION_ID"))
                        operation = key("operational-refund", partner, transaction) if transaction else key(
                            "operational-refund", partner, order, sku, day, ordinal
                        ) if day else ""
                    if not day or day not in source.days or not operation or not units:
                        continue
                    reference = key(campaign, order, sku, original_day) if original_day else ""
                    result[source.key].append(Event(
                        day, kind, operation, key(partner, order), scope, units, amount, denomination,
                        (("offerId", sku),), article=sku, name=code(row.get("OFFER_NAME")),
                        shop=shops.get(campaign, ""), original=reference, sale_day=original_day,
                    ))
    return [OperationalInput(source, events) for source, events in result.items()]


ACCEPTED_RETURNS = {"Claimed ok", "Claimed defective", "Refunded", "Refund by partner"}


def agreed_price(item):
    price = item.get("sellerAgreedPrice") or item.get("partnerAgreedPrice") or {}
    cur, minor = currency(price.get("currency")), price.get("amount")
    if type(minor) is not int or minor < 0 or cur not in {"RUB", "KZT", "BYN"}:
        return cur, None
    if item.get("sellerAgreedPrice") and item.get("partnerAgreedPrice") and (
        item["sellerAgreedPrice"] != item["partnerAgreedPrice"]
    ):
        return cur, None
    sale = item.get("salePrice")
    discount = item.get("sellerAgreedDiscount") or item.get("partnerAgreedDiscount")
    if sale and discount and (
        currency(sale.get("currency")) != cur or currency(discount.get("currency")) != cur
        or type(sale.get("amount")) is not int or type(discount.get("amount")) is not int
        or sale["amount"] - discount["amount"] != minor
    ):
        return cur, None
    equivalent = item.get("sellerAgreedPriceRub") or item.get("partnerAgreedPriceRub")
    if cur != "RUB" and isinstance(equivalent, dict) and currency(equivalent.get("currency")) == "RUB":
        rub = equivalent.get("amount")
        if type(rub) is int and rub > 0:
            return "RUB", Decimal(rub).scaleb(-2)
    return cur, Decimal(minor).scaleb(-2)


def lamoda_operational(sources, days):
    orders = {}
    histories = defaultdict(set)
    for source in sources:
        if source.key not in {"lamoda-fbo-orders", "lamoda-fbs-orders", "lamoda-fbo-order_statuses", "lamoda-fbs-order_statuses"}:
            continue
        for page in pages(source):
            context = page.get("scope") or {}
            endpoint = context.get("endpoint", "")
            scope = Scope("lamoda", code(context.get("seller_id")), code(context.get("model")))
            body = page.get("response") or {}
            if source.key.endswith("-orders") and context.get("primary") is False and endpoint.startswith("/v2/orders/"):
                orders[scope, endpoint.rsplit("/", 1)[-1]] = body
            elif source.key.endswith("-order_statuses") and endpoint.endswith("/item-statuses"):
                order = endpoint.split("/")[-2]
                for row in body.get("statuses", ()):
                    status = row.get("status") or {}
                    if status.get("description") in {"Delivered", *ACCEPTED_RETURNS} and row.get("createdAt"):
                        histories[scope, order, code(row.get("sku"))].add((row["createdAt"], status["description"]))
    details = defaultdict(list)
    for (scope, order), body in orders.items():
        for item in body.get("items", ()):
            details[scope, order, code(item.get("sku"))].append(item)
    accepted = set(days)
    result = defaultdict(list)
    for (scope, order, sku), events in histories.items():
        candidates = details[scope, order, sku]
        if len(candidates) != 1 or not code(candidates[0].get("id")):
            # Several equal SKUs in the same order have no item ID in the status-history response.
            continue
        item = candidates[0]
        sold = min((stamp for stamp, state in events if state == "Delivered"), default=None)
        if not sold:
            continue
        returned = min((stamp for stamp, state in events if state in ACCEPTED_RETURNS and stamp > sold), default=None)
        cur, amount = agreed_price(item)
        original = key(order, item.get("id"))
        for kind, stamp in zip(LAMODA_KINDS, (sold, returned), strict=True):
            if not stamp or (day := event_day(stamp)) not in accepted:
                continue
            result[f"lamoda-{scope.model.lower()}-order_statuses"].append(Event(
                day, kind, original, order, scope, 1, amount, cur, (("sku", sku),),
                article=code(item.get("externalSku")), name=code(item.get("description")), size=code(item.get("size")),
                original=original, sale_day=event_day(sold),
            ))
    return [OperationalInput(source, events) for source, events in result.items()]


def preserve_operational_basis(db):
    # Keep the last confirmed valuation even if a later 1C export trims old register periods.
    rows = db.execute(
        "SELECT scope,reference,item,sale_day,base_units,book_cost FROM events "
        "WHERE kind IN (?,?) AND reference<>'' AND item<>'' AND sale_day<>'' AND book_cost IS NOT NULL",
        (YANDEX_KINDS[0], LAMODA_KINDS[0]),
    )
    with localcontext(prec=48):
        for scope, reference, item, day, units, cost in rows:
            if decimal(units) and decimal(cost) and min(decimal(units), decimal(cost)) > 0:
                db.execute("INSERT OR REPLACE INTO operational_basis VALUES(?,?,?,?,?)",
                           (scope, reference, item, day, str(decimal(cost) / decimal(units))))


def value_operational_costs(db, master):
    rows = db.execute("SELECT * FROM events WHERE kind IN (?,?,?,?) AND item<>'' AND base_units IS NOT NULL AND sale_day<>''",
                      (*YANDEX_KINDS, *LAMODA_KINDS)).fetchall()
    costs = HistoricalCosts(master.iter_item_costs({row["item"] for row in rows}))
    with localcontext(prec=48):
        for row in rows:
            cost = costs.get(row["item"], date.fromisoformat(row["sale_day"]))
            if cost is None and row["reference"]:
                basis = db.execute(
                    "SELECT unit_cost FROM operational_basis WHERE scope=? AND reference=? AND item=? AND sale_day=?",
                    (row["scope"], row["reference"], row["item"], row["sale_day"]),
                ).fetchone()
                if basis:
                    cost = decimal(basis[0])
            if cost is None or row["sale_day"] > row["day"]:
                continue
            db.execute("UPDATE events SET book_cost=? WHERE scope=? AND kind=? AND operation=?",
                       (str(cost * decimal(row["base_units"])), row["scope"], row["kind"], row["operation"]))


def retain_yandex_operational(db):
    days = [row[0] for row in db.execute("SELECT day FROM coverage WHERE source IN ('yandex-orders_report','yandex-payments') GROUP BY day HAVING count(*)=2")]
    for day in days:
        db.execute("DELETE FROM yandex_operational_history WHERE day=?", (day,))
        db.execute("DELETE FROM yandex_operational_days WHERE day=?", (day,))
        if db.execute("SELECT 1 FROM events WHERE day=? AND kind IN (?,?) AND (amount IS NULL OR currency<>'RUB') LIMIT 1", (day, *YANDEX_KINDS)).fetchone():
            continue
        db.execute("INSERT INTO yandex_operational_history SELECT scope,operation,kind,day,units,amount,currency FROM events WHERE day=? AND kind IN (?,?)", (day, *YANDEX_KINDS))
        db.execute("INSERT INTO yandex_operational_days VALUES(?)", (day,))


def compare_yandex_closures(db, sources):
    recorded = {row[0] for row in db.execute("SELECT day FROM yandex_operational_days")}
    closures = {}
    for source in sources:
        if source.key == "yandex-realization" and source.days and recorded.intersection(source.days):
            closures[source.days[0][:7]] = source
    for month, source in closures.items():
        days = recorded.intersection(source.days)
        closed = defaultdict(lambda: [0, Decimal(0)])
        valid = True
        for report in source.reports:
            if report.get("state") != "saved":
                continue
            seen = set()
            for sheet, table in sheets(source.path, report):
                if sheet not in {"delivered", "returned"}:
                    continue
                seen.add(sheet)
                for row in table:
                    for kind, day, units, amount, _ in realization(sheet, row):
                        if day not in days:
                            continue
                        if units is None or amount is None:
                            valid = False
                            continue
                        values = closed[day, kind]
                        values[0] += units
                        values[1] += amount
            if seen != {"delivered", "returned"}:
                valid = False
        if not valid:
            continue
        comparison = []
        for day in sorted(days):
            for kind, operational_kind in zip(("report_sale", "report_return"), YANDEX_KINDS, strict=True):
                row = db.execute("SELECT coalesce(sum(units),0),decimal_sum(amount) FROM yandex_operational_history WHERE day=? AND kind=?",
                                 (day, operational_kind)).fetchone()
                confirmed = closed[day, kind]
                comparison.append({"day": day, "kind": kind, "units_difference": row[0] - confirmed[0],
                                   "amount_difference": str(decimal(row[1] or "0") - confirmed[1])})
        db.execute("INSERT OR REPLACE INTO yandex_closure_check VALUES(?,?)", (month, json.dumps(comparison)))
