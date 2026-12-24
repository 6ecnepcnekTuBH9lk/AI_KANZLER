import json
from bisect import bisect_right
from decimal import Decimal

from .domain import decimal


def ratio(numerator, denominator):
    if numerator is None or not denominator or denominator < 0:
        return None
    return (Decimal(numerator) * 100 / denominator).quantize(Decimal("0.01"))


def funnel(db, where, args):
    rows = db.execute(
        "SELECT state,CASE WHEN count(units)=count(*) THEN sum(units) END units "
        f"FROM events WHERE {where} AND kind='funnel' GROUP BY state",
        args,
    ).fetchall()
    if not rows:
        return None
    result = {row["state"]: row["units"] for row in rows}
    result["ctr"] = ratio(result.get("clicks"), result.get("impressions"))
    result["cart_rate"] = ratio(result.get("carts"), result.get("clicks"))
    result["fulfillment_rate"] = ratio(result.get("delivered_from_orders"), result.get("orders"))
    return result


def wb_funnel(db, where, args, span):
    rows = db.execute(
        "SELECT state,CASE WHEN count(units)=count(*) THEN sum(units) END units "
        f"FROM events WHERE {where} AND kind='wb_funnel' AND day=? AND sale_day=? GROUP BY state",
        (*args, span.end.isoformat(), span.start.isoformat()),
    ).fetchall()
    if not rows:
        return None
    result = {row["state"]: row["units"] for row in rows}
    result["cart_rate"] = ratio(result.get("carts"), result.get("opens"))
    return result


def shipment_totals(db, where, args, sources):
    marks = ",".join("?" for _ in sources)
    return [
        dict(row)
        for row in db.execute(
            "SELECT source,kind,state,count(*) operations,CASE WHEN count(units)=count(*) THEN sum(units) END units "
            f"FROM events WHERE {where} AND kind IN ('shipment','shipment_measure') AND source IN ({marks}) "
            "GROUP BY source,kind,state ORDER BY source,kind,state",
            (*args, *sources),
        )
    ]


def price_bands(values, currency):
    limits = {
        "KZT": (20000, 50000, 100000, 200000),
        "BYN": (100, 200, 400, 800),
    }.get(currency, (3000, 5000, 10000, 20000))
    counts = [0] * (len(limits) + 1)
    for amount in values:
        if amount is not None:
            counts[bisect_right(limits, Decimal(amount))] += 1
    return {"limits": limits, "counts": counts}


def listed_prices(db, where, args, last):
    snapshots = db.execute(
        "WITH latest AS (SELECT source,max(day) day FROM stock_observations WHERE day<=? GROUP BY source), "
        f"selected AS (SELECT * FROM events WHERE {where} AND kind='listed_price') "
        "SELECT e.source,e.market,e.model,e.shop,e.currency,count(*) positions,"
        "min(e.amount COLLATE decimal_order) minimum,max(e.amount COLLATE decimal_order) maximum,"
        "json_group_array(e.amount) amounts,count(b.amount) paired_positions,decimal_sum(b.amount) base,"
        "decimal_sum(CASE WHEN b.amount IS NOT NULL THEN e.amount END) discounted,max(observed_at) observed_at "
        "FROM selected e JOIN latest l ON l.source=e.source AND l.day=e.day "
        "JOIN stock_observations o ON o.source=e.source AND o.day=e.day "
        "LEFT JOIN events b ON b.scope=e.scope AND b.operation=e.operation AND b.kind='listed_base_price' "
        "GROUP BY e.source,e.market,e.model,e.shop,e.currency ORDER BY e.market,e.model,e.shop,e.currency",
        (last.isoformat(), *args),
    )
    result = []
    for row in snapshots:
        info = dict(row)
        info["bands"] = price_bands(json.loads(info.pop("amounts")), info["currency"])
        base, discounted = decimal(info.pop("base")), decimal(info.pop("discounted"))
        result.append({**info, "discount": ratio(base - discounted, base) if base and discounted else None})
    return result


def active_promos(db, last):
    return db.execute(
        "SELECT count(operation) promotions,max(observed_at) observed_at FROM stock_observations o "
        "LEFT JOIN events e ON e.source=o.source AND e.day=o.day AND e.kind='promotion' "
        "WHERE o.source='yandex-promos' AND o.day=(SELECT max(day) FROM stock_observations "
        "WHERE source='yandex-promos' AND day<=?)",
        (last.isoformat(),),
    ).fetchone()


def boost(db, where, args, span):
    rows = db.execute(
        "SELECT state, count(DISTINCT scope) accounts, CASE WHEN count(units)=count(*) THEN sum(units) END units,"
        "CASE WHEN count(amount)=count(*) THEN decimal_sum(amount) END amount "
        f"FROM events WHERE {where} AND kind='boost' AND day=? AND sale_day=? GROUP BY state",
        (*args, span.end.isoformat(), span.start.isoformat()),
    ).fetchall()
    if not rows:
        return None
    result = {
        row["state"]: row["units"] for row in rows if row["state"] in {"impressions", "clicks", "orders"}
    }
    money = {row["state"]: decimal(row["amount"]) for row in rows if row["accounts"] == 1}
    result["cost_share"] = ratio(money.get("spend"), money.get("attributed_sales"))
    return result


def assortment_insights(db, where, args):
    result = {}
    result["collections"] = [
        dict(row)
        for row in db.execute(
            f"SELECT collection,sum(units) units FROM events WHERE {where} AND kind='order' AND collection<>'' "
            "GROUP BY collection HAVING sum(units)>0 ORDER BY units DESC,collection LIMIT 30",
            args,
        )
    ]
    result["sizes"] = [
        dict(row)
        for row in db.execute(
            f"SELECT size,sum(units) units FROM events WHERE {where} AND kind='order' AND size<>'' "
            "GROUP BY size HAVING sum(units)>0 ORDER BY units DESC,size LIMIT 30",
            args,
        )
    ]
    result["abc"] = [
        dict(row)
        for row in db.execute(
            "WITH product_demand AS (SELECT product,max(name) name,max(article) article,sum(units) units "
            f"FROM events WHERE {where} AND kind='order' GROUP BY product HAVING sum(units)>0), "
            "ranked AS (SELECT *,sum(units) OVER() AS total,coalesce(sum(units) OVER (ORDER BY units DESC "
            "GROUPS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING),0) AS earlier FROM product_demand) "
            "SELECT product,name,article,units, CASE WHEN earlier*100<total*80 THEN 'A' "
            "WHEN earlier*100<total*95 THEN 'B' ELSE 'C' END class "
            "FROM ranked ORDER BY units DESC,product LIMIT 30",
            args,
        )
    ]
    return result


def cancellations(db, where, args):
    return [
        dict(row)
        for row in db.execute(
            "SELECT market,model,source,count(*) operations,"
            "CASE WHEN count(units)=count(*) THEN sum(units) END units "
            f"FROM events WHERE {where} AND (kind='order' OR (kind='posting' AND NOT EXISTS "
            "(SELECT 1 FROM events ordered WHERE ordered.scope=events.scope AND ordered.operation=events.operation "
            "AND ordered.kind='order'))) "
            "AND lower(state) IN ('cancelled','canceled') GROUP BY market,model,source ORDER BY market,model,source",
            args,
        )
    ]


def discounts(db, where, args):
    rows = db.execute(
        "SELECT market,model,source,currency,count(CASE WHEN state='before_discount' THEN 1 END) positions,"
        "decimal_sum(CASE WHEN state='before_discount' THEN amount END) before,"
        "decimal_sum(CASE WHEN state='after_discount' THEN amount END) after "
        f"FROM events WHERE {where} AND kind='price_sample' AND currency<>'' GROUP BY market,model,source,currency "
        "ORDER BY market,model,currency",
        args,
    )
    result = []
    for row in rows:
        before, after = decimal(row["before"]), decimal(row["after"])
        if before is not None and after is not None:
            result.append({**dict(row), "discount": ratio(before - after, before)})
    return result


def return_reasons(db, where, args):
    return [
        dict(row)
        for row in db.execute(
            "SELECT market,model,coalesce(nullif(state,''),'Причина недоступна') reason,count(*) operations,sum(units) units "
            f"FROM events WHERE {where} AND kind='return_flow' GROUP BY market,model,reason ORDER BY operations DESC,market,model,reason LIMIT 30",
            args,
        )
    ]
