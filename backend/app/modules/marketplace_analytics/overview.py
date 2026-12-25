from collections import defaultdict
from decimal import Decimal, localcontext

from .domain import Window, decimal
from .finance import (
    FINANCIAL_AREAS,
    PROFIT_AREAS,
    comparable_coverage,
    finance_kinds,
    report_finance,
    sufficient_coverage,
)
from .queries import MARKETS, ORDER_SOURCES, covered, metrics, source_in_market

KEYS = ("order_amount", "order_units", "net_sales", "net_units", "cost", "mup", "profit", "ros")
ORDER_KEYS = KEYS[:2]
FINANCE_KEYS = KEYS[2:]
PLATFORMS = ("wb", "ozon", "yandex", "lamoda")
CATEGORY = "CASE WHEN item='' OR category IN ('','<>') THEN '' ELSE category END"


def selected_areas(market):
    return [key for key in FINANCIAL_AREAS if not market or key == market or (
        market == "lamoda" and key.startswith("lamoda-")
    )]


def area_key(row):
    return f"lamoda-{row['model'].lower()}" if row["market"] == "lamoda" else row["market"]


def total(values):
    known = [decimal(value) for value in values if value is not None]
    with localcontext(prec=48):
        return sum(known, Decimal(0)) if known else None


def metric_value(key, value):
    if value is None:
        return None
    return int(value) if key in {"order_units", "net_units"} else format(decimal(value), "f")


def status(areas, included, complete, reasons=(), *, comparable=None):
    return {"areas": list(areas), "included": list(included), "complete": list(complete), "reasons": list(reasons),
            "comparable": list(complete if comparable is None else comparable)}


def quality(state):
    if not state["included"]:
        return ["unavailable"]
    flags = []
    basis = state.get("basis", {})
    if "operational" in basis.values():
        flags.append("operational")
    if (state["areas"] != state["included"] or any(k.startswith("lamoda-") for k in basis)
            or any(k not in state["complete"] and basis.get(k) != "operational" for k in state["included"])
            or (state.get("cost_coverage", {}).get("line_coverage") or 100) < 100):
        flags.append("partial")
    return flags or ["confirmed"]


def area_period(db, filters, span, coverage, market, legacy):
    scoped = filters.model_copy(update={"market": market})
    order = metrics(db, scoped, span, coverage, legacy_ozon_orders=legacy)
    finance = report_finance(db, scoped, span, include_details=False)
    return period_values(market, finance, order, scoped.shop)


def period_values(market, finance, order=None, shop=""):
    result = {**(order or {}), **{key: finance[key] for key in FINANCE_KEYS}, "net_units": finance["net_market_units"]}
    evaluated = finance.get("evaluated")
    partial_keys = set()
    for key in ("cost", "mup", "profit", "ros"):
        if result[key] is None and evaluated and evaluated.get(key) is not None:
            result[key] = evaluated[key]
            partial_keys.add(key)
    result["finance_basis"] = finance["basis"]
    result["operational_lamoda"] = finance["operational_lamoda"]
    result["costed_subset"] = evaluated
    result["costed_total_lines"] = finance["goods_lines"] if finance["net_sales"] is not None else 0
    states = {}
    for key, completeness in (("order_amount", "money_complete"), ("order_units", "units_complete")):
        if order is None:
            continue
        known = result[key] is not None
        complete = order[completeness]
        reason = (f"Рублевая цена подтверждена для {order['priced_lines']} из {order['lines']} строк."
                  if key == "order_amount" else f"Количество подтверждено для {order['sized_lines']} из {order['lines']} строк.")
        reasons = [] if complete else [reason] if order["coverage"] == order["expected"] and not shop else ["Неполное покрытие источников заказов или выбранного магазина."]
        ruble_scope = key == "order_amount" and known and not order["missing_amount"] and order["coverage"] == order["expected"] and not shop
        if ruble_scope and not complete:
            reasons.append("Заказы в других валютах исключены из рублевой суммы и ее динамики.")
        states[key] = status([market], [market] if known else [], [market] if complete else [], reasons,
                             comparable=[market] if complete or ruble_scope else [])
    for key in FINANCE_KEYS:
        known = result[key] is not None
        partial = key in partial_keys
        operational = finance["basis"] == "operational"
        reasons = [] if known and not partial and not operational else list(finance["reasons"])
        if partial and key in {"profit", "ros"}:
            reasons.append("Оцененная реализация и себестоимость; все сверенные расходы площадки учтены полностью.")
        if key not in {"profit", "ros"}:
            reasons = [reason for reason in reasons if not reason.startswith(("Итог расходов", "Общие расходы площадки"))]
        if key in {"net_sales", "net_units"}:
            reasons = [reason for reason in reasons if not reason.startswith("Себестоимость")]
        if not known and key == "net_units":
            reasons.append("Количество реализованных и возвращенных единиц не подтверждено.")
        if not known and key in {"mup", "ros"}:
            denominator = (evaluated or finance)["cost" if key == "mup" else "net_sales"]
            if denominator is not None and denominator <= 0:
                reasons.append("Знаменатель коэффициента равен нулю или отрицателен.")
        if not known and not reasons:
            reasons = ["Недостаточно данных для расчета показателя."]
        states[key] = status([market], [market] if known else [], [market] if known and not partial and not operational else [], reasons,
                             comparable=[market] if known and (not partial or sufficient_coverage(evaluated)) else [])
        states[key]["basis"] = {market: finance["basis"]}
        if evaluated and key in {"cost", "mup", "profit", "ros"} and known:
            states[key]["cost_coverage"] = {name: evaluated[name] for name in ("lines", "total_lines", "amount", "total_amount", "line_coverage", "amount_coverage")}
    counts = finance["operation_counts"]
    for key, state in states.items():
        if key in ORDER_KEYS:
            source = order["lines"]
            used = order["priced_lines" if key == "order_amount" else "sized_lines"]
        elif key in ("net_sales", "net_units"):
            source = counts["all"]
            used = counts["priced_rub" if key == "net_sales" else "sized"]
        else:
            source, used = counts["rub"], finance["valued_lines"]
        used = used if result[key] is not None else 0
        state["operations"] = {"total": source, "included": used, "excluded": source - used}
        result[key] = metric_value(key, result[key])
        state["quality"] = quality(state)
    result["metric_status"] = states
    return result


def combine(areas, values, *, base=None, keys=KEYS):
    result = dict(base or {})
    states = {}
    for key in keys:
        eligible = [area for area in areas if key not in {"profit", "ros"} or area in PROFIT_AREAS]
        included = [area for area in eligible if values[area][key] is not None]
        if key in {"mup", "ros"}:
            # A loss or a return-only slice still contributes to the combined numerator and denominator.
            required = "cost" if key == "mup" else "profit"
            included = [area for area in eligible if values[area][required] is not None and values[area]["net_sales"] is not None]
        # For ratios the contribution can be valid even if the local denominator is non-positive.
        source_key = {"mup": "cost", "ros": "profit"}.get(key, key)
        contributors = [values[area]["metric_status"][source_key] for area in included]
        complete = [area for area in included if area in values[area]["metric_status"][source_key]["complete"]]
        comparable = [area for area in included if area in values[area]["metric_status"][source_key]["comparable"]]
        if key in {"mup", "ros"}:
            def assessed_sales(area):
                subset = values[area].get("costed_subset")
                return subset["net_sales"] if subset else values[area]["net_sales"]

            above = total(assessed_sales(area) if key == "mup" else values[area]["profit"] for area in included)
            below = total(values[area]["cost"] if key == "mup" else assessed_sales(area) for area in included)
            with localcontext(prec=48):
                result[key] = above / below * (100 if key == "ros" else 1) if below is not None and below > 0 else None
        else:
            result[key] = total(values[area][key] for area in included)
        reasons = [f"{MARKETS[area]}: {reason}" for area in areas if area not in complete
                   for reason in values[area]["metric_status"][key]["reasons"]]
        if result[key] is None:
            if key in {"mup", "ros"} and below is not None and below <= 0:
                reasons.append("Знаменатель коэффициента равен нулю или отрицателен.")
            included = complete = comparable = []
        result[key] = metric_value(key, result[key])
        states[key] = status(areas, included, complete, reasons, comparable=comparable)
        states[key]["basis"] = {area: values[area]["finance_basis"] for area in included} if key in FINANCE_KEYS else {}
        states[key]["operations"] = {
            field: sum(state["operations"][field] for state in contributors)
            for field in ("total", "included", "excluded")
        }
        if key in {"mup", "ros"}:
            states[key]["numerator"] = above
            states[key]["denominator"] = below
        if key in {"cost", "mup", "profit", "ros"}:
            subsets = [values[area]["costed_subset"] for area in included if values[area].get("costed_subset")]
            if subsets:
                lines, all_lines = (sum(row[field] for row in subsets) for field in ("lines", "total_lines"))
                amount, all_amount = (total(row[field] for row in subsets) for field in ("amount", "total_amount"))
                states[key]["cost_coverage"] = {"lines": lines, "total_lines": all_lines,
                    "line_coverage": Decimal(lines) * 100 / all_lines if all_lines else None,
                    "amount": amount, "total_amount": all_amount,
                    "amount_coverage": amount * 100 / all_amount if all_amount else None}
    for state in states.values():
        state["quality"] = quality(state)
    result["metric_status"] = states
    return result


def order_base(areas, values):
    base = {key: sum(values[area][key] for area in areas) for key in (
        "lines", "mapped", "coverage", "expected", "missing_amount", "priced_lines", "sized_lines"
    )}
    base["normalized_units"] = total(values[area]["normalized_units"] for area in areas)
    base["orders"] = sum(values[area]["orders"] for area in areas) if all(values[area]["orders"] is not None for area in areas) else None
    base["money_complete"] = all(values[area]["money_complete"] for area in areas)
    base["units_complete"] = all(values[area]["units_complete"] for area in areas)
    return base


def combined_costed_subset(areas, values):
    subsets = [values[area]["costed_subset"] for area in areas if values[area].get("costed_subset")]
    if not subsets:
        return None
    cost = total(row["cost"] for row in subsets)
    sales = total(row["net_sales"] for row in subsets)
    with localcontext(prec=48):
        return {"cost": metric_value("cost", cost), "mup": metric_value("mup", sales / cost if cost > 0 else None),
                "lines": sum(row["lines"] for row in subsets), "total_lines": sum(values[area]["costed_total_lines"] for area in areas)}


def comparison(current, previous, comparable, keys=KEYS):
    details = {}
    for key in keys:
        now, before = decimal(current[key]), decimal(previous[key])
        a, b = (value["metric_status"][key] for value in (current, previous))
        reason = ""
        if not comparable:
            reason = "Нужны непересекающиеся периоды равной длины."
        elif now is None or before is None or not a["included"]:
            reason = "Показатель недоступен в одном из периодов."
            for state, label in ((a, "текущем"), (b, "предыдущем")):
                if key in {"mup", "ros"} and any(
                    "Знаменатель коэффициента" in text for text in state.get("reasons", ())
                ):
                    base = "себестоимость" if key == "mup" else "чистые продажи"
                    reason = f"В {label} периоде {base} - ноль или отрицательное значение."
                    break
            if key in {"profit", "ros"} and any(
                "Общие расходы площадки" in message
                for state in (a, b) for message in state.get("reasons", ())
            ):
                reason = "Общие расходы площадки не распределяются по товарам и магазинам."
        elif set(a["included"]) != set(b["included"]) or a.get("basis") != b.get("basis"):
            different = set(a["included"]) ^ set(b["included"])
            if different:
                reason = "Различается состав площадок - " + ", ".join(MARKETS.get(m, m) for m in sorted(different))
            else:
                reason = "Различается база реализации - оперативная и отчетная."
        elif set(a["included"]) != set(a["comparable"]) or set(b["included"]) != set(b["comparable"]):
            causes = []
            for label, state in (("текущий", a), ("предыдущий", b)):
                missing = set(state["included"]) - set(state["comparable"])
                if missing:
                    causes.append(label + " период - " + ", ".join(MARKETS.get(m, m) for m in sorted(missing)))
            rule = "Недостаточное покрытие операций или оборота" if key in ORDER_KEYS else (
                "Покрытие операций или оборота ниже 95% либо неизвестно"
            )
            reason = rule + " (" + ", ".join(causes) + ")."
        elif not comparable_coverage(a.get("cost_coverage"), b.get("cost_coverage")):
            if b.get("operations", {}).get("total") == 0 and not before:
                reason = "В предыдущем периоде нет операций. Процент от нулевой базы не рассчитывается."
            elif a.get("operations", {}).get("total") == 0 and not now:
                reason = "В текущем периоде нет операций для сравнения покрытия."
            else:
                reason = "Для сравнения нужно покрытие операций и оборота от 95% с разницей до 5 п.п."
        absolute = relative = None
        if not reason:
            with localcontext(prec=48):
                absolute = now - before
                if key not in {"mup", "ros"} and before and not (key in {"profit", "gross_profit"} and now * before <= 0):
                    relative = absolute * 100 / abs(before)
        details[key] = {"absolute": absolute, "relative": relative, "reason": reason}
    return details


def change_fields(current, previous, comparable):
    details = comparison(current, previous, comparable)
    changes = {key: row["absolute" if key in {"mup", "ros"} else "relative"] for key, row in details.items()}
    return {"changes": changes, "comparison_details": details}


def order_groups(db, filters, span):
    where, args = filters.where(span)
    return db.execute(
        f"SELECT day,market,model,{CATEGORY} category,count(*) lines,count(units) sized,sum(units) units,"
        "count(CASE WHEN currency='RUB' THEN amount END) priced,"
        "decimal_sum(CASE WHEN currency='RUB' THEN amount END) amount FROM events "
        f"WHERE {where} AND kind='order' GROUP BY day,market,model,{CATEGORY}", args,
    ).fetchall()


def order_values(rows, area, span, coverage, filters, legacy):
    sources = ("ozon-analytics",) if legacy and area == "ozon" else tuple(
        key for key in ORDER_SOURCES if source_in_market(key, area)
    )
    full = covered(coverage, sources, span) == len(sources) * len(span.days()) and not filters.shop
    lines = sum(row["lines"] for row in rows)
    result = {}
    states = {}
    for key, field, count in (("order_amount", "amount", "priced"), ("order_units", "units", "sized")):
        value = total(row[field] for row in rows) if rows else Decimal(0) if full else None
        complete = full and sum(row[count] for row in rows) == lines
        result[key] = value
        states[key] = status([area], [area] if value is not None else [], [area] if complete else [])
    result["metric_status"] = states
    return result


def group_orders(rows, areas, span, coverage, filters, legacy):
    values = {area: order_values(rows.get(area, []), area, span, coverage, filters, legacy) for area in areas}
    result = {}
    for key in ORDER_KEYS:
        included = [area for area in areas if values[area][key] is not None]
        complete = [area for area in included if area in values[area]["metric_status"][key]["complete"]]
        result[key] = metric_value(key, total(values[area][key] for area in included))
        state = status(areas, included, complete)
        state["quality"] = quality(state)
        result.setdefault("metric_status", {})[key] = state
    return result


def platform_areas(platform, areas):
    return [area for area in areas if area == platform or (platform == "lamoda" and area.startswith("lamoda-"))]


def grouped_finance(db, filters, current, *, daily=False):
    dimension = "day" if daily else CATEGORY
    where, args = filters.where(current)
    kinds = finance_kinds(db, filters.market, current)
    result = defaultdict(dict)
    for row in db.execute(
        f"SELECT market,model,{dimension} bucket,kind,decimal_sum(CASE WHEN currency='RUB' THEN amount END) amount,sum(units) units "
        f"FROM events WHERE {where} AND kind IN (?,?) "
        f"GROUP BY market,model,{dimension},kind", (*args, *kinds),
    ):
        result[row["bucket"]][area_key(row), "report_sale" if row["kind"] == kinds[0] else "report_return"] = row
    return result


def category_values(orders, finance, areas, current, coverage, filters, legacy, period_values):
    order = group_orders(orders, areas, current, coverage, filters, legacy)
    for metric, column in (("net_sales", "amount"), ("net_units", "units")):
        available = [area for area in areas if period_values[area][metric] is not None]
        amounts = []
        for area in available:
            sale, returned = (finance.get((area, kind)) for kind in ("report_sale", "report_return"))
            sold = decimal(sale[column]) if sale else None
            refunded = decimal(returned[column]) if returned else None
            amounts.append((sold or Decimal(0)) - (refunded or Decimal(0)))
        order[metric] = metric_value(metric, total(amounts))
        complete = [area for area in available if area in period_values[area]["metric_status"][metric]["complete"]]
        state = status(areas, available, complete,
            [f"{MARKETS[area]}: {reason}" for area in available if area not in complete for reason in period_values[area]["metric_status"][metric]["reasons"]])
        state["basis"] = {area: period_values[area]["finance_basis"] for area in available}
        state["quality"] = quality(state)
        order["metric_status"][metric] = state
    return order


def period_summary(db, filters, span, coverage, legacy):
    areas = selected_areas(filters.market)
    values = {area: area_period(db, filters, span, coverage, area, legacy) for area in areas}
    if len(areas) == 1:
        return values[areas[0]]
    return combine(areas, values, base=order_base(areas, values))


def overview(db, filters, current, previous, bounds, coverage, legacy, comparable):
    areas = selected_areas(filters.market)
    platforms = {platform: platform_areas(platform, areas) for platform in PLATFORMS}
    platforms = {key: value for key, value in platforms.items() if value}
    now = {area: area_period(db, filters, current, coverage, area, legacy) for area in areas}
    before = {area: area_period(db, filters, previous, coverage, area, legacy) for area in areas}

    def summary(values, keys):
        if len(keys) == 1:
            return values[keys[0]]
        return combine(keys, values, base=order_base(keys, values))

    current_metrics = summary(now, areas)
    previous_metrics = summary(before, areas)
    current_metrics = {**current_metrics, "costed_subset": combined_costed_subset(areas, now)}
    previous_metrics = {**previous_metrics, "costed_subset": combined_costed_subset(areas, before)}
    market_rows = []
    for market, keys in {**platforms, **{area: [area] for area in areas if area.startswith("lamoda-")}}.items():
        a, b = (now[keys[0]], before[keys[0]]) if market in areas else (
            summary(now, keys), summary(before, keys)
        )
        delta = change_fields(a, b, comparable)
        market_rows.append({"market": market, "title": MARKETS[market], "current": a, "previous": b,
                            **delta, "change": delta["changes"]["order_units"]})

    timeline = Window(min(current.start, previous.start), max(current.end, previous.end)) if filters.product else current
    by_day, by_category = defaultdict(lambda: defaultdict(list)), defaultdict(lambda: defaultdict(list))
    scopes = [filters] if filters.market else [filters.model_copy(update={"market": key}) for key in platforms]
    for scoped in scopes:
        for row in order_groups(db, scoped, timeline):
            area = area_key(row)
            by_day[row["day"]][area].append(row)
            if current.start.isoformat() <= row["day"] <= current.end.isoformat():
                by_category[row["category"]][area].append(row)
    by_sale_day = defaultdict(dict)
    for area in areas:
        if now[area]["net_sales"] is not None or now[area]["net_units"] is not None:
            scoped = filters.model_copy(update={"market": area})
            for stamp, values in grouped_finance(db, scoped, current, daily=True).items():
                by_sale_day[stamp].update(values)
    series = []
    for day in timeline.days():
        if filters.product and not (current.start <= day <= current.end or previous.start <= day <= previous.end):
            continue
        selected = by_day[day.isoformat()]
        span = Window(day, day)
        def daily_values(keys, stamp=day, orders=selected, window=span):
            if current.start <= stamp <= current.end:
                return category_values(orders, by_sale_day[stamp.isoformat()], keys, window, coverage, filters, legacy, now)
            return group_orders(orders, keys, window, coverage, filters, legacy)

        series.append({"day": day.isoformat(), **daily_values(areas),
                       "markets": {key: daily_values(keys) for key, keys in platforms.items()}})

    finances = defaultdict(dict)
    for area in areas:
        if now[area]["net_sales"] is not None or now[area]["net_units"] is not None:
            for category, values in grouped_finance(db, filters.model_copy(update={"market": area}), current).items():
                finances[category].update(values)
    categories = []
    for category in sorted(by_category.keys() | finances.keys()):
        orders, finance = by_category.get(category, {}), finances.get(category, {})
        values = category_values(orders, finance, areas, current, coverage, filters, legacy, now)
        categories.append({"category": category or "Без категории", "has_orders": bool(orders), **values,
                           "units": values["order_units"], "amount": values["order_amount"],
                           "markets": {key: category_values(orders, finance, keys, current, coverage, filters, legacy, now)
                                       for key, keys in platforms.items()}})
    return {"current": current_metrics, "previous": previous_metrics,
            **change_fields(current_metrics, previous_metrics, comparable), "markets": market_rows,
            "categories": categories, "series": series}
