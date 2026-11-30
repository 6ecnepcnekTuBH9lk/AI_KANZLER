"""Read one consistent snapshot and enforce the 1C version 1 contract."""

import json
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from itertools import product

from app.shared.exchange import Exchange, ExchangeError, Snapshot
from pydantic import ValidationError

from .models import CHANNELS, GROUPS, Export

FOLDER, FILENAME = "GMROI_Корпоративный", "GMROI.json"
MONEY_TOLERANCE = Decimal("0.01")
QUANTITY_TOLERANCE = Decimal("0.000001")


def month_distance(first, last):
    return (last.year - first.year) * 12 + last.month - first.month


def add_months(day, months):
    year, month = divmod(day.year * 12 + day.month - 1 + months, 12)
    return date(year, month + 1, 1)


def months(first, last):
    return [add_months(first, i) for i in range(month_distance(first, last) + 1)]


@dataclass(frozen=True)
class Source:
    snapshot: Snapshot
    data: Export

    def metadata(self):
        return {
            "available": True,
            "exported": self.data.exported,
            "schema_version": self.data.schema_version,
            "version": self.snapshot.digest,
            "first": self.data.first,
            "last": self.data.last,
            "dates": [point.date for point in self.data.points],
            "target": self.data.target,
        }


def diagnostics(sales, stocks):
    return {
        **{
            field: sum(getattr(row, field) for row in sales)
            for field in ("missing_rows", "missing_quantity", "missing_revenue", "missing_net_revenue")
        },
        **{
            field: sum(getattr(row, field) for row in stocks)
            for field in ("missing_positions", "warehouse_missing", "consignment_missing")
        },
        "unknown_rows": sum(row.channel == 9 for row in sales),
        "missing_sales_months": len({row.month for row in sales if row.missing_rows}),
        "missing_stock_dates": len({row.date for row in stocks if row.missing_positions}),
    }


def _invalid(message, code="invalid_export"):
    raise ExchangeError(code, message)


def _object(entries):
    result = dict(entries)
    if len(result) != len(entries):
        raise ValueError("Повторяющееся поле JSON")
    return result


def _nonfinite(_value):
    raise ValueError("Неконечное число")


def parse(snapshot):
    try:
        raw = json.loads(
            snapshot.raw.decode("utf-8-sig"),
            parse_float=Decimal,
            parse_constant=_nonfinite,
            object_pairs_hook=_object,
        )
    except (ValueError, RecursionError):
        raise ExchangeError("invalid_json", "Файл GMROI.json не содержит корректный JSON UTF-8.") from None
    if isinstance(raw, dict) and type(raw.get("ВерсияСхемы")) is int and raw["ВерсияСхемы"] != 1:
        _invalid("Версия схемы GMROI.json не поддерживается.", "schema_version")
    try:
        data = Export.model_validate(raw)
    except ValidationError as exc:
        field = ".".join(map(str, exc.errors(include_input=False, include_context=False)[0]["loc"]))
        raise ExchangeError(
            "invalid_field", f"Отсутствует или некорректно заполнено поле «{field}»."
        ) from None
    validate(data)
    return Source(snapshot, data)


def validate(data):
    if (len(data.points), len(data.sales), len(data.stocks)) != (
        data.point_count,
        data.sale_count,
        data.stock_count,
    ):
        _invalid("Заявленное число записей не соответствует содержимому файла.")
    try:
        origin = add_months(data.first, -12)
    except ValueError:
        _invalid("Начальная расчётная дата не позволяет построить окно в 12 календарных месяцев.")
    if (
        data.origin != origin
        or [point.date for point in data.points] != months(data.first, data.last)
        or any(point.start != add_months(point.date, -12) for point in data.points)
    ):
        _invalid("Расчётные точки или границы скользящих окон не совпадают с метаданными.")
    sale_keys = {(row.month, row.group, row.channel) for row in data.sales}
    stock_keys = {(row.date, row.group) for row in data.stocks}
    if len(sale_keys) != len(data.sales) or len(stock_keys) != len(data.stocks):
        _invalid("В продажах или запасах есть повторяющиеся строки.", "duplicate_rows")

    calendar = months(origin, data.last)
    sales_months = {row.month for row in data.sales}
    expected_months = set(calendar[:-1])
    if missing := expected_months - sales_months:
        _invalid(f"Нет продаж за обязательный месяц {min(missing):%m.%Y}.", "missing_sales")
    if sales_months != expected_months or len(sales_months) != data.month_count:
        _invalid("Месяцы продаж выходят за границы выгрузки или не совпадают с метаданными.")
    required_stock = set(product(calendar, GROUPS))
    if missing := required_stock - stock_keys:
        day, group = min(missing)
        _invalid(f"Нет запаса на {day:%d.%m.%Y} по группе «{group}».", "missing_stock")
    if stock_keys != required_stock or len(calendar) != data.stock_date_count:
        _invalid("Даты запасов выходят за границы выгрузки или не совпадают с метаданными.")

    for row in data.sales:
        if row.channel not in CHANNELS:
            _invalid(f"Недопустимый код канала продаж за {row.month:%m.%Y}.")
        if abs(row.profit - (row.revenue - row.cost)) > MONEY_TOLERANCE:
            _invalid(f"Валовая прибыль не согласуется с выручкой и себестоимостью за {row.month:%m.%Y}.")
    for row in data.stocks:
        if (
            abs(row.cost - row.warehouse_cost - row.consignment_cost) > MONEY_TOLERANCE
            or abs(row.quantity - row.warehouse_quantity - row.consignment_quantity) > QUANTITY_TOLERANCE
        ):
            _invalid(f"Общий запас не согласуется с компонентами на {row.date:%d.%m.%Y}.")

    tolerances = dict.fromkeys(("missing_revenue", "missing_net_revenue"), MONEY_TOLERANCE)
    tolerances.update(
        dict.fromkeys(("missing_quantity", "warehouse_missing", "consignment_missing"), QUANTITY_TOLERANCE)
    )
    for field, value in diagnostics(data.sales, data.stocks).items():
        if abs(getattr(data.diagnostics, field) - value) > tolerances.get(field, 0):
            alias = type(data.diagnostics).model_fields[field].alias
            _invalid(f"Диагностический показатель «{alias}» не согласуется со строками выгрузки.")


def read_snapshot(exchange: Exchange):
    files = exchange.files(FOLDER, ".json")
    name = next((item for item in files if item.casefold() == FILENAME.casefold()), None)
    if not name:
        _invalid("В папке обмена отсутствует GMROI.json.", "missing_file")
    return exchange.read(FOLDER, name)


def load(exchange: Exchange):
    return parse(read_snapshot(exchange))
