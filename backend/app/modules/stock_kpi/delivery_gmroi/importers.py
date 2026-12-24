import json
from collections import defaultdict
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal, DecimalException

from app.shared.exchange import DELIVERY as MODULE_FOLDER
from app.shared.exchange import Exchange, ExchangeError, Snapshot
from app.shared.strict_json import finite_json, object_fields
from pydantic import ValidationError

from .models import Export, Point


@dataclass(frozen=True)
class Season:
    source: Snapshot
    export: Export
    deliveries: dict[tuple[int, str], tuple[Point, ...]]

    def metadata(self):
        data = self.export
        return {
            "id": str(data.id),
            "season": data.season,
            "calculated": data.calculated,
            "exported": data.exported,
            "base": data.base,
            "rows": data.total,
            "schema": data.version,
            "version": self.source.digest,
            "size": self.source.size,
            "modified_ns": self.source.modified_ns,
            "file": self.source.name,
        }


def parse(source: Snapshot) -> Season:
    try:
        payload = json.loads(
            source.raw.decode("utf-8-sig"),
            parse_float=Decimal,
            parse_constant=finite_json,
            object_pairs_hook=object_fields,
        )
    except (ValueError, DecimalException, RecursionError):
        raise ExchangeError("invalid_json", "Файл не содержит корректный JSON UTF-8.") from None
    if not isinstance(payload, dict):
        raise ExchangeError("invalid_export", "Выгрузка должна содержать объект с метаданными и строками.")
    if "ВерсияСхемы" in payload and payload["ВерсияСхемы"] != 1:
        raise ExchangeError("schema_version", "Версия схемы выгрузки не поддерживается.")
    try:
        data = Export.model_validate(payload)
    except ValidationError as error:
        field = ".".join(map(str, error.errors(include_input=False, include_context=False)[0]["loc"]))
        raise ExchangeError(
            "invalid_field", f"Отсутствует обязательное поле или указан неверный тип: {field}."
        ) from None
    if data.total != len(data.rows):
        raise ExchangeError("row_count", "Количество строк не совпадает с метаданными.")
    if data.base > data.calculated:
        raise ExchangeError("invalid_dates", "Базовая дата позже даты расчета.")
    groups = defaultdict(list)
    for row in data.rows:
        if row.season != data.season or row.calculated != data.calculated:
            raise ExchangeError("row_metadata", "Сезон или дата расчета строки не совпадают с выгрузкой.")
        groups[row.nos, row.number].append(row)
    deliveries = {}
    for key, points in groups.items():
        points.sort(key=lambda point: point.step)
        _validate_points(points, data)
        deliveries[key] = tuple(points)
    return Season(source, data, deliveries)


def _validate_points(points: list[Point], data: Export):
    first = points[0]
    metadata = ("supplier_code", "supplier", "first_receipt", "quantity", "suppliers_per_key")
    if [point.step for point in points] != list(range(len(points))):
        raise ExchangeError("invalid_steps", "Есть дубли или пропуски расчетных шагов поставки.")
    try:
        start = first.first_receipt.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
        previous = None
        for point in points:
            if any(getattr(point, name) != getattr(first, name) for name in metadata):
                raise ExchangeError("delivery_metadata", "Метаданные поставки меняются между шагами.")
            expected = min(start + timedelta(days=30 * point.step), data.calculated)
            if point.step == 25:
                expected = data.calculated
            if (
                point.point_date != expected
                or (point.point_date - start).days != point.days
                or previous is not None
                and point.point_date <= previous
            ):
                raise ExchangeError("invalid_points", "Даты, возраст или порядок точек поставки некорректны.")
            previous = point.point_date
    except OverflowError:
        raise ExchangeError("invalid_points", "Дата расчетной точки вне допустимого диапазона.") from None
    if points[-1].point_date != data.calculated:
        raise ExchangeError("last_point", "Последняя точка поставки не совпадает с датой расчета.")


def discover(exchange: Exchange):
    try:
        names = exchange.files(MODULE_FOLDER, ".json")
    except ExchangeError as error:
        return {}, {"status": error.code, "message": error.message, "issues": []}
    candidates = defaultdict(list)
    issues = []
    for name in names:
        try:
            season = parse(exchange.read(MODULE_FOLDER, name))
        except ExchangeError as error:
            issues.append({"file": name, "code": error.code, "message": error.message})
        else:
            candidates[season.export.id].append(season)
    seasons = {}
    for key, files in candidates.items():
        dates = lambda item: (item.export.calculated, item.export.exported)
        latest = max(map(dates, files))
        current = [item for item in files if dates(item) == latest]
        chosen = current[0]
        if any(
            item.export.model_dump(exclude={"rows"}) != chosen.export.model_dump(exclude={"rows"})
            or item.deliveries != chosen.deliveries
            for item in current[1:]
        ):
            for item in current:
                issues.append(
                    {
                        "file": item.source.name,
                        "code": "season_conflict",
                        "message": "Есть конфликтующие выгрузки сезона с одинаковыми датами.",
                    }
                )
            continue
        seasons[key] = chosen
        if len(files) > 1:
            issues.append(
                {
                    "file": current[0].source.name,
                    "code": "duplicate_season",
                    "message": "У сезона несколько файлов. Выбрана актуальная версия по датам выгрузки.",
                }
            )
    if seasons:
        return seasons, {"status": "available", "message": "Выгрузки доступны.", "issues": issues}
    if names:
        return {}, {"status": "invalid_exports", "message": "Корректных выгрузок нет.", "issues": issues}
    return {}, {"status": "empty", "message": "В папке модуля нет JSON-выгрузок.", "issues": []}
