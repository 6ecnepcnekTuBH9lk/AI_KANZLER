"""Exact month windows and corporate indicators, in rubles."""

from collections import defaultdict
from decimal import ROUND_CEILING, Decimal

from app.core.exceptions import InputError

from .importers import add_months, month_distance, months
from .models import CHANNELS, GROUPS

SALES_FIELDS = ("quantity", "revenue", "net_revenue", "returns", "cost")
STOCK_FIELDS = (
    "warehouse_quantity",
    "warehouse_cost",
    "consignment_quantity",
    "consignment_cost",
    "missing_positions",
    "warehouse_missing",
    "consignment_missing",
)


def ratio(numerator, denominator):
    return numerator / denominator if denominator else None


def sums(rows, fields):
    return {key: sum((getattr(row, key) for row in rows), Decimal(0)) for key in fields}


def sales_totals(rows):
    values = sums(rows, SALES_FIELDS)
    values["profit"] = values["revenue"] - values["cost"]
    values["margin"] = ratio(values["profit"], values["revenue"])
    return values


def stock_totals(rows):
    values = sums(rows, STOCK_FIELDS)
    values["quantity"] = values["warehouse_quantity"] + values["consignment_quantity"]
    values["cost"] = values["warehouse_cost"] + values["consignment_cost"]
    return values


def indicators(sales, stocks, date):
    totals = sales_totals(sales)
    inventory = sum(row.warehouse_cost + row.consignment_cost for row in stocks if row.date == date)
    average = sum(row.warehouse_cost + row.consignment_cost for row in stocks) / Decimal(13)
    return {
        **totals,
        "inventory": inventory,
        "average_inventory": average,
        "gmroi": ratio(totals["profit"], average),
    }


def target_gap(company, target):
    profit, stock, gmroi = (company[key] for key in ("profit", "average_inventory", "gmroi"))
    valid_stock = stock > 0
    required = target * stock if valid_stock else None
    shortfall = max(Decimal(0), required - profit) if required is not None else None
    allowed = profit / target if valid_stock and profit > 0 else None
    excess = max(Decimal(0), stock - allowed) if allowed is not None else None
    return {
        "deviation": gmroi - target if gmroi is not None else None,
        "execution": ratio(gmroi, target) if gmroi is not None else None,
        "achieved": gmroi >= target if gmroi is not None else None,
        "required_profit": required,
        "profit_shortfall": shortfall,
        "profit_growth": ratio(shortfall, profit) if shortfall is not None and profit > 0 else None,
        "allowed_inventory": allowed,
        "inventory_excess": excess,
        "inventory_reduction": ratio(excess, stock) if excess is not None else None,
    }


def delta(first, last):
    if first is None or last is None:
        return {"absolute": None, "relative": None}
    change = last - first
    return {"absolute": change, "relative": ratio(change, first)}


def factors(first, last):
    initial, final = first["company"], last["company"]
    s0, s1 = initial["average_inventory"], final["average_inventory"]
    if not s0 or not s1 or first["date"] == last["date"]:
        return None
    p0, p1 = initial["profit"], final["profit"]
    profit = (p1 - p0) / s0
    inventory = p1 / s1 - p1 / s0
    total = p1 / s1 - p0 / s0
    return {
        "profit": profit,
        "inventory": inventory,
        "total": total,
        "profit_share": profit / total if profit >= 0 and inventory >= 0 and total > 0 else None,
        "inventory_share": inventory / total if profit >= 0 and inventory >= 0 and total > 0 else None,
    }


def pace(first, last, target):
    start, end = first["company"]["gmroi"], last["company"]["gmroi"]
    intervals = month_distance(first["date"], last["date"])
    monthly = (end - start) / intervals if start is not None and end is not None and intervals else None
    remaining, estimate = None, None
    if end is not None and end < target and monthly is not None and monthly > 0:
        remaining = int(((target - end) / monthly).to_integral_value(rounding=ROUND_CEILING))
        try:
            estimate = add_months(last["date"], remaining)
        except ValueError:
            pass
    return {
        "monthly": monthly,
        "intervals": intervals,
        "months_to_target": remaining,
        "estimated_date": estimate,
    }


def selected_points(data, first, last):
    dates = {point.date for point in data.points}
    if first not in dates or last not in dates or first > last:
        raise InputError("Выберите начало и конец периода в пределах доступных расчётных дат.")
    return [point for point in data.points if first <= point.date <= last]


def source_rows(data, first, last):
    lower = add_months(first, -12)
    sales = sorted(
        (row for row in data.sales if lower <= row.month < last),
        key=lambda row: (row.month, GROUPS.index(row.group), row.channel),
    )
    stocks = sorted(
        (row for row in data.stocks if lower <= row.date <= last),
        key=lambda row: (row.date, GROUPS.index(row.group)),
    )
    return sales, stocks


def window(point, sales_by_month, stocks_by_date, target):
    dates = months(point.start, point.date)
    sales = [row for month in dates[:-1] for row in sales_by_month[month]]
    stocks = [row for day in dates for row in stocks_by_date[day]]
    company = indicators(sales, stocks, point.date)
    groups = []
    for name in GROUPS:
        totals = indicators(
            [row for row in sales if row.group == name],
            [row for row in stocks if row.group == name],
            point.date,
        )
        groups.append(
            {
                "name": name,
                **totals,
                "profit_share": ratio(totals["profit"], company["profit"]),
                "inventory_share": ratio(totals["average_inventory"], company["average_inventory"]),
            }
        )
    channels = []
    for code, name in CHANNELS.items():
        rows = [row for row in sales if row.channel == code]
        if rows:
            totals = sales_totals(rows)
            channels.append(
                {
                    "code": code,
                    "name": name,
                    **totals,
                    "revenue_share": ratio(totals["revenue"], company["revenue"]),
                }
            )
    return {
        "date": point.date,
        "start": point.start,
        "company": company,
        "groups": groups,
        "goal": target_gap(company, target),
        "channels": channels,
        "months": [{"date": month, **sales_totals(sales_by_month[month])} for month in dates[:-1]],
        "stocks": [
            {
                "date": day,
                **stock_totals(stocks_by_date[day]),
                "groups": [{"name": row.group, **stock_totals([row])} for row in stocks_by_date[day]],
            }
            for day in dates
        ],
    }


def series(data, first, last):
    points = selected_points(data, first, last)
    sales, stocks = source_rows(data, first, last)
    sale_index, stock_index = defaultdict(list), defaultdict(list)
    for row in sales:
        sale_index[row.month].append(row)
    for row in stocks:
        stock_index[row.date].append(row)
    return [window(point, sale_index, stock_index, data.target) for point in points], sales, stocks
