from decimal import Decimal

from .importers import season_start
from .metrics import calculate, ratio

METHOD = [
    "GMROI - накопленная валовая прибыль / простое среднее исторических запасов от нулевой точки. Показатель не годовой.",
    "Выручка учитывается с НДС. Валовая прибыль - выручка минус плановая себестоимость. Вознаграждение комиссионеров не вычитается.",
    "Реализация - накопленная плановая себестоимость продаж / стоимость закупки. Доля остатка - стоимость запаса / стоимость закупки.",
    "При сравнении используются одинаковые полные 30-дневные точки внутри одного типа сезона. Неполный шаг входит в итог.",
]
LIMITS = [
    "Нормативы GMROI отсутствуют. Единый GMROI по разным коллекциям не рассчитывается.",
    "Закупка учитывает весь период до даты расчёта, включая приобретения после окончания сезона. Завершённая коллекция может измениться при обновлении.",
    "Плановая себестоимость и её временные границы взяты из 1С. Неизвестная себестоимость не оценивается, а отражается как предупреждение.",
    "Отчёты комиссионеров отражаются на конец календарного месяца. Выручка может поступать крупной суммой в одном интервале, а отчёт за прошлый месяц - отсутствовать в начале нового. При необходимости повторите расчёт после 10-15 числа.",
    "Закупка по товарным группам и распределение запасов по каналам отсутствуют. GMROI по каналам не определяется.",
]
COMPARISON_FIELDS = ("gmroi", "profit", "revenue", "inventory", "average_inventory", "margin", "realization")


def sort_key(item):
    data = item.data
    return data.year, data.season_end, str(data.id)


def defaults(items):
    ordered = sorted(items, key=sort_key, reverse=True)
    current = [
        item
        for item in ordered
        if not item.data.finished and season_start(item.data) <= item.data.calculated.date()
    ]
    if current:
        first = current[0]
    else:
        first = next((item for item in ordered if item.data.status == "Готово"), None)
    if first is None:
        return []
    previous = [
        item
        for item in ordered
        if item.data.kind == first.data.kind and item.data.finished and item.data.year < first.data.year
    ]
    return [str(item.data.id) for item in [first, *previous[:2]]]


def warning_lines(data):
    warnings = [line.replace("—", "-").replace("–", "-") for line in data.diagnostics.warnings]
    d = data.diagnostics
    if any(
        (data.purchase.missing_positions, d.missing_movements, d.missing_stock_positions, d.missing_sale_rows)
    ):
        warnings.append(
            f"Отсутствует себестоимость: закупка - {data.purchase.missing_positions} поз.; "
            f"движения - {d.missing_movements} строк; запас по всем точкам - {d.missing_stock_positions} поз.; "
            f"продажи - {d.missing_sale_rows} исходных строк."
        )
    if d.unknown_channel_rows:
        warnings.append(f"Неопределённый канал (9): {d.unknown_channel_rows} строк. Суммы учтены в итогах.")
    if data.stocks:
        initial = sum(
            row.warehouse_cost + row.consignment_cost for row in data.stocks if row.date == data.start
        )
        threshold = data.purchase.threshold
        if abs(initial - threshold) > abs(threshold) * Decimal("0.02"):
            warnings.append(
                "Историческая оценка запаса в нулевой точке отличается от фиксированного порога более чем на 2%."
            )
    return list(dict.fromkeys(warnings))


def fmt(value, scale=1, suffix=""):
    if value is None:
        return "-"
    integer, fraction = f"{value * scale:,.2f}".split(".")
    fraction = fraction.rstrip("0")
    return integer.replace(",", " ") + ("," + fraction if fraction else "") + suffix


def comparison(rows):
    result = {}
    for kind in ("A", "S"):
        collections = [row for row in rows if row["metadata"]["kind"] == kind]
        days = {}
        for row in collections:
            for point in row["points"]:
                if point["step"] and not point["partial"]:
                    days.setdefault(point["days"], {})[row["metadata"]["id"]] = {
                        field: point[field] for field in COMPARISON_FIELDS
                    }
        result[kind] = [{"days": day, "values": days[day]} for day in sorted(days)]
    return result


def conclusions(rows):
    output = []
    ready = [row for row in rows if row["summary"].get("gmroi") is not None]
    for kind in ("A", "S"):
        comparable = [row for row in ready if row["metadata"]["kind"] == kind]
        if len(comparable) < 2:
            continue
        full = [
            {p["days"]: p for p in row["points"] if p["step"] and not p["partial"] and p["gmroi"] is not None}
            for row in comparable
        ]
        days = set.intersection(*(set(points) for points in full))
        if days:
            day = max(days)
            values = [
                f"{row['metadata']['name']} - GMROI {fmt(points[day]['gmroi'])}, "
                f"прибыль {fmt(points[day]['profit'], suffix=' руб.')}, запас средний "
                f"{fmt(points[day]['average_inventory'], suffix=' руб.')}"
                for row, points in zip(comparable, full, strict=True)
            ]
            output.append(f"Сопоставимый полный шаг {day} дней: " + "; ".join(values) + ".")
            base = full[1][day]["gmroi"]
            delta = ratio(full[0][day]["gmroi"] - base, base)
            if delta is not None:
                output[-1] += (
                    f" На том же шаге изменение GMROI {comparable[0]['metadata']['name']} к "
                    f"{comparable[1]['metadata']['name']} - {fmt(delta, 100, ' %')}."
                )
    if ready:
        latest = ready[0]
        summary = latest["summary"]
        name = latest["metadata"]["name"]
        previous = latest["points"][-2]
        development = ""
        if previous["gmroi"] is not None:
            development = (
                f"{name}: на {'неполном' if summary['partial'] else 'последнем'} шаге GMROI "
                f"изменился с {fmt(previous['gmroi'])} до {fmt(summary['gmroi'])}. "
                f"Изменение накопленной прибыли - {fmt(summary['profit'] - previous['profit'])} руб., "
                f"среднего запаса - {fmt(summary['average_inventory'] - previous['average_inventory'])} руб. "
            )
        output.append(
            f"{development}{name}: накопленная маржинальность {fmt(summary['margin'], 100, ' %')}, "
            f"маржинальность последнего интервала {fmt(summary['interval']['margin'], 100, ' %')}."
        )
        if latest["channels"]["total"]:
            lead = max(latest["channels"]["total"], key=lambda row: row["revenue"])
            groups = [(group, points[-1]["revenue"]) for group, points in latest["groups"].items() if points]
            best = max(groups, key=lambda item: item[1])
            output.append(
                f"{name}: наибольшая выручка в группе «{best[0]}» ({fmt(best[1])} руб.) и канале "
                f"«{lead['name']}» (доля выручки {fmt(lead['share'], 100, ' %')})."
            )
    finished = [r for r in ready if r["metadata"]["finished"]]
    if finished:
        values = [
            f"{r['metadata']['name']} - {fmt(r['summary']['inventory'])} руб. "
            f"({fmt(r['summary']['remaining'], 100, ' %')}) за {r['summary']['days']} дней"
            for r in finished
        ]
        output.append(
            "Фактический остаток завершённых коллекций при разной длительности расчёта: "
            + "; ".join(values)
            + "."
        )
    affected = [row["metadata"]["name"] for row in rows if row["warnings"]]
    quality = (
        ["Предупреждения качества источников: " + ", ".join(affected) + ". Подробности приведены отдельно."]
        if affected
        else []
    )
    return output[: 6 - len(quality)] + quality


def analyze(items):
    rows = []
    for item in sorted(items, key=sort_key, reverse=True):
        data = item.data
        points, groups, channels = calculate(data)
        rows.append(
            {
                "metadata": item.metadata(),
                "purchase": data.purchase.model_dump(),
                "summary": points[-1]
                if points
                else dict.fromkeys(
                    (
                        "date",
                        "days",
                        "gmroi",
                        "units",
                        "revenue",
                        "cost",
                        "profit",
                        "margin",
                        "inventory",
                        "inventory_units",
                        "average_inventory",
                        "realization",
                        "remaining",
                    )
                ),
                "points": points,
                "groups": groups,
                "channels": channels,
                "warnings": warning_lines(data),
                "diagnostics": data.diagnostics.model_dump(exclude={"warnings"}),
            }
        )
    slices = {row["metadata"]["calculated"] for row in rows}
    return {
        "collections": rows,
        "versions": {row["metadata"]["id"]: row["metadata"]["version"] for row in rows},
        "comparison": comparison(rows),
        "conclusions": conclusions(rows),
        "method": METHOD,
        "limits": LIMITS,
        "warnings": ["Выбранные коллекции рассчитаны на разные даты. Срез неоднороден."]
        if len(slices) > 1
        else [],
    }
