"""Read API for a pinned SQLite version, including bulk lookups."""

import json
from collections import defaultdict
from contextlib import contextmanager
from decimal import Decimal
from itertools import batched, chain
from unicodedata import normalize

FILTERS = {
    "kind": "kind",
    "category": "category",
    "collection": "collection",
    "brand": "brand",
    "quality": "quality",
    "deleted": "deleted",
}
from .schema import LABELS

FILTER_KINDS = {
    "kind": "Справочник.ВидыНоменклатуры",
    "category": "Справочник.ТоварныеКатегории",
    "collection": "Справочник.КоллекцииНоменклатуры",
    "brand": "Справочник.Марки",
    "quality": "Перечисление.ГрадацииКачества",
}

ITEM_PRESENTATIONS = {"brand": "Марка", "collection": "КоллекцияНоменклатуры"}
COST_REFERENCES = {
    "ДокументПоставки": ("ИдентификаторДокументаПоставки", "document"),
    "СкладПоставки": ("ИдентификаторСкладаПоставки", "warehouse"),
    "ЗаказПоставщику": ("ИдентификаторЗаказаПоставщику", "document"),
    "ДокументОплаты": ("ИдентификаторДокументаОплаты", "document"),
}
SORTS = {
    "code": "code",
    "article": "text_order(article)",
    "name": "text_order(name_search)",
    "id": "id",
    "brand": "text_order(brand_label)",
    "collection": "text_order(collection_label)",
}


def text_order(value):
    if not value:
        return None
    return normalize("NFC", value).strip().casefold().replace("ё", "е") or None


def item_presentation(field):
    return (
        "NULLIF(TRIM(COALESCE("
        "(SELECT json_extract(r.payload,'$.Представление') FROM master_references r "
        f"""WHERE r.id=json_extract(master_items.payload,'$.{field}."$master_ref"')),"""
        f"json_extract(master_items.payload,'$.{field}.Представление'))),'')"
    )


CHILDREN = {
    "characteristics": (
        "master_characteristics c JOIN master_variants v ON v.characteristic=c.id",
        "v.item",
        "c.id",
        "c.*",
    ),
    "barcodes": ("master_barcodes b", "b.item", "b.id", "b.*"),
    "packages": ("master_packages p", "p.id", "p.id", "p.*"),
    "properties": ("master_item_properties p", "p.item", "p.property,p.id", "p.*"),
    "costs": ("master_cost_history c", "c.item", "c.period DESC,c.id", "c.*"),
    "issues": (
        "master_import_issues i",
        "i.item",
        "i.id",
        "i.id,i.severity,i.code,i.section,i.source_row,i.item,i.characteristic,i.barcode,i.usage",
    ),
}


class MasterData:
    def __init__(self, store):
        self.store = store

    def get_active_version(self):
        return self.store.active()

    @contextmanager
    def snapshot(self, identifier=None):
        with self.store.pinned(identifier) as (version, db):
            yield Catalog(version, db)


class Catalog:
    def __init__(self, version, db):
        self.version, self.db = version, db

    def rows(self, sql, args=()):
        return [dict(row) for row in self.db.execute(sql, args)]

    def page(self, table, where, params, order, offset, limit, columns="*"):
        rows = self.rows(
            f"SELECT {columns} FROM {table} WHERE {where} ORDER BY {order} LIMIT ? OFFSET ?",
            (*params, limit, offset),
        )
        count = self.db.execute(f"SELECT count(*) FROM {table} WHERE {where}", params).fetchone()[0]
        return {"items": rows, "total": count, "version": self.version["id"]}

    def unpack(self, rows):
        def ref_ids(v):
            if isinstance(v, dict):
                if v.keys() == {"$master_ref"}:
                    yield v["$master_ref"]
                else:
                    yield from chain.from_iterable(map(ref_ids, v.values()))
            elif isinstance(v, list):
                yield from chain.from_iterable(map(ref_ids, v))

        def restore(v):
            if isinstance(v, dict):
                if v.keys() == {"$master_ref"}:
                    return mapping[v["$master_ref"]]
                return {k: restore(x) for k, x in v.items()}
            if isinstance(v, list):
                return list(map(restore, v))
            # JSON consumers based on JavaScript cannot represent larger integers exactly.
            if isinstance(v, Decimal) or (type(v) is int and abs(v) >= 2**53):
                return str(v)
            return v

        sources = []
        references = set()
        for row in rows:
            source = row.pop("payload", None)
            if source:
                obj = json.loads(source, parse_float=Decimal)
                sources.append((row, obj))
                references.update(ref_ids(obj))
        mapping = {}
        for batch in batched(references, 400):
            mapping.update(
                (key, restore(json.loads(payload, parse_float=Decimal)))
                for key, payload in self.db.execute(
                    f"SELECT id,payload FROM master_references WHERE id IN ({','.join('?' for _ in batch)})",
                    batch,
                )
            )
        for row, obj in sources:
            row["source"] = restore(obj)
        return rows

    def list_items(self, q, filters, sort, descending, offset, limit):
        conditions, params = [], []
        if q:
            conditions.append(
                "(id=? OR code=? OR article=? OR wb=? OR lamoda=? OR bitrix=? OR "
                "name_search LIKE ? ESCAPE '\\' OR id IN (SELECT item FROM master_barcodes WHERE code=?))"
            )
            escaped = q.casefold().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            params.extend((q.lower(), q, q, q, q, q, f"%{escaped}%", q))
        for key, column in FILTERS.items():
            value = filters.get(key)
            if value is not None:
                conditions.append(f"{column}=?")
                params.append(value)
        direction = "DESC" if descending else "ASC"
        # Keep the default code sort indexed. Empty codes already come last in descending order.
        key = "NULLIF(code,'')" if sort == "code" and not descending else SORTS[sort]
        order = f"{key} {direction} NULLS LAST,id"
        fields = "id,code,article,name,bitrix,deleted,kind,category,collection,brand,quality"
        if sort in ITEM_PRESENTATIONS:
            fields += f",{item_presentation(ITEM_PRESENTATIONS[sort])} AS {sort}_label"
        if sort not in {"code", "id"}:
            self.db.create_function("text_order", 1, text_order, deterministic=True)
        page = self.page(
            "master_items",
            " AND ".join(conditions) or "1",
            params,
            order,
            offset,
            limit,
            fields,
        )
        ids = [row["id"] for row in page["items"]]
        if not ids:
            return page
        labels = ",".join(
            f"{item_presentation(field)} AS {key}_label"
            for key, field in ITEM_PRESENTATIONS.items()
            if key != sort
        )
        presentations = {
            row["id"]: row
            for row in self.rows(
                f"SELECT id,{labels},json_extract(payload,'$.ПометкаУдаления') AS deletion "
                f"FROM master_items WHERE id IN ({','.join('?' for _ in ids)})",
                ids,
            )
        }
        for row in page["items"]:
            row.update(presentations[row["id"]])
        return page

    def filter_values(self):
        return {
            col: self.rows(
                "SELECT value,label FROM (SELECT k AS value,"
                "(SELECT NULLIF(TRIM(json_extract(r.payload,'$.Представление')),'') "
                "FROM master_references r WHERE r.kind=? AND r.key=k "
                "AND NULLIF(TRIM(json_extract(r.payload,'$.Представление')),'') IS NOT NULL "
                "ORDER BY r.id LIMIT 1) AS label "
                f"FROM (SELECT DISTINCT {col} k FROM master_items WHERE {col}<>'')) "
                "WHERE label IS NOT NULL ORDER BY label,value LIMIT 500",
                (kind,),
            )
            for col, kind in FILTER_KINDS.items()
        }

    def get_item(self, item_id):
        rows = self.unpack(self.rows("SELECT * FROM master_items WHERE id=?", (item_id,)))
        return rows[0] if rows else None

    def get_item_by_code(self, code):
        return self.unpack(self.rows("SELECT * FROM master_items WHERE code=? ORDER BY id", (code,)))

    def find_items_by_article(self, article):
        return self.unpack(self.rows("SELECT * FROM master_items WHERE article=? ORDER BY id", (article,)))

    def children(self, item, section, offset=0, limit=100, characteristic=None):
        table, column, order, fields = CHILDREN[section]
        if section == "packages":
            where = "p.id IN (SELECT DISTINCT package FROM master_barcodes WHERE item=?)"
        else:
            where = f"{column}=?"
        params = [item]
        if characteristic is not None and section in {"barcodes", "costs"}:
            where += " AND characteristic=?"
            params.append(characteristic)
        page = self.page(table, where, params, order, offset, limit, fields)
        rows = self.unpack(page["items"])
        if section in {"barcodes", "costs", "issues"}:
            self.attach_labels(
                rows, "characteristic", "master_characteristics", "name", "Характеристика не найдена"
            )
        if section == "barcodes":
            self.attach_labels(rows, "package", "master_packages", "name", "Упаковка не найдена")
        if section == "issues":
            self.label_issues(rows)
        if section == "costs":
            self.cost_reference_labels(rows)
        return page

    def attach_labels(self, rows, key, table, expression, missing):
        ids = tuple(dict.fromkeys(row[key] for row in rows if row.get(key)))
        names = (
            dict(
                self.db.execute(
                    f"SELECT id,{expression} FROM {table} WHERE id IN ({','.join('?' for _ in ids)})",
                    ids,
                )
            )
            if ids
            else {}
        )
        for row in rows:
            value = row.get(key)
            row[f"{key}_label"] = names.get(value, missing) if value else None

    def cost_reference_labels(self, rows):
        links = []
        for row in rows:
            source = row.get("source", {})
            keys = {
                field: (family, identifier.lower())
                for field, (source_key, family) in COST_REFERENCES.items()
                if isinstance(identifier := source.get(source_key), str) and identifier
            }
            links.append(keys)
        ids = list(dict.fromkeys(key for link in links for _, key in link.values()))
        if not ids:
            return
        presentations = {
            (row["family"], row["key"]): row["label"]
            for row in self.rows(
                "SELECT family,key,min(label) AS label FROM ("
                "SELECT CASE WHEN kind='Справочник.Склады' THEN 'warehouse' ELSE 'document' END AS family,"
                "key,NULLIF(TRIM(json_extract(payload,'$.Представление')),'') AS label "
                "FROM master_references WHERE (kind='Справочник.Склады' OR kind GLOB 'Документ.*') "
                f"AND key IN ({','.join('?' for _ in ids)})) "
                "GROUP BY family,key HAVING count(DISTINCT label)=1",
                ids,
            )
        }
        for row, keys in zip(rows, links, strict=True):
            row["cost_reference_labels"] = {
                field: presentations[key] for field, key in keys.items() if key in presentations
            }

    def label_issues(self, rows):
        for row in rows:
            row["message"] = LABELS.get(row["code"], "Неклассифицированная проблема")

    def get_characteristics(self, item_id, offset=0, limit=100):
        return self.children(item_id, "characteristics", offset, limit)

    def get_barcodes(self, item_id, characteristic_id=None, offset=0, limit=100):
        return self.children(item_id, "barcodes", offset, limit, characteristic_id)

    def get_item_properties(self, item_id, offset=0, limit=100):
        return self.children(item_id, "properties", offset, limit)

    def get_cost_history(self, item_id, characteristic_id=None, offset=0, limit=100):
        return self.children(item_id, "costs", offset, limit, characteristic_id)

    def issue_filters(self, severity, code, item):
        conditions, params = [], []
        for key, value in (("severity", severity), ("code", code), ("item", item)):
            if value:
                conditions.append(f"{key}=?")
                params.append(value)
        return " AND ".join(conditions) or "1", params

    def issues(self, severity=None, code=None, item=None, offset=0, limit=100):
        where, params = self.issue_filters(severity, code, item)
        page = self.page("master_import_issues i", where, params, "id", offset, limit, CHILDREN["issues"][3])
        rows = page["items"]
        self.attach_labels(
            rows, "characteristic", "master_characteristics", "name", "Характеристика не найдена"
        )
        self.attach_labels(
            rows,
            "item",
            "master_items",
            "COALESCE(NULLIF(code,''),NULLIF(name,''),'Товар')",
            "Товар не найден",
        )
        self.label_issues(rows)
        return {**page, "labels": LABELS}

    def issue_rows(self, severity=None, code=None, item=None):
        where, params = self.issue_filters(severity, code, item)
        return self.db.execute(
            f"SELECT severity,code,section,source_row,item,characteristic,barcode,usage "
            f"FROM master_import_issues WHERE {where} ORDER BY id",
            params,
        )

    def bulk(self, table, keys, fields, decode=False):
        found = defaultdict(list)
        for batch in batched(dict.fromkeys(keys), 400):
            placeholders = ",".join("(" + ",".join("?" for _ in fields) + ")" for _ in batch)
            rows = self.rows(
                f"SELECT * FROM {table} WHERE ({','.join(fields)}) IN (VALUES {placeholders})",
                tuple(chain.from_iterable(batch)),
            )
            if decode:
                self.unpack(rows)
            for row in rows:
                found[tuple(row[f] for f in fields)].append(row)
        return found

    def _lookup(self, table, keys, fields, decode=False):
        keys = list(dict.fromkeys(map(tuple, keys)))
        found = self.bulk(table, keys, fields, decode)
        return {
            "version": self.version["id"],
            "results": [
                {
                    "key": key,
                    "candidates": found.get(key, []),
                    "missing": not found.get(key),
                    "ambiguous": len(found.get(key, [])) > 1,
                }
                for key in keys
            ],
        }

    def find_barcodes(self, codes):
        lookup = self._lookup("master_barcodes", ((code,) for code in codes), ("code",))
        for r in lookup["results"]:
            r["ambiguous"] = (
                len({(v["item"], v["characteristic"], v["package"]) for v in r["candidates"]}) > 1
            )
            for row in r["candidates"]:
                row.pop("payload", None)
        return lookup

    def find_variants_by_barcode(self, barcode):
        return self.find_barcodes([barcode])

    def get_items(self, ids):
        return self._lookup("master_items", ((i,) for i in ids), ("id",), True)

    def get_variants(self, pairs):
        return self._lookup("master_variants", pairs, ("item", "characteristic"))

    def matching_variants(self, keys, *, by_item=False):
        """Read presentation and eligibility from the same pinned version."""
        fields = ("v.item",) if by_item else ("v.item", "v.characteristic")
        keys = ((key,) for key in keys) if by_item else keys
        for batch in batched(dict.fromkeys(keys), 400):
            placeholders = ",".join("(" + ",".join("?" for _ in fields) + ")" for _ in batch)
            yield from self.rows(
                "SELECT v.item,v.characteristic,v.origin,master_items.code,master_items.name,article,wb,lamoda,"
                "master_items.deleted, c.deleted AS characteristic_deleted,c.name AS size,"
                f"{item_presentation('Марка')} AS brand,{item_presentation('КоллекцияНоменклатуры')} AS collection "
                "FROM master_variants v JOIN master_items ON master_items.id=v.item "
                "LEFT JOIN master_characteristics c ON c.id=v.characteristic "
                f"WHERE ({','.join(fields)}) IN (VALUES {placeholders}) ORDER BY v.item,v.characteristic",
                tuple(chain.from_iterable(batch)),
            )

    def matching_articles(self):
        return self.db.execute("SELECT id,article,wb,lamoda FROM master_items")

    def get_cost_histories(self, pairs):
        lookup = self._lookup("master_cost_history", pairs, ("item", "characteristic"), True)
        for item in lookup["results"]:
            # Multiple dated rows are a history, not an ambiguous match.
            item["ambiguous"] = False
            item["candidates"].sort(key=lambda row: (row["period"], row["id"]))
        return lookup

    def iter_item_costs(self, items):
        for batch in batched(dict.fromkeys(items), 400):
            marks = ",".join("?" for _ in batch)
            yield from self.db.execute(
                "SELECT item,period,quantity,full_cost FROM master_cost_history "
                f"WHERE valid=1 AND item IN ({marks})",
                batch,
            )

    def item_categories(self, items):
        field = item_presentation("ТоварнаяКатегория")
        for batch in batched(dict.fromkeys(items), 400):
            marks = ",".join("?" for _ in batch)
            yield from self.db.execute(f"SELECT id,{field} FROM master_items WHERE id IN ({marks})", batch)

    def package_ratios(self, packages):
        for batch in batched(dict.fromkeys(packages), 400):
            marks = ",".join("?" for _ in batch)
            yield from self.db.execute(
                f"SELECT id,numerator,denominator FROM master_packages WHERE ratio_valid=1 AND id IN ({marks})",
                batch,
            )
