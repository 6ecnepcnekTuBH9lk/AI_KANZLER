"""Period-specific views of published observations and platform reports."""

from collections import defaultdict
from decimal import Decimal

from .inputs import SOURCES
from .insights import boost, funnel, wb_funnel

# Constrain the leading column of events_market_kind_day for the all-platform view.
MARKETS = tuple(sorted({source.partition("-")[0] for source in SOURCES}))


def scoped_where(filters, span):
    where, args = filters.where(span)
    if not filters.market:
        marks = ",".join("?" for _ in MARKETS)
        where += f" AND market IN ({marks})"
        args.extend(MARKETS)
    return where, args


def engagement(db, filters, span, coverage):
    where, args = scoped_where(filters, span)

    def available(source):
        return all((source, day.isoformat()) in coverage for day in span.days())

    return {
        "funnel": funnel(db, where, args) if available("yandex-analytics") else None,
        "wb_funnel": wb_funnel(db, where, args, span) if available("wb-sales_funnel") else None,
        "boost": boost(db, where, args, span) if available("yandex-boost") else None,
    }


def stock_series(db, filters, window, observed):
    where, args = scoped_where(filters, window)
    rows = db.execute(
        "SELECT source,day,market,state AS label,count(*) positions,count(units) known,sum(units) units "
        f"FROM events WHERE {where} AND kind='stock' GROUP BY source,day,market,state ORDER BY source,state,day",
        args,
    )
    latest = {}
    for source, day in observed:
        if day <= window.end.isoformat():
            latest[source] = max(day, latest.get(source, ""))
    stocks, history = [], []
    for row in rows:
        source, day = row["source"], row["day"]
        if (source, day) not in observed:
            continue
        observation = {**dict(row), "observed_at": observed[source, day], "title": SOURCES[source][1]}
        history.append(observation)
        if day == latest[source]:
            stocks.append(observation)
    return stocks, history


def assortment_reach(db, filters, span, observed):
    """One date per measure. Count matched items once, even for shared seller inventory."""
    result = {}
    for kind, event in (("stock", "stock"), ("price", "listed_price")):
        sources = {
            source
            for source, (flow, _) in SOURCES.items()
            if flow == kind and (not filters.market or source.startswith(filters.market + "-"))
        }
        days = [
            day
            for source, day in observed
            if source in sources and span.start.isoformat() <= day <= span.end.isoformat()
        ]
        if not days:
            continue
        day = max(days)
        captured = sorted(source for source in sources if (source, day) in observed)
        where, args = filters.where(span)
        marks = ",".join("?" for _ in captured)
        condition = (
            "(state IN ('Количество по API','Количество по складам WB','Количество продавца','Годные') "
            "OR state LIKE 'Наличие%')"
            if kind == "stock"
            else "amount IS NOT NULL"
        )
        # Coverage is based on all applicable rows, including explicit zero balances.
        eligible = "units>0" if kind == "stock" else "amount IS NOT NULL"
        row = db.execute(
            "SELECT count(*) positions,count(nullif(item,'')) mapped,"
            f"count(DISTINCT CASE WHEN {eligible} THEN nullif(item,'') END) items,"
            "count(units) known,count(DISTINCT source) provided "
            f"FROM events WHERE day=? AND kind=? AND source IN ({marks}) AND {where} AND {condition}",
            (day, event, *captured, *args),
        ).fetchone()
        if row["positions"]:
            complete = row["mapped"] == row["positions"] and (
                kind != "stock" or row["known"] == row["positions"]
            )
            result[kind] = {
                "day": day,
                "value": row["items"] if row["items"] or complete else None,
                "mapped": row["mapped"],
                "known": row["known"] if kind == "stock" else row["positions"],
                "positions": row["positions"],
                "complete": complete and row["provided"] == len(sources),
                "sources": row["provided"],
                "expected": len(sources),
            }
    return result


def price_history(db, filters, window):
    """Compare only identical offers from one price list within the selected window."""
    days = [
        r[0]
        for r in db.execute(
            "SELECT day FROM stock_observations WHERE source=? AND day BETWEEN ? AND ? ORDER BY day",
            (filters.price_source, window.start.isoformat(), window.end.isoformat()),
        )
    ]
    if len(days) < 2:
        return {"days": days, "brands": [], "offers": []}
    where, args = filters.where(window)
    market = filters.price_source.partition("-")[0]
    rows = db.execute(
        "SELECT day,scope,json_extract(operation,'$[1]') key_type,json_extract(operation,'$[2]') sku,"
        f"item,size,code,article,brand,amount FROM events WHERE {where} AND market=? AND source=? "
        "AND kind='listed_price' AND shop=? AND currency=? AND item<>'' AND amount IS NOT NULL "
        "AND json_valid(operation) AND json_extract(operation,'$[0]')=day ORDER BY day",
        (*args, market, filters.price_source, filters.price_shop, filters.price_currency),
    )
    first = {}
    brands = defaultdict(lambda: {"up": 0, "down": 0, "same": 0})
    offers = {}
    for row in rows:
        day = row["day"]
        if day not in days or not row["sku"] or not row["key_type"]:
            continue
        key = (row["scope"], row["key_type"], row["sku"], row["item"], row["size"])
        if day == days[0]:
            first[key] = row["amount"]
        elif day == days[-1] and key in first:
            change = Decimal(row["amount"]) - Decimal(first[key])
            brands[row["brand"] or "Без бренда"][
                "up" if change > 0 else "down" if change < 0 else "same"
            ] += 1
        # A large catalog stays on the server. Narrowing the global search enables individual lines.
        if offers is not None:
            if key not in offers and len(offers) >= 100:
                offers = None
            else:
                offer = offers.setdefault(
                    key,
                    {
                        "label": " - ".join(
                            dict.fromkeys(
                                x for x in (row["code"], row["article"], row["size"], row["sku"]) if x
                            )
                        ),
                        "prices": {},
                    },
                )
                offer["prices"][day] = row["amount"]
    return {
        "days": [d.isoformat() for d in window.days() if days[0] <= d.isoformat() <= days[-1]],
        "brands": sorted(
            ({"brand": k, **v} for k, v in brands.items()),
            key=lambda row: (-(row["up"] + row["down"]), row["brand"]),
        ),
        "offers": sorted(
            (offer for offer in (offers or {}).values() if len(offer["prices"]) >= 2),
            key=lambda item: item["label"],
        ),
        "narrow": offers is None,
    }
