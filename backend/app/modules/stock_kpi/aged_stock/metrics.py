from collections import defaultdict

from app.core.exceptions import InputError

from ..corporate_gmroi.models import GROUPS
from .models import AGE_LABELS, BALANCES, NOS, TOTAL, UNASSIGNED

MATRIX_LABELS = (
    "Новый по обоим способам",
    "Новый по коллекции, старый по поступлению",
    "Старый по коллекции, новый по поступлению",
    "Старый по обоим способам",
)
FIELDS = (*BALANCES, "positions", "missing_positions", "warehouse_missing", "consignment_missing")
CARRY = " переходящий остаток"


def calendar(day):
    warm = 3 <= day.month <= 8
    fall_year = day.year - int(day.month <= 2)
    spring_year = day.year + int(day.month >= 9)
    spring, fall = f"Весна-Лето {spring_year}", f"Осень-Зима {fall_year}"
    return [spring, fall, spring + CARRY] if warm else [fall, spring, fall + CARRY]


def classifications(source, first, last, overrides):
    dates = source.rows
    if first not in dates or last not in dates or first > last:
        raise InputError("Выберите даты в пределах расчётного ряда Aged Stock.")
    if set(overrides) - dates.keys():
        raise InputError("Одна из дат настройки отсутствует в выгрузке.")
    result = {}
    for day in dates:
        if not first <= day <= last:
            continue
        proposed = calendar(day)
        selected = sorted(set(overrides[day])) if day in overrides else proposed
        available = {r.collection for r in dates[day] if r.id.int and not r.nos} | set(proposed)
        if set(selected) - available or {NOS, UNASSIGNED} & set(selected):
            raise InputError(f"В перечне на {day:%d.%m.%Y} есть недоступные коллекции.")
        result[day.isoformat()] = {"names": selected, "manual": day in overrides}
    return result


def ratio(numerator, denominator):
    return numerator / denominator if denominator > 0 else None


def totals(rows):
    return {key: sum(getattr(r, key) for r in rows) for key in FIELDS}


def old_collection(row, names):
    return not row.nos and (not row.id.int or row.collection not in names)


def old_arrival(row):
    return not row.nos and row.age != 1


def summarize(rows, names):
    values = totals(rows)
    balance = values["cost"]
    matrix = [[] for _ in MATRIX_LABELS]
    ages = defaultdict(list)
    for row in rows:
        matrix[2 * old_collection(row, names) + old_arrival(row)].append(row)
        ages[row.age].append(row)
    partition = [totals(bucket) for bucket in matrix]
    old_c = partition[2]["cost"] + partition[3]["cost"]
    old_a = partition[1]["cost"] + partition[3]["cost"]
    age_rows = []
    for code, label in AGE_LABELS.items():
        bucket = ages[code]
        data = totals(bucket)
        nos = sum(r.cost for r in bucket if r.nos)
        age_rows.append(
            {
                "age": label,
                **data,
                "share": ratio(data["cost"], balance),
                "nos": nos,
                "non_nos": data["cost"] - nos,
                "old_arrival": 0 if code == 1 else data["cost"] - nos,
            }
        )
    nos_rows = [r for r in rows if r.nos]
    nos = sum(r.cost for r in nos_rows)
    return {
        **values,
        "old_collection": old_c,
        "share_collection": ratio(old_c, balance),
        "old_arrival": old_a,
        "share_arrival": ratio(old_a, balance),
        "difference": old_a - old_c,
        "difference_share": ratio(old_a - old_c, balance),
        "consignment_share": ratio(values["consignment_cost"], balance),
        "nos": nos,
        "nos_share": ratio(nos, balance),
        "nos_quantity": sum(r.quantity for r in nos_rows),
        "nos_recent": age_rows[0]["nos"],
        "nos_older": sum(r["nos"] for r in age_rows[1:4]),
        "nos_unknown": age_rows[4]["nos"],
        "matrix": [
            {"label": label, **row, "share": ratio(row["cost"], balance)}
            for label, row in zip(MATRIX_LABELS, partition, strict=True)
        ],
        "ages": age_rows,
    }


def snapshot(rows, applied):
    names = set(applied["names"])
    groups = {key: [r for r in rows if r.group == key] for key in GROUPS} | {TOTAL: rows}
    breakdown = []
    for (group, name, age), bucket in group_rows(rows, lambda r: (r.group, r.collection, r.age)).items():
        row = bucket[0]
        breakdown.append(
            {
                "group": group,
                "collection": name,
                "age": AGE_LABELS[age],
                **totals(bucket),
                "old_collection": old_collection(row, names),
                "old_arrival": old_arrival(row),
                "problem": age == 5 or any(r.negative or r.missing_positions or not r.id.int for r in bucket),
            }
        )
    collections = []
    for group, bucket in groups.items():
        for name, items in group_rows(bucket, lambda r: r.collection).items():
            cost = sum(r.cost for r in items)
            old = old_collection(items[0], names)
            arrival = sum(r.cost for r in items if old_arrival(r))
            collections.append(
                {
                    "group": group,
                    "collection": name,
                    "cost": cost,
                    "quantity": sum(r.quantity for r in items),
                    "old": old,
                    "old_collection": cost if old else 0,
                    "old_arrival": arrival,
                    "share_arrival": ratio(arrival, cost),
                }
            )
    return {
        "groups": [{"name": key, **summarize(bucket, names)} for key, bucket in groups.items()],
        "collections": sorted(collections, key=lambda r: (-r["cost"], r["collection"])),
        "breakdown": sorted(breakdown, key=lambda r: (-r["cost"], r["collection"])),
    }


def group_rows(rows, key):
    grouped = defaultdict(list)
    for row in rows:
        grouped[key(row)].append(row)
    return grouped


def compare(start, end, ending_rows):
    before, after = start["groups"][-1], end["groups"][-1]
    start_names = set(start["classification"]["names"])
    intermediate = sum(r.cost for r in ending_rows if old_collection(r, start_names))
    mid_share = ratio(intermediate, after["cost"])
    p0, p1 = before["share_collection"], after["share_collection"]
    available = p0 is not None and p1 is not None
    stock = mid_share - p0 if available else None
    change = p1 - mid_share if available else None
    return {
        "first": start["date"],
        "last": end["date"],
        "initial": p0,
        "final": p1,
        "intermediate": mid_share,
        "intermediate_cost": intermediate,
        "delta": (stock + change) if available else None,
        "stock": stock,
        "classification": change,
        "money_delta": after["old_collection"] - before["old_collection"],
        "money_stock": intermediate - before["old_collection"],
        "money_classification": after["old_collection"] - intermediate,
        "changed": set(end["classification"]["names"]) != start_names,
        "manual": start["classification"]["manual"] or end["classification"]["manual"],
    }
