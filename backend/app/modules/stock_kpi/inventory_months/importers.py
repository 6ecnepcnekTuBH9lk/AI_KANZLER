import json
from collections import defaultdict
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

from app.shared.exchange import Exchange, ExchangeError, Snapshot
from app.shared.strict_json import finite_json, object_fields
from pydantic import ValidationError

from ..corporate_gmroi.importers import add_months, months
from ..corporate_gmroi.models import GROUPS
from . import models
from .models import CHANNELS, PERIODS, Export, GoalSettings, LegacyExport

FOLDER, FILENAME = "TIM", "TIM.json"


@dataclass(frozen=True)
class Source:
    snapshot: Snapshot
    data: Export | LegacyExport
    rows: dict

    def metadata(self, goal=None):
        d = self.data
        goal = goal or self.legacy_goal()
        low, high = (goal.min_reduction, goal.max_reduction) if goal else models.GOAL_REDUCTIONS
        return {
            "available": True,
            "version": self.snapshot.digest,
            "exported": d.exported,
            "schema_version": d.schema_version,
            "first": d.first,
            "last": d.last,
            **({"base": goal.base} if goal else {}),
            "min_reduction": low,
            "max_reduction": high,
            "dates": months(d.first, d.last),
        }

    def legacy_goal(self):
        d = self.data
        if isinstance(d, LegacyExport):
            return GoalSettings(d.base, d.min_reduction, d.max_reduction)
        return None


def diagnostics(index):
    values = list(index.values())
    return {
        "missing_stock": sum(any(r.missing_stock_count > 0 for r in rows) for rows in values),
        **{
            f"missing_sales{w}": sum(
                any(getattr(r, f"missing_sales_count{w}") > 0 for r in rows) for rows in values
            )
            for w in PERIODS
        },
        "unknown": sum(any(r.unknown_count3 or r.unknown_count6 for r in rows) for rows in values),
        "negative": sum(r.stock < 0 or r.quantity < 0 for rows in values for r in rows),
        **{
            f"no_sales{w}": sum(r.stock > 0 and getattr(r, f"sales{w}") <= 0 for rows in values for r in rows)
            for w in PERIODS
        },
    }


def invalid(message, code="invalid_export"):
    raise ExchangeError(code, message)


def parse(snapshot, *, live=False):
    try:
        obj = json.loads(
            snapshot.raw.decode("utf-8-sig"),
            parse_float=Decimal,
            parse_constant=finite_json,
            object_pairs_hook=object_fields,
        )
    except (ValueError, RecursionError):
        raise ExchangeError("invalid_json", "Файл TIM.json повреждён или не является JSON UTF-8.") from None
    version = obj.get("ВерсияСхемы") if isinstance(obj, dict) else None
    if type(version) is int and version not in (1, 2):
        invalid("Версия схемы TIM.json не поддерживается.", "schema_version")
    if type(version) is int and version == 1 and live:
        invalid("Для нового анализа нужна выгрузка TIM версии 2.", "schema_version")
    try:
        d = (LegacyExport if version == 1 else Export).model_validate(obj)
    except ValidationError as exc:
        path = ".".join(map(str, exc.errors(include_input=False, include_context=False)[0]["loc"]))
        raise ExchangeError("invalid_field", f"Проверьте обязательное поле TIM «{path}».") from None
    legacy = isinstance(d, LegacyExport)
    if legacy and not 0 < d.min_reduction <= d.max_reduction < 100:
        invalid("Целевые проценты снижения TIM выходят за допустимые границы.")
    history = set(months(d.first, d.last))
    points = {point.date: point for point in d.points}
    if (
        not history
        or len(points) != len(d.points)
        or len(points) != d.point_count
        or set(points) != (history | {d.base} if legacy else history)
        or (legacy and (len(history) != d.history_count or d.base > d.last))
        or (legacy and d.last > d.exported.date().replace(day=1))
        or (not legacy and d.last != d.exported.date().replace(day=1))
        or len(d.rows) != d.row_count
    ):
        invalid("Неполная история TIM, повторяющиеся даты или несогласованные счётчики.")
    for day, p in points.items():
        try:
            boundaries = add_months(day, -3), add_months(day, -6)
        except ValueError:
            invalid("Дата TIM не позволяет построить окна продаж.")
        if (p.start3, p.start6) != boundaries or (
            legacy and (p.base, p.historical) != (day == d.base, day in history)
        ):
            invalid(f"Неверные признаки или границы окон на {day:%d.%m.%Y}.")
    rows = defaultdict(list)
    seen = set()
    for r in d.rows:
        key = (r.date, r.id)
        if r.date not in points or key in seen:
            invalid("Виды номенклатуры повторяются на дате или относятся к неизвестной точке.")
        seen.add(key)
        checks = [
            (
                r.quantity - r.warehouse_quantity - r.commission_quantity,
                r.stock - r.warehouse_cost - r.commission_cost,
            )
        ]
        for w in PERIODS:
            checks.append(
                (
                    getattr(r, f"sold{w}") - sum(getattr(r, f"q_{ch}{w}") for ch in CHANNELS),
                    getattr(r, f"sales{w}") - sum(getattr(r, f"c_{ch}{w}") for ch in CHANNELS),
                )
            )
        if any(q != 0 or money.quantize(Decimal(".01"), rounding=ROUND_HALF_UP) != 0 for q, money in checks):
            invalid(f"Итоги запасов или продаж не согласованы на {r.date:%d.%m.%Y}.")
        rows[r.date].append(r)
    for day, p in points.items():
        if len(rows[day]) != p.count or {row.group for row in rows[day]} != set(GROUPS):
            invalid(f"Неполный набор групп или неверное число строк на {day:%d.%m.%Y}.")
    if diagnostics(rows) != d.diagnostics.model_dump(exclude={"warnings"}):
        invalid("Диагностические счётчики TIM не совпадают с содержимым выгрузки.")
    return Source(snapshot, d, dict(rows))


def read_snapshot(exchange: Exchange):
    name = next((n for n in exchange.files(FOLDER, ".json") if n.casefold() == FILENAME.casefold()), None)
    if name is None:
        invalid("В папке обмена отсутствует TIM.json.", "missing_file")
    return exchange.read(FOLDER, name)


def load(exchange: Exchange):
    return parse(read_snapshot(exchange), live=True)
