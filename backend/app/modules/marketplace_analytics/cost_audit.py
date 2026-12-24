from datetime import date
from decimal import Decimal

from .domain import HistoricalCosts


def coverage_by_operation(db, where, args, kinds=("report_sale", "report_return")):
    """Measure cost coverage separately for sales and returns, in source units and currency."""
    return [
        dict(row)
        for row in db.execute(
            "SELECT kind,currency,count(*) lines,count(book_cost) valued_lines,"
            "sum(units) units,sum(CASE WHEN book_cost IS NOT NULL THEN units END) valued_units,"
            "count(units) known_unit_lines,count(amount) priced_lines,decimal_sum(amount) amount,"
            "decimal_sum(CASE WHEN book_cost IS NOT NULL THEN amount END) valued_amount "
            f"FROM events WHERE {where} AND kind IN (?,?) "
            "GROUP BY kind,currency ORDER BY kind,currency",
            (*args, *kinds),
        )
    ]


def missing_costs(db, master, where, args, mapping_issues):
    """Yield problems for a local diagnostic export from the same pinned inputs as the calculation."""
    missing = db.execute(
        "SELECT * FROM events "
        f"WHERE {where} AND kind IN ('report_sale','report_return') AND book_cost IS NULL "
        "ORDER BY day,kind,operation",
        args,
    ).fetchall()
    items = (row[0] for row in db.execute("SELECT DISTINCT item FROM events WHERE item<>''"))
    costs = HistoricalCosts(master.iter_item_costs(items))
    for row in missing:
        reason = mapping_issues.get((row["scope"], row["kind"], row["operation"]))
        if reason is None and not row["item"]:
            reason = "missing_mapping"
        if reason is None:
            reason = _cost_reason(db, row, costs)
        yield {
            **{
                field: row[field]
                for field in (
                    "day",
                    "kind",
                    "operation",
                    "article",
                    "size",
                    "code",
                    "units",
                    "base_units",
                    "amount",
                    "currency",
                    "sale_day",
                    "reference",
                )
            },
            "reason": reason,
        }


def _cost_reason(db, row, costs):
    if row["units"] is None:
        return "quantity_or_packaging"
    if row["currency"] != "RUB" or row["amount"] is None:
        return "other"
    if row["kind"] == "report_sale":
        return _sale_cost_reason(row, costs)
    if not row["reference"]:
        return "missing_original_sale"
    candidates = db.execute(
        "SELECT item,units,sale_day,base_units,amount,reference,currency FROM events "
        "WHERE kind='report_sale' AND scope=? AND reference=? AND currency=? "
        "AND coalesce(nullif(sale_day,''),day)<=? LIMIT 2",
        (row["scope"], row["reference"], row["currency"], row["day"]),
    ).fetchall()
    if len(candidates) != 1:
        return "missing_original_sale" if not candidates else "other"
    sale = candidates[0]
    if sale["item"] and sale["item"] != row["item"]:
        return "invalid_mapping"
    if sale["units"] and row["units"] > sale["units"]:
        return "quantity_or_packaging"
    return _sale_cost_reason(sale, costs)


def _sale_cost_reason(row, costs):
    if not row["item"]:
        return "missing_mapping"
    if row["units"] is None or row["base_units"] is None or Decimal(row["base_units"]) <= 0:
        return "quantity_or_packaging"
    if row["sale_day"] and costs.get(row["item"], date.fromisoformat(row["sale_day"])) is None:
        return "missing_historical_cost"
    return "other"
