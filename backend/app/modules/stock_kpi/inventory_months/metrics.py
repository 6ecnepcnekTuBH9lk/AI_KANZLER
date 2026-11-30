from collections import defaultdict
from decimal import Decimal

from app.core.exceptions import InputError

from ..corporate_gmroi.models import GROUPS
from . import models
from .models import CHANNELS, NUMERIC, PERIODS, GoalSettings

TOTAL = "Общий итог"
BASE, MISSED, MET, BELOW, UNDEFINED = "База", "Не достигнута", "В цели", "Сильнее цели", "Не определён"
BEFORE_BASE = "До базовой даты"


def ratio(value, base):
    return value / base if base > 0 else None


def tim(stock, monthly):
    return ratio(stock, monthly) if stock >= 0 else None


def indicators(data):
    return {
        **data,
        **{f"monthly{w}": data[f"sales{w}"] / Decimal(w) for w in PERIODS},
        **{f"tim{w}": tim(data["stock"], data[f"sales{w}"] / Decimal(w)) for w in PERIODS},
    }


def totals(rows):
    return indicators({key: sum(getattr(r, key) for r in rows) for key in NUMERIC})


def target(value, base, d, *, is_base=False, before_base=False, legacy=True):
    if before_base:
        return {"base": base, "low": None, "high": None, "status": BEFORE_BASE, "change": None}
    valid = base is not None and base > 0
    low = base * (1 - d.max_reduction / 100) if valid else None
    high = base * (1 - d.min_reduction / 100) if valid else None
    if value is None:
        status = UNDEFINED
    elif is_base and (valid or legacy):
        status = BASE
    elif not valid:
        status = UNDEFINED
    else:
        status = MISSED if value > high else BELOW if value < low else MET
    return {
        "base": base,
        "low": low,
        "high": high,
        "status": status,
        "change": value / base - 1 if valid and value is not None else None,
    }


def scenario(stock, monthly, goal):
    low, high = goal["low"], goal["high"]
    valid = low is not None and stock > 0 and monthly > 0
    result = {
        "stock_range": None,
        "sales_range": None,
        "stock_change": None,
        "sales_change": None,
        "stock_rate": None,
        "sales_rate": None,
    }
    if not valid:
        message = "Для сценария нужны положительные запас, продажи и границы цели."
        if stock == 0 and monthly > 0 and low is not None:
            result["stock_range"] = (monthly * low, monthly * high)
            message = "При нулевом запасе изменение продаж не позволяет достичь положительного TIM."
        return result | {"message": message}
    result["stock_range"] = (monthly * low, monthly * high)
    result["sales_range"] = (stock / high, stock / low)
    if goal["status"] == MISSED:
        result["stock_change"] = (stock - monthly * high, stock - monthly * low)
        result["sales_change"] = (stock / high - monthly, stock / low - monthly)
        result["stock_rate"] = tuple(v / stock for v in result["stock_change"])
        result["sales_rate"] = tuple(v / monthly for v in result["sales_change"])
    message = {
        BELOW: "TIM ниже цели. Дальнейшее снижение запаса может ухудшить обеспеченность.",
        MET: "TIM в диапазоне. Дополнительное изменение не требуется.",
        BASE: "Базовая точка используется для сравнения.",
    }.get(goal["status"], "")
    return result | {"message": message}


def factors(first, last, w):
    s0, s1 = first["stock"], last["stock"]
    v0, v1 = first[f"monthly{w}"], last[f"monthly{w}"]
    if first[f"tim{w}"] is None or last[f"tim{w}"] is None:
        return None
    return {
        "stock": (s1 - s0) / v0,
        "sales": s1 / v1 - s1 / v0,
        "total": s1 / v1 - s0 / v0,
        "stock_change": s1 - s0,
        "sales_change": v1 - v0,
        "stock_rate": ratio(s1 - s0, s0),
        "sales_rate": ratio(v1 - v0, v0),
    }


def selection(source, first, last):
    d = source.data
    if not d.first <= first <= last <= d.last or first not in source.rows or last not in source.rows:
        raise InputError("Выберите начало и конец периода в пределах исторического ряда TIM.")
    return sorted(day for day in source.rows if first <= day <= last)


def select_goal(source, last, base, reductions=None):
    legacy = source.legacy_goal()
    if legacy is not None:
        return legacy
    if base not in source.rows or base > last:
        raise InputError("Базовая дата должна входить в выгрузку TIM и не превышать конец периода.")
    return GoalSettings(base, *(reductions if reductions is not None else models.GOAL_REDUCTIONS))


def group_rows(rows):
    grouped = defaultdict(list)
    for r in rows:
        grouped[r.group].append(r)
    return {name: totals(grouped[name]) for name in GROUPS} | {TOTAL: totals(rows)}


def channels(values):
    rows = []
    for code, (_, name) in CHANNELS.items():
        fields = {
            f"{key}{w}": values[f"{prefix}_{code}{w}"]
            for w in PERIODS
            for key, prefix in (("sold", "q"), ("sales", "c"))
        }
        if (
            code == "unknown"
            and not any(fields.values())
            and not any(values[f"unknown_count{w}"] for w in PERIODS)
        ):
            continue
        rows.append({"name": name, **fields})
    rows.append(
        {"name": TOTAL, **{f"{key}{w}": values[f"{key}{w}"] for w in PERIODS for key in ("sold", "sales")}}
    )
    for row in rows:
        for w in PERIODS:
            row[f"monthly{w}"] = row[f"sales{w}"] / Decimal(w)
            row[f"share{w}"] = ratio(row[f"sales{w}"], values[f"sales{w}"])
    return rows
