import re
from collections import defaultdict
from decimal import Decimal
from itertools import pairwise

from ..corporate_gmroi.analytics import fmt, money, percent
from .importers import diagnostics
from .metrics import CARRY, calendar, compare, ratio, snapshot
from .models import TOTAL

METHOD = [
    "Источник - ежемесячная выгрузка 1С. В запас входят товары качества «Новый» на складах без франчайзи и у внешних комиссионеров. Оценка ведётся по средневзвешенной полной плановой себестоимости закупки.",
    "По коллекции старым считается запас вне календарного или выбранного перечня новых коллекций. Для марта-августа учитываются весенний и осенний сезоны текущего года и весенний переходящий остаток. Для сентября-февраля - осенний сезон, следующий весенний и осенний переходящий остаток.",
    "По поступлению старым считается запас категорий 6-12, 12-24, более 24 месяцев и запас без найденного внешнего поступления. NOS всегда новый по обоим способам. Пустая коллекция по коллекции всегда старая.",
    "Доли считаются от суммы стоимости запасов. При неположительной общей стоимости доля не определяется. Отрицательные остатки и пропуски плановой себестоимости сохраняются и могут влиять на доли.",
    "В факторном анализе сначала применяем прежний перечень к запасу последней даты, затем оцениваем изменение классификации. Фактор запаса включает изменение состава, количества и оценки.",
    "Последнее внешнее поступление относится к номенклатуре. Это не возраст отдельной единицы товара. Историческая принадлежность к коллекциям определяется по текущим реквизитам справочника 1С.",
]
SEASON_RE = re.compile(r"(?:Весна-Лето|Осень-Зима) \d{4}")


def season_view(point):
    seasons = defaultdict(Decimal)
    for row in point["collections"]:
        if row["group"] != TOTAL or not row["old"]:
            continue
        name = row["collection"]
        root = name.removesuffix(CARRY)
        seasons[root if SEASON_RE.fullmatch(root) else name] += row["old_collection"]
    balance = point["groups"][-1]["old_collection"]
    return [
        {"name": name, "cost": cost, "share": ratio(cost, balance)}
        for name, cost in sorted(seasons.items(), key=lambda pair: (-pair[1], pair[0]))
    ]


def findings(points, factors, seasons, season_changes, issues):
    end = points[-1]["groups"][-1]
    final = points[-1]
    result = [
        f"Старый запас по коллекции составляет {money(end['old_collection'])} ({percent(end['share_collection'])}), по поступлению - {money(end['old_arrival'])} ({percent(end['share_arrival'])}). Разница способов {money(end['difference'])}.",
    ]
    if factors:
        start = points[0]["groups"][-1]
        relative = end["difference_share"]
        a0, a1 = start["share_arrival"], end["share_arrival"]
        result.append(
            f"За выбранный период стоимость старого запаса изменилась на {money(factors['money_delta'])} по коллекции "
            f"и на {money(end['old_arrival'] - start['old_arrival'])} по поступлению. "
            f"Изменение долей: {pp(factors['delta'])} и {pp(a1 - a0 if a0 is not None and a1 is not None else None)}."
        )
        result.append(
            f"Вклад запасов {pp(factors['stock'])}, вклад пересмотра классификации {pp(factors['classification'])}."
            + (f" Расхождение долей на последнюю дату {pp(relative)}." if relative is not None else "")
        )
    groups = final["groups"][:-1]
    top = max(groups, key=lambda row: row["old_collection"])
    comparable = [g for g in groups if g["share_collection"] is not None]
    text = (
        f"Наибольшая стоимость старого запаса по коллекции - {top['name']} ({money(top['old_collection'])})"
    )
    if comparable:
        highest = max(comparable, key=lambda row: row["share_collection"])
        text += f", наибольшая доля - {highest['name']} ({percent(highest['share_collection'])})"
    result.append(text + ".")
    if seasons:
        leaders = seasons[:5]
        total = ratio(sum(r["cost"] for r in leaders), end["old_collection"])
        result.append(
            "Крупнейший вклад в старый запас: "
            + ", ".join(f"{row['name']} ({money(row['cost'])})" for row in leaders)
            + f". Их общая доля {percent(total)}."
        )
    if factors and season_changes:
        largest = max(season_changes, key=lambda r: abs(r["change"]))
        result.append(
            f"Наибольшее изменение старого запаса по коллекциям: {largest['collection']} ({money(largest['change'])})."
        )
    age = max(end["ages"], key=lambda row: row["old_arrival"])
    result.append(
        f"В способе по поступлению крупнейшая возрастная категория старого запаса - «{age['age']}», {money(age['old_arrival'])} без NOS."
    )
    differences = [r for r in final["breakdown"] if r["old_collection"] != r["old_arrival"]]
    for collection_old in (False, True):
        matched = [r for r in differences if r["old_collection"] == collection_old]
        if matched:
            row = max(matched, key=lambda r: abs(r["cost"]))
            direction = "только по коллекции" if collection_old else "только по поступлению"
            result.append(
                f"Среди строк, старых {direction}, наибольший вклад: {row['collection']}, {row['group']}, «{row['age']}» ({money(row['cost'])})."
            )
    result.append(
        f"NOS без поступления в последние 6 месяцев при наличии более раннего поступления: {money(end['nos_older'])}. Без найденного поступления: {money(end['nos_unknown'])}."
    )
    if issues:
        result.append("Предупреждения качества источников: " + ". ".join(issues) + ".")
    return result


def pp(value):
    return "-" if value is None else fmt(100 * value, signed=True) + " п. п."


def analyze(source, first, last, applied):
    points = [
        {
            "date": day,
            "classification": applied[day.isoformat()],
            "proposed": calendar(day),
            **snapshot(rows, applied[day.isoformat()]),
        }
        for day, rows in source.rows.items()
        if first <= day <= last
    ]
    monthly = [compare(a, b, source.rows[b["date"]]) for a, b in pairwise(points)]
    factors = compare(points[0], points[-1], source.rows[last]) if len(points) > 1 else None
    diag = diagnostics({day: rows for day, rows in source.rows.items() if first <= day <= last})
    issues = [
        f"{label}: {diag[key]}"
        for key, label in (
            ("missing_cost", "точек с отсутствующей себестоимостью"),
            ("negative", "строк с отрицательным запасом"),
            ("unassigned", "строк без коллекции"),
            ("no_receipt", "строк без внешнего поступления"),
            ("nonpositive", "точек с неположительной стоимостью запаса"),
        )
        if diag[key]
    ]
    if any(
        value is not None and not 0 <= value <= 1
        for p in points
        for g in p["groups"]
        for value in (g["share_collection"], g["share_arrival"])
    ):
        issues.append("есть доли вне диапазона 0-100% вследствие знаков исходных остатков")
    seasons = season_view(points[-1])
    ends = [
        {r["collection"]: r["old_collection"] for r in p["collections"] if r["group"] == TOTAL}
        for p in (points[0], points[-1])
    ]
    changes = (
        [
            {
                "collection": name,
                "first": ends[0].get(name, 0),
                "last": ends[1].get(name, 0),
                "change": ends[1].get(name, 0) - ends[0].get(name, 0),
            }
            for name in ends[0].keys() | ends[1].keys()
        ]
        if factors
        else []
    )
    changes.sort(key=lambda r: (-abs(r["change"]), r["collection"]))
    return {
        "source": source.metadata(),
        "period": {"first": first, "last": last},
        "points": points,
        "monthly": monthly,
        "factors": factors,
        "seasons": seasons,
        "season_changes": changes,
        "diagnostics": diag,
        "conclusions": findings(points, factors, seasons, changes, issues),
        "method": METHOD,
    }
