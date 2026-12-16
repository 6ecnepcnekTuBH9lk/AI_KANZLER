"""Version database schema. Business keys are separate from the source representation."""

SCHEMA = """
CREATE TABLE master_metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE master_references (
 id INTEGER PRIMARY KEY, kind TEXT NOT NULL, key TEXT NOT NULL, payload TEXT NOT NULL,
 UNIQUE(kind, key, payload)
);
CREATE TABLE master_items (
 id TEXT PRIMARY KEY, code TEXT, article TEXT, name TEXT, name_search TEXT, bitrix TEXT,
 wb TEXT, lamoda TEXT, deleted INTEGER, kind TEXT, category TEXT, collection TEXT,
 brand TEXT, quality TEXT, owning_kind TEXT, owner TEXT, usage TEXT, uom TEXT, payload TEXT
);
CREATE TABLE master_characteristics (
 id TEXT PRIMARY KEY, owner TEXT, owner_kind TEXT, name TEXT, name_search TEXT, deleted INTEGER,
 bitrix TEXT, gtin TEXT, payload TEXT
);
CREATE TABLE master_variants (
 item TEXT NOT NULL, characteristic TEXT NOT NULL, origin TEXT NOT NULL,
 PRIMARY KEY(item, characteristic)
) WITHOUT ROWID;
CREATE TABLE master_packages (
 id TEXT PRIMARY KEY, owner TEXT, owner_kind TEXT, parent TEXT, unit TEXT, name TEXT,
 numerator TEXT, denominator TEXT, ratio_valid INTEGER, payload TEXT
);
CREATE TABLE master_barcodes (
 id INTEGER PRIMARY KEY, code TEXT, item TEXT, characteristic TEXT, package TEXT,
 is_gtin INTEGER, gtin_valid INTEGER, organization TEXT, identifiable INTEGER DEFAULT 0,
 quantity_valid INTEGER DEFAULT 0, payload TEXT
);
CREATE TABLE master_item_properties (
 id INTEGER PRIMARY KEY, item TEXT, property TEXT, name TEXT, source_line TEXT, value_type TEXT, payload TEXT
);
CREATE TABLE master_property_definitions (
 id TEXT NOT NULL, name TEXT, UNIQUE(id, name)
);
CREATE TABLE master_cost_history (
 id INTEGER PRIMARY KEY, item TEXT, characteristic TEXT, period TEXT, quantity TEXT,
 full_cost TEXT, purchase_cost TEXT, extra_cost TEXT, supply TEXT, valid INTEGER, payload TEXT
);
CREATE TABLE master_import_issues (
 id INTEGER PRIMARY KEY, severity TEXT NOT NULL, code TEXT NOT NULL, section TEXT NOT NULL,
 source_row TEXT NOT NULL, item TEXT, characteristic TEXT, barcode TEXT,
 usage TEXT NOT NULL, payload TEXT
);
"""

INSERTS = {
    "items": ("master_items", 19),
    "characteristics": ("master_characteristics", 9),
    "packages": ("master_packages", 10),
    "barcodes": ("master_barcodes", 9),
    "properties": ("master_item_properties", 6),
    "costs": ("master_cost_history", 10),
}
INDEXES = """
CREATE INDEX items_code ON master_items(code);
CREATE INDEX items_article ON master_items(article);
CREATE INDEX items_name ON master_items(name_search);
CREATE INDEX items_bitrix ON master_items(bitrix);
CREATE INDEX items_wb ON master_items(wb);
CREATE INDEX items_lamoda ON master_items(lamoda);
CREATE INDEX items_kind ON master_items(kind);
CREATE INDEX items_category ON master_items(category);
CREATE INDEX items_collection ON master_items(collection);
CREATE INDEX items_brand ON master_items(brand);
CREATE INDEX items_quality ON master_items(quality);
CREATE INDEX items_owner ON master_items(owner);
CREATE INDEX items_owning_kind ON master_items(owning_kind);
CREATE INDEX characteristics_owner ON master_characteristics(owner, owner_kind);
CREATE INDEX characteristics_name ON master_characteristics(owner,name_search);
CREATE INDEX characteristics_bitrix ON master_characteristics(bitrix);
CREATE INDEX barcodes_code ON master_barcodes(code);
CREATE INDEX barcodes_variant ON master_barcodes(item,characteristic,id);
CREATE INDEX barcodes_package ON master_barcodes(package,item);
CREATE INDEX props_item ON master_item_properties(item,property,id);
CREATE INDEX props_definition ON master_item_properties(property,name);
CREATE INDEX costs_variant ON master_cost_history(item,characteristic,period,id);
CREATE INDEX costs_item_period ON master_cost_history(item,period,id);
"""
ISSUE_INDEXES = """
CREATE INDEX issues_category ON master_import_issues(code,id);
CREATE INDEX issues_severity ON master_import_issues(severity,id);
CREATE INDEX issues_item ON master_import_issues(item,id);
"""

LABELS = {
    "missing_item": "Товар отсутствует в снимке.",
    "missing_characteristic": "Характеристика отсутствует в снимке.",
    "incompatible_owner": "Характеристика не принадлежит допустимой области товара.",
    "missing_variant": "Характеристики используются, но вариант не указан.",
    "missing_unit": "Нет базовой единицы измерения.",
    "missing_package": "Упаковка отсутствует или не указана.",
    "invalid_package_ratio": "Коэффициент не определен.",
    "invalid_gtin": "Формат или контрольная цифра GTIN не подтверждены.",
    "duplicate_barcode": "Код повторяется в нескольких строках.",
    "conflicting_barcode": "Код указывает на разные варианты или упаковки.",
    "duplicate_article": "Артикул повторяется.",
    "duplicate_bitrix": "Идентификатор Битрикс повторяется.",
    "duplicate_characteristic_name": "Название характеристики повторяется у владельца.",
    "duplicate_property_name": "Разные свойства имеют одинаковое название.",
    "variant_without_cost": "Для варианта нет пригодных записей плановой стоимости.",
    "missing_supply": "Документ поставки отсутствует.",
    "empty_characteristic": "В записи стоимости не указана характеристика.",
    "empty_characteristic_name": "Имя характеристики отсутствует.",
    "deleted": "Есть пометка удаления.",
    "reference_variations": "Сохранены разные исходные представления ссылки.",
    "missing_package_parent": "Родитель упаковки отсутствует в снимке.",
    "invalid_cost": "Дата, цена или количество не отвечают контракту.",
    "invalid_record": "Не заполнен обязательный ключ или тип значения неверен.",
}
