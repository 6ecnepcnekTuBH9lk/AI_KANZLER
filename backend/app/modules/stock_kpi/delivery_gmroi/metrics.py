from dataclasses import dataclass
from decimal import Decimal

from .models import Point

ZERO = Decimal(0)
HORIZONS = (90, 180, 270)


def ratio(numerator: Decimal, denominator: Decimal):
    return numerator / denominator if denominator else None


@dataclass(frozen=True)
class Metrics:
    received: Decimal
    sold: Decimal
    revenue: Decimal
    cost: Decimal
    average_inventory: Decimal
    inventory: Decimal
    units: Decimal

    @property
    def profit(self):
        return self.revenue - self.cost

    @property
    def gmroi(self):
        return ratio(self.profit, self.average_inventory)

    def summary(self, *, initial=False):
        return {
            "received": self.received,
            "sold": self.sold,
            "revenue": self.revenue,
            "cost": self.cost,
            "profit": self.profit,
            "inventory": self.inventory,
            "average_inventory": self.average_inventory,
            "units": self.units,
            "gmroi": None if initial else self.gmroi,
            "margin": ratio(self.profit, self.revenue),
            "sell_through": ratio(self.sold, self.received),
        }


@dataclass(frozen=True)
class CalculatedPoint:
    raw: Point
    totals: Metrics

    @property
    def full(self):
        return 1 <= self.raw.step <= 24 and self.raw.days == self.raw.step * 30

    def summary(self):
        return {
            **self.totals.summary(initial=self.raw.step == 0),
            "source": self.raw.model_dump(),
            "step": self.raw.step,
            "days": self.raw.days,
            "point_date": self.raw.point_date,
            "step_profit": self.raw.revenue - self.raw.cost,
            "interval_margin": ratio(self.raw.revenue - self.raw.cost, self.raw.revenue),
        }


@dataclass(frozen=True)
class Delivery:
    id: int
    points: tuple[CalculatedPoint, ...]

    @property
    def last(self):
        return self.points[-1]

    def horizons(self):
        return {point.raw.days: point for point in self.points if point.full}

    def summary(self):
        last = self.last
        raw = last.raw
        horizons = self.horizons()
        first_interval = next((point.raw.days for point in self.points if point.raw.sold > 0), None)
        return {
            **last.totals.summary(initial=raw.step == 0),
            "id": self.id,
            "number": raw.number,
            "supplier": raw.supplier,
            "supplier_code": raw.supplier_code,
            "kind": "nos" if raw.nos else "seasonal",
            "first_receipt": raw.first_receipt,
            "days": raw.days,
            "steps": len(self.points),
            "first_positive_interval_end": first_interval if raw.nos else None,
            **{f"gmroi_{day}": horizons[day].totals.gmroi if day in horizons else None for day in HORIZONS},
        }


def calculate(identifier: int, points: tuple[Point, ...]):
    revenue = cost = sold = inventory_sum = ZERO
    calculated = []
    for point in points:
        revenue += point.revenue
        cost += point.cost
        sold += point.sold
        inventory_sum += point.inventory
        calculated.append(
            CalculatedPoint(
                point,
                Metrics(
                    point.quantity,
                    sold,
                    revenue,
                    cost,
                    inventory_sum / (point.step + 1),
                    point.inventory,
                    point.units,
                ),
            )
        )
    return Delivery(identifier, tuple(calculated))


def combine(metrics: list[Metrics]):
    fields = ("received", "sold", "revenue", "cost", "average_inventory", "inventory", "units")
    return Metrics(*(sum((getattr(metric, key) for metric in metrics), ZERO) for key in fields))
