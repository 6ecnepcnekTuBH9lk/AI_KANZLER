from bisect import bisect_right
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation, localcontext

from app.shared.export_names import MOSCOW

DAY = timedelta(days=1)


@dataclass(frozen=True)
class Window:
    start: date
    end: date

    def days(self):
        return [self.start + DAY * i for i in range((self.end - self.start).days + 1)]

    def payload(self):
        return {"start": self.start.isoformat(), "end": self.end.isoformat()}


def windows(today):
    return Window(today - DAY * 14, today - DAY * 8), Window(today - DAY * 7, today - DAY)


def moscow_day(value):
    if not isinstance(value, str):
        return None
    try:
        instant = datetime.fromisoformat(value)
        return (instant.astimezone(MOSCOW) if instant.tzinfo else instant).date()
    except (ValueError, OverflowError):
        return None


def decimal(value):
    if type(value) not in (str, int, Decimal):
        return None
    try:
        amount = Decimal(value)
    except InvalidOperation:
        return None
    return amount if amount.is_finite() and (not amount or abs(amount.adjusted()) <= 20) else None


def currency(value):
    value = value.upper() if isinstance(value, str) else ""
    if value == "RUR":
        return "RUB"
    return value if len(value) == 3 and value.isascii() and value.isalpha() else ""


class HistoricalCosts:
    """Cumulative weighted purchase prices at nomenclature level."""

    def __init__(self, records):
        by_item = defaultdict(dict)
        with localcontext(prec=48):
            for item, period, units, price in records:
                day, units, price = moscow_day(period), decimal(units), decimal(price)
                if not day or units is None or price is None or units <= 0 or price <= 0:
                    continue
                quantity, amount = by_item[item].get(day, (0, 0))
                by_item[item][day] = quantity + units, amount + price * units
            self.totals = {}
            for item, history in by_item.items():
                days = sorted(history)
                quantity = amount = Decimal(0)
                costs = []
                for day in days:
                    units, total = history[day]
                    quantity += units
                    amount += total
                    costs.append(amount / quantity)
                self.totals[item] = days, costs

    def get(self, item, day):
        dates, costs = self.totals.get(item, ((), ()))
        index = bisect_right(dates, day)
        return costs[index - 1] if index else None


def finance_metrics(*, gross, refunds, cost, expenses, compensation):
    """Inputs are complete, same-currency, tax-compatible aggregates, or None."""
    with localcontext(prec=48):
        net = gross - refunds if gross is not None and refunds is not None else None
        profit = net - cost if net is not None and cost is not None else None
        after = profit - expenses + compensation if None not in (profit, expenses, compensation) else None
        return {
            "net_sales": net,
            "cost": cost,
            "mup": net / cost if net is not None and cost is not None and cost > 0 else None,
            "gross_profit": profit,
            "profit": after,
            "ros": after * 100 / net if after is not None and net is not None and net > 0 else None,
        }
