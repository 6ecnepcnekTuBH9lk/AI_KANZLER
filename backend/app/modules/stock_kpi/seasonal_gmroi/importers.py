import json
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal, DecimalException

from app.shared.exchange import COLLECTION as MODULE_FOLDER
from app.shared.exchange import Exchange, ExchangeError, Snapshot
from app.shared.strict_json import finite_json, object_fields
from pydantic import ValidationError

from .models import CHANNELS, GROUPS, Export

MONEY_TOLERANCE = Decimal("0.01")
UNIT_TOLERANCE = Decimal("0.000001")


@dataclass(frozen=True)
class Collection:
    source: Snapshot
    data: Export

    def metadata(self):
        payload = self.data.model_dump(exclude={"points", "stocks", "sales", "purchase", "diagnostics"})
        return {**payload, "id": str(self.data.id), "version": self.source.digest, "file": self.source.name}


def require(condition, code, message):
    if not condition:
        raise ExchangeError(code, message)


def parse(source: Snapshot) -> Collection:
    try:
        payload = json.loads(
            source.raw.decode("utf-8-sig"),
            parse_float=Decimal,
            parse_constant=finite_json,
            object_pairs_hook=object_fields,
        )
    except (ValueError, DecimalException, RecursionError):
        raise ExchangeError("invalid_json", "Файл не содержит корректный JSON UTF-8.") from None
    if isinstance(payload, dict) and payload.get("ВерсияСхемы", 1) != 1:
        raise ExchangeError("schema_version", "Версия схемы выгрузки не поддерживается.")
    try:
        data = Export.model_validate(payload)
    except ValidationError as error:
        field = ".".join(map(str, error.errors(include_input=False, include_context=False)[0]["loc"]))
        raise ExchangeError(
            "invalid_field", f"Отсутствует обязательное поле или указан неверный тип: {field}."
        ) from None
    try:
        validate(data)
    except (OverflowError, DecimalException):
        raise ExchangeError("invalid_range", "Дата или число вне допустимого диапазона.") from None
    return Collection(source, data)


def season_limit(data):
    if data.kind == "A":
        return datetime.combine(date(data.year + 1, 3, 1), time.min)
    return datetime.combine(date(data.year, 9, 1), time.min)


def season_start(data):
    return date(data.year, 9 if data.kind == "A" else 3, 1)


def validate(data):
    require(
        data.id.int != 0 and data.code == f"{data.year % 10}{data.kind}" and bool(data.name.strip()),
        "identity",
        "Некорректный UUID, код, год или название коллекции.",
    )
    boundary = season_limit(data)
    require(
        data.season_end.date() == (boundary - timedelta(days=1)).date()
        and data.finished == (data.calculated >= boundary)
        and data.limit == min(data.calculated, boundary),
        "season_dates",
        "Окончание сезона, его статус или последняя допустимая точка некорректны.",
    )
    require(
        (data.point_count, data.stock_count, data.sale_count)
        == (len(data.points), len(data.stocks), len(data.sales)),
        "row_count",
        "Количество точек, запасов или продаж не совпадает с метаданными.",
    )
    purchase = data.purchase
    require(purchase.code == data.code, "row_code", "Код коллекции в закупке отличается от метаданных.")
    require(
        abs(purchase.threshold - purchase.cost * Decimal("0.15")) <= MONEY_TOLERANCE,
        "threshold",
        "Порог начала расчета должен составлять 15% стоимости закупки.",
    )
    require(
        purchase.missing_positions <= purchase.positions,
        "purchase_diagnostics",
        "Счетчик закупок некорректен.",
    )
    if purchase.first is not None or purchase.last is not None:
        require(
            purchase.first is not None
            and purchase.last is not None
            and purchase.first <= purchase.last
            and purchase.last.date() <= data.calculated.date(),
            "purchase_dates",
            "Даты закупки некорректны.",
        )
    validate_points(data)
    validate_rows(data)


def validate_points(data):
    calculated = data.status in {"Готово", "ТолькоНулеваяТочка"}
    if not calculated:
        require(
            not (data.points or data.sales or data.stocks)
            and all(
                value is None
                for value in (data.start, data.threshold_date, data.threshold_stock, data.threshold_units)
            )
            and bool((data.reason or "").strip()),
            "status",
            "Для статуса отсутствия расчета требуются причина и пустые расчетные массивы.",
        )
        return
    require(
        data.start is not None
        and data.threshold_date is not None
        and data.threshold_stock is not None
        and data.threshold_units is not None
        and data.purchase.cost > 0
        and data.purchase.quantity > 0
        and data.purchase.positions > 0
        and data.purchase.base is not None
        and data.start >= data.purchase.base,
        "threshold",
        "В рассчитанной коллекции отсутствует положительная закупка или метаданные достижения порога.",
    )
    require(
        data.start == datetime.combine(data.threshold_date + timedelta(days=1), time.min)
        and data.threshold_stock + MONEY_TOLERANCE >= data.purchase.threshold,
        "threshold",
        "Начало расчета или фактическая стоимость запаса при достижении порога некорректны.",
    )
    require(
        (len(data.points) >= 2 if data.status == "Готово" else len(data.points) == 1)
        and data.points[-1].date == data.limit,
        "points",
        "Количество точек не соответствует статусу или отсутствует последняя точка.",
    )
    for step, point in enumerate(data.points):
        exact = data.start + timedelta(days=step * 30)
        expected = min(exact, data.limit)
        duration = (point.date - data.points[step - 1].date).days if step else 0
        partial = step > 0 and duration < 30
        require(
            point.step == step
            and point.date == expected
            and point.days == (point.date - data.start).days
            and point.duration == duration
            and point.partial == partial
            and (step == 0 or duration > 0)
            and (not partial or step == len(data.points) - 1),
            "points",
            "Нарушена последовательность или длительность расчетных шагов.",
        )


def validate_rows(data):
    required = {(point.date, group) for point in data.points for group in GROUPS}
    stock_keys = {(stock.date, stock.group) for stock in data.stocks}
    require(
        len(stock_keys) == len(data.stocks) and stock_keys == required,
        "stocks",
        "Для каждой точки требуются три уникальные строки запаса.",
    )
    for stock in data.stocks:
        require(
            stock.code == data.code
            and abs(stock.units - stock.warehouse_units - stock.consignment_units) <= UNIT_TOLERANCE
            and abs(stock.cost - stock.warehouse_cost - stock.consignment_cost) <= MONEY_TOLERANCE,
            "stock_totals",
            "Код коллекции или сумма складских и комиссионных остатков некорректны.",
        )
    seen = set()
    for sale in data.sales:
        key = sale.step, sale.group, sale.channel
        require(
            sale.code == data.code
            and 0 < sale.step < len(data.points)
            and sale.channel in CHANNELS
            and sale.channel_name.replace("ё", "е") == CHANNELS[sale.channel].replace("ё", "е")
            and sale.start == data.points[sale.step - 1].date
            and sale.end == data.points[sale.step].date,
            "sales",
            "Код коллекции, канал или интервал строки продаж некорректны.",
        )
        require(key not in seen, "duplicate_sales", "Дубли строки продаж по шагу, группе и каналу.")
        require(
            abs(sale.revenue - sale.cost - sale.profit) <= MONEY_TOLERANCE,
            "profit",
            "Валовая прибыль не совпадает с разницей выручки и себестоимости.",
        )
        seen.add(key)
    diagnostics = data.diagnostics
    require(
        diagnostics.missing_stock_positions == sum(row.missing_positions for row in data.stocks)
        and diagnostics.missing_sale_rows == sum(row.missing_rows for row in data.sales)
        and diagnostics.unknown_channel_rows == sum(row.channel == 9 for row in data.sales),
        "diagnostics",
        "Диагностические счетчики не совпадают с доступными строками.",
    )


def discover(exchange: Exchange):
    issues = []
    try:
        names = exchange.files(MODULE_FOLDER, ".json")
    except ExchangeError as error:
        return {}, {"status": error.code, "message": error.message, "issues": issues}
    candidates = defaultdict(list)
    for name in names:
        try:
            item = parse(exchange.read(MODULE_FOLDER, name))
        except ExchangeError as error:
            issues.append({"file": name, "code": error.code, "message": error.message})
        else:
            candidates[item.data.id].append(item)
    collections = {}
    for key, files in candidates.items():
        dates = lambda item: (item.data.calculated, item.data.exported)
        latest = max(map(dates, files))
        current = [item for item in files if dates(item) == latest]
        if any(item.source.digest != current[0].source.digest for item in current[1:]):
            for item in current:
                issues.append(
                    {
                        "file": item.source.name,
                        "code": "collection_conflict",
                        "message": "Разные версии коллекции с одинаковыми датами.",
                    }
                )
            continue
        collections[key] = current[0]
        if len(files) > 1:
            issues.append(
                {
                    "file": current[0].source.name,
                    "code": "duplicate_collection",
                    "message": "У коллекции несколько файлов. Использована последняя версия.",
                }
            )
    if collections:
        return collections, {"status": "available", "message": "", "issues": issues}
    return {}, {
        "status": "invalid_exports" if names else "empty",
        "message": "Корректных выгрузок нет." if names else "В папке модуля нет JSON-выгрузок.",
        "issues": issues,
    }
