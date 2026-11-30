from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import Field, StrictBool, StrictInt, StrictStr, create_model

from ..corporate_gmroi.models import (
    Amount,
    Count,
    Group,
    Month,
    SourceModel,
    Timestamp,
    Version,
)
from ..corporate_gmroi.models import (
    Period as StockPeriod,
)

GOAL_REDUCTIONS = (Decimal(15), Decimal(20))


@dataclass(frozen=True)
class GoalSettings:
    base: date
    min_reduction: Decimal
    max_reduction: Decimal


PERIODS = (3, 6)
CHANNELS = {
    "retail": ("Розница", "Розница"),
    "external": ("РеализацииВнешним", "Реализации внешним"),
    "commission": ("ОтчетыКомиссионеров", "Отчёты комиссионеров"),
    "unknown": ("НеопределенныйКанал", "Неопределённый канал"),
}
SUFFIX = {3: "ЗаТриМесяца", 6: "ЗаШестьМесяцев"}
NUMERIC = {
    "warehouse_quantity": "КоличествоНаСкладах",
    "warehouse_cost": "СтоимостьНаСкладах",
    "commission_quantity": "КоличествоУКомиссионеров",
    "commission_cost": "СтоимостьУКомиссионеров",
    **{
        f"{key}_{channel}{window}": prefix + alias + SUFFIX[window]
        for channel, (alias, _) in CHANNELS.items()
        for window in PERIODS
        for key, prefix in (("q", "Количество"), ("c", "Стоимость"))
    },
    "quantity": "ОбщееКоличествоЗапаса",
    "stock": "ОбщаяСтоимостьЗапаса",
    "missing_stock_count": "КоличествоПозицийЗапасаБезСебестоимости",
    "missing_warehouse": "КоличествоНаСкладахБезСебестоимости",
    "missing_commission": "КоличествоУКомиссионеровБезСебестоимости",
    **{
        f"{key}{window}": alias + SUFFIX[window]
        for window in PERIODS
        for key, alias in (
            ("sold", "ОбщееКоличествоПродано"),
            ("sales", "ОбщаяСебестоимостьПродаж"),
            ("missing_sales_count", "КоличествоПозицийПродажБезСебестоимости"),
            ("missing_sold", "КоличествоПроданоБезСебестоимости"),
            ("unknown_count", "КоличествоДвиженийНеопределенногоКанала"),
        )
    },
}
Row = create_model(
    "Row",
    __base__=SourceModel,
    date=(Month, Field(alias="ДатаРасчетнойТочки")),
    group=(Group, Field(alias="ГруппаНоменклатуры")),
    id=(UUID, Field(alias="ВидНоменклатуры")),
    name=(StrictStr, Field(alias="НаименованиеВидаНоменклатуры")),
    **{key: (Count if "_count" in key else Amount, Field(alias=alias)) for key, alias in NUMERIC.items()},
)


class Point(SourceModel):
    date: Month = Field(alias="ДатаРасчетнойТочки")
    start3: Month = Field(alias="ДатаНачалаПродажЗаТриМесяца")
    start6: Month = Field(alias="ДатаНачалаПродажЗаШестьМесяцев")
    count: Count = Field(alias="КоличествоСтрок")


class LegacyPoint(Point):
    historical: StrictBool = Field(alias="ВходитВИсторическийРяд")
    base: StrictBool = Field(alias="ЭтоБазоваяТочка")


class Diagnostics(SourceModel):
    missing_stock: Count = Field(alias="КоличествоТочекБезСебестоимостиЗапасов")
    missing_sales3: Count = Field(alias="КоличествоТочекБезСебестоимостиПродажЗаТриМесяца")
    missing_sales6: Count = Field(alias="КоличествоТочекБезСебестоимостиПродажЗаШестьМесяцев")
    unknown: Count = Field(alias="КоличествоТочекСНеопределеннымКаналом")
    negative: Count = Field(alias="КоличествоСтрокСОтрицательнымЗапасом")
    no_sales3: Count = Field(alias="КоличествоСтрокСЗапасомБезПродажЗаТриМесяца")
    no_sales6: Count = Field(alias="КоличествоСтрокСЗапасомБезПродажЗаШестьМесяцев")
    warnings: list[StrictStr] = Field(alias="Предупреждения")


class Export(SourceModel):
    schema_version: StrictInt = Field(alias="ВерсияСхемы")
    exported: Timestamp = Field(alias="ДатаВыгрузки")
    first: Month = Field(alias="ДатаНачалаРасчета")
    last: Month = Field(alias="ДатаОкончанияРасчета")
    point_count: Count = Field(alias="КоличествоРасчетныхТочек", gt=0)
    row_count: Count = Field(alias="КоличествоСтрокДанных", gt=0)
    points: list[Point] = Field(alias="РасчетныеТочки")
    rows: list[Row] = Field(alias="ДанныеПоВидам")
    diagnostics: Diagnostics = Field(alias="Диагностика")


class LegacyExport(Export):
    base: Month = Field(alias="БазоваяДата")
    min_reduction: Amount = Field(alias="МинимальноеСнижениеTIMПроцентов")
    max_reduction: Amount = Field(alias="МаксимальноеСнижениеTIMПроцентов")
    history_count: Count = Field(alias="КоличествоТочекИсторическогоРяда", gt=0)
    points: list[LegacyPoint] = Field(alias="РасчетныеТочки")


class Period(StockPeriod):
    base: Month


class ReportRequest(Period):
    version: Version
    format: Literal["xlsx", "docx", "both"] = "both"
