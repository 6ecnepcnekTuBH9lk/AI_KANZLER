from ..corporate_gmroi.analytics import fmt, money, percent
from .importers import diagnostics
from .metrics import (
    BELOW,
    MET,
    TOTAL,
    channels,
    factors,
    group_rows,
    indicators,
    ratio,
    scenario,
    select_goal,
    selection,
    target,
)
from .models import PERIODS

METHOD = [
    "TIM3 и TIM6 показывают обеспеченность запасом в месяцах: стоимость запаса на дату / среднемесячная себестоимость продаж за 3 или 6 закрытых месяцев.",
    "Запас включает складские остатки без франчайзи и остатки у внешних комиссионеров. Внутренние обороты исключены. Продажи по всем каналам, возвраты и корректировки включены с исходным знаком.",
    "Запас и оба окна продаж оценены по единой плановой закупочной цене номенклатуры на дату. В корпоративном GMROI оценка продаж привязана к отдельным месяцам.",
    "Цель рассчитывается от базовой даты 1С отдельно по каждой группе и обоим окнам. Границы включаются в диапазон. Снижение сильнее цели требует оценки обеспеченности.",
]
LIMITS = [
    "При отрицательной стоимости запаса или неположительных продажах TIM не определяется. Нулевой запас при положительных продажах даёт TIM = 0.",
    "Отсутствие плановой себестоимости может искажать TIM. Нулевые чистые продажи не означают отсутствия движений.",
    "Продажи получены из регистра «ВыручкаИСебестоимостьПродаж». Отдельных помесячных сумм в выгрузке нет.",
    "История пересчитывается при обновлении 1С. Стоимость зависит от оценки, а сезонность ограничивает сравнение. Сценарии условны.",
]


def notes(row):
    result = []
    if row.quantity < 0 or row.stock < 0:
        result.append("Отрицательный запас")
    for w in PERIODS:
        if row.stock > 0 and getattr(row, f"sold{w}") <= 0:
            result.append(f"Неположительное чистое количество продаж за {w} мес.")
        if row.stock > 0 and getattr(row, f"sales{w}") <= 0:
            result.append(f"Неположительная себестоимость продаж за {w} мес.")
        if getattr(row, f"missing_sales_count{w}"):
            result.append(f"Продажи без себестоимости за {w} мес.")
    if row.missing_stock_count:
        result.append("Запас без себестоимости")
    if row.unknown_count3 or row.unknown_count6:
        result.append("Неопределённый канал")
    return result


def changes(initial, final):
    result = []
    for identifier in initial.keys() | final.keys():
        old, new = initial.get(identifier), final.get(identifier)
        a, b = (old.stock if old else None), (new.stock if new else None)
        difference = (b or 0) - (a or 0)
        row = new or old
        result.append(
            {
                "id": str(identifier),
                "name": row.name.strip(),
                "group": row.group,
                "first": a,
                "last": b,
                "change": difference,
                "rate": ratio(difference, a) if a is not None and b is not None else None,
            }
        )
    return {
        "up": sorted((r for r in result if r["change"] > 0), key=lambda r: (-r["change"], r["id"]))[:5],
        "down": sorted((r for r in result if r["change"] < 0), key=lambda r: (r["change"], r["id"]))[:5],
    }


def make_point(source, day, baseline, initial, goal, *, legacy):
    rows = source.rows[day]
    groups = group_rows(rows)
    total = groups[TOTAL]
    types = []
    for row in rows:
        previous = initial.get(row.id)
        flags = notes(row)
        types.append(
            {
                "id": str(row.id),
                "group": row.group,
                "name": row.name.strip(),
                **indicators({key: getattr(row, key) for key in ("sales3", "sales6", "stock", "quantity")}),
                "share": ratio(row.stock, total["stock"]),
                "change": row.stock - (previous.stock if previous else 0),
                "issues": flags,
                "absent_first": previous is None,
            }
        )
    missing = initial.keys() - {r.id for r in rows}
    for identifier in missing:
        row = initial[identifier]
        types.append(
            {
                "id": str(identifier),
                "group": row.group,
                "name": row.name.strip(),
                **dict.fromkeys(("stock", "quantity", "monthly3", "monthly6", "tim3", "tim6", "share")),
                "change": -row.stock,
                "issues": [],
                "absent_first": False,
                "absent_current": True,
            }
        )
    types.sort(key=lambda r: (r["stock"] is None, -(r["stock"] or 0), r["name"], r["id"]))
    return {
        "date": day,
        "groups": [
            {
                "name": name,
                **values,
                "share": ratio(values["stock"], total["stock"]),
                "goals": {
                    w: target(
                        values[f"tim{w}"],
                        baseline[name][f"tim{w}"],
                        goal,
                        is_base=day == goal.base,
                        before_base=not legacy and day < goal.base,
                        legacy=legacy,
                    )
                    for w in PERIODS
                },
                "channels": channels(values),
            }
            for name, values in groups.items()
        ],
        "types": types,
    }


def warnings(source, diag, latest, base, baseline, base_date):
    result = []
    for key, label in (
        ("missing_stock", "Запас без плановой себестоимости"),
        ("missing_sales3", "Продажи за 3 месяца без себестоимости"),
        ("missing_sales6", "Продажи за 6 месяцев без себестоимости"),
        ("unknown", "Неопределённый канал включён в итоги"),
    ):
        if diag[key]:
            result.append(f"{label} - расчётных точек: {diag[key]}")
    if diag["negative"]:
        result.append(f"Отрицательный запас - строк по выбранным датам: {diag['negative']}")
    if diag["no_sales3"] or diag["no_sales6"]:
        result.append(
            f"Запас с неположительной стоимостью продаж - строк за 3/6 мес.: {diag['no_sales3']}/{diag['no_sales6']}"
        )
    if any(baseline[TOTAL][f"tim{w}"] is None or baseline[TOTAL][f"tim{w}"] <= 0 for w in PERIODS):
        result.append("На базовой дате отсутствует положительный корпоративный TIM для одного или обоих окон")
    if any(base[key] for key in ("missing_stock", "missing_sales3", "missing_sales6", "unknown", "negative")):
        result.append(f"В базовой точке {base_date:%d.%m.%Y} есть диагностические отклонения")
    if latest["negative"]:
        result.append(f"На последнюю дату строк с отрицательным запасом: {latest['negative']}")
    if source.data.exported.day <= 5:
        result.append(
            "Документы предыдущего месяца могут быть отражены не полностью, включая отчёты комиссионеров"
        )
    return result


def findings(points, decomposition, scenarios, structure, notes):
    latest = points[-1]["groups"][-1]
    output = []
    for w in PERIODS:
        goal = latest["goals"][w]
        line = f"TIM{w} на последнюю дату - {fmt(latest[f'tim{w}'])} мес., {goal['status'].lower()}. Изменение к базе {percent(goal['change'])}, цель {fmt(goal['low'])} - {fmt(goal['high'])} мес."
        if scenarios[w]["stock_change"]:
            line += f" Нижняя оценка необходимого снижения запаса - {money(scenarios[w]['stock_change'][0])}"
        values = [p["groups"][-1][f"tim{w}"] for p in points if p["groups"][-1][f"tim{w}"] is not None]
        if len(values) > 1:
            line += f" Минимум {fmt(min(values))}, максимум {fmt(max(values))} мес."
        first = points[0]["groups"][-1][f"tim{w}"]
        last = latest[f"tim{w}"]
        if len(points) > 1 and first is not None and last is not None:
            line += f" Изменение с первой даты {fmt(last - first, signed=True)} мес."
        output.append(line)
    if len(points) > 1:
        dates = {
            state: [
                f"TIM{w} {p['date']:%m.%Y}"
                for w in PERIODS
                for p in points
                if p["groups"][-1]["goals"][w]["status"] == state
            ]
            for state in (MET, BELOW)
        }
        output.append(
            "В цели: "
            + (", ".join(dates[MET]) or "-")
            + ". Сильнее цели: "
            + (", ".join(dates[BELOW]) or "-")
            + "."
        )
    if any(decomposition.values()):
        output.append(
            "Факторы выбранного периода: "
            + ". ".join(
                f"TIM{w} - вклад запаса {fmt(item['stock'], 4, signed=True)}, продаж {fmt(item['sales'], 4, signed=True)} мес"
                for w, item in decomposition.items()
                if item
            )
            + "."
        )
    initial_groups = {g["name"]: g for g in points[0]["groups"]}

    def group_summary(row):
        initial = initial_groups[row["name"]]["tim3"]
        trend = (
            f", изменение TIM3 за период {fmt(row['tim3'] - initial, signed=True)} мес."
            if len(points) > 1 and initial is not None and row["tim3"] is not None
            else ""
        )
        return f"{row['name']} - {percent(row['share'])} запаса, TIM3 {fmt(row['tim3'])} ({row['goals'][3]['status'].lower()}){trend}"

    output.append(
        "Товарные группы: " + "; ".join(group_summary(row) for row in points[-1]["groups"][:-1]) + "."
    )
    if any(structure.values()):
        output.append(
            "Крупнейшие изменения стоимости по видам: "
            + ", ".join(
                f"{entries[0]['name']} ({money(entries[0]['change'])})"
                for entries in structure.values()
                if entries
            )
            + ". Вклад закупок, продаж и переоценки отдельно не определяется."
        )
    if latest["stock"] > 0 and latest["monthly3"] > 0 and latest["monthly6"] > 0:
        recent, long = latest["monthly3"], latest["monthly6"]
        comparison = "выше" if recent > long else "ниже" if recent < long else "на уровне"
        output.append(
            f"Среднемесячная себестоимость продаж за 3 месяца ({money(recent)}) {comparison} значения за 6 месяцев ({money(long)})."
        )
    previous = points[0]["groups"][-1]
    output.append(
        f"Запас у комиссионеров составляет {money(latest['commission_cost'])} ({percent(ratio(latest['commission_cost'], latest['stock']))} общего запаса)."
        + (
            f" Изменение за период {money(latest['commission_cost'] - previous['commission_cost'])}"
            if len(points) > 1
            else ""
        )
    )
    if notes:
        output.append("Предупреждения качества источников: " + "; ".join(notes) + ".")
    return output


def analyze(source, first, last, base=None, *, reductions=None):
    dates = selection(source, first, last)
    d = source.data
    legacy = d.schema_version == 1
    goal = select_goal(source, last, base, reductions)
    baseline = group_rows(source.rows[goal.base])
    initial = {r.id: r for r in source.rows[first]}
    points = [make_point(source, day, baseline, initial, goal, legacy=legacy) for day in dates]
    start, end = points[0]["groups"][-1], points[-1]["groups"][-1]
    scenarios = {w: scenario(end["stock"], end[f"monthly{w}"], end["goals"][w]) for w in PERIODS}
    decomposition = {w: factors(start, end, w) if first != last else None for w in PERIODS}
    structure = (
        changes(initial, {r.id: r for r in source.rows[last]}) if first != last else {"up": [], "down": []}
    )
    selected_diag = diagnostics({day: source.rows[day] for day in dates})
    latest_diag = diagnostics({last: source.rows[last]})
    base_diag = diagnostics({goal.base: source.rows[goal.base]})
    quality = warnings(source, selected_diag, latest_diag, base_diag, baseline, goal.base)
    return {
        "source": source.metadata(goal),
        "period": {"first": first, "last": last},
        "points": points,
        "scenarios": scenarios,
        "factors": decomposition,
        "structure": structure,
        "diagnostics": {
            "source": d.diagnostics.model_dump(),
            "selected": selected_diag,
            "latest": latest_diag,
            "base": base_diag,
        },
        "conclusions": findings(points, decomposition, scenarios, structure, quality),
        "method": METHOD
        if legacy
        else [
            *METHOD[:-1],
            "Цель рассчитывается от выбранной базовой даты отдельно по каждой группе и обоим окнам. Границы включаются в диапазон. Даты до базы сохраняют фактические показатели. Снижение сильнее цели требует оценки обеспеченности.",
        ],
        "limits": LIMITS,
    }
