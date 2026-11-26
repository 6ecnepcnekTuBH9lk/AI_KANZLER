from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, StringConstraints


def date_time(value):
    if not isinstance(value, str):
        raise ValueError("Expected an ISO date")  # noqa: TRY004 - Pydantic validation error
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is not None:
        raise ValueError("Expected a local calendar date")
    return parsed


def decimal_number(value):
    if type(value) is int:
        value = Decimal(value)
    if not isinstance(value, Decimal) or not value.is_finite():
        raise ValueError("Expected a finite number")
    if value and not Decimal("1e-24") <= value.copy_abs() <= Decimal("1e30"):
        raise ValueError("Number is outside the supported range")
    return value


def uuid_value(value):
    if not isinstance(value, str):
        raise ValueError("Expected a UUID string")  # noqa: TRY004 - Pydantic validation error
    return UUID(value)


IsoDate = Annotated[datetime, BeforeValidator(date_time)]
Amount = Annotated[Decimal, BeforeValidator(decimal_number)]
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]
Counter = Annotated[int, Field(ge=0)]
SeasonId = Annotated[UUID, BeforeValidator(uuid_value)]


class SourceModel(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True)


class Point(SourceModel):
    season: Text = Field(alias="Сезон")
    calculated: IsoDate = Field(alias="ДатаРасчета")
    nos: Annotated[int, Field(ge=0, le=1)] = Field(alias="ПризнакNOS")
    number: Text = Field(alias="НомерПоставки")
    supplier_code: Text = Field(alias="КодПоставщика")
    supplier: Text = Field(alias="Поставщик")
    suppliers_per_key: Annotated[int, Field(ge=1)] = Field(alias="КоличествоПоставщиковПоКлючу")
    first_receipt: IsoDate = Field(alias="ДатаПервогоПоступления")
    quantity: Amount = Field(alias="КоличествоПоставки")
    step: Annotated[int, Field(ge=0, le=25)] = Field(alias="Шаг")
    point_date: IsoDate = Field(alias="ДатаТочки")
    days: Counter = Field(alias="ДнейОтНачала")
    inventory: Amount = Field(alias="ЗапасТысячРублей")
    units: Amount = Field(alias="ЗапасЕдиниц")
    revenue: Amount = Field(alias="ВыручкаЗаШагТысячРублей")
    cost: Amount = Field(alias="СебестоимостьЗаШагТысячРублей")
    sold: Amount = Field(alias="ПроданоЗаШаг")
    received: Amount = Field(alias="ПоступилоНарастающимИтогом")


class Export(SourceModel):
    version: Annotated[int, Field(ge=1, le=1)] = Field(alias="ВерсияСхемы")
    id: SeasonId = Field(alias="ИдентификаторСезона")
    season: Text = Field(alias="Сезон")
    calculated: IsoDate = Field(alias="ДатаРасчета")
    base: IsoDate = Field(alias="БазоваяДата")
    exported: IsoDate = Field(alias="ДатаВыгрузки")
    total: Counter = Field(alias="КоличествоСтрок")
    rows: list[Point] = Field(alias="Данные")


class ReportRequest(BaseModel):
    season_id: UUID
    version: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    suppliers: list[Text] = Field(default_factory=list, max_length=500)
    kind: Literal["all", "seasonal", "nos"] = "all"
    format: Literal["xlsx", "docx", "both"] = "both"
