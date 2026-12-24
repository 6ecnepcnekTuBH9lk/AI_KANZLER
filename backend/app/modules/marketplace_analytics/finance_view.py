"""Presentation aggregates from the same two reports used by the financial tables."""

from decimal import localcontext

from .domain import decimal
from .finance import COMPONENTS, EXPENSES, report_finance
from .overview import (
    FINANCE_KEYS,
    combine,
    comparison,
    metric_value,
    period_values,
    quality,
    selected_areas,
    status,
    total,
)
from .queries import MARKETS

EXTRA = ("gross_sales", "refunds", "gross_profit", "expenses", "compensation", "payout")
FIELDS = (*FINANCE_KEYS, *EXTRA)


def expense_parts(market, report):
    amount = report["expenses"]
    if amount is None:
        return None
    sources = {"wb": {"wb-finance", "wb-settlement"}, "ozon": {"ozon-finance"}, "yandex": {"yandex-services"}}
    parts = {}
    for row in report["components"]:
        key = row["metric"]
        if row["source"] not in sources.get(market, ()) or key == "compensations":
            continue
        if market == "wb" and key not in EXPENSES:
            continue
        if (
            key not in COMPONENTS
            or key in parts
            or row["currency"] != "RUB"
            or row["priced"] != row["lines"]
            or decimal(row["amount"]) is None
        ):
            return None
        parts[key] = decimal(row["amount"])
    if total(parts.values()) != amount:
        return None
    return [
        {
            "label": COMPONENTS[key],
            "amount": format(value, "f"),
            "share": format(value * 100 / amount, "f") if amount > 0 else None,
        }
        for key, value in parts.items()
    ]


def waterfall(report, values):
    basis = report["evaluated"] or report
    if basis["gross_profit"] is None:
        return []
    steps = []

    def step(label, start, end, change):
        steps.append(
            {
                "label": label,
                "start": format(start, "f"),
                "end": format(end, "f"),
                "amount": format(change, "f"),
            }
        )

    with localcontext(prec=48):
        sales, gross = basis["net_sales"], basis["gross_profit"]
        step("Чистые продажи", 0, sales, sales)
        step("Себестоимость", sales, gross, -basis["cost"])
        step("Валовая прибыль", 0, gross, gross)
        profit = decimal(values["profit"])
        if profit is not None:
            after = gross - report["expenses"]
            step("Расходы", gross, after, -report["expenses"])
            step("Компенсации", after, profit, report["compensation"])
            step("Прибыль", 0, profit, profit)
    return steps


def extra_status(key, areas, reports, values):
    if key in ("gross_sales", "refunds", "gross_profit"):
        return values["metric_status"]["cost" if key == "gross_profit" else "net_sales"]
    included = [area for area in areas if reports[area][key] is not None]
    basis = {area: reports[area]["basis"] for area in included}
    complete = [area for area in included if basis[area] != "operational"]
    state = status(areas, included, complete, comparable=included)
    state["basis"] = basis
    # Only Ozon's recognized credits depend on historical cost coverage.
    if key == "compensation" and "ozon" in included:
        subset = reports["ozon"]["evaluated"]
        if subset:
            state["cost_coverage"] = {
                k: subset[k] for k in ("lines", "total_lines", "line_coverage", "amount_coverage")
            }
    state["quality"] = quality(state)
    return state


def enrich(values, reports):
    for key in EXTRA:

        def get_value(report, field=key):
            if field == "gross_profit" and report["evaluated"]:
                return report["evaluated"][field]
            return report[field]

        values[key] = metric_value(key, total(get_value(report) for report in reports.values()))
        values["metric_status"][key] = extra_status(key, list(reports), reports, values)
    return values


def finance_snapshot(db, filters, current, previous):
    markets = selected_areas(filters.market)
    comparable = current.end - current.start == previous.end - previous.start and previous.end < current.start
    reports = {}
    values = {}
    summary = {}
    for period, span in (("current", current), ("previous", previous)):
        reports[period] = {}
        values[period] = {}
        for market in markets:
            report = report_finance(db, filters.model_copy(update={"market": market}), span)
            reports[period][market] = report
            item = enrich(period_values(market, report), {market: report})
            values[period][market] = item
            report["display"] = {key: item[key] for key in FIELDS}
            report["waterfall"] = waterfall(report, item)
            report["expense_parts"] = expense_parts(market, report)
            check = report["ozon_reconciliation"]
            if check:
                actual = check["accrual_total"]
                check["difference"] = actual - check["expected_total"] if actual is not None else None
        result = (
            combine(markets, values[period], keys=FINANCE_KEYS)
            if len(markets) > 1
            else values[period][markets[0]]
        )
        summary[period] = enrich(result, reports[period]) if len(markets) > 1 else result
    details = comparison(summary["current"], summary["previous"], comparable, FIELDS)
    areas = [
        {
            "market": key,
            "title": MARKETS[key],
            "current": reports["current"][key],
            "previous": reports["previous"][key],
            "comparison_details": comparison(
                values["current"][key], values["previous"][key], comparable, FIELDS
            ),
        }
        for key in markets
    ]
    return {
        **summary,
        "finance_areas": areas,
        "comparison_details": details,
        "changes": {k: d["absolute" if k in ("mup", "ros") else "relative"] for k, d in details.items()},
    }
