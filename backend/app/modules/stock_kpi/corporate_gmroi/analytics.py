"""Deterministic commentary derived from the same windows as the reports."""

from decimal import ROUND_HALF_UP, Decimal

from .importers import diagnostics
from .metrics import delta, factors, pace, ratio, series

METHOD = [
    "GMROI = валовая прибыль за скользящие 12 месяцев / средний товарный запас.",
    "Расчётная дата - первое число месяца. Продажи берутся до неё, среднее значение запаса - по 13 равновесным остаткам с обеими крайними датами.",
    "Валовая прибыль = выручка с НДС минус плановая себестоимость. Вознаграждение комиссионеров не вычитается.",
    "Запас включает склады без франчайзи и товар у внешних комиссионеров. Продажи комиссионеров учитываются по их отчётам. Внутренние обороты исключены.",
    "Возвраты и корректировки уже учтены в продажах. В детализации возвраты без НДС относятся к документам возврата от клиентов.",
    "Цель источника относится к методике с выручкой с НДС. Сравнение товарных групп с ней - ориентир компании.",
]
LIMITS = [
    "Отсутствующая плановая себестоимость может завышать GMROI. История пересчитывается при обновлении выгрузки после изменений в 1С.",
    "При выручке с НДС и плановой себестоимости, которая может учитываться без НДС, GMROI выше сопоставимого расчёта с выручкой без НДС. Налоговый состав себестоимости выгрузкой не подтверждён.",
    "GMROI по каналам не определяется: в 1С нет распределения среднего запаса между каналами.",
    "Условная дата достижения цели - линейная экстраполяция наблюдаемого темпа; результат зависит от сохранения этого темпа.",
]


def fmt(value, digits=2, *, signed=False):
    if value is None:
        return "-"
    amount = Decimal(value).quantize(Decimal(1).scaleb(-digits), rounding=ROUND_HALF_UP)
    return f"{amount:{'+' if signed else ''},.{digits}f}".replace(",", " ").replace(".", ",")


def money(value):
    return fmt(value / Decimal(1_000_000)) + " млн руб." if value is not None else "-"


def percent(value):
    return fmt(value * 100) + "%" if value is not None else "-"


def quality(data, sales, stocks):
    quality = diagnostics(sales, stocks)
    net_share = ratio(quality["missing_net_revenue"], sum(row.net_revenue for row in sales))
    quality["missing_net_share"] = net_share
    quality["above_reference"] = net_share is not None and net_share > Decimal("0.005")
    notes = []
    if any(
        quality[field]
        for field in ("missing_rows", "missing_quantity", "missing_net_revenue", "missing_revenue")
    ):
        reference = "доля превышает ориентир 0,5%" if quality["above_reference"] else "ориентир 0,5%"
        notes.append(
            f"Продажи без плановой себестоимости: {fmt(quality['missing_rows'], 0)} позиций в "
            f"{quality['missing_sales_months']} мес., {fmt(quality['missing_quantity'], 0)} ед., "
            f"{money(quality['missing_net_revenue'])} без НДС ({percent(net_share)} выручки без НДС, {reference}); "
            f"выручка с НДС {money(quality['missing_revenue'])}"
        )
    if any(quality[field] for field in ("missing_positions", "warehouse_missing", "consignment_missing")):
        notes.append(
            f"Запасы без себестоимости: {fmt(quality['missing_positions'], 0)} позиций по "
            f"{quality['missing_stock_dates']} датам, на складах {fmt(quality['warehouse_missing'], 0)} ед., "
            f"у комиссионеров {fmt(quality['consignment_missing'], 0)} ед."
        )
    if quality["unknown_rows"]:
        notes.append(f"Канал 9: {quality['unknown_rows']} строк учтены отдельно и входят в продажи компании")
    if data.exported.day <= 7:
        notes.append(
            "Предыдущий месяц может быть ещё не полностью закрыт в 1С, возможны поздние отчёты комиссионеров"
        )
    return quality, notes


def sensitivities(latest):
    current = latest["company"]
    revenue, stock, profit = current["revenue"], current["average_inventory"], current["profit"]
    items = []
    if stock > 0 and revenue > 0:
        extra = revenue * Decimal("0.01")
        items.append(
            f"При росте маржинальности на 1 п. п. выручка и запас неизменны: "
            f"прибыль {money(extra)} дополнительно, прирост GMROI {fmt(extra / stock)}."
        )
    if stock > 0 and profit > 0:
        group = max(latest["groups"], key=lambda row: row["average_inventory"])
        reduction = group["average_inventory"] * Decimal("0.01")
        if 0 < reduction < stock:
            change = profit / (stock - reduction) - current["gmroi"]
            items.append(
                f"Если средний запас группы «{group['name']}» снизится на 1% ({money(reduction)}) "
                f"при той же прибыли, GMROI вырастет на {fmt(change)}."
            )
    return items


def conclusions(points, target, changes, decomposition, speed, warnings):
    first, latest = points[0], points[-1]
    current, goal = latest["company"], latest["goal"]
    attained = sum(item["goal"]["achieved"] is True for item in points)
    gmroi = fmt(current["gmroi"])
    head = (
        f"На {latest['date']:%d.%m.%Y} GMROI {gmroi} при цели {fmt(target)}. "
        f"Отклонение {fmt(goal['deviation'], signed=True)}. Цель достигнута на {attained} из {len(points)} дат."
    )
    if changes["gmroi"]["absolute"] is not None:
        head += f" Изменение с первой даты {fmt(changes['gmroi']['absolute'], signed=True)}."
    result = [head]
    if decomposition:
        result.append(
            f"Вклад прибыли в изменение GMROI {fmt(decomposition['profit'], signed=True)}, "
            f"вклад среднего запаса {fmt(decomposition['inventory'], signed=True)}."
        )
    result.append(
        f"Валовая прибыль {money(current['profit'])}, маржинальность {percent(current['margin'])}. "
        + (
            f"Прибыль изменилась на {percent(changes['profit']['relative'])}, маржа - на "
            f"{fmt(changes['margin']['absolute'] * 100, signed=True)} п. п."
            if changes["margin"]["absolute"] is not None
            else ""
        )
    )
    result.append(
        f"Средний запас {money(current['average_inventory'])}, фактический {money(current['inventory'])}."
        + (
            f" Изменение среднего запаса {percent(changes['average_inventory']['relative'])}."
            if changes["average_inventory"]["relative"] is not None
            else ""
        )
    )
    result.append(
        "Эффективность групп: "
        + "; ".join(
            f"{row['name']} - GMROI {fmt(row['gmroi'])}, доли в прибыли и среднем запасе "
            f"{percent(row['profit_share'])} и {percent(row['inventory_share'])}"
            for row in latest["groups"]
        )
        + "."
    )
    if speed["monthly"] is not None:
        line = f"Средний месячный темп GMROI {fmt(speed['monthly'], signed=True)}."
        if speed["estimated_date"]:
            line += f" При его сохранении условная дата достижения цели {speed['estimated_date']:%m.%Y} (линейная экстраполяция)."
        elif speed["monthly"] <= 0 and not goal["achieved"]:
            line += " При сохранении наблюдаемого темпа цель не достигается."
        result.append(line)
    if goal["profit_shortfall"] is not None:
        result.append(
            f"При неизменном среднем запасе недостаток прибыли {money(goal['profit_shortfall'])}. "
            f"При неизменной прибыли избыток среднего запаса {money(goal['inventory_excess'])}."
            + (
                " Сценарий снижения запаса неприменим при неположительной прибыли."
                if goal["inventory_excess"] is None
                else ""
            )
        )
    if latest["channels"]:
        result.append(
            "Каналы продаж: "
            + "; ".join(
                f"{row['name']} - маржинальность {percent(row['margin'])}, доля выручки "
                f"{percent(row['revenue_share'])}"
                for row in latest["channels"]
            )
            + "."
        )
    if len(points) > 1:
        early = {row["date"]: row["profit"] for row in first["months"]}
        recent = {row["date"]: row["profit"] for row in latest["months"]}
        old_stock = {row["date"]: row["cost"] for row in first["stocks"]}
        new_stock = {row["date"]: row["cost"] for row in latest["stocks"]}
        stock_change = (
            sum(new_stock[day] for day in new_stock.keys() - old_stock.keys())
            - sum(old_stock[day] for day in old_stock.keys() - new_stock.keys())
        ) / Decimal(13)
        result.append(
            f"Вошедшие в последнее окно месяцы дали "
            f"{money(sum(recent[day] for day in recent.keys() - early.keys()))} валовой прибыли, "
            f"выбывшие из первого окна - {money(sum(early[day] for day in early.keys() - recent.keys()))}. "
            f"Замена исторических остатков изменила средний запас на {money(stock_change)}."
        )
    if warnings:
        result.append("Предупреждения качества источников: " + "; ".join(warnings) + ".")
    return [line.strip() for line in result]


def analyze(source, first, last):
    data = source.data
    points, sales, stocks = series(data, first, last)
    initial, latest = points[0], points[-1]
    changes = {
        key: delta(initial["company"][key], latest["company"][key]) if first != last else delta(None, None)
        for key in ("gmroi", "profit", "revenue", "average_inventory", "margin")
    }
    decomposition = factors(initial, latest)
    speed = pace(initial, latest, data.target)
    checks, warnings = quality(data, sales, stocks)
    return {
        "source": source.metadata(),
        "period": {"first": first, "last": last},
        "points": points,
        "changes": changes,
        "factors": decomposition,
        "pace": speed,
        "diagnostics": checks,
        "source_diagnostics": data.diagnostics.model_dump(),
        "warnings": warnings,
        "conclusions": conclusions(points, data.target, changes, decomposition, speed, warnings),
        "sensitivities": sensitivities(latest),
        "method": METHOD,
        "limits": LIMITS,
    }
