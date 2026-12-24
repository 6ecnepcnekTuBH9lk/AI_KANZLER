"""Posting-level financial evidence from saved accruals, retained across publications."""

import json
from collections import defaultdict
from datetime import date
from decimal import Decimal, localcontext

from app.modules.product_matching.sources import Scope, raw_pages

from .adapters import event_day, key
from .domain import HistoricalCosts, currency, decimal
from .ozon_currency import report_currency


def pages(source):
    return raw_pages(source.path, source.digest, decode=lambda raw: json.loads(raw, parse_float=Decimal))


def posting_movements(source):
    account = source.options.get("_account_ref")
    if not account:
        return
    scope = Scope("ozon", account).key
    for page in pages(source):
        for row in page["response"].get("accruals", ()):
            day = event_day(row["date"])
            if day not in source.days or row.get("accrued_category") != "POSTING":
                continue
            posting = str(row.get("unit_number") or "")
            for position, item in enumerate((row.get("posting") or {}).get("products") or ()):
                commission = item.get("commission") or {}
                price = commission.get("seller_price") or {}
                fee = commission.get("sale_commission") or commission.get("commission") or {}
                quantity, amount, charge = item.get("quantity"), decimal(price.get("amount")), decimal(fee.get("amount"))
                sku = str(item.get("sku") or "")
                if (not posting or not sku or type(quantity) is not int or quantity <= 0 or not amount
                        or charge is None or currency(price.get("currency")) != "RUB" or currency(fee.get("currency")) != "RUB"):
                    continue
                yield (scope, str(row["accrual_id"]), position, posting, sku, day, quantity, str(amount), str(charge))


def retain_movements(db, inputs):
    sources = {source.job: source for source in inputs if source.key == "ozon-finance"}
    for source in sources.values():
        # Materialize only the small monetary leaf data before updating the retained ledger.
        for movement in list(posting_movements(source)):
            old = db.execute("SELECT * FROM ozon_posting_movements WHERE scope=? AND accrual=? AND position=?", movement[:3]).fetchone()
            if old and (tuple(old[:7]) != movement[:7] or decimal(old[7]) != decimal(movement[7]) or decimal(old[8]) != decimal(movement[8])):
                raise ValueError("Conflicting Ozon posting accrual")
            if not old:
                db.execute("INSERT INTO ozon_posting_movements VALUES(?,?,?,?,?,?,?,?,?)", movement)


def daily_controls(db, sources):
    db.execute("DELETE FROM ozon_daily_control")
    db.execute("DELETE FROM ozon_recognition")
    for source in sources:
        if source.key != "ozon-realization_daily":
            continue
        denomination = getattr(source, "ozon_realization_currency", "")
        if denomination and currency(denomination) != "RUB":
            continue
        scope = Scope("ozon", str(source.options.get("_account_ref") or "")).key
        totals = defaultdict(lambda: [Decimal(0)] * 6)
        invalid = set()
        for page in pages(source):
            params = page["parameters"]
            day = date(params["year"], params["month"], params["day"]).isoformat()
            if day not in source.days:
                continue
            values = totals[day]
            for row in page["response"].get("rows", ()):
                for field, sign in (("delivery_commission", 1), ("return_commission", -1)):
                    detail = row.get(field) or {}
                    if not detail.get("quantity"):
                        continue
                    if report_currency(page["response"], row, detail) != "RUB":
                        invalid.add(day)
                        continue
                    price = decimal(row.get("seller_price_per_instance"))
                    amount, fee, total = (decimal(detail.get(name)) for name in ("amount", "standard_fee", "total"))
                    # Reports without a bonus column must still reconcile before recognition.
                    bonus = decimal(detail.get("bonus", 0))
                    adjustments = [decimal(detail.get(name, 0)) for name in ("bank_coinvestment", "pick_up_point_coinvestment")]
                    if (None in (price, amount, bonus, fee, total, *adjustments)
                            or any(decimal(detail.get(k, 0)) != 0 for k in ("compensation", "stars", "commission"))
                            or amount + bonus + sum(adjustments) - fee != total):
                        invalid.add(day)
                        continue
                    operation = key(day, row.get("rowNumber"), field)
                    db.execute("INSERT INTO ozon_recognition VALUES(?,?,?,?,?,?)", (
                        scope, operation, day, str(sign * bonus), str(sign * sum(adjustments)),
                        str(price * detail["quantity"]),
                    ))
                    if amount < 0:
                        invalid.add(day)
                        continue
                    for index, value in enumerate((price * detail["quantity"], amount, bonus, sum(adjustments), fee, total)):
                        values[index] += sign * value
        db.executemany("INSERT INTO ozon_daily_control VALUES(?,?,?,?,?,?,?,?)", (
            (scope, day, *(str(value) for value in values)) for day, values in totals.items() if day not in invalid
        ))


def exact_posting_groups(db, sources):
    """Require equality at day/SKU/seller-price grain; remove proven same-day posting offsets only."""
    daily = defaultdict(lambda: {1: [], -1: []})
    for source in sources:
        if source.key != "ozon-realization_daily":
            continue
        for event in source.events():
            if event.kind not in {"report_sale", "report_return"} or not event.units or event.amount is None or event.currency != "RUB":
                continue
            sku = next((value for kind, value in event.identifiers if kind == "sku"), "")
            key = (event.scope.key, event.day, sku, event.seller_unit_price)
            daily[key][1 if event.kind == "report_sale" else -1].append(event)
    if not daily:
        return
    days = [key[1] for key in daily]
    ledger = defaultdict(lambda: {1: [], -1: []})
    for row in db.execute("SELECT * FROM ozon_posting_movements WHERE day BETWEEN ? AND ?", (min(days), max(days))):
        amount = decimal(row["seller_amount"])
        ledger[row["scope"], row["day"], row["sku"], abs(amount) / row["units"]][1 if amount > 0 else -1].append(row)
    for key, pair in daily.items():
        movements = ledger[key]
        sold, returned = (sum(event.units for event in pair[sign]) for sign in (1, -1))
        extra = sum(row["units"] for row in movements[-1]) - returned
        if extra:
            if extra < 0 or sum(row["units"] for row in movements[1]) - sold != extra:
                continue
            reversals = {(row["posting"], row["units"]): row for row in movements[-1]}
            offsets = [row for row in movements[1] if (row["posting"], row["units"]) in reversals]
            if len(reversals) != len(movements[-1]) or sum(row["units"] for row in offsets) != extra:
                continue
            excluded = {(row["posting"], row["units"]) for row in offsets}
            movements = {sign: [row for row in movements[sign] if (row["posting"], row["units"]) not in excluded] for sign in (1, -1)}
        if sum(row["units"] for row in movements[1]) == sold and sum(row["units"] for row in movements[-1]) == returned:
            yield pair[1], movements[1], pair[-1], movements[-1]


def original_basis(db, movement, row, costs, master, revision):
    scope, posting, sku = (movement[key] for key in ("scope", "posting", "sku"))
    history = db.execute("SELECT * FROM ozon_posting_movements WHERE scope=? AND posting=? AND sku=? AND day<=?",
                         (scope, posting, sku, movement["day"])).fetchall()
    sales = [line for line in history if decimal(line["seller_amount"]) > 0]
    sold = sum(line["units"] for line in sales)
    returned = sum(line["units"] for line in history if decimal(line["seller_amount"]) < 0)
    if not sold or returned > sold or len({line["day"] for line in sales}) != 1:
        return None
    price = abs(decimal(movement["seller_amount"])) / movement["units"]
    if any(decimal(line["seller_amount"]) / line["units"] != price for line in sales):
        return None
    day = sales[0]["day"]
    existing = db.execute("SELECT * FROM ozon_posting_basis WHERE scope=? AND posting=? AND sku=?", (scope, posting, sku)).fetchone()
    if existing:
        if (existing["item"], existing["day"], existing["units"], decimal(existing["unit_price"])) != (row["item"], day, sold, price):
            return None
        return tuple(existing)
    cost = costs.get(row["item"], date.fromisoformat(day))
    if cost is None or row["base_units"] is None:
        return None
    cost *= decimal(row["base_units"]) / row["units"]
    return (scope, posting, sku, day, row["item"], sold, str(price), str(cost), master.version["id"], revision)


def recover_returns(db, sources, master, revision):
    rows = {(row["scope"], row["operation"]): row for row in db.execute(
        "SELECT * FROM events WHERE market='ozon' AND kind='report_return' AND book_cost IS NULL AND item<>'' AND base_units IS NOT NULL"
    )}
    sales = {(row["scope"], row["operation"]): row for row in db.execute(
        "SELECT * FROM events WHERE market='ozon' AND kind='report_sale' AND book_cost IS NOT NULL AND item<>'' AND base_units IS NOT NULL"
    )}
    costs = HistoricalCosts(master.iter_item_costs({row["item"] for row in (*rows.values(), *sales.values())}))
    with localcontext(prec=48):
        groups = list(exact_posting_groups(db, sources))
        for events, movements, _, _ in groups:
            matched = [sales.get((event.scope.key, event.key)) for event in events]
            if not matched or any(row is None for row in matched) or len({(row["item"], decimal(row["base_units"]) / row["units"]) for row in matched}) != 1:
                continue
            for movement in movements:
                basis = original_basis(db, movement, matched[0], costs, master, revision)
                if basis:
                    db.execute("INSERT OR IGNORE INTO ozon_posting_basis VALUES(?,?,?,?,?,?,?,?,?,?)", basis)
        for _, _, events, movements in groups:
            matched = [rows.get((event.scope.key, event.key)) for event in events]
            if not matched or any(row is None for row in matched):
                continue
            if len({(row["item"], decimal(row["base_units"]) / row["units"]) for row in matched}) != 1:
                continue
            bases = [original_basis(db, movement, matched[0], costs, master, revision) for movement in movements]
            if any(basis is None for basis in bases):
                continue
            units = {decimal(basis[7]) for basis in bases}
            if len(matched) > 1 and len(units) != 1:
                continue
            values = [decimal(basis[7]) * movement["units"] for basis, movement in zip(bases, movements, strict=True)]
            for basis, movement, value in zip(bases, movements, values, strict=True):
                db.execute("INSERT OR IGNORE INTO ozon_posting_basis VALUES(?,?,?,?,?,?,?,?,?,?)", basis)
                db.execute("INSERT OR IGNORE INTO ozon_return_links VALUES(?,?,?,?,?,?,?,?)", (
                    movement["scope"], movement["accrual"], movement["position"], movement["posting"], movement["sku"], basis[3], movement["units"], str(value),
                ))
            for row in matched:
                cost = sum(values) if len(matched) == 1 else next(iter(units)) * row["units"]
                db.execute("UPDATE events SET book_cost=? WHERE scope=? AND kind='report_return' AND operation=?", (str(cost), row["scope"], row["operation"]))
