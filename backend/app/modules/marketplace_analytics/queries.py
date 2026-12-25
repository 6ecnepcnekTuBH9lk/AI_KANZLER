from datetime import date
from functools import partial
from typing import Literal

from app.core.exceptions import BusinessError
from pydantic import BaseModel, Field

from .dependencies import missing_days
from .domain import DAY, Window, finance_metrics
from .extended import assortment_reach, engagement, price_history, scoped_where, stock_series
from .finance import COMPONENTS, FINANCIAL_AREAS, finance_kinds, report_finance, sufficient_coverage
from .inputs import SNAPSHOT_KINDS, SOURCES
from .insights import (
    active_promos,
    assortment_insights,
    boost,
    cancellations,
    discounts,
    listed_prices,
    return_reasons,
    shipment_totals,
)
from .recommendations import (
    boost_signal,
    demand_signals,
    finance_signals,
    order_change,
    size_signals,
    stock_signals,
)
from .storage import ORDER_TOTALS, published

MARKETS = {
    "wb": "Wildberries",
    "ozon": "Ozon",
    "yandex": "Яндекс Маркет",
    "lamoda": "Lamoda",
    "lamoda-fbo": "Lamoda FBO",
    "lamoda-fbs": "Lamoda FBS",
}
ORDER_SOURCES = ("wb-orders", "ozon-fbo", "ozon-fbs", "yandex-orders", "lamoda-fbo-orders", "lamoda-fbs-orders")
OZON_ORDER_METHOD = "postings_v1"
FILTERS = ("category", "brand", "collection", "size", "shop", "article", "product")


class Filters(BaseModel):
    market: Literal["", "wb", "ozon", "yandex", "lamoda", "lamoda-fbo", "lamoda-fbs"] = ""
    category: str = Field("", max_length=250)
    brand: str = Field("", max_length=250)
    collection: str = Field("", max_length=250)
    size: str = Field("", max_length=250)
    shop: str = Field("", max_length=250)
    article: str = Field("", max_length=250)
    product: str = Field("", max_length=64)
    q: str = Field("", max_length=120)
    offset: int = Field(0, ge=0)
    limit: int = Field(30, ge=1, le=100)
    sort: Literal["units", "amount", "name", "code", "article", "item_type", "category", "brand",
                  "collection", "color", "size", "market", "change", "net_units", "net_sales",
                  "returns", "cost", "gross_profit", "mup", "stock", "cost_percent", "turnover_percent", "sale_price"] = "units"
    direction: Literal["asc", "desc"] | None = None
    exact_size: bool = False
    start: date | None = None
    end: date | None = None
    compare_start: date | None = None
    compare_end: date | None = None

    def where(self, span):
        sql, values = ["day BETWEEN ? AND ?"], [span.start.isoformat(), span.end.isoformat()]
        if self.market:
            market, _, model = self.market.partition("-")
            sql.append("market=?")
            values.append(market)
            if model:
                sql.append("model=?")
                values.append(model.upper())
        for column in FILTERS:
            if value := getattr(self, column):
                if column == "category" and value == "<>":
                    sql.append("(item='' OR category IN ('','<>'))")
                else:
                    if column == "category":
                        sql.append("item<>''")
                    sql.append(f"{column}=?")
                    values.append(value)
        if self.product and self.exact_size and not self.size:
            sql.append("size=''")
        if self.q:
            sql.append("text_match(name||' '||article||' '||code, ?)")
            values.append(self.q)
        return " AND ".join(sql), values


class PriceFilters(Filters):
    price_source: str = Field(max_length=100)
    price_currency: str = Field(max_length=12)
    price_shop: str = Field("", max_length=250)
    published_at: str = Field(max_length=64)


def from_payload(value):
    return Window(date.fromisoformat(value["start"]), date.fromisoformat(value["end"]))


def source_in_market(source, market):
    return not market or source.startswith(market + "-")


def covered(coverage, sources, span):
    return sum((source, day.isoformat()) in coverage for source in sources for day in span.days())


def metrics(db, filters, span, coverage, *, legacy_ozon_orders=False):
    wh, args = filters.where(span)
    order_sources = ORDER_SOURCES if not legacy_ozon_orders else (
        "wb-orders", "ozon-analytics", "yandex-orders", "lamoda-fbo-orders", "lamoda-fbs-orders"
    )
    sources = tuple(key for key in order_sources if source_in_market(key, filters.market))
    have = covered(coverage, sources, span)
    expected = len(sources) * len(span.days())
    detailed = bool(filters.q or any(getattr(filters, column) for column in FILTERS))
    if detailed:
        row = db.execute(f"SELECT {ORDER_TOTALS} FROM events WHERE {wh} AND kind='order'", args).fetchone()
        orders = row["orders"] if row["ordered_lines"] == row["lines"] else None
    else:
        row = db.execute(
            "SELECT coalesce(sum(lines),0) lines,sum(sized) sized,sum(units) units,"
            "decimal_sum(base_units) base_units,sum(orders) orders,sum(ordered_lines) ordered_lines,"
            "decimal_sum(rub) rub,sum(priced) priced,coalesce(sum(mapped),0) mapped,"
            f"coalesce(sum(unknown_amount),0) unknown_amount FROM daily_orders WHERE {wh}",
            args,
        ).fetchone()
        orders = None
        if row["ordered_lines"] == row["lines"]:
            orders = (
                row["orders"]
                if span.start == span.end
                else db.execute(
                    f"SELECT count(DISTINCT nullif(order_key,'')) FROM events WHERE {wh} AND kind='order'",
                    args,
                ).fetchone()[0]
            )
    lines = row["lines"]
    complete = expected > 0 and have == expected and not filters.shop
    full = complete
    money = row["rub"] if lines else ("0" if complete else None)
    units = row["units"] if lines else (0 if complete else None)
    return {
        "order_amount": money,
        "order_units": units,
        "orders": None if legacy_ozon_orders and filters.market == "ozon" else (orders if lines else (0 if complete else None)),
        "normalized_units": row["base_units"],
        "lines": lines,
        "mapped": row["mapped"],
        "priced_lines": row["priced"] or 0,
        "sized_lines": row["sized"] or 0,
        "coverage": have,
        "expected": expected,
        "missing_amount": row["unknown_amount"],
        "money_complete": full and (row["priced"] or 0) == lines and not filters.shop,
        "units_complete": full and (row["sized"] or 0) == lines and not filters.shop,
        **finance_metrics(gross=None, refunds=None, cost=None, expenses=None, compensation=None),
        "net_units": None,
    }


def grouped(db, filters, current, kind):
    wh, args = scoped_where(filters, current)
    if kind == "financial":
        rows = []
        for market in FINANCIAL_AREAS:
            if filters.market and market != filters.market and not (filters.market == "lamoda" and market.startswith("lamoda-")):
                continue
            clause, params = filters.model_copy(update={"market": market}).where(current)
            kinds = finance_kinds(db, market, current)
            rows.extend({**dict(row), "market": market} for row in db.execute(
                "SELECT kind,currency,count(*) operations,count(nullif(item,'')) mapped,"
                "count(book_cost) valued,decimal_sum(amount) amount FROM events "
                f"WHERE {clause} AND kind IN (?,?,'report_other') GROUP BY kind,currency ORDER BY kind,currency",
                (*params, *kinds),
            ))
        return rows
    if kind == "components":
        return [
            {**dict(row), "label": COMPONENTS.get(row["label"], row["label"])}
            for row in db.execute(
                f"SELECT market,state AS label,currency,count(*) operations,decimal_sum(amount) amount FROM events WHERE {wh} "
                "AND kind IN ('report_component','accrual','payment_transaction','payment_order','settlement') GROUP BY market,state,currency ORDER BY market,state,currency",
                args,
            )
        ]
    if kind == "currencies":
        return [
            dict(row)
            for row in db.execute(
                f"SELECT currency,count(*) operations,decimal_sum(amount) amount FROM events WHERE {wh} "
                "AND kind='order' AND currency<>'' GROUP BY currency ORDER BY currency",
                args,
            )
        ]
    return [
        dict(row)
        for row in db.execute(
            f"SELECT market,model,kind,shop,count(*) operations,sum(units) units FROM events WHERE {wh} "
            "AND kind IN ('operational_sale','operational_return','posting','return_flow') GROUP BY market,model,kind,shop "
            "ORDER BY market,model,kind,shop",
            args,
        )
    ]


def filter_options(db):
    options = {
        column: [row[0] for row in db.execute(
            f"SELECT DISTINCT {column} FROM events WHERE {column}<>'' ORDER BY {column} LIMIT 250"
        )]
        for column in ("brand", "collection", "size", "shop")
    }
    options["category"] = [row[0] for row in db.execute(
        "SELECT DISTINCT CASE WHEN item='' OR category IN ('','<>') THEN '<>' ELSE category END AS value "
        "FROM events ORDER BY value LIMIT 250"
    )]
    return options


def snapshot(db, filters, tab, *, required_sources=(), master=None, assortment_cache=None):
    publication = published(db)
    if not publication:
        return {"publication": None}
    current, previous = (from_payload(publication[name]) for name in ("current", "previous"))
    bounds = Window(previous.start, current.end)
    current = Window(filters.start or current.start, filters.end or current.end)
    previous = Window(filters.compare_start or previous.start, filters.compare_end or previous.end)
    if any(not bounds.start <= span.start <= span.end <= bounds.end for span in (current, previous)):
        raise BusinessError("Выберите даты внутри опубликованного 14-дневного периода.")
    if tab == "price_history":
        if filters.published_at != publication["published_at"]:
            raise BusinessError("Данные обновились. Откройте расширенную аналитику заново.")
        return price_history(db, filters, Window(current.start, filters.end or bounds.end + DAY))
    public = {name: publication[name] for name in ("current", "previous", "published_at")}
    legacy_ozon_orders = publication.get("ozon_order_method") != OZON_ORDER_METHOD
    public["ozon_order_method"] = "legacy_analytics" if legacy_ozon_orders else OZON_ORDER_METHOD
    metric = partial(metrics, legacy_ozon_orders=legacy_ozon_orders)
    public["source_failures"] = publication.get("source_failures", [])
    coverage = {(row[0], row[1]) for row in db.execute("SELECT source,day FROM coverage")}
    if "source_dependencies" not in publication and required_sources:
        missing = missing_days(coverage, required_sources, tuple(day.isoformat() for day in bounds.days()))
        public["source_failures"] = sorted(set(public["source_failures"]) | missing.keys())
    result = {"publication": public, "period": current.payload(), "comparison": previous.payload()}
    if tab == "filters":
        return {**result, "options": publication["filter_options"] if "filter_options" in publication else filter_options(db)}
    if tab == "extended":
        from .overview import period_summary

        result["current"] = period_summary(db, filters, current, coverage, legacy_ozon_orders)
    if tab == "assortment":
        from .assortment import assortment

        return {**result, **assortment(db, filters, current, previous, bounds, coverage, legacy_ozon_orders,
                                        publication, master, assortment_cache)}
    if tab == "finance":
        from .finance_view import finance_snapshot

        return {
            **result,
            **finance_snapshot(db, filters, current, previous),
            "financial": grouped(db, filters, current, "financial"),
            "components": grouped(db, filters, current, "components"),
            "currencies": grouped(db, filters, current, "currencies"),
        }
    if tab == "extended":
        wh, args = scoped_where(filters, current)
        last = filters.end or bounds.end + DAY
        detail_filters = filters.q or any(getattr(filters, column) for column in FILTERS)
        promotions = (
            active_promos(db, last) if filters.market in {"", "yandex"} and not detail_filters else None
        )
        shipment_sources = [
            source
            for source, (kind, _) in SOURCES.items()
            if kind == "shipment" and covered(coverage, [source], current) == len(current.days())
        ]
        observed = {(row[0], row[1]): row[2] for row in db.execute(
            "SELECT source,day,observed_at FROM stock_observations"
        )}
        window = Window(current.start, last)
        stocks, history = stock_series(db, filters, window, observed)
        previous_reach = assortment_reach(db, filters, previous, observed)
        reach = assortment_reach(db, filters, window, observed)
        # A newer morning observation must not displace a comparable closing pair.
        if last > current.end and any(
            item["day"] == previous.end.isoformat() and key in reach
            and reach[key]["day"] > current.end.isoformat()
            for key, item in previous_reach.items()
        ):
            closing = assortment_reach(db, filters, current, observed)
            for key, item in closing.items():
                if (item["day"] == current.end.isoformat()
                        and previous_reach.get(key, {}).get("day") == previous.end.isoformat()):
                    reach[key] = item
        return {
            **result,
            "operational": grouped(db, filters, current, "operational"),
            "stocks": stocks,
            "stock_history": history,
            "observation_days": [day.isoformat() for day in window.days()],
            "selected_market": filters.market,
            "reach": reach,
            "previous_reach": previous_reach,
            "periods_comparable": current.end - current.start == previous.end - previous.start and previous.end < current.start,
            **engagement(db, filters, current, coverage),
            "previous_engagement": engagement(db, filters, previous, coverage),
            **assortment_insights(db, wh, args),
            "discounts": discounts(db, wh, args),
            "return_reasons": return_reasons(db, wh, args),
            "cancellations": cancellations(db, wh, args),
            "shipments": [
                {**row, "title": SOURCES[row["source"]][1]}
                for row in shipment_totals(db, wh, args, shipment_sources)
            ]
            if shipment_sources
            else [],
            "listed_prices": listed_prices(db, *scoped_where(filters, window), last),
            "promotions": dict(promotions) if promotions and promotions["observed_at"] else None,
            "observation_coverage": [
                {
                    "title": title,
                    "current": covered(observed, [source], current),
                    "previous": covered(observed, [source], previous),
                    "current_days": len(current.days()),
                    "previous_days": len(previous.days()),
                }
                for source, (kind, title) in SOURCES.items()
                if kind in {"stock", "price"} and source_in_market(source, filters.market)
            ],
            "sources": [
                {
                    "title": title,
                    "issue": source in publication.get("source_failures", ()),
                    "current": covered(coverage, [source], current),
                    "previous": covered(coverage, [source], previous),
                }
                for source, (kind, title) in SOURCES.items()
                if kind not in SNAPSHOT_KINDS and source_in_market(source, filters.market)
            ],
        }
    if tab == "overview":
        from .overview import overview

        comparable_periods = current.end - current.start == previous.end - previous.start and previous.end < current.start
        return {**result, **overview(db, filters, current, previous, bounds, coverage, legacy_ozon_orders, comparable_periods)}
    by_market = [
        {
            "market": key,
            "title": title,
            "current": metric(db, filters.model_copy(update={"market": key}), current, coverage),
            "previous": metric(db, filters.model_copy(update={"market": key}), previous, coverage),
        }
        for key, title in MARKETS.items()
        if not filters.market
        or key == filters.market
        or (filters.market == "lamoda" and key.startswith("lamoda-"))
    ]
    comparable_periods = (
        current.end - current.start == previous.end - previous.start and previous.end < current.start
    )
    for row in by_market:
        if row["market"] in FINANCIAL_AREAS:
            scoped = filters.model_copy(update={"market": row["market"]})
            for span, label in ((current, "current"), (previous, "previous")):
                stats = report_finance(db, scoped, span, include_details=False)
                subset = stats["subset"]
                evaluated = subset if sufficient_coverage(subset) else None
                row[label]["basis"] = stats["basis"]
                row[label]["financial_coverage"] = subset
                row[label]["evaluated"] = stats["evaluated"]
                row[label].update(
                    {
                        key: evaluated[key] if evaluated and key in {"cost", "mup", "profit", "ros"} else stats[key]
                        for key in ("net_sales", "cost", "mup", "profit", "ros", "net_units", "expenses")
                    }
                )
        row["change"] = order_change(row["current"], row["previous"]) if comparable_periods else None
    if tab == "recommendations":
        ad_signals = []
        if (
            filters.market in {"", "yandex"}
            and comparable_periods
            and all(
                covered(coverage, ["yandex-boost"], span) == len(span.days()) for span in (previous, current)
            )
        ):
            values = [boost(db, *filters.where(span), span) for span in (current, previous)]
            ad_signals = boost_signal(*values)
        return {
            **result,
            "recommendations": [
                *finance_signals(by_market, comparable_periods),
                *stock_signals(db, filters, current, bounds, coverage),
                *size_signals(db, filters, current, by_market),
                *demand_signals(by_market, filters.market),
                *ad_signals,
            ],
        }
    raise BusinessError("Неизвестная вкладка аналитики.")
