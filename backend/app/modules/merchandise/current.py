"""Rules and reference profiles for the current merchandise workflow."""

import re
from collections import defaultdict
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from statistics import mean

from app.core.exceptions import InputError
from app.modules.merchandise import planning
from app.shared.excel import number
from openpyxl import load_workbook


def completed_sunday(cutoff):
    return cutoff - timedelta(days=cutoff.weekday() + 1)


def load_profiles(path, start):
    book = load_workbook(path, read_only=True, data_only=True, keep_links=False)
    monthly, weekly = {}, {}
    try:
        for sheet, output in (("План по месяцам", monthly), ("WB план недельный", weekly)):
            header = None
            for row in book[sheet].values:
                if header is None:
                    if "Артикул" in row:
                        header = row
                    continue
                article = row[header.index("Артикул")]
                if not article:
                    continue
                if article in output:
                    raise InputError(f"В эталоне дублируется артикул на листе «{sheet}».")
                values = list(zip(header, row, strict=False))
                if output is monthly:
                    anchor = number(row[header.index("Исправленный PLAN сезона")])
                    profile = {
                        month: number(row[header.index(label)])
                        for month, label in zip(
                            (0, 9, 10, 11, 12, 1, 2),
                            ("До 31.08 / pre-season", "Сен", "Окт", "Ноя", "Дек", "Янв", "Фев"),
                            strict=True,
                        )
                    }
                else:
                    anchor = number(row[header.index("PLAN сезона")])
                    profile = {}
                    for label, value in values:
                        match = re.match(r"W(\d{2})\s+(\d{2})\.(\d{2})", str(label or ""))
                        if match:
                            month = int(match[3])
                            week = date(start.year + (month < 6), month, int(match[2]))
                            profile[week] = number(value)
                if not anchor or not profile or any(v is None or v < 0 for v in profile.values()):
                    output[str(article)] = (anchor, None)
                else:
                    output[str(article)] = (anchor, profile)
    except (ValueError, KeyError, IndexError) as exc:
        raise InputError("Эталон отчёта не содержит обязательные заголовки плановых профилей.") from exc
    finally:
        book.close()
    return monthly, weekly


def make_plan(plan, category, fact, start, end, profiles, wb):
    if not plan:
        return None, [
            "Нет строки в утверждённом WB PLAN." if wb else "Нет строки в утверждённом ARTICLE PLAN."
        ]
    target, base = plan["target"], fact["base"]
    entry = fact["store_date"] or fact["sales_date"] or fact["warehouse_date"]
    if not target or not 0 < target <= 1 or not base or base <= 0 or not entry:
        return None, ["Для плана нужны корректные Target ST, положительный начальный остаток и дата входа."]
    if wb and not plan.get("deadline"):
        return None, ["В WB PLAN отсутствует корректный срок реализации."]
    last = plan.get("deadline") or end
    last = min(last, end)
    if entry > last:
        return None, ["Дата входа позже конца планового окна."]
    total = int(Decimal(str(base * target)).quantize(Decimal(1), rounding=ROUND_HALF_UP))
    if total <= 0:
        return None, ["Сезонный план после округления равен нулю."]
    if fact["article"] in profiles:
        original, profile = profiles[fact["article"]]
        if not profile:
            return None, ["Эталонный профиль для артикула неполон или содержит некорректные значения."]
        source = "База: эталонный «WB план недельный»" if wb else "База: эталонный «План по месяцам»"
        qa = []
        days_by_period = defaultdict(list)
        for day in planning.days(entry, last):
            days_by_period[
                day - timedelta(days=day.weekday()) if wb else 0 if day < start else day.month
            ].append(day)
        weights = {}
        for period, day_list in days_by_period.items():
            share = profile.get(period, 0)
            denominator = 7 if wb else len(day_list)
            for day in day_list:
                weights[day] = share / denominator
    else:
        if not category or category.get("invalid_months"):
            return None, ["Нет эталонной траектории и однозначной корректной формы CATEGORY PLAN."]
        weights = {}
        original = None
        source = "Fallback: CATEGORY PLAN — новый WB SKU" if wb else "Fallback: CATEGORY PLAN — новый SKU"
        qa = [
            (
                "Новый WB SKU — отсутствует эталонная недельная траектория"
                if wb
                else "Новый SKU — отсутствует эталонная поартикульная траектория"
            )
            + "; использован CATEGORY PLAN"
        ]
        active_months = defaultdict(list)
        for day in planning.days(entry, last):
            active_months[(day.year, day.month)].append(day)
        for (_, month), day_list in active_months.items():
            value = category["months"].get(month)
            if value is None and day_list[-1] >= start:
                return None, qa + ["Категорийная форма неполна для активного месяца."]
            # Category plans only cover the official season. No pre-season target is invented.
            if value is not None and value < 0:
                return None, qa + ["Категорийная форма содержит отрицательное значение."]
            for day in day_list:
                weights[day] = (value or 0) / len(day_list)
    weight = sum(weights.values())
    if not weight:
        return None, qa + ["В актуальном окне нет положительных весов плановой траектории."]
    daily = {day: value * total / weight for day, value in weights.items()}
    delivery = plan.get("second_date")
    if delivery and plan.get("second_qty") and not wb:
        before = sum(value for day, value in daily.items() if day <= delivery)
        gate = min(base * min(target, 0.7), total)
        if 0 < before < gate:
            for day, value in daily.items():
                daily[day] = value * (gate / before if day <= delivery else (total - gate) / (total - before))
        elif before == 0 and gate:
            qa.append(
                "До даты второй поставки отсутствует положительный эталонный план для масштабирования gate."
            )
    last_active = max(day for day, value in daily.items() if value)
    daily[last_active] += total - sum(daily.values())
    weekly = defaultdict(float)
    for day, value in daily.items():
        weekly[day - timedelta(days=day.weekday())] += value
    running = 0
    points = []
    for week, value in sorted(weekly.items()):
        running += value
        points.append(
            {
                "week_start": week.isoformat(),
                "week_end": min(week + timedelta(days=6), last).isoformat(),
                "pct": running / base,
                "units": value,
            }
        )
    return {
        "target": target,
        "season_units": total,
        "daily": {day: value / base for day, value in daily.items()},
        "weekly": points,
        "original_units": original,
        "source": source,
        "gate_plan_st": sum(value for day, value in daily.items() if delivery and day <= delivery) / base
        if delivery
        else None,
    }, qa


def facts_until(fact, entry, control):
    weekly, daily = fact["weekly"], fact["daily"]
    if not entry or entry > control or control - timedelta(days=6) not in weekly:
        return None, None
    start = entry - timedelta(days=entry.weekday())
    amounts = []
    for monday in planning.days(start, control):
        if monday.weekday() != 0:
            continue
        active = list(planning.days(max(monday, entry), monday + timedelta(days=6)))
        if daily and all(daily.get(day) is not None for day in active):
            amounts.append(sum(daily[day] for day in active))
        else:
            amounts.append(weekly.get(monday))
    return (sum(amounts) if amounts and None not in amounts else None), (
        "Продажи первой активной недели взяты из недельного FACT: ежедневный разрез недоступен."
        if entry.weekday() and not daily
        else None
    )


def tempo(fact, control):
    monday = control - timedelta(days=6)
    values = [fact["weekly"].get(monday - timedelta(days=i * 7)) for i in range(4)]
    a = mean(values[:2]) if None not in values[:2] else None
    b = mean(values[2:]) if None not in values[2:] else None
    pace = 0.6 * a + 0.4 * b if a is not None and b is not None else None
    return values, a, b, pace


def observation_minimum(metrics, plan):
    narrow = "узкосезон" in (plan or {}).get("type", "").lower()
    minimum = metrics.get("norms", {}).get("observation_days", {}).get("value") or (7 if narrow else 14)
    return minimum, max(minimum, 14 if narrow else 21)


def blocking_reasons(metrics, plan, trajectory, plan_notes, fact, control, critical_issues):
    reasons = list(critical_issues)
    target = plan.get("target") if plan else None
    if not plan:
        reasons.append("Строка отсутствует в актуальном поартикульном плане.")
    elif target is None or not 0 < target <= 1:
        reasons.append("В актуальном плане отсутствует корректный индивидуальный Target ST.")
    base = fact["base"]
    if base is None or base <= 0:
        reasons.append("В FACT отсутствует положительный начальный остаток.")
    entry = date.fromisoformat(metrics["entry"]) if metrics["entry"] else None
    if entry is None:
        reasons.append("В FACT нет даты входа, начала продаж или поступления на склад.")
    elif entry > control:
        reasons.append(f"Дата входа {entry:%d.%m.%Y} позже контроля {control:%d.%m.%Y}.")
    if trajectory is None and plan and target and 0 < target <= 1 and base and base > 0 and entry:
        reasons.extend(plan_notes)
    if metrics["current_week"] is None:
        reasons.append(f"Нет числовых продаж в FACT за контрольную неделю W{control.isocalendar().week:02d}.")
    if entry and entry <= control and metrics["season_fact"] is None and not critical_issues:
        missing = []
        for monday in planning.days(entry - timedelta(days=entry.weekday()), control):
            if (
                monday.weekday()
                or monday + timedelta(days=6) == control
                or fact["weekly"].get(monday) is not None
            ):
                continue
            active = planning.days(max(monday, entry), monday + timedelta(days=6))
            if any(fact["daily"].get(day) is None for day in active):
                missing.append(monday.strftime("%d.%m.%Y"))
        if missing:
            reasons.append("Пропуски FACT за активные недели с понедельника: " + ", ".join(missing) + ".")
    minimum, _ = observation_minimum(metrics, plan)
    if metrics["age"] is not None and metrics["age"] < minimum:
        reasons.append(f"Дней наблюдения: {metrics['age']}, требуется минимум {minimum}.")
    if entry and plan and metrics["deadline"] is None:
        reasons.append("По актуальному плану не определён индивидуальный конец окна реализации.")
    if metrics["pace"] is None:
        reasons.append("Нет четырёх числовых значений продаж завершённых недель для устойчивого темпа.")
    if metrics["plan_units"] == 0:
        reasons.append("Накопительный PLAN на конец WNN равен нулю.")
    return reasons


def status(metrics, operations, plan, critical):
    execution = metrics["execution"]
    fact, target = metrics["season_fact"], metrics["season_plan"]
    projected, pace_ratio = metrics["forecast"], metrics["pace_ratio"]
    forecast_ok = projected is not None and target is not None and projected >= target
    fulfilled = fact is not None and target is not None and fact >= target
    minimum, mature_at = observation_minimum(metrics, plan)
    mature = (metrics.get("age") or 0) >= mature_at
    hit = (
        mature
        and execution is not None
        and execution >= 1.15
        and forecast_ok
        and (fulfilled or pace_ratio is not None and pace_ratio >= 1)
        and metrics.get("avg2") is not None
        and metrics.get("avg4") is not None
        and min(metrics["avg2"], metrics["avg4"]) > 0
    )
    if critical or fact is None or target is None or metrics.get("age") is None:
        return "НЕДОСТАТОЧНО ДАННЫХ"
    if hit:
        return "ХИТ"
    if fulfilled:
        return "В ПЛАНЕ"
    if execution is None or metrics["age"] < minimum or projected is None:
        return "НЕДОСТАТОЧНО ДАННЫХ"
    if forecast_ok and (execution >= 0.85 or (pace_ratio is not None and pace_ratio >= 1)):
        return "В ПЛАНЕ"
    supply_problem = operations.get("sizes_ok") is not True or operations.get("representation_ok") is not True
    if (
        mature
        and execution < 0.7
        and not forecast_ok
        and pace_ratio is not None
        and pace_ratio < 1
        and not supply_problem
    ):
        return "АУТСАЙДЕР"
    return "РИСК"
