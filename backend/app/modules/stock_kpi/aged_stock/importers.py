import json
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from app.shared.exchange import ExchangeError, Snapshot
from app.shared.strict_json import finite_json, object_fields
from pydantic import ValidationError

from ..corporate_gmroi.importers import add_months, months
from ..corporate_gmroi.models import GROUPS
from .metrics import calendar
from .models import UNASSIGNED, Export, Row

FOLDER, FILENAME = "Aged_Stock", "Aged_Stock.json"


def diagnostics(index):
    rows = [row for values in index.values() for row in values]
    return {
        "missing_cost": sum(any(r.missing_positions for r in values) for values in index.values()),
        "negative": sum(r.negative for r in rows),
        "unassigned": sum(not r.id.int for r in rows),
        "no_receipt": sum(r.age == 5 for r in rows),
        "no_receipt_positions": sum(r.positions for r in rows if r.age == 5),
        "nonpositive": sum(sum(r.cost for r in values) <= 0 for values in index.values()),
    }


@dataclass(frozen=True)
class Source:
    snapshot: Snapshot
    data: Export
    rows: dict[date, list[Row]]

    def metadata(self):
        return {
            "available": True,
            "version": self.snapshot.digest,
            "exported": self.data.exported,
            "schema_version": self.data.schema_version,
            "first": self.data.first,
            "last": self.data.last,
            "dates": list(self.rows),
            "calendar": {day.isoformat(): calendar(day) for day in self.rows},
            "collections": {
                day.isoformat(): sorted(
                    {r.collection for r in rows if r.id.int and not r.nos and r.collection != UNASSIGNED}
                )
                for day, rows in self.rows.items()
            },
        }


def invalid(message, code="invalid_export"):
    raise ExchangeError(code, message)


def parse(snapshot):
    try:
        raw = json.loads(
            snapshot.raw.decode("utf-8-sig"),
            parse_float=Decimal,
            parse_constant=finite_json,
            object_pairs_hook=object_fields,
        )
    except (ValueError, RecursionError):
        invalid("Файл Aged_Stock.json повреждён или не является JSON UTF-8.", "invalid_json")
    version = raw.get("ВерсияСхемы") if isinstance(raw, dict) else None
    if type(version) is int and version != 1:
        invalid("Версия схемы Aged Stock не поддерживается.", "schema_version")
    try:
        data = Export.model_validate(raw)
    except ValidationError as exc:
        field = ".".join(map(str, exc.errors(include_input=False, include_context=False)[0]["loc"]))
        invalid(f"Проверьте поле Aged Stock «{field}».", "invalid_field")
    days = months(data.first, data.last)
    points = {p.date: p for p in data.points}
    if (
        not days
        or set(points) != set(days)
        or len(points) != len(data.points)
        or len(points) != data.point_count
        or len(data.rows) != data.row_count
        or data.last != data.exported.date().replace(day=1)
    ):
        invalid("История Aged Stock неполна, содержит повторы или не согласуется с метаданными.")
    for day, point in points.items():
        try:
            boundaries = tuple(add_months(day, -n) for n in (6, 12, 24))
        except ValueError:
            invalid("Не удалось построить календарные границы возраста.")
        if (point.six, point.twelve, point.twenty_four) != boundaries:
            invalid(f"Возрастные границы не соответствуют дате {day:%d.%m.%Y}.")
    rows = defaultdict(list)
    seen = set()
    for r in data.rows:
        key = (r.date, r.group, r.id, r.age)
        if r.date not in points or key in seen:
            invalid("Повтор строки коллекции или неизвестная расчётная дата.")
        seen.add(key)
        if r.missing_positions > r.positions or (r.id.int and not r.name.strip()):
            invalid("Проверьте название коллекции и количество позиций без себестоимости.")
        difference = r.cost - r.warehouse_cost - r.consignment_cost
        if r.quantity != r.warehouse_quantity + r.consignment_quantity or difference.quantize(
            Decimal(".01"), rounding=ROUND_HALF_UP
        ):
            invalid(f"Итоги стоимости или количества не сходятся на {r.date:%d.%m.%Y}.")
        rows[r.date].append(r)
    for day, point in points.items():
        if len(rows[day]) != point.count or {r.group for r in rows[day]} != set(GROUPS):
            invalid(f"Не сходится количество строк или набор товарных групп на {day:%d.%m.%Y}.")
    if diagnostics(rows) != data.diagnostics.model_dump(exclude={"warnings"}):
        invalid("Счётчики диагностики Aged Stock не согласуются с исходными строками.")
    return Source(snapshot, data, {day: rows[day] for day in days})


def read_snapshot(exchange):
    filename = next(
        (name for name in exchange.files(FOLDER, ".json") if name.casefold() == FILENAME.casefold()), None
    )
    if filename is None:
        invalid("В каталоге обмена отсутствует Aged_Stock.json.", "missing_file")
    return exchange.read(FOLDER, filename)


def load(exchange):
    return parse(read_snapshot(exchange))
