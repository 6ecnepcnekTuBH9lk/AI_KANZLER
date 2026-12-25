"""One row per published product, size and marketplace model, independent of pagination."""

from collections import defaultdict
from decimal import Decimal
from itertools import batched

from app.core.exceptions import BusinessError
from app.modules.master_data.catalog import item_presentation

from .domain import DAY, Window, decimal
from .finance import evaluated_totals, finance_window
from .overview import order_values, period_summary, selected_areas
from .queries import MARKETS
from .recommendations import order_change

TEXT = {"name", "code", "article", "item_type", "category", "brand", "collection", "color", "market"}
IDENTITY = "product,size,market,model"


def characteristics(master, version, items):
    if not version or master is None or not items:
        return {}
    kind = item_presentation("ВидНоменклатуры")
    color = item_presentation("Арт_Цвет")
    result = {}
    try:
        # The mapping and product descriptions must refer to the very same publication.
        with master.snapshot(version) as catalog:
            for batch in batched(sorted(items), 400):
                params = ",".join("?" for _ in batch)
                rows = catalog.db.execute(
                    f"SELECT id,{kind},COALESCE({color},CASE WHEN json_type(payload,'$.Арт_Цвет')='text' "
                    f"THEN json_extract(payload,'$.Арт_Цвет') END) FROM master_items WHERE id IN ({params})",
                    batch,
                )
                for item, item_type, label in rows:
                    result[item] = (item_type or "", label or "")
    except BusinessError:
        # Never substitute the latest catalog for a retired version.
        return {}
    return result


def order_period(db, scoped, span, area, coverage, legacy):
    where, args = scoped.where(span)
    full = order_values([], area, span, coverage, scoped, legacy)["order_units"] is not None
    result = {}
    for item in db.execute(
        f"SELECT {IDENTITY},max(item) item,max(name) name,max(code) code,max(article) article,"
        "max(category) category,max(brand) brand,max(collection) collection,count(*) lines,"
        "count(nullif(item,'')) mapped,sum(units) units,count(units) sized,"
        "decimal_sum(CASE WHEN currency='RUB' THEN amount END) amount "
        f"FROM events WHERE {where} AND kind='order' GROUP BY {IDENTITY}",
        args,
    ):
        result[item["product"], item["size"]] = dict(item)
    return result, full


def financial_rows(db, scoped, span):
    kinds, source, covered, expected = finance_window(db, scoped.market, span)
    where, args = scoped.where(span)
    rows = defaultdict(list)
    if source and covered == expected:
        for row in db.execute(
            f"SELECT {IDENTITY},kind,max(item) item,max(name) name,max(code) code,max(article) article,"
            "max(category) category,max(brand) brand,max(collection) collection,"
            "count(*) count_all,count(units) sized,sum(units) units,"
            "sum(CASE WHEN currency='RUB' THEN 1 ELSE 0 END) rub, "
            "sum(CASE WHEN amount IS NULL OR currency='' THEN 1 ELSE 0 END) missing,"
            "sum(CASE WHEN market='ozon' AND state<>'buyer_amount' THEN 1 ELSE 0 END) legacy,"
            "sum(CASE WHEN currency='RUB' THEN units END) rub_units,"
            "decimal_sum(CASE WHEN currency='RUB' THEN amount END) sales,"
            "count(CASE WHEN currency='RUB' THEN book_cost END) lines,"
            "decimal_sum(CASE WHEN currency='RUB' AND book_cost IS NOT NULL THEN amount END) amount,"
            "decimal_sum(CASE WHEN currency='RUB' THEN book_cost END) cost "
            f"FROM events WHERE {where} AND kind IN (?,?,'finance_review') GROUP BY {IDENTITY},kind",
            (*args, *kinds),
        ):
            rows[row["product"], row["size"]].append(row)
    return rows, kinds


def item_finance(records, kinds):
    if not records or any(row["kind"] == "finance_review" for row in records):
        return {}
    result = {}
    sold, returned = kinds
    if all(row["sized"] == row["count_all"] for row in records):
        result["returns"] = sum(row["units"] for row in records if row["kind"] == returned)
        result["net_units"] = sum(row["units"] for row in records if row["kind"] == sold) - result["returns"]
    count = sum(row["rub"] for row in records)
    if not count or any(
        row["missing"] or row["legacy"] or (row["market"] != "lamoda" and row["count_all"] != row["rub"])
        for row in records
    ):
        return result
    result["net_sales"] = sum(
        (1 if row["kind"] == sold else -1) * decimal(row["sales"]) for row in records if row["rub"]
    )
    for row in records:
        if row["kind"] == sold and row["sized"] == row["count_all"] and row["rub_units"] and row["rub_units"] > 0:
            result["sale_price"] = decimal(row["sales"]) / row["rub_units"]
    valued = [row for row in records if row["lines"]]
    result["cost_percent"] = Decimal(sum(row["lines"] for row in valued)) * 100 / count
    # Sales and returns are separate positive amounts before netting, as in report_finance.
    turnover = sum(decimal(row["sales"]) for row in records if row["rub"])
    if turnover > 0:
        covered = sum(decimal(row["amount"]) for row in valued)
        result["turnover_percent"] = Decimal(100) * covered / turnover
    if valued:
        evaluated = evaluated_totals(valued, kinds)
        result.update({k: evaluated[k] for k in ("cost", "mup", "gross_profit")})
    return result


def inventory(db, filters, current, bounds):
    last = filters.end or bounds.end + DAY
    where, args = filters.where(Window(current.start, last))
    rows = db.execute(
        "WITH latest AS (SELECT source,max(day) day FROM stock_observations WHERE day<=? GROUP BY source) "
        f"SELECT {IDENTITY},min(day) first_day,max(day) stock_day,count(*) positions,count(units) known,"
        "sum(units) stock FROM events "
        f"WHERE {where} AND kind='stock' AND (source,day) IN (SELECT source,day FROM latest) "
        "AND (state IN ('Количество по API','Количество по складам WB','Количество продавца','Годные') "
        f"OR state LIKE 'Наличие%') GROUP BY {IDENTITY}",
        (last.isoformat(), *args),
    )
    return {
        (r["product"], r["size"], r["market"], r["model"]): (r["stock"], r["stock_day"])
        for r in rows
        if r["positions"] == r["known"] and r["first_day"] == r["stock_day"]
    }


def build_rows(db, filters, current, previous, bounds, coverage, legacy, publication, master):
    comparable = current.end - current.start == previous.end - previous.start and previous.end < current.start
    rows = []
    for area in selected_areas(filters.market):
        scope = filters.model_copy(update={"market": area})
        now, full = order_period(db, scope, current, area, coverage, legacy)
        before, prior = order_period(db, scope, previous, area, coverage, legacy)
        sales, kinds = financial_rows(db, scope, current)
        for key in sorted(now.keys() | sales.keys()):
            if key not in now and all(r["kind"] == "finance_review" for r in sales[key]):
                continue
            order = now.get(key)
            if order is None:
                row = dict(sales[key][0])
                order = {
                    k: row[k]
                    for k in (
                        "product",
                        "size",
                        "market",
                        "model",
                        "item",
                        "name",
                        "code",
                        "article",
                        "category",
                        "brand",
                        "collection",
                    )
                }
                order.update(
                    lines=0, sized=0, mapped=0, units=0 if full else None, amount="0" if full else None
                )
            old = before.get(key)
            change = None
            if comparable and old:
                change = order_change(
                    {
                        "order_units": order["units"],
                        "units_complete": full and order["sized"] == order["lines"],
                    },
                    {"order_units": old["units"], "units_complete": prior and old["sized"] == old["lines"]},
                )
            rows.append(
                {**order, "change": change, "platform": MARKETS[area], **item_finance(sales.get(key), kinds)}
            )
    details = characteristics(
        master, publication.get("master_version"), {row["item"] for row in rows if row["item"]}
    )
    stock = inventory(db, filters, current, bounds)
    for row in rows:
        kind, color = details.get(row.pop("item"), ("", ""))
        row["item_type"] = kind if kind not in ("<>", row["name"]) else ""
        row["color"] = color if color != "<>" else ""
        if row["category"] in ("<>", kind, row["name"]):
            row["category"] = ""
        row["stock"], row["stock_day"] = stock.get(
            (row["product"], row["size"], row["market"], row["model"]), (None, None)
        )
    return rows, period_summary(db, filters, current, coverage, legacy)


def page(rows, filters):
    field = filters.sort
    descending = filters.direction == "desc" if filters.direction else field not in TEXT

    def sort_value(row):
        value = row.get("platform" if field == "market" else field)
        if field == "size":
            size = decimal(value.replace(",", "."))
            return (0, size) if size is not None else (1, value.casefold())
        return value.casefold() if field in TEXT else Decimal(value)

    known, missing = [], []
    for row in rows:
        (missing if row.get(field) in (None, "") else known).append(row)
    known.sort(key=sort_value, reverse=descending)
    ordered = known + missing
    return {"items": ordered[filters.offset : filters.offset + filters.limit], "total": len(rows)}


def assortment(db, filters, current, previous, bounds, coverage, legacy, publication, master, cache):
    # Sort and paginate a new list. Shared rows remain immutable.
    params = filters.model_dump(exclude={"sort", "direction", "limit", "offset"})
    key = (publication.get("id"), publication["published_at"], tuple(params.items()))
    def build():
        return build_rows(db, filters, current, previous, bounds, coverage, legacy, publication, master)

    if cache is None:
        rows, summary = build()
    elif isinstance(cache, dict):
        if key not in cache:
            cache[key] = build()
        rows, summary = cache[key]
    else:
        rows, summary = cache.get_or_build(key, build)
    return {"current": summary, **page(rows, filters)}
