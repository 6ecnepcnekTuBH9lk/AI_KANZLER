from collections import defaultdict

from .importers import Season
from .metrics import ZERO, Delivery, calculate, combine, ratio

KINDS = {"seasonal": "Сезонные", "nos": "NOS"}
METHOD = (
    (
        "GMROI - накопленная валовая прибыль / простое среднее запасов от нулевой точки. "
        "Коэффициент не приводится к году. Итог группы - отношение сумм."
    ),
    "Сезонная поставка - заказ поставщику без NOS. Поставка NOS - отдельное приобретение постоянного ассортимента.",
    (
        "Распределение продаж и остатков по FIFO выполняет 1С. Выручка с НДС, себестоимость плановая, "
        "вознаграждение комиссионеров не вычитается. Суммы указаны в тыс. руб."
    ),
    (
        "Полный горизонт включает только поставки с фактической точкой на 30, 60, 90 и далее дней. "
        "Неполная точка учитывается в итоговом GMROI."
    ),
)
LIMITS = (
    (
        "Выгрузка не содержит точного дня первой продажи NOS и независимого GMROI коллекции. "
        "Для NOS доступен только первый расчётный интервал с положительными продажами."
    ),
    "Даты показывают актуальность файла. Наличие файла не подтверждает участие сезона в регламентной выгрузке.",
    (
        "Последний месяц может быть неполным из-за отчётности комиссионеров. Первая точка может предшествовать "
        "оприходованию на склад. Плановая стоимость зависит от даты точки."
    ),
)


def warnings(delivery: Delivery):
    last = delivery.last
    raw = last.raw
    kind = "nos" if raw.nos else "seasonal"
    checks = [
        (
            raw.received != raw.quantity,
            "receipt_mismatch",
            "Накопленные поступления расходятся с объёмом поставки.",
        ),
        (raw.suppliers_per_key > 1, "supplier_conflict", "Источник указал несколько поставщиков по ключу."),
        (
            last.totals.average_inventory == 0,
            "zero_average",
            "Средняя стоимость запаса равна нулю, GMROI не определён.",
        ),
        (last.totals.sold > raw.quantity, "oversold", "Накопленные продажи превышают объём поставки."),
    ]
    result = [
        {
            "code": code,
            "message": message,
            "delivery_id": delivery.id,
            "number": raw.number,
            "kind": kind,
            "step": None,
        }
        for condition, code, message in checks
        if condition
    ]
    for point in delivery.points:
        row = point.raw
        for condition, code, message in (
            (
                row.units > 0 and row.inventory == 0,
                "stock_without_cost",
                "Положительный запас с нулевой стоимостью.",
            ),
            (row.sold < 0, "negative_sales", "Отрицательное количество продаж за шаг."),
            (row.revenue < 0, "negative_revenue", "Отрицательная выручка за шаг."),
            (row.cost < 0, "negative_cost", "Отрицательная себестоимость за шаг."),
        ):
            if condition:
                result.append(
                    {
                        "code": code,
                        "message": message,
                        "delivery_id": delivery.id,
                        "number": raw.number,
                        "kind": kind,
                        "step": row.step,
                    }
                )
    return result


def aggregate(deliveries):
    return {
        **combine([delivery.last.totals for delivery in deliveries]).summary(),
        "deliveries": len(deliveries),
        "suppliers": len({delivery.last.raw.supplier_code for delivery in deliveries}),
    }


def dynamics(groups):
    buckets = defaultdict(list)
    for kind, deliveries in groups.items():
        for delivery in deliveries:
            for day, point in delivery.horizons().items():
                buckets[kind, day].append(point)
    return [
        {
            "kind": kind,
            "days": day,
            "deliveries": len(points),
            **combine([point.totals for point in points]).summary(),
            "interval_margin": ratio(
                sum((point.raw.revenue - point.raw.cost for point in points), ZERO),
                sum((point.raw.revenue for point in points), ZERO),
            ),
        }
        for (kind, day), points in sorted(buckets.items(), key=lambda item: (item[0][1], item[0][0]))
    ]


def _format(value, digits=2):
    if value is None:
        return "-"
    return f"{value:,.{digits}f}".replace(",", " ").replace(".", ",")


def delivery_count(count):
    if 11 <= count % 100 <= 14:
        return f"{count} поставок"
    last_digit = count % 10
    form = "поставка" if last_digit == 1 else "поставки" if 2 <= last_digit <= 4 else "поставок"
    return f"{count} {form}"


def quality_conclusion(quality, source_issues):
    statements = []
    for issue in quality:
        location = f"Поставка {issue['number']} ({KINDS[issue['kind']]})"
        if issue["step"] is not None:
            location += f", шаг {issue['step']}"
        statements.append(f"{location}: {issue['message']}")
    statements.extend(f"Источник {issue['file']}: {issue['message']}" for issue in source_issues)
    unique = list(dict.fromkeys(statements))
    if unique:
        return " ".join([f"Зафиксировано предупреждений качества данных - {len(unique)}.", *unique])
    return None


def conclusions(groups, summaries, suppliers, trend, quality, source_issues, *, compact_numbers=False):
    def number(value, digits=2):
        result = _format(value, 2 if compact_numbers else digits)
        return result.rstrip("0").rstrip(",") if compact_numbers and "," in result else result

    def percentage(value):
        return "-" if compact_numbers and value is None else f"{number(value)} %"

    output = []
    for kind, deliveries in groups.items():
        label = KINDS[kind]
        summary = summaries[kind]
        output.append(
            f"{label} - GMROI {number(summary['gmroi'])}, остаток {number(summary['units'], 0)} ед. "
            f"на {number(summary['inventory'])} тыс. руб. Продано {number(summary['sold'], 0)} ед."
        )
        if kind == "nos" and deliveries:
            with_sales = sum(any(point.raw.sold > 0 for point in delivery.points) for delivery in deliveries)
            realized = ratio(summary["sold"] * 100, summary["received"])
            output.append(
                f"NOS - реализация {percentage(realized)}. С положительными продажами - "
                f"{delivery_count(with_sales)}. Всего - {delivery_count(len(deliveries))}."
            )
        ranked = [row for row in (delivery.summary() for delivery in deliveries) if row["gmroi"] is not None]
        if ranked:
            high, low = max(ranked, key=lambda row: row["gmroi"]), min(ranked, key=lambda row: row["gmroi"])
            output.append(
                f"{label} - максимальный GMROI {number(high['gmroi'])} ({high['number']}), "
                f"минимальный {number(low['gmroi'])} ({low['number']})."
            )
        leaders = [item for item in suppliers if item["kind"] == kind]
        if leaders:
            leader = leaders[0]
            top = max(delivery.last.totals.average_inventory for delivery in deliveries)
            concentration = ratio(top * 100, summary["average_inventory"])
            no_sales = sum(
                not any(point.raw.sold > 0 for point in delivery.points) for delivery in deliveries
            )
            output.append(
                f"{label} - наибольшая валовая прибыль у поставщика «{leader['name']}» "
                f"({number(leader['profit'])} тыс. руб.). Доля крупнейшей поставки в среднем запасе "
                f"{percentage(concentration)}. Без положительных продаж - {delivery_count(no_sales)}."
            )
        items = [item for item in trend if item["kind"] == kind]
        if items:
            first, last = items[0], items[-1]
            margins = [
                None if last[key] is None else last[key] * 100 for key in ("margin", "interval_margin")
            ]
            output.append(
                f"{label} - GMROI на {first['days']}-й день {number(first['gmroi'])} "
                f"({delivery_count(first['deliveries'])}), на {last['days']}-й день {number(last['gmroi'])} "
                f"({delivery_count(last['deliveries'])}). На последнем горизонте маржа накопленная {percentage(margins[0])}, "
                f"интервальная {percentage(margins[1])}. Состав выборки может различаться."
            )
    quality_line = quality_conclusion(quality, source_issues)
    if quality_line:
        output.append(quality_line)
    return output


def analyze(season: Season, kind="all", suppliers=(), *, source_issues=(), compact_numbers=False):
    all_deliveries = [
        calculate(index, points) for index, (_, points) in enumerate(sorted(season.deliveries.items()), 1)
    ]
    choices = {}
    groups = {key: [] for key in KINDS if kind in {"all", key}}
    by_supplier = defaultdict(list)
    for delivery in all_deliveries:
        row = delivery.last.raw
        choices[row.supplier_code] = row.supplier
        key = "nos" if row.nos else "seasonal"
        if key in groups and (not suppliers or row.supplier_code in suppliers):
            groups[key].append(delivery)
            by_supplier[key, row.supplier_code].append(delivery)
    selected = [delivery for group in groups.values() for delivery in group]
    summaries = {key: aggregate(deliveries) for key, deliveries in groups.items()}
    supplier_rows = sorted(
        [
            {
                **aggregate(deliveries),
                "kind": key,
                "code": code,
                "name": deliveries[0].last.raw.supplier,
                "delivery_ids": [delivery.id for delivery in deliveries],
            }
            for (key, code), deliveries in by_supplier.items()
        ],
        key=lambda row: (-row["profit"], row["code"]),
    )
    trend = dynamics(groups)
    quality = [warning for delivery in selected for warning in warnings(delivery)]
    return selected, {
        "season": season.metadata(),
        "choices": [
            {"code": code, "name": name}
            for code, name in sorted(choices.items(), key=lambda item: (item[1], item[0]))
        ],
        "summaries": summaries,
        "total": aggregate(selected),
        "deliveries": [delivery.summary() for delivery in selected],
        "suppliers": supplier_rows,
        "dynamics": trend,
        "warnings": quality,
        "conclusions": conclusions(
            groups, summaries, supplier_rows, trend, quality, source_issues, compact_numbers=compact_numbers
        ),
        "method": METHOD,
        "limits": LIMITS,
    }
