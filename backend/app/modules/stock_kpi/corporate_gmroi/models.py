from datetime import date, datetime, time
from typing import Annotated, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, StrictInt, StrictStr, StringConstraints

from ..seasonal_gmroi.models import Amount, Count

GROUPS = ("Аксессуары", "Обувь и аксессуары для обуви", "Одежда")
CHANNELS = {1: "Розница", 2: "Реализации внешним", 3: "Отчёты комиссионеров", 9: "Неопределённый канал"}
Group = Literal["Аксессуары", "Обувь и аксессуары для обуви", "Одежда"]


def local_timestamp(value):
    if not isinstance(value, str) or len(value) < 19 or value[10] != "T":
        raise ValueError("Ожидается локальное время ISO 8601")
    stamp = datetime.fromisoformat(value)
    if stamp.tzinfo is not None:
        raise ValueError("Ожидается местное время 1С без смещения")
    return stamp


def month_start(value):
    if isinstance(value, str) and len(value) == 10:
        day = date.fromisoformat(value)
    else:
        stamp = local_timestamp(value)
        if stamp.time() != time():
            raise ValueError("Начало месяца должно иметь время 00:00:00")
        day = stamp.date()
    if day.day != 1:
        raise ValueError("Ожидается первое число месяца")
    return day


Month = Annotated[date, BeforeValidator(month_start)]
Timestamp = Annotated[datetime, BeforeValidator(local_timestamp)]
Version = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]


class SourceModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Point(SourceModel):
    date: Month = Field(alias="ДатаРасчетнойТочки")
    start: Month = Field(alias="ДатаНачалаОкна")


class Sale(SourceModel):
    month: Month = Field(alias="МесяцПродажи")
    group: Group = Field(alias="ГруппаНоменклатуры")
    channel: StrictInt = Field(alias="КодКаналаПродаж")
    channel_name: StrictStr = Field(alias="КаналПродаж")
    quantity: Amount = Field(alias="КоличествоПродано")
    revenue: Amount = Field(alias="ВыручкаСНДС")
    net_revenue: Amount = Field(alias="ВыручкаБезНДС")
    returns: Amount = Field(alias="СуммаВозвратовБезНДС")
    cost: Amount = Field(alias="ПлановаяСебестоимостьПродаж")
    profit: Amount = Field(alias="ВаловаяПрибыль")
    missing_rows: Count = Field(alias="КоличествоСтрокПродажБезСебестоимости")
    missing_quantity: Amount = Field(alias="КоличествоПроданоБезСебестоимости")
    missing_revenue: Amount = Field(alias="ВыручкаСНДСБезПлановойСебестоимости")
    missing_net_revenue: Amount = Field(alias="ВыручкаБезНДСБезПлановойСебестоимости")


class Stock(SourceModel):
    date: Month = Field(alias="ДатаРасчетнойТочки")
    group: Group = Field(alias="ГруппаНоменклатуры")
    warehouse_quantity: Amount = Field(alias="КоличествоНаСкладах")
    warehouse_cost: Amount = Field(alias="СтоимостьНаСкладах")
    consignment_quantity: Amount = Field(alias="КоличествоУКомиссионеров")
    consignment_cost: Amount = Field(alias="СтоимостьУКомиссионеров")
    quantity: Amount = Field(alias="ОбщееКоличествоЗапаса")
    cost: Amount = Field(alias="ОбщаяСтоимостьЗапаса")
    missing_positions: Count = Field(alias="КоличествоПозицийБезСебестоимости")
    warehouse_missing: Amount = Field(alias="КоличествоНаСкладахБезСебестоимости")
    consignment_missing: Amount = Field(alias="КоличествоУКомиссионеровБезСебестоимости")


class Diagnostics(SourceModel):
    missing_rows: Count = Field(alias="КоличествоСтрокПродажБезСебестоимости")
    missing_quantity: Amount = Field(alias="КоличествоПроданоБезСебестоимости")
    missing_revenue: Amount = Field(alias="ВыручкаСНДСБезПлановойСебестоимости")
    missing_net_revenue: Amount = Field(alias="ВыручкаБезНДСБезПлановойСебестоимости")
    unknown_rows: Count = Field(alias="КоличествоСтрокНеопределенногоКанала")
    missing_positions: Count = Field(alias="КоличествоПозицийЗапасаБезСебестоимостиПоТочкам")
    warehouse_missing: Amount = Field(alias="КоличествоНаСкладахБезСебестоимостиПоТочкам")
    consignment_missing: Amount = Field(alias="КоличествоУКомиссионеровБезСебестоимостиПоТочкам")
    missing_stock_dates: Count = Field(alias="КоличествоДатЗапасовБезСебестоимости")
    missing_sales_months: Count = Field(alias="КоличествоМесяцевПродажБезСебестоимости")
    warnings: list[StrictStr] = Field(alias="Предупреждения")


class Export(SourceModel):
    schema_version: StrictInt = Field(alias="ВерсияСхемы")
    exported: Timestamp = Field(alias="ДатаВыгрузки")
    first: Month = Field(alias="ДатаНачалаРасчета")
    last: Month = Field(alias="ДатаОкончанияРасчета")
    origin: Month = Field(alias="ДатаНачалаИсходныхДанных")
    target: Amount = Field(alias="ЦелевойGMROI", gt=0)
    point_count: Count = Field(alias="КоличествоРасчетныхТочек", gt=0)
    month_count: Count = Field(alias="КоличествоМесяцевПродаж")
    stock_date_count: Count = Field(alias="КоличествоДатЗапасов")
    sale_count: Count = Field(alias="КоличествоСтрокПродаж")
    stock_count: Count = Field(alias="КоличествоСтрокЗапасов")
    points: list[Point] = Field(alias="РасчетныеТочки")
    sales: list[Sale] = Field(alias="Продажи")
    stocks: list[Stock] = Field(alias="Запасы")
    diagnostics: Diagnostics = Field(alias="Диагностика")


class Period(SourceModel):
    first: Month
    last: Month


class ReportRequest(Period):
    version: Version
    format: Literal["xlsx", "docx", "both"] = "both"
