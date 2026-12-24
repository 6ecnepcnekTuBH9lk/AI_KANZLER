export type Row = Record<string, unknown>;

const dash = "-";
const guid = /\b[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\b/gi;
const compactGuid = /^(?=.*[a-f])[0-9a-f]{32}$/i;
const referenceType =
  /^(?:Справочник|Перечисление|Документ|ПланВидовХарактеристик)\./;

export function userText(value: string) {
  if (compactGuid.test(value) || referenceType.test(value)) return dash;
  const readable = value.replace(guid, "");
  return readable.trim() ? readable : dash;
}

export function exactNumber(value: unknown): string {
  if (value == null || value === "") return dash;
  if (typeof value !== "string" && typeof value !== "number") return dash;
  const text = String(value);
  const parts = /^([+-]?)(\d+)(?:\.(\d+))?(?:e([+-]?\d+))?$/i.exec(text);
  if (!parts) return userText(text);
  const [, sign, whole, decimals = "", exponent = "0"] = parts;
  let integer = whole;
  let fraction = decimals;
  const shift = Number(exponent);
  const scientific = Math.abs(shift) > 1000;
  if (shift && !scientific) {
    const digits = integer + fraction;
    const point = integer.length + shift;
    integer = point <= 0 ? "0" : digits.slice(0, point).padEnd(point, "0");
    fraction = point <= 0 ? "0".repeat(-point) + digits : digits.slice(point);
  }
  return (
    sign +
    integer.replace(/\B(?=(\d{3})+(?!\d))/g, "\u00a0") +
    (fraction ? "," + fraction : "") +
    (scientific ? "e" + exponent : "")
  );
}

export function logical(value: unknown) {
  if (value === true || value === 1) return "Да";
  if (value === false || value === 0) return "Нет";
  return dash;
}

export function dateValue(value: unknown) {
  if (typeof value !== "string" || !value) return dash;
  if (/^\d{4}-\d{2}-\d{2}$/.test(value))
    return value.split("-").reverse().join(".");
  const date = new Date(value);
  return Number.isNaN(date.getTime())
    ? userText(value)
    : date.toLocaleString("ru-RU", { timeZone: "Europe/Moscow" });
}

export function valueText(value: unknown): string {
  if (typeof value === "string") return userText(value);
  if (typeof value === "number") return exactNumber(value);
  if (typeof value === "boolean") return logical(value);
  if (Array.isArray(value))
    return (
      value
        .map(valueText)
        .filter((s) => s !== dash)
        .join(", ") || dash
    );
  if (value && typeof value === "object") {
    const source = value as Row;
    if (
      "Представление" in source ||
      "Идентификатор" in source ||
      "Тип" in source
    ) {
      const label = valueText(source.Представление);
      return label === dash ? "Представление недоступно" : label;
    }
    return (
      Object.values(source)
        .map(valueText)
        .filter((s) => s !== dash)
        .join(", ") || dash
    );
  }
  return dash;
}

export function propertyType(value: unknown) {
  const types: Record<string, string> = {
    "Дополнительное значение": "Список значений",
    "Дополнительное значение (иерархия)": "Иерархический список",
    Булево: "Логическое",
    Число: "Число",
    Строка: "Строка",
    Дата: "Дата",
  };
  return types[String(value)] || (value ? "Тип не определен" : dash);
}

export function propertyValue(row: Row) {
  const value = (row.source as Row | undefined)?.Значение;
  switch (row.value_type) {
    case "Число":
      return exactNumber(value);
    case "Булево":
      return logical(value);
    case "Дата":
      return dateValue(value);
    default:
      return valueText(value);
  }
}

const labels: Record<string, string> = {
  Код: "Код",
  Наименование: "Наименование",
  НаименованиеПолное: "Полное наименование",
  Артикул: "Артикул",
  Б_Идентификатор: "Идентификатор Битрикс",
  Арт_АртикулВайлдберрис: "Артикул Wildberries",
  Арт_АртикулЛамода: "Артикул Lamoda",
  КодДляПоиска: "Код для поиска",
  ПометкаУдаления: "Пометка удаления",
  Качество: "Качество",
  ТипНоменклатуры: "Тип номенклатуры",
  ВидНоменклатуры: "Вид номенклатуры",
  ТоварнаяКатегория: "Товарная категория",
  Родитель: "Родительская группа",
  Марка: "Бренд",
  КоллекцияНоменклатуры: "Коллекция",
  Арт_Пол: "Пол",
  Арт_ГруппаВидовТоваров: "Группа видов товаров",
  Арт_ГруппаСоставов: "Группа составов",
  Арт_ГруппаСоставовПодкладка: "Группа составов подкладки",
  Арт_ГруппаСоставовПодошва: "Группа составов подошвы",
  Арт_НоваяКоллекция: "Новая коллекция",
  СезоннаяГруппа: "Сезонная группа",
  ЦеноваяГруппа: "Ценовая группа",
  Арт_Цвет: "Цвет",
  Арт_Состав: "Состав",
  Арт_Силуэт: "Силуэт",
  Арт_Стиль: "Стиль",
  Арт_Трикотаж: "Трикотаж",
  Арт_ГеометрическиеРазмеры: "Геометрические размеры",
  к_РазмернаяСетка: "Размерная сетка",
  Описание: "Описание",
  Арт_ОсновнойПоставщик: "Основной поставщик",
  Арт_СтранаПроисхождения: "Страна происхождения",
  Производитель: "Производитель",
  Арт_ДатаИзготовления: "Дата изготовления",
  СтавкаНДС: "Ставка НДС",
  КодТНВЭД: "Код ТН ВЭД",
  ГруппаФинансовогоУчета: "Группа финансового учета",
  ГруппаАналитическогоУчета: "Группа аналитического учета",
  ЕдиницаИзмерения: "Единица измерения",
  ЕдиницаДляОтчетов: "Единица для отчетов",
  КоэффициентЕдиницыДляОтчетов: "Коэффициент единицы для отчетов",
  ИспользоватьУпаковки: "Использовать упаковки",
  НаборУпаковок: "Набор упаковок",
  ИспользованиеХарактеристик: "Использование характеристик",
  ВладелецХарактеристик: "Владелец характеристик",
  Арт_ПутьКФотографии: "Путь к фотографии",
  Арт_СсылкаНаСайт: "Ссылка на сайт",
  КиЗГИСМGTIN: "GTIN маркировки",
  Владелец: "Владелец",
  Штрихкод: "Штрихкод",
  ЭтоGTIN: "Признак GTIN",
  ОрганизацияGTIN: "Организация GTIN",
  Числитель: "Числитель",
  Знаменатель: "Знаменатель",
  ТипУпаковки: "Тип упаковки",
  ТипИзмеряемойВеличины: "Тип измеряемой величины",
  КоличествоУпаковок: "Количество упаковок",
  Свойство: "Свойство",
  НомерСтроки: "Номер строки",
  ТипЗначения: "Тип значения",
  Значение: "Значение",
  Период: "Период",
  ЦенаЗакупкиРегл: "Закупочная цена (регл. учет)",
  ЦенаДопРасходовРегл: "Допрасходы (регл. учет)",
  ЦенаПолнаяРегл: "Плановая цена (регл. учет)",
  ЦенаЗакупкиУпр: "Закупочная цена (упр. учет)",
  ЦенаДопРасходовУпр: "Допрасходы (упр. учет)",
  ЦенаПолнаяУпр: "Плановая цена (упр. учет)",
  ЦенаКурсовойРазницы: "Цена курсовой разницы",
  КоличествоЗакупки: "Количество закупки",
  ДопРасходыРасчетные: "Расчетные допрасходы",
  Валюта: "Валюта",
  Курс: "Курс",
  Кратность: "Кратность",
  ВалютаПоставки: "Валюта поставки",
  КурсПоставки: "Курс поставки",
  КратностьПоставки: "Кратность поставки",
  ДатаПоставки: "Дата поставки",
};

const dimensions = [
  "Вес",
  "Объем",
  "Длина",
  "Площадь",
  "Высота",
  "Ширина",
  "Глубина",
];
const classifications = new Set([
  "Модель",
  "ВидКармана",
  "КоличествоКарманов",
  "ФормаВоротника",
  "ВидЗастежки",
  "НаличиеВнутреннихЭлементов",
  "ВидПодклада",
  "ЦветПодклада",
  "ВидПодклада2",
  "ВидМанжета",
  "ДизайнТкани",
  "ВидМеха",
  "Ширина",
  "ФактураТкани",
  "Дизайн",
  "Состав",
  "Вид",
  "Форма",
  "Толщина",
  "ТипПроизводства",
  "ГраммажТкани",
  "Отделка",
  "НизБрюк",
  "КарманПередний",
  "КарманЗадний",
  "ВидПояса",
  "ШиринаВоротника",
  "ФормаПлеча",
  "ЦветТканиПодклада",
  "ФактураТканиПодклада",
  "ВидРисунка",
  "ЦветФурнитуры",
  "ФормаВоротника1",
  "ФормаВоротника2",
  "ФормаВоротника3",
  "ВидКармана2",
  "Материал",
  "ЦветОтстрочки",
  "ОбработкаТкани",
  "Номинал",
  "ЧастичноеПогашение",
]);
const logicalFields = new Set([
  "ПометкаУдаления",
  "Арт_НоваяКоллекция",
  "Арт_Трикотаж",
  "ИспользоватьУпаковки",
  "ЭтоGTIN",
  "ДопРасходыРасчетные",
  "Кл_ЧастичноеПогашение",
]);
const dateFields = new Set(["Арт_ДатаИзготовления", "ДатаПоставки", "Период"]);
const numericFields = new Set([
  "Числитель",
  "Знаменатель",
  "КоличествоУпаковок",
  "КоэффициентЕдиницыДляОтчетов",
  "КоличествоЗакупки",
  "Курс",
  "Кратность",
  "КурсПоставки",
  "КратностьПоставки",
  "НомерСтроки",
  "Кл_КоличествоКарманов",
  "Кл_Номинал",
  ...Object.keys(labels).filter(
    (key) => key.startsWith("Цена") && key !== "ЦеноваяГруппа",
  ),
]);
for (const dimension of dimensions) {
  labels[dimension] = dimension;
  labels[dimension + "ЕдиницаИзмерения"] = dimension + " - единица измерения";
  labels[dimension + "Использовать"] = "Учитывать " + dimension.toLowerCase();
  labels[dimension + "Числитель"] = dimension + " - числитель";
  labels[dimension + "Знаменатель"] = dimension + " - знаменатель";
  logicalFields.add(dimension + "Использовать");
  for (const suffix of ["", "Числитель", "Знаменатель"])
    numericFields.add(dimension + suffix);
}

const costReferences = [
  ["ДокументПоставки", "Документ поставки", "ИдентификаторДокументаПоставки"],
  ["СкладПоставки", "Склад поставки", "ИдентификаторСкладаПоставки"],
  ["ЗаказПоставщику", "Заказ поставщику", "ИдентификаторЗаказаПоставщику"],
  ["ДокументОплаты", "Документ оплаты", "ИдентификаторДокументаОплаты"],
];

export function detailRows(row: Row, section: string) {
  const source = (row.source as Row | undefined) || {};
  const result = Object.entries(source).flatMap(([key, value]) => {
    let label = labels[key];
    if (key.startsWith("Кл_") && classifications.has(key.slice(3))) {
      label = key
        .slice(3)
        .replace(
          /([а-яё])([А-ЯЁ\d])/g,
          (_, lower, upper) => lower + " " + upper.toLowerCase(),
        );
    }
    if (!label) return [];
    if (key === "Родитель" && section === "packages")
      label = "Родительская упаковка";
    const children =
      section === "properties" && key === "Значение"
        ? propertyValue(row)
        : key === "ТипЗначения"
          ? propertyType(value)
          : logicalFields.has(key)
            ? logical(value)
            : dateFields.has(key)
              ? dateValue(value)
              : numericFields.has(key)
                ? exactNumber(value)
                : valueText(value);
    return [{ key, label, children }];
  });
  if (section === "barcodes" || section === "costs") {
    result.push({
      key: "characteristic",
      label: "Характеристика",
      children: valueText(row.characteristic_label),
    });
  }
  if (section === "barcodes") {
    result.push({
      key: "package",
      label: "Упаковка",
      children: valueText(row.package_label),
    });
  }
  if (section === "costs") {
    for (const [key, label, sourceKey] of costReferences) {
      const value =
        source[key] ||
        (row.cost_reference_labels as Row | undefined)?.[key] ||
        source[sourceKey];
      const children =
        value && typeof value === "string" && valueText(value) === dash
          ? "Представление недоступно"
          : valueText(value);
      result.push({ key, label, children });
    }
  }
  return result;
}

const usages: Record<string, string> = {
  quarantine: "Карантин",
  identify_only: "Только идентификация",
  gtin_unverified: "GTIN не подтвержден",
  review: "Требуется проверка",
  usable: "Можно использовать",
  item_cost: "Себестоимость по номенклатуре",
  no_cost: "Себестоимость недоступна",
};

export function issueUsage(value: unknown) {
  return (
    usages[String(value)] || (value ? "Использование не определено" : dash)
  );
}
