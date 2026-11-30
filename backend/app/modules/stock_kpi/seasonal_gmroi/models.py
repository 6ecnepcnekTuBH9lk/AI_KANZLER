from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    Field,
    StrictBool,
    StrictInt,
    StrictStr,
    StringConstraints,
)


def numeric(value):
    if isinstance(value, bool) or not isinstance(value, (int, Decimal, float)):
        raise ValueError("Ожидается число JSON")  # noqa: TRY004 - преобразуется в ошибку валидации Pydantic.
    return value


def local(value):
    if value.tzinfo is not None:
        raise ValueError("Требуется локальная дата 1С")
    return value


Amount = Annotated[
    Decimal, BeforeValidator(numeric), Field(allow_inf_nan=False, max_digits=32, decimal_places=18)
]
Count = Annotated[int, Field(strict=True, ge=0)]
LocalDateTime = Annotated[
    datetime, BeforeValidator(lambda x: x if isinstance(x, str) else _invalid_date()), AfterValidator(local)
]
LocalDate = Annotated[
    date, BeforeValidator(lambda x: x if isinstance(x, str) and len(x) == 10 else _invalid_date())
]
Version = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
Group = Literal["Одежда", "Аксессуары", "Обувь и аксессуары для обуви"]
GROUPS = ("Одежда", "Аксессуары", "Обувь и аксессуары для обуви")
CHANNELS = {1: "Розница", 2: "Реализации", 3: "Комиссионеры", 9: "Неопределённый канал"}
Status = Literal["Готово", "НетДанныхДляРасчета", "ПорогНеДостигнут", "ТолькоНулеваяТочка"]


def _invalid_date():
    raise ValueError("Ожидается дата ISO 8601")


class Purchase(BaseModel):
    code: StrictStr = Field(alias="КодКоллекции")
    positions: Count = Field(alias="КоличествоПозицийНоменклатуры")
    quantity: Amount = Field(alias="КоличествоЗакуплено")
    cost: Amount = Field(alias="СтоимостьЗакупки")
    threshold: Amount = Field(alias="СтоимостьПорогаНачалаРасчета")
    missing_positions: Count = Field(alias="КоличествоПозицийБезСебестоимости")
    missing_quantity: Amount = Field(alias="КоличествоЗакупленоБезСебестоимости")
    first: LocalDateTime | None = Field(alias="ДатаПервогоПриобретения")
    last: LocalDateTime | None = Field(alias="ДатаПоследнегоПриобретения")
    base: LocalDateTime | None = Field(alias="БазоваяДата")


class Point(BaseModel):
    step: Count = Field(alias="НомерШага")
    date: LocalDateTime = Field(alias="ДатаРасчетнойТочки")
    days: Count = Field(alias="ДнейОтНачала")
    duration: Count = Field(alias="ДлительностьШага")
    partial: StrictBool = Field(alias="НеполныйШаг")


class Stock(BaseModel):
    code: StrictStr = Field(alias="КодКоллекции")
    date: LocalDateTime = Field(alias="ДатаРасчетнойТочки")
    group: Group = Field(alias="ГруппаНоменклатуры")
    warehouse_units: Amount = Field(alias="КоличествоНаСкладах")
    warehouse_cost: Amount = Field(alias="СтоимостьНаСкладах")
    consignment_units: Amount = Field(alias="КоличествоУКомиссионеров")
    consignment_cost: Amount = Field(alias="СтоимостьУКомиссионеров")
    units: Amount = Field(alias="ОбщееКоличествоЗапаса")
    cost: Amount = Field(alias="ОбщаяСтоимостьЗапаса")
    missing_positions: Count = Field(alias="КоличествоПозицийБезСебестоимости")
    warehouse_missing: Amount = Field(alias="КоличествоНаСкладахБезСебестоимости")
    consignment_missing: Amount = Field(alias="КоличествоУКомиссионеровБезСебестоимости")


class Sale(BaseModel):
    code: StrictStr = Field(alias="КодКоллекции")
    step: Count = Field(alias="НомерШага")
    start: LocalDateTime = Field(alias="НачалоШага")
    end: LocalDateTime = Field(alias="КонецШага")
    group: Group = Field(alias="ГруппаНоменклатуры")
    channel: StrictInt = Field(alias="КодКаналаПродаж")
    channel_name: StrictStr = Field(alias="КаналПродаж")
    units: Amount = Field(alias="КоличествоПродано")
    revenue: Amount = Field(alias="ВыручкаСНДС")
    cost: Amount = Field(alias="ПлановаяСебестоимостьПродаж")
    profit: Amount = Field(alias="ВаловаяПрибыль")
    missing_rows: Count = Field(alias="КоличествоСтрокПродажБезСебестоимости")
    missing_units: Amount = Field(alias="КоличествоПроданоБезСебестоимости")
    missing_revenue: Amount = Field(alias="ВыручкаБезПлановойСебестоимости")


class Diagnostics(BaseModel):
    missing_movements: Count = Field(alias="КоличествоСтрокДвиженийБезСебестоимости")
    missing_stock_positions: Count = Field(alias="КоличествоПозицийЗапасаБезСебестоимостиПоТочкам")
    missing_sale_rows: Count = Field(alias="КоличествоСтрокПродажБезСебестоимости")
    unknown_channel_rows: Count = Field(alias="КоличествоСтрокНеопределенногоКанала")
    warnings: list[StrictStr] = Field(alias="Предупреждения")


class Export(BaseModel):
    schema_version: StrictInt = Field(alias="ВерсияСхемы")
    id: UUID = Field(alias="ИдентификаторКоллекции")
    name: StrictStr = Field(alias="Коллекция")
    code: StrictStr = Field(alias="КодКоллекции")
    year: Annotated[int, Field(strict=True, ge=1000, le=9998)] = Field(alias="ГодКоллекции")
    kind: Literal["A", "S"] = Field(alias="ТипКоллекции")
    calculated: LocalDateTime = Field(alias="ДатаРасчета")
    cost_boundary: LocalDateTime = Field(alias="ГраницаПлановойСебестоимости")
    exported: LocalDateTime = Field(alias="ДатаВыгрузки")
    season_end: LocalDateTime = Field(alias="ДатаОкончанияСезона")
    finished: StrictBool = Field(alias="СезонЗавершен")
    limit: LocalDateTime = Field(alias="ДатаПоследнейДопустимойТочки")
    threshold_date: LocalDate | None = Field(alias="ДатаДостиженияПорога")
    start: LocalDateTime | None = Field(alias="ДатаНачалаРасчета")
    threshold_stock: Amount | None = Field(alias="СтоимостьЗапасаПриДостиженииПорога")
    threshold_units: Amount | None = Field(alias="КоличествоЗапасаПриДостиженииПорога")
    status: Status = Field(alias="СтатусРасчета")
    reason: StrictStr | None = Field(alias="ПричинаОтсутствияРасчета")
    point_count: Count = Field(alias="КоличествоРасчетныхТочек")
    stock_count: Count = Field(alias="КоличествоСтрокЗапасов")
    sale_count: Count = Field(alias="КоличествоСтрокПродаж")
    purchase: Purchase = Field(alias="Закупка")
    points: list[Point] = Field(alias="РасчетныеТочки")
    stocks: list[Stock] = Field(alias="Запасы")
    sales: list[Sale] = Field(alias="Продажи")
    diagnostics: Diagnostics = Field(alias="Диагностика")


class Selection(BaseModel):
    ids: Annotated[list[UUID], Field(min_length=1)]


class ReportRequest(Selection):
    versions: dict[UUID, Version]
    format: Literal["xlsx", "docx"] = "xlsx"
