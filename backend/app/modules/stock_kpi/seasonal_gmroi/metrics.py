from collections import defaultdict
from decimal import Decimal

from .models import CHANNELS, GROUPS

ZERO = Decimal(0)


def ratio(numerator, denominator):
    return numerator / denominator if denominator else None


def sales_totals(rows):
    units = sum((row.units for row in rows), ZERO)
    revenue = sum((row.revenue for row in rows), ZERO)
    cost = sum((row.cost for row in rows), ZERO)
    return units, revenue, cost


def sales_metrics(units, revenue, cost):
    profit = revenue - cost
    return {
        "units": units,
        "revenue": revenue,
        "cost": cost,
        "profit": profit,
        "margin": ratio(profit, revenue),
    }


def series(data, stocks, sales, purchase=None):
    cumulative_units = cumulative_revenue = cumulative_cost = stock_sum = ZERO
    points = []
    for point in data.points:
        stock = stocks[point.date]
        warehouse_units = sum((row.warehouse_units for row in stock), ZERO)
        warehouse_cost = sum((row.warehouse_cost for row in stock), ZERO)
        consignment_units = sum((row.consignment_units for row in stock), ZERO)
        consignment_cost = sum((row.consignment_cost for row in stock), ZERO)
        inventory = warehouse_cost + consignment_cost
        units, revenue, cost = sales_totals(sales[point.step])
        cumulative_units += units
        cumulative_revenue += revenue
        cumulative_cost += cost
        stock_sum += inventory
        average = stock_sum / (point.step + 1)
        cumulative = sales_metrics(cumulative_units, cumulative_revenue, cumulative_cost)
        points.append(
            {
                **point.model_dump(),
                "start": data.points[point.step - 1].date if point.step else None,
                "end": point.date if point.step else None,
                "interval": sales_metrics(units, revenue, cost),
                **cumulative,
                "warehouse_units": warehouse_units,
                "warehouse_cost": warehouse_cost,
                "consignment_units": consignment_units,
                "consignment_cost": consignment_cost,
                "inventory_units": warehouse_units + consignment_units,
                "inventory": inventory,
                "average_inventory": average,
                "gmroi": ratio(cumulative["profit"] * (point.step + 1), stock_sum) if point.step else None,
                "realization": ratio(cumulative_cost, purchase) if purchase is not None else None,
                "remaining": ratio(inventory, purchase) if purchase is not None else None,
            }
        )
    return points


def channel_detail(data):
    totals = defaultdict(list)
    intervals = defaultdict(lambda: defaultdict(list))
    for row in data.sales:
        totals[row.channel].append(row)
        intervals[row.step][row.channel].append(row)

    def summarize(group):
        amounts = {code: sales_metrics(*sales_totals(rows)) for code, rows in sorted(group.items())}
        total = sum((value["revenue"] for value in amounts.values()), ZERO)
        return [
            {"code": code, "name": CHANNELS[code], **value, "share": ratio(value["revenue"], total)}
            for code, value in amounts.items()
        ]

    return {"total": summarize(totals), "steps": {step: summarize(rows) for step, rows in intervals.items()}}


def calculate(data):
    stocks, sales = defaultdict(list), defaultdict(list)
    group_stocks = {group: defaultdict(list) for group in GROUPS}
    group_sales = {group: defaultdict(list) for group in GROUPS}
    for row in data.stocks:
        stocks[row.date].append(row)
        group_stocks[row.group][row.date].append(row)
    for row in data.sales:
        sales[row.step].append(row)
        group_sales[row.group][row.step].append(row)
    return (
        series(data, stocks, sales, data.purchase.cost),
        {group: series(data, group_stocks[group], group_sales[group]) for group in GROUPS},
        channel_detail(data),
    )
