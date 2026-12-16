"""Build and validate an isolated, immutable master snapshot."""

import json
import re
import sqlite3
from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from time import perf_counter
from uuid import UUID

from .schema import INDEXES, INSERTS, ISSUE_INDEXES, SCHEMA
from .stream import COUNTERS, InvalidSnapshot, Reader, encode

ITEM, CHARACTERISTIC, PACKAGE = (
    "ИдентификаторНоменклатуры",
    "ИдентификаторХарактеристики",
    "ИдентификаторУпаковки",
)
NO_CHARACTERISTICS = "НеИспользовать"
INDIVIDUAL = "ИндивидуальныеДляНоменклатуры"
COMMON = "ОбщиеДляВидаНоменклатуры"
SAFE_STAGES = (
    "Источник",
    "Копирование",
    "Метаданные и потоковый импорт",
    "Счетчики",
    "Индексы",
    "Связи и варианты",
    "Качество",
    "Активация",
    "Очистка",
)
BATCH = 1500


def guid(value):
    if not isinstance(value, str) or len(value) != 36:
        return ""
    try:
        parsed = UUID(value)
    except ValueError:
        return ""
    return str(parsed) if parsed.int else ""


def foreign_key(value):
    if value in ("", None, "00000000-0000-0000-0000-000000000000"):
        return ""
    return guid(value) or (value if isinstance(value, str) else "(invalid-reference)")


def ref(value):
    if not isinstance(value, dict):
        return ""
    return guid(value.get("Идентификатор")) or text(value.get("Код"))


def kind(value):
    return text(value.get("Тип")) if isinstance(value, dict) else ""


def text(value):
    return value if isinstance(value, str) else ""


def exact(value):
    return str(value) if type(value) in {int, Decimal} else None


def positive(value):
    return type(value) in {int, Decimal} and value > 0


def date_value(value):
    if not isinstance(value, str):
        return False
    try:
        datetime.fromisoformat(value)
    except ValueError:
        return False
    return len(value) >= 10


def gtin(value):
    return (
        len(value) in {8, 12, 13, 14}
        and re.fullmatch("[0-9]+", value) is not None
        and (sum(int(c) * (1 if j % 2 == 0 else 3) for j, c in enumerate(reversed(value))) % 10 == 0)
    )


def quoted_decimal(value):
    return str(value) if isinstance(value, Decimal) else value


def reference_encoder(connection):
    @lru_cache(maxsize=16384)
    def save(ref_kind, key, payload):
        connection.execute(
            "INSERT OR IGNORE INTO master_references(kind,key,payload) VALUES (?,?,?)",
            (ref_kind, key, payload),
        )
        return connection.execute(
            "SELECT id FROM master_references WHERE kind=? AND key=? AND payload=?", (ref_kind, key, payload)
        ).fetchone()[0]

    def normalize(value):
        if isinstance(value, dict):
            ref_kind = kind(value)
            if ref_kind and ref(value) and "Представление" in value:
                return {"$master_ref": save(ref_kind, ref(value), encode(value))}
            return {key: normalize(member) for key, member in value.items()}
        if isinstance(value, list):
            return [normalize(member) for member in value]
        return value

    return normalize


def projection(section, row):
    i, c, p = (foreign_key(row.get(k)) for k in (ITEM, CHARACTERISTIC, PACKAGE))
    if section == "items":
        name = text(row.get("Наименование"))
        category_fields = (
            "ВидНоменклатуры",
            "ТоварнаяКатегория",
            "КоллекцияНоменклатуры",
            "Марка",
            "Качество",
        )
        return (
            i,
            text(row.get("Код")),
            text(row.get("Артикул")),
            name,
            name.casefold(),
            text(row.get("Б_Идентификатор")),
            text(row.get("Арт_АртикулВайлдберрис")),
            text(row.get("Арт_АртикулЛамода")),
            int(row.get("ПометкаУдаления") is True),
            *(ref(row.get(k)) for k in category_fields),
            ref(row.get("ВидНоменклатуры")),
            ref(row.get("ВладелецХарактеристик")),
            ref(row.get("ИспользованиеХарактеристик")),
            ref(row.get("ЕдиницаИзмерения")),
        )
    if section == "characteristics":
        owner = row.get("Владелец")
        name = text(row.get("Наименование"))
        return (
            c,
            guid(row.get("ИдентификаторВладельца")) or ref(owner),
            kind(owner),
            name,
            name.casefold(),
            int(row.get("ПометкаУдаления") is True),
            text(row.get("Б_Идентификатор")),
            text(row.get("КиЗГИСМGTIN")),
        )
    if section == "packages":
        owner = row.get("Владелец")
        num, den = row.get("Числитель"), row.get("Знаменатель")
        return (
            p,
            ref(owner),
            kind(owner),
            ref(row.get("Родитель")),
            ref(row.get("ЕдиницаИзмерения")),
            text(row.get("Наименование")),
            exact(num),
            exact(den),
            int(positive(num) and positive(den)),
        )
    if section == "barcodes":
        code = text(row.get("Штрихкод"))
        return (
            code,
            i,
            c,
            p,
            int(row.get("ЭтоGTIN") is True),
            int(gtin(code)),
            ref(row.get("ОрганизацияGTIN")),
        )
    if section == "properties":
        return (
            i,
            guid(row.get("ИдентификаторСвойства")),
            text(row.get("Свойство")),
            exact(row.get("НомерСтроки")),
            text(row.get("ТипЗначения")),
        )
    period = row.get("Период")
    qty, cost = row.get("КоличествоЗакупки"), row.get("ЦенаПолнаяРегл")
    return (
        i,
        c,
        text(period),
        exact(qty),
        exact(cost),
        exact(row.get("ЦенаЗакупкиРегл")),
        exact(row.get("ЦенаДопРасходовРегл")),
        guid(row.get("ИдентификаторДокументаПоставки")),
        int(date_value(period) and positive(qty) and positive(cost)),
    )


def insert_sql(section):
    table, columns = INSERTS[section]
    if section == "barcodes":
        columns = 8
        table += "(code,item,characteristic,package,is_gtin,gtin_valid,organization,payload)"
    elif section == "properties":
        table += "(item,property,name,source_line,value_type,payload)"
    elif section == "costs":
        table += (
            "(item,characteristic,period,quantity,full_cost,purchase_cost,extra_cost,supply,valid,payload)"
        )
    return f"INSERT INTO {table} VALUES ({','.join('?' for _ in range(columns))})"


def record_issue(db, code, section, number, payload):
    db.execute(
        "INSERT INTO master_import_issues(severity,code,section,source_row,usage,payload) "
        "VALUES ('local',?,?,?,'quarantine',?)",
        (code, section, str(number), payload),
    )


def consume(db, reader, size, progress, space):
    metadata, counts, pending = {}, Counter(), defaultdict(list)
    normalize = reference_encoder(db)
    sql = {key: insert_sql(key) for key in INSERTS}
    total = 0
    for section, obj in reader.rows():
        if section in {"metadata", "diagnostics"}:
            metadata[section] = obj
            if section == "metadata":
                validate_metadata(obj)
            continue
        counts[section] += 1
        total += 1
        fields = projection(section, obj)
        payload = encode(normalize(obj))
        bad_key = section in {"items", "characteristics", "packages"} and not guid(fields[0])
        if bad_key:
            record_issue(db, "invalid_record", section, counts[section], payload)
        else:
            pending[section].append((*fields, payload))
        if len(pending[section]) == BATCH:
            db.executemany(sql[section], pending[section])
            pending[section].clear()
        if total % 18000 == 0:
            db.commit()
            space()
            fraction = min(1, reader.bytes_read / max(1, size))
            progress(25 + int(fraction * 42), f"Потоковый импорт. Прочитано строк: {total}.")
    for section, rows in pending.items():
        db.executemany(sql[section], rows)
    db.commit()
    return metadata, {key: counts[key] for key in COUNTERS}


def validate_metadata(meta):
    if type(meta.get("ВерсияСхемы")) is not int or meta["ВерсияСхемы"] != 1:
        raise InvalidSnapshot("Поддерживается версия схемы 1.")
    if not guid(meta.get("ИдентификаторВыгрузки")) or not date_value(meta.get("ДатаВыгрузки")):
        raise InvalidSnapshot("Некорректный идентификатор или дата выгрузки.")
    if meta.get("Режим") != "ПолныйСнимок" or not text(meta.get("Источник")).strip():
        raise InvalidSnapshot("Ожидается полный снимок с заполненным источником.")


def validate_counts(db, metadata, counts):
    diagnostics = metadata["diagnostics"]
    if not date_value(diagnostics.get("ДатаОкончания")):
        raise InvalidSnapshot("В диагностике отсутствует дата окончания.")
    if any(
        type(diagnostics.get(field)) is not int or diagnostics[field] != counts[key]
        for key, field in COUNTERS.items()
    ):
        raise InvalidSnapshot("Контрольные счетчики не совпадают с входными массивами.")
    for key in ("items", "characteristics", "packages"):
        actual = db.execute(f"SELECT count(*) FROM {INSERTS[key][0]}").fetchone()[0]
        if not actual and (counts[key] or key == "items"):
            raise InvalidSnapshot("Основной раздел не содержит пригодных ключей.")
    for key, value in metadata.items():
        db.execute("INSERT INTO master_metadata VALUES (?,?)", (key, encode(value)))


def add_issues(db, severity, code, section, usage, query):
    db.execute(
        "INSERT INTO master_import_issues(severity,code,section,usage,source_row,item,characteristic,barcode) "
        f"SELECT ?,?,?,?, CAST(src AS TEXT), item, characteristic, barcode FROM ({query})",
        (severity, code, section, usage),
    )


def link_query(table):
    return (
        f"SELECT s.id AS src,s.item,s.characteristic,"
        f"{'s.code' if table == 'master_barcodes' else 'NULL'} AS barcode "
        f"FROM {table} s LEFT JOIN master_items i ON i.id=s.item "
        "LEFT JOIN master_characteristics c ON c.id=s.characteristic "
        "LEFT JOIN master_variants v ON v.item=s.item AND v.characteristic=s.characteristic "
    )


def simple_query(table, field="item", characteristic="NULL", barcode="NULL"):
    return f"SELECT id AS src,{field} AS item,{characteristic} AS characteristic,{barcode} AS barcode FROM {table}"


def validate_links(db):
    db.execute(
        "INSERT INTO master_variants SELECT id,'','no_characteristics' FROM master_items WHERE usage=?",
        (NO_CHARACTERISTICS,),
    )
    db.execute(
        "INSERT INTO master_variants "
        "SELECT i.id,c.id,'individual' FROM master_characteristics c JOIN master_items i ON i.id=c.owner "
        "WHERE c.owner_kind=? AND i.usage=?",
        ("Справочник.Номенклатура", INDIVIDUAL),
    )
    db.execute(
        "INSERT INTO master_variants "
        "SELECT i.id,c.id,'shared' FROM master_characteristics c "
        "JOIN master_items i ON i.usage=? AND (i.owning_kind=c.owner OR i.owner=c.owner) "
        "WHERE c.owner_kind=?",
        (COMMON, "Справочник.ВидыНоменклатуры"),
    )
    for table, section in (("master_barcodes", "barcodes"), ("master_cost_history", "costs")):
        base = link_query(table)
        add_issues(db, "local", "missing_item", section, "quarantine", base + "WHERE i.id IS NULL")
        add_issues(
            db,
            "local",
            "missing_characteristic",
            section,
            "quarantine",
            base + "WHERE s.characteristic<>'' AND c.id IS NULL",
        )
        add_issues(
            db,
            "local",
            "incompatible_owner",
            section,
            "quarantine",
            base + "WHERE i.id IS NOT NULL AND c.id IS NOT NULL AND v.item IS NULL",
        )
    add_issues(
        db,
        "local",
        "missing_item",
        "characteristics",
        "quarantine",
        simple_query("master_characteristics", "owner", "id")
        + " WHERE owner_kind='Справочник.Номенклатура' AND NOT EXISTS "
        "(SELECT 1 FROM master_items i WHERE i.id=master_characteristics.owner)",
    )
    add_issues(
        db,
        "local",
        "missing_item",
        "properties",
        "quarantine",
        simple_query("master_item_properties")
        + " WHERE NOT EXISTS (SELECT 1 FROM master_items i WHERE i.id=master_item_properties.item)",
    )
    add_issues(
        db,
        "local",
        "invalid_record",
        "properties",
        "quarantine",
        simple_query("master_item_properties") + " WHERE property=''",
    )
    add_issues(
        db,
        "local",
        "invalid_cost",
        "costs",
        "quarantine",
        simple_query("master_cost_history", characteristic="characteristic") + " WHERE valid=0",
    )
    db.execute(
        "UPDATE master_cost_history SET valid=0 WHERE valid=1 AND ("
        "NOT EXISTS (SELECT 1 FROM master_items i WHERE i.id=master_cost_history.item) OR "
        "(characteristic<>'' AND NOT EXISTS (SELECT 1 FROM master_variants v "
        "WHERE v.item=master_cost_history.item AND v.characteristic=master_cost_history.characteristic)))"
    )
    db.execute(
        "INSERT INTO master_property_definitions "
        "SELECT DISTINCT property,name FROM master_item_properties WHERE property<>''"
    )


def check_barcodes(db):
    base = simple_query("master_barcodes", characteristic="characteristic", barcode="code")
    add_issues(db, "local", "invalid_record", "barcodes", "quarantine", base + " WHERE code=''")
    add_issues(
        db,
        "local",
        "missing_variant",
        "barcodes",
        "quarantine",
        link_query("master_barcodes") + "WHERE i.id IS NOT NULL AND s.characteristic='' AND v.item IS NULL",
    )
    add_issues(
        db,
        "local",
        "missing_package",
        "barcodes",
        "identify_only",
        base + " WHERE NOT EXISTS (SELECT 1 FROM master_packages p WHERE p.id=master_barcodes.package)",
    )
    add_issues(
        db,
        "local",
        "invalid_package_ratio",
        "barcodes",
        "identify_only",
        base
        + " WHERE EXISTS (SELECT 1 FROM master_packages p WHERE p.id=master_barcodes.package AND p.ratio_valid=0)",
    )
    add_issues(
        db,
        "warning",
        "invalid_gtin",
        "barcodes",
        "gtin_unverified",
        base + " WHERE is_gtin=1 AND gtin_valid=0",
    )
    db.execute(
        "CREATE TEMP TABLE repeated_codes AS SELECT code, "
        "(min(item)<>max(item) OR min(characteristic)<>max(characteristic) OR min(package)<>max(package)) AS conflict "
        "FROM master_barcodes WHERE code<>'' GROUP BY code HAVING count(*)>1"
    )
    db.execute("CREATE UNIQUE INDEX repeated_code ON repeated_codes(code)")
    for conflict, severity, code, usage in (
        (0, "warning", "duplicate_barcode", "usable"),
        (1, "local", "conflicting_barcode", "quarantine"),
    ):
        add_issues(
            db,
            severity,
            code,
            "barcodes",
            usage,
            base + f" WHERE code IN (SELECT code FROM repeated_codes WHERE conflict={conflict})",
        )
    db.execute(
        "UPDATE master_barcodes SET identifiable=1 WHERE code<>'' AND EXISTS (SELECT 1 FROM master_variants v "
        "WHERE v.item=master_barcodes.item AND v.characteristic=master_barcodes.characteristic) "
        "AND NOT EXISTS (SELECT 1 FROM repeated_codes r WHERE r.code=master_barcodes.code AND r.conflict=1)"
    )
    db.execute(
        "UPDATE master_barcodes SET quantity_valid=1 WHERE identifiable=1 "
        "AND EXISTS(SELECT 1 FROM master_packages p WHERE p.id=master_barcodes.package AND p.ratio_valid=1) "
        "AND EXISTS(SELECT 1 FROM master_items i WHERE i.id=master_barcodes.item AND i.uom<>'')"
    )


def warn_quality(db):
    for table, section, base, rules in (
        (
            "master_items",
            "items",
            simple_query("master_items", "id"),
            (
                ("local", "missing_unit", "identify_only", "uom=''"),
                ("warning", "deleted", "review", "deleted=1"),
                (
                    "warning",
                    "duplicate_article",
                    "review",
                    "article IN (SELECT article FROM master_items WHERE article<>'' GROUP BY article HAVING count(*)>1)",
                ),
                (
                    "warning",
                    "duplicate_bitrix",
                    "review",
                    "bitrix IN (SELECT bitrix FROM master_items WHERE bitrix<>'' GROUP BY bitrix HAVING count(*)>1)",
                ),
            ),
        ),
        (
            "master_characteristics",
            "characteristics",
            simple_query("master_characteristics", "owner", "id"),
            (
                ("warning", "empty_characteristic_name", "review", "name=''"),
                ("warning", "deleted", "review", "deleted=1"),
                (
                    "warning",
                    "duplicate_bitrix",
                    "review",
                    "bitrix IN (SELECT bitrix FROM master_characteristics WHERE bitrix<>'' GROUP BY bitrix HAVING count(*)>1)",
                ),
                (
                    "warning",
                    "duplicate_characteristic_name",
                    "review",
                    (
                        "(owner,name_search) IN (SELECT owner,name_search FROM master_characteristics "
                        "WHERE owner<>'' AND name_search<>'' GROUP BY owner,name_search HAVING count(*)>1)"
                    ),
                ),
            ),
        ),
        (
            "master_cost_history",
            "costs",
            simple_query("master_cost_history", characteristic="characteristic"),
            (
                ("warning", "missing_supply", "usable", "supply=''"),
                ("warning", "empty_characteristic", "item_cost", "characteristic=''"),
            ),
        ),
        (
            "master_item_properties",
            "properties",
            simple_query("master_item_properties"),
            (
                (
                    "warning",
                    "duplicate_property_name",
                    "usable",
                    "name IN (SELECT name FROM master_property_definitions GROUP BY name HAVING count(DISTINCT id)>1)",
                ),
            ),
        ),
    ):
        for severity, code, usage, condition in rules:
            add_issues(db, severity, code, section, usage, base + " WHERE " + condition)
    add_issues(
        db,
        "local",
        "invalid_package_ratio",
        "packages",
        "identify_only",
        simple_query("master_packages", "NULL") + " WHERE ratio_valid=0",
    )
    add_issues(
        db,
        "local",
        "missing_package_parent",
        "packages",
        "review",
        simple_query("master_packages", "NULL")
        + " WHERE parent<>'' AND NOT EXISTS(SELECT 1 FROM master_packages p WHERE p.id=master_packages.parent)",
    )
    add_issues(
        db,
        "warning",
        "reference_variations",
        "references",
        "usable",
        simple_query("master_references", "NULL")
        + " WHERE (kind,key) IN (SELECT kind,key FROM master_references GROUP BY kind,key HAVING count(*)>1)",
    )
    add_issues(
        db,
        "warning",
        "variant_without_cost",
        "variants",
        "no_cost",
        "SELECT v.item||':'||v.characteristic AS src,v.item,v.characteristic,NULL AS barcode "
        "FROM master_variants v WHERE NOT EXISTS(SELECT 1 FROM master_cost_history c "
        "WHERE c.item=v.item AND c.characteristic=v.characteristic AND c.valid=1)",
    )


def build(source: Path, target: Path, progress, space, signature=None):
    started = perf_counter()
    timings = {}
    with closing(sqlite3.connect(target)) as db:
        db.execute("PRAGMA journal_mode=DELETE")
        db.execute("PRAGMA temp_store=FILE")
        db.execute("PRAGMA cache_size=-32768")
        db.executescript(SCHEMA)
        try:
            with source.open("rb") as stream:
                reader = Reader(stream)
                metadata, counts = consume(db, reader, source.stat().st_size, progress, space)
                if signature and (
                    reader.bytes_read != signature["bytes"]
                    or reader.sha256.hexdigest() != signature["sha256"]
                ):
                    raise InvalidSnapshot("Контрольная сумма локальной копии не совпала.")
        except sqlite3.IntegrityError:
            raise InvalidSnapshot("В основных сущностях найдены повторяющиеся GUID.") from None
        except InvalidSnapshot:
            raise
        except (ValueError, ArithmeticError, RecursionError):
            raise InvalidSnapshot("Недопустимая кодировка, число или вложенность JSON.") from None
        timings["stream"] = round(perf_counter() - started, 3)
        progress(69, "Сверка счетчиков выгрузки.")
        validate_counts(db, metadata, counts)
        begin = perf_counter()
        progress(72, "Построение поисковых индексов.")
        db.executescript(INDEXES)
        timings["indexes"] = round(perf_counter() - begin, 3)
        begin = perf_counter()
        space()
        progress(82, "Проверка связей и формирование товарных вариантов.")
        validate_links(db)
        check_barcodes(db)
        progress(88, "Контроль качества снимка.")
        warn_quality(db)
        db.executescript(ISSUE_INDEXES)
        db.execute("ANALYZE")
        db.commit()
        if db.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
            raise InvalidSnapshot("Не удалось подтвердить целостность SQLite.")
        timings["validation"] = round(perf_counter() - begin, 3)
        summary = {
            "counts": counts,
            **{
                k: db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
                for k, table in (
                    ("variants", "master_variants"),
                    ("references", "master_references"),
                    ("property_definitions", "master_property_definitions"),
                )
            },
            "issues": {
                f"{s}:{c}:{section}": n
                for s, c, section, n in db.execute(
                    "SELECT severity,code,section,count(*) FROM master_import_issues GROUP BY severity,code,section"
                )
            },
            "quarantine": db.execute(
                "SELECT count(*) FROM master_import_issues WHERE usage='quarantine'"
            ).fetchone()[0],
            "timings": timings,
        }
    return json.loads(encode(metadata)), summary
