from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, StrictInt, StrictStr, StringConstraints

from ..corporate_gmroi.models import Amount, Count, Group, Month, Period, SourceModel, Timestamp, Version

AGE_LABELS = {
    1: "До 6 месяцев",
    2: "6-12 месяцев",
    3: "12-24 месяца",
    4: "Более 24 месяцев",
    5: "Нет внешнего поступления",
}
NOS = "NOS"
UNASSIGNED = "Коллекция не указана"
TOTAL = "Общий итог"
BALANCES = (
    "warehouse_quantity",
    "warehouse_cost",
    "consignment_quantity",
    "consignment_cost",
    "quantity",
    "cost",
)
Collection = Annotated[str, StringConstraints(strict=True, min_length=1, max_length=300)]


class Point(SourceModel):
    date: Month = Field(alias="ДатаРасчетнойТочки")
    six: Month = Field(alias="ДатаШестьМесяцевНазад")
    twelve: Month = Field(alias="ДатаДвенадцатьМесяцевНазад")
    twenty_four: Month = Field(alias="ДатаДвадцатьЧетыреМесяцаНазад")
    count: Count = Field(alias="КоличествоСтрок", gt=0)


class Row(SourceModel):
    date: Month = Field(alias="ДатаРасчетнойТочки")
    group: Group = Field(alias="ГруппаНоменклатуры")
    id: UUID = Field(alias="ИдентификаторКоллекции")
    name: StrictStr = Field(alias="НаименованиеКоллекции")
    age: StrictInt = Field(alias="КодВозрастнойКатегории", ge=1, le=5)
    positions: Count = Field(alias="КоличествоПозицийНоменклатуры", gt=0)
    warehouse_quantity: Amount = Field(alias="КоличествоНаСкладах")
    warehouse_cost: Amount = Field(alias="СтоимостьНаСкладах")
    consignment_quantity: Amount = Field(alias="КоличествоУКомиссионеров")
    consignment_cost: Amount = Field(alias="СтоимостьУКомиссионеров")
    quantity: Amount = Field(alias="ОбщееКоличествоЗапаса")
    cost: Amount = Field(alias="ОбщаяСтоимостьЗапаса")
    missing_positions: Count = Field(alias="КоличествоПозицийБезСебестоимости")
    warehouse_missing: Amount = Field(alias="КоличествоНаСкладахБезСебестоимости")
    consignment_missing: Amount = Field(alias="КоличествоУКомиссионеровБезСебестоимости")

    @property
    def collection(self):
        return self.name if self.id.int else UNASSIGNED

    @property
    def nos(self):
        return self.id.int != 0 and self.name == NOS

    @property
    def negative(self):
        return any(getattr(self, key) < 0 for key in BALANCES)


class Diagnostics(SourceModel):
    missing_cost: Count = Field(alias="КоличествоТочекБезСебестоимостиЗапасов")
    negative: Count = Field(alias="КоличествоСтрокСОтрицательнымЗапасом")
    unassigned: Count = Field(alias="КоличествоСтрокБезКоллекции")
    no_receipt: Count = Field(alias="КоличествоСтрокБезВнешнегоПоступления")
    no_receipt_positions: Count = Field(alias="КоличествоПозицийБезВнешнегоПоступления")
    nonpositive: Count = Field(alias="КоличествоТочекСНеположительнойСтоимостьюЗапаса")
    warnings: list[StrictStr] = Field(alias="Предупреждения")


class Export(SourceModel):
    schema_version: StrictInt = Field(alias="ВерсияСхемы")
    exported: Timestamp = Field(alias="ДатаВыгрузки")
    first: Month = Field(alias="ДатаНачалаРасчета")
    last: Month = Field(alias="ДатаОкончанияРасчета")
    point_count: Count = Field(alias="КоличествоРасчетныхТочек", gt=0)
    row_count: Count = Field(alias="КоличествоСтрокДанных", gt=0)
    points: list[Point] = Field(alias="РасчетныеТочки")
    rows: list[Row] = Field(alias="ДанныеПоКоллекциям")
    diagnostics: Diagnostics = Field(alias="Диагностика")


class AnalysisRequest(Period):
    overrides: dict[Month, list[Collection]] = Field(default_factory=dict)


class ReportRequest(AnalysisRequest):
    version: Version
    format: Literal["xlsx", "docx", "both"] = "both"
