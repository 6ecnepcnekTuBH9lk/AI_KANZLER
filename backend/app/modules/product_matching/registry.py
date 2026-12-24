"""Transactional current register and append-only decision versions."""

import json
import sqlite3
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from hashlib import sha256
from itertools import batched, chain

from app.core.exceptions import BusinessError

from .algorithm import VERSION, pair
from .sources import codes, folded

SCHEMA = """
CREATE TABLE IF NOT EXISTS matching_catalogs (
 id TEXT PRIMARY KEY, scope TEXT NOT NULL, market TEXT NOT NULL, account TEXT NOT NULL, model TEXT NOT NULL,
 source_job TEXT NOT NULL, digest TEXT NOT NULL, received TEXT NOT NULL, variants INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS matching_runs (
 id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, master TEXT NOT NULL, created TEXT NOT NULL,
 algorithm INTEGER NOT NULL, summary TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS matching_runs_fingerprint ON matching_runs(fingerprint);
CREATE TABLE IF NOT EXISTS matching_products (
 id TEXT PRIMARY KEY, scope TEXT NOT NULL, market TEXT NOT NULL, account TEXT NOT NULL, model TEXT NOT NULL,
 external_key TEXT NOT NULL, external_article TEXT NOT NULL, name TEXT NOT NULL, search TEXT NOT NULL,
 status TEXT NOT NULL, method TEXT NOT NULL, warnings INTEGER NOT NULL, available INTEGER NOT NULL,
 catalog TEXT NOT NULL REFERENCES matching_catalogs(id), master TEXT NOT NULL,
 revision INTEGER NOT NULL, updated TEXT NOT NULL, product TEXT NOT NULL, decision TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS matching_product_scope ON matching_products(scope,available);
CREATE INDEX IF NOT EXISTS matching_product_status ON matching_products(status,market);
CREATE INDEX IF NOT EXISTS matching_product_names ON matching_products(name,id);
CREATE TABLE IF NOT EXISTS matching_identifiers (
 product TEXT NOT NULL REFERENCES matching_products(id), kind TEXT NOT NULL, value TEXT NOT NULL,
 PRIMARY KEY(product,kind,value)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS matching_identifier_lookup ON matching_identifiers(kind,value,product);
CREATE TABLE IF NOT EXISTS matching_history (
 revision INTEGER PRIMARY KEY, product_id TEXT NOT NULL, product TEXT NOT NULL, decision TEXT NOT NULL,
 previous_target TEXT, source TEXT NOT NULL, reason TEXT NOT NULL, operation TEXT,
 created TEXT NOT NULL, valid_from TEXT, valid_until TEXT,
 available INTEGER NOT NULL,
 catalog TEXT NOT NULL REFERENCES matching_catalogs(id), master TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS matching_history_product ON matching_history(product_id,revision);
CREATE INDEX IF NOT EXISTS matching_recheck ON matching_products(scope, revision)
 WHERE json_extract(decision,'$.recheck_requested')=1;
CREATE TABLE IF NOT EXISTS matching_scope_inputs (
 scope TEXT PRIMARY KEY, catalog TEXT NOT NULL REFERENCES matching_catalogs(id),
 master TEXT NOT NULL, algorithm INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS matching_check (
 id INTEGER PRIMARY KEY CHECK(id=1), checked TEXT NOT NULL, state TEXT NOT NULL
);
"""

ACTIVE = ("automatic", "manual")
STATUS = {
    "automatic": "Сопоставлено автоматически",
    "manual": "Подтверждено вручную",
    "review": "Требуется проверка",
    "conflict": "Конфликт",
    "ambiguous": "Неоднозначное соответствие",
    "no_characteristic": "Нет допустимой характеристики",
    "quarantine": "Карантин",
    "not_found": "Соответствие не найдено",
    "stale": "Связь требует повторной проверки",
}
WARNINGS = {
    "invalid_gtin": "Контрольная цифра GTIN не подтверждена",
    "different_packages": "Штрихкоды относятся к разным упаковкам",
    "quantity_unavailable": "Пересчет количества недоступен",
    "item_deleted": "Товар 1С помечен на удаление",
    "characteristic_deleted": "Характеристика помечена на удаление",
    "article_conflict": "Подтвержденный артикул указывает на другой товар",
    "ozon_attribute_8292": "Назначение атрибута Ozon 8292 для категории не подтверждено",
    "size_conflict": "Подтвержденные размеры расходятся",
    "size_unverified": "Размеры расходятся. Сопоставимость шкал не подтверждена",
    "article_unverified": "Альтернативный артикул требует проверки",
    "missing_external_key": "Маркетплейс не передал ключ варианта",
    "target_missing": "Ранее выбранный вариант отсутствует в 1С",
    "target_changed": "Каталог указывает на другой вариант 1С",
    "evidence_changed": "Прежнее основание больше не подтверждается",
    "master_updated": "Активная версия справочника изменилась. Требуется пересчет",
    "catalog_unavailable": "Каталог недоступен. Показано предыдущее решение",
}
METHODS = {
    "barcode": "По штрихкоду",
    "article_size": "По артикулу и размеру",
    "article": "По артикулу",
    "manual": "Вручную",
}


def stamp():
    return datetime.now(UTC).isoformat()


def dump(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def digest(value):
    return sha256(dump(value).encode()).hexdigest()


def decode(row):
    if row is None:
        return None
    result = dict(row)
    for key in ("product", "decision", "previous_target"):
        if key in result and result[key] is not None:
            result[key] = json.loads(result[key])
    return result


def with_current_sources(record, active_master, unavailable_scopes):
    if record and record["available"]:
        decision = record["decision"]
        unavailable = record.get("scope") in unavailable_scopes
        if unavailable:
            decision["warnings"].append("catalog_unavailable")
        if decision["status"] in ACTIVE:
            master_changed = active_master is not None and record["master"] != active_master
            if master_changed:
                decision["warnings"].append("master_updated")
            if unavailable or master_changed:
                decision["status"] = "stale"
                decision["identifiable"] = decision["quantity_valid"] = False
    return record


def identifiers(product):
    yield (product["key_type"], product["external_key"])
    yield from (("barcode", value.strip()) for value in product["barcodes"] if value.strip())
    for name, values in product["identifiers"].items():
        yield from ((name, value) for value in codes(values) if value.strip())


def context_decision(previous, calculated, valid):
    if not previous or not (target := previous.get("target")):
        return calculated
    old_key = pair(target)
    current = calculated.get("target")
    suggested = pair(current) if current else None
    manual = previous["method"] == "manual"
    basis = previous.get("basis") or digest(previous["evidence"])
    same_evidence = basis == digest(calculated["evidence"])
    if not manual and suggested == old_key:
        return calculated
    alerts = list(calculated["warnings"])
    live = valid.get(old_key)
    if live is None:
        alerts.append("target_missing")
    elif suggested and suggested != old_key and (not manual or not same_evidence):
        alerts.append("target_changed")
    elif (not manual and not current) or (
        not same_evidence
        and calculated["status"]
        in {
            "conflict",
            "quarantine",
            "ambiguous",
            "no_characteristic",
        }
    ):
        alerts.append("evidence_changed")
    blocking = any(value in alerts for value in ("target_missing", "target_changed", "evidence_changed"))
    preserved = (
        target
        if not live
        else {
            **target,
            **live,
        }
    )
    return {
        **calculated,
        "status": "stale" if blocking else "manual" if manual else "automatic",
        "method": previous["method"],
        **({"basis": basis} if manual else {}),
        "target": preserved,
        "identifiable": not blocking and (manual or calculated["identifiable"]),
        "quantity_valid": not blocking and suggested == old_key and calculated["quantity_valid"],
        "warnings": tuple(dict.fromkeys(alerts)),
    }


class Registry:
    def __init__(self, root):
        root.mkdir(parents=True, exist_ok=True)
        self.path = root / "registry.db"
        self.admission = root / "admission.db"
        with closing(sqlite3.connect(self.path, timeout=20)) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(SCHEMA)
            with db:
                # Reuse the actual published versions when upgrading an existing register.
                if db.execute("PRAGMA user_version").fetchone()[0] == 0:
                    db.execute(
                        "INSERT OR IGNORE INTO matching_scope_inputs "
                        "SELECT scope,catalog,master,coalesce((SELECT algorithm FROM matching_runs "
                        "WHERE master=p.master ORDER BY rowid DESC LIMIT 1),0) FROM "
                        "(SELECT scope,catalog,master,max(updated) FROM matching_products "
                        "WHERE available=1 GROUP BY scope) p"
                    )
                    db.execute("PRAGMA user_version=1")
        with closing(sqlite3.connect(self.admission)) as db:
            db.execute("CREATE TABLE IF NOT EXISTS guard (id INTEGER PRIMARY KEY)")

    @contextmanager
    def transaction(self, write=False):
        with closing(sqlite3.connect(self.path, timeout=20)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db

    def acquire(self):
        db = sqlite3.connect(self.admission, timeout=0, check_same_thread=False)
        try:
            db.execute("BEGIN EXCLUSIVE")
        except sqlite3.OperationalError as exc:
            db.close()
            if exc.sqlite_errorcode not in {sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED}:
                raise
            return None
        return db

    def runs(self):
        with self.transaction() as db:
            return db.execute("SELECT id,created,summary FROM matching_runs").fetchall()

    def last_run(self):
        with self.transaction() as db:
            return db.execute("SELECT * FROM matching_runs ORDER BY rowid DESC LIMIT 1").fetchone()

    def last_check(self):
        with self.transaction() as db:
            row = db.execute("SELECT checked,state FROM matching_check WHERE id=1").fetchone()
            return dict(row) if row else {}

    def record_check(self, checked, state):
        with self.transaction(write=True) as db:
            db.execute(
                "INSERT INTO matching_check VALUES (1,?,?) ON CONFLICT(id) DO UPDATE "
                "SET checked=excluded.checked,state=excluded.state WHERE excluded.checked>=matching_check.checked",
                (checked, state),
            )

    def applied_catalogs(self):
        with self.transaction() as db:
            return {
                row["scope"]: (row["digest"], row["received"])
                for row in db.execute(
                    "SELECT i.scope,c.digest,c.received FROM matching_scope_inputs i "
                    "JOIN matching_catalogs c ON c.id=i.catalog"
                )
            }

    def pending(self, sources, master):
        if not sources:
            return {}
        with self.transaction() as db:
            applied = {
                row["scope"]: (row["digest"], row["master"], row["algorithm"])
                for row in db.execute(
                    "SELECT i.scope,c.digest,i.master,i.algorithm FROM matching_scope_inputs i "
                    "JOIN matching_catalogs c ON c.id=i.catalog"
                )
            }
            recheck = {
                row[0]
                for row in db.execute(
                    "SELECT scope FROM matching_products WHERE json_extract(decision,'$.recheck_requested')=1 "
                    "AND available=1"
                )
            }
        pending = {}
        for scope, source in sources.items():
            previous, previous_master, algorithm = applied.get(scope.key, (None, None, None))
            if (
                scope.key in recheck
                or not source.matches(previous)
                or (previous_master, algorithm) != (master, VERSION)
            ):
                pending[scope] = source
        return pending

    def target_keys(self, scopes):
        # Only selected namespaces should be read. Retired rows can reappear.
        if not scopes:
            return set()
        with self.transaction() as db:
            rows = db.execute(
                "SELECT json_extract(decision,'$.target.item'),"
                "json_extract(decision,'$.target.characteristic') FROM matching_products "
                f"WHERE scope IN ({','.join('?' for _ in scopes)}) AND json_extract(decision,'$.target.item') IS NOT NULL",
                tuple(scopes),
            )
            return {(item, char or "") for item, char in rows}

    def current(self, product_id, active_master=None, unavailable_scopes=()):
        with self.transaction() as db:
            row = db.execute("SELECT * FROM matching_products WHERE id=?", (product_id,)).fetchone()
            return with_current_sources(decode(row), active_master, unavailable_scopes)

    def revisions(self, product_id):
        with self.transaction() as db:
            return [
                str(row[0])
                for row in db.execute(
                    "SELECT revision FROM matching_history WHERE product_id=? ORDER BY revision DESC",
                    (product_id,),
                )
            ]

    def history(self, product_id, limit=30, offset=0, *, excluded=()):
        with self.transaction() as db:
            return [
                decode(row)
                for row in db.execute(
                    "SELECT * FROM matching_history WHERE product_id=? AND revision NOT IN "
                    "(SELECT value FROM json_each(?)) ORDER BY revision DESC LIMIT ? OFFSET ?",
                    (product_id, dump([int(key) for key in excluded]), limit, offset),
                )
            ]

    def _save(
        self,
        db,
        product,
        decision,
        old,
        catalog,
        master,
        operation,
        reason,
        source,
        available=True,
        valid_from=None,
        valid_until=None,
    ):
        flags = int(bool(decision["warnings"]))
        product_json, decision_json = dump(product), dump(decision)
        current_target = decision.get("target") or {}
        index = tuple(dict.fromkeys(identifiers(product)))
        search = folded(
            " ".join(
                (
                    product["article"],
                    product["name"],
                    product["external_key"],
                    current_target.get("code") or "",
                    current_target.get("article") or "",
                    *product["barcodes"],
                    *(value for _, value in index),
                )
            )
        )
        # On unchanged evidence reuse the decision revision. The current view still records the refreshed inputs.
        previous_decision = old and old["decision"]
        changed = (
            not old
            or previous_decision != decision_json
            or bool(old["available"]) != available
            or source == "manual"
        )
        moment = stamp() if changed else old["updated"]
        revision = old["revision"] if old else None
        if changed:
            prior = json.loads(previous_decision).get("target") if previous_decision else None
            if source != "manual" and old and decision["method"] == "manual":
                period = db.execute(
                    "SELECT valid_from,valid_until FROM matching_history WHERE revision=?", (revision,)
                ).fetchone()
                valid_from, valid_until = period
            revision = db.execute(
                "INSERT INTO matching_history(product_id,product,decision,previous_target,source,reason,operation,"
                "created,valid_from,valid_until,available,catalog,master) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    product["id"],
                    product_json,
                    decision_json,
                    dump(prior),
                    source,
                    reason,
                    operation,
                    moment,
                    valid_from,
                    valid_until,
                    int(available),
                    catalog,
                    master,
                ),
            ).lastrowid
        ident = product["scope"]
        db.execute(
            "INSERT INTO matching_products VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(id) DO UPDATE SET external_article=excluded.external_article,name=excluded.name,"
            "search=excluded.search,status=excluded.status,method=excluded.method,warnings=excluded.warnings,"
            "available=excluded.available,catalog=excluded.catalog,master=excluded.master,"
            "revision=excluded.revision,updated=excluded.updated,product=excluded.product,decision=excluded.decision",
            (
                product["id"],
                product["scope_key"],
                ident["market"],
                ident["account"],
                ident["model"],
                product["external_key"],
                product["article"],
                product["name"],
                search,
                decision["status"],
                decision["method"],
                flags,
                int(available),
                catalog,
                master,
                revision,
                moment,
                product_json,
                decision_json,
            ),
        )
        if not old or old["product"] != product_json:
            db.execute("DELETE FROM matching_identifiers WHERE product=?", (product["id"],))
            db.executemany(
                "INSERT INTO matching_identifiers VALUES(?,?,?)",
                ((product["id"], kind, value) for kind, value in index),
            )

    def publish(self, sources, products, decisions, valid, master, operation, fingerprint, issues, expected):
        with self.transaction(write=True) as db:
            breakdown = []
            for scope, source in sources.items():
                stats = {
                    "market": scope.market,
                    "model": scope.model,
                    "matched": 0,
                    "unmatched": 0,
                    "conflicts": 0,
                }
                breakdown.append(stats)
                catalog = (
                    digest([scope.key, source.version, source.job])
                    if source.content_digest
                    else digest([scope.key, source.digest])
                )
                members = products[scope]
                db.execute(
                    "INSERT OR IGNORE INTO matching_catalogs VALUES(?,?,?,?,?,?,?,?,?)",
                    (
                        catalog,
                        scope.key,
                        scope.market,
                        scope.account,
                        scope.model,
                        source.job,
                        source.version,
                        source.received,
                        len(members),
                    ),
                )
                old = {
                    row["id"]: row
                    for row in db.execute("SELECT * FROM matching_products WHERE scope=?", (scope.key,))
                }
                for key, entry in members.items():
                    product = {**entry.payload(), "scope_key": scope.key}
                    before = old.pop(key, None)
                    previous = json.loads(before["decision"]) if before else None
                    calculated = decisions[key].payload()
                    # Read the latest concurrent decision inside the write transaction, not from a stale snapshot.
                    target = previous and previous.get("target")
                    if target and pair(target) not in valid and pair(target) not in expected:
                        # A concurrent manual decision has already validated this target in its own master version.
                        if before["master"] != master:
                            calculated["warnings"] = (*calculated["warnings"], "evidence_changed")
                        merged = context_decision(previous, calculated, {pair(target): target})
                    else:
                        merged = context_decision(previous, calculated, valid)
                    status = merged["status"]
                    stats["matched" if status in ACTIVE else "unmatched"] += 1
                    stats["conflicts"] += int(status in {"ambiguous", "conflict"})
                    self._save(
                        db,
                        product,
                        merged,
                        before,
                        catalog,
                        master,
                        operation,
                        "Проверка полного каталога",
                        "automatic",
                    )
                for before in old.values():
                    if before["available"]:
                        self._save(
                            db,
                            json.loads(before["product"]),
                            json.loads(before["decision"]),
                            before,
                            catalog,
                            master,
                            operation,
                            "Товар отсутствует в новом полном каталоге",
                            "automatic",
                            available=False,
                        )
                db.execute(
                    "INSERT OR REPLACE INTO matching_scope_inputs VALUES (?,?,?,?)",
                    (scope.key, catalog, master, VERSION),
                )
            db.execute(
                "INSERT INTO matching_runs VALUES(?,?,?,?,?,?)",
                (
                    operation,
                    fingerprint,
                    master,
                    stamp(),
                    VERSION,
                    dump({"unavailable": issues, "breakdown": breakdown}),
                ),
            )
            return breakdown

    def manual(self, product_id, revision, target, reason, mode, master, valid_from, valid_until):
        with self.transaction(write=True) as db:
            before = db.execute("SELECT * FROM matching_products WHERE id=?", (product_id,)).fetchone()
            if not before:
                raise BusinessError("Внешний товар не найден.")
            if before["revision"] != revision:
                raise BusinessError("Решение изменилось. Откройте актуальные подробности.")
            previous = json.loads(before["decision"])
            if mode != "revoke":
                if before["master"] != master or not before["available"]:
                    raise BusinessError(
                        "Запись изменилась или отсутствует в каталоге. Откройте актуальные подробности."
                    )
                if not any(
                    not candidate.get("missing") and pair(candidate) == pair(target)
                    for candidate in previous["candidates"]
                ):
                    raise BusinessError("Выбранный вариант больше не входит в список кандидатов.")
            if mode == "revoke":
                if previous["method"] != "manual":
                    raise BusinessError("У товара нет ручного подтверждения.")
                decision = {
                    **previous,
                    "status": "review",
                    "method": "",
                    "target": None,
                    "identifiable": False,
                    "quantity_valid": False,
                }
                decision.pop("basis", None)
                decision["recheck_requested"] = True
            else:
                if mode == "confirm" and previous["target"] and pair(previous["target"]) != pair(target):
                    raise BusinessError("Для замены связи подтвердите ее изменение.")
                decision = {
                    **previous,
                    "status": "manual",
                    "method": "manual",
                    "target": target,
                    "identifiable": True,
                    "quantity_valid": False,
                }
                decision["basis"] = digest(previous["evidence"])
                decision.pop("recheck_requested", None)
                decision["warnings"] = [
                    code
                    for code, condition in (
                        *(
                            (code, True)
                            for code in previous["warnings"]
                            if code
                            not in {
                                "target_missing",
                                "target_changed",
                                "evidence_changed",
                                "item_deleted",
                                "characteristic_deleted",
                            }
                        ),
                        ("item_deleted", target["deleted"]),
                        ("characteristic_deleted", target["characteristic_deleted"]),
                    )
                    if condition
                ]
            self._save(
                db,
                json.loads(before["product"]),
                decision,
                before,
                before["catalog"],
                master,
                None,
                reason,
                "manual",
                bool(before["available"]),
                valid_from,
                valid_until,
            )
            return decode(db.execute("SELECT * FROM matching_products WHERE id=?", (product_id,)).fetchone())

    def listing(
        self,
        *,
        search="",
        market=None,
        model=None,
        scope=None,
        status=None,
        method=None,
        problem=None,
        offset=0,
        limit=25,
        sort="name",
        descending=False,
        active_master=None,
        unavailable_scopes=(),
    ):
        where, args = [], []
        state = "status"
        warned = "warnings"
        bindings = ()
        if active_master is not None or unavailable_scopes:
            unavailable = "(available=1 AND scope IN (SELECT value FROM json_each(?2)))"
            state = (
                f"CASE WHEN available=1 AND (master!=?1 OR {unavailable}) "
                "AND status IN ('automatic','manual') THEN 'stale' ELSE status END"
            )
            warned = f"(warnings=1 OR {unavailable} OR ({state})='stale')"
            bindings = (active_master, dump(sorted(unavailable_scopes)))
            # Reserve the numbered parameters even when the query has no status filter.
            where.append("?2 IS NOT NULL")
        for column, value in (
            ("market", market),
            ("model", model),
            ("scope", scope),
            (f"({state})", status),
            ("method", method),
        ):
            if value is not None:
                where.append(f"{column}=?")
                args.append(value)
        if search:
            where.append("search LIKE ? ESCAPE '\\'")
            escaped = folded(search).replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            args.append(f"%{escaped}%")
        if problem == "warnings":
            where.append(f"{warned}=1")
        elif problem == "missing":
            where.append("available=0")
        elif problem:
            where.append(f"(({state}) NOT IN ('automatic','manual') OR available=0)")
        clause = " AND ".join(where) or "1"
        order = {
            "name": "name COLLATE UNICODE",
            "article": "external_article COLLATE UNICODE",
            "updated": "updated",
        }[sort]
        direction = "DESC" if descending else "ASC"
        with self.transaction() as db:
            db.create_collation("UNICODE", lambda a, b: (folded(a) > folded(b)) - (folded(a) < folded(b)))
            total = db.execute(
                f"SELECT count(*) FROM matching_products WHERE {clause}", (*bindings, *args)
            ).fetchone()[0]
            rows = [
                with_current_sources(decode(row), active_master, unavailable_scopes)
                for row in db.execute(
                    f"SELECT * FROM matching_products WHERE {clause} ORDER BY {order} {direction},id LIMIT ? OFFSET ?",
                    (*bindings, *args, limit, offset),
                )
            ]
        return {"items": rows, "total": total}

    def summary(self, master=None, unavailable_scopes=()):
        with self.transaction() as db:
            rows = db.execute(
                "SELECT p.scope,p.market,p.account,p.model,p.status,p.available,p.warnings,p.master,"
                "max(c.received) AS received,count(*) AS count FROM matching_products p "
                "JOIN matching_catalogs c ON c.id=p.catalog "
                "GROUP BY p.scope,p.status,p.available,p.warnings,p.master ORDER BY p.market,p.model,p.account"
            ).fetchall()
        result = {}
        for row in rows:
            stats = result.setdefault(
                row["scope"],
                {
                    **{key: row[key] for key in ("scope", "market", "account", "model", "received")},
                    "total": 0,
                    "missing": 0,
                    "warnings": 0,
                    "source_unavailable": row["scope"] in unavailable_scopes,
                    "counts": {},
                    "coverage": 0,
                },
            )
            if not row["available"]:
                stats["missing"] += row["count"]
                continue
            stats["received"] = max(stats["received"], row["received"])
            stats["total"] += row["count"]
            status = (
                "stale"
                if (stats["source_unavailable"] or (master is not None and row["master"] != master))
                and row["status"] in ACTIVE
                else row["status"]
            )
            stats["counts"][status] = stats["counts"].get(status, 0) + row["count"]
            if row["warnings"] or status == "stale" or stats["source_unavailable"]:
                stats["warnings"] += row["count"]
        for stats in result.values():
            confirmed = sum(stats["counts"].get(status, 0) for status in ACTIVE)
            stats["coverage"] = 100 * confirmed / stats["total"] if stats["total"] else None
        return list(result.values())

    @contextmanager
    def snapshot(self, revision=None, active_master=None, unavailable_scopes=()):
        with self.transaction() as db:
            maximum = db.execute("SELECT coalesce(max(revision),0) FROM matching_history").fetchone()[0]
            if revision is not None and not 0 <= revision <= maximum:
                raise BusinessError("Версия решений недоступна.")
            yield MappingSnapshot(
                db,
                maximum if revision is None else revision,
                revision is None,
                active_master,
                unavailable_scopes,
            )


class MappingSnapshot:
    def __init__(self, db, revision, current, active_master, unavailable_scopes):
        self.db, self.revision, self.current = db, revision, current
        self.active_master = active_master if current else None
        self.unavailable_scopes = unavailable_scopes if current else ()

    def get_mappings_batch(self, product_ids):
        result = {}
        for batch in batched(dict.fromkeys(product_ids), 400):
            marks = ",".join("?" for _ in batch)
            if self.current:
                rows = self.db.execute(f"SELECT * FROM matching_products WHERE id IN ({marks})", batch)
            else:
                rows = self.db.execute(
                    "SELECT h.* FROM matching_history h JOIN (SELECT product_id,max(revision) AS revision "
                    f"FROM matching_history WHERE product_id IN ({marks}) AND revision<=? GROUP BY product_id) last "
                    "ON h.revision=last.revision",
                    (*batch, self.revision),
                )
            for row in rows:
                record = with_current_sources(decode(row), self.active_master, self.unavailable_scopes)
                decision = record["decision"]
                result[record.get("id") or record["product_id"]] = {
                    **record,
                    "mapping": decision["target"]
                    if record.get("available", True) and decision["status"] in ACTIVE
                    else None,
                }
        return result

    def resolve_external_identifiers_batch(self, keys):
        # Scoped external values can legitimately resolve to more than one candidate.
        if not self.current:
            raise BusinessError("Архивные решения доступны по сохраненному внешнему ключу.")
        result = {}
        for batch in batched(dict.fromkeys(keys), 250):
            tuples = ",".join("(?,?,?)" for _ in batch)
            rows = self.db.execute(
                "WITH requested(scope,kind,value) AS (VALUES " + tuples + ") "
                "SELECT p.scope,i.kind,i.value,p.id FROM requested r "
                "JOIN matching_identifiers i ON i.kind=r.kind AND i.value=r.value "
                "JOIN matching_products p ON p.id=i.product AND p.scope=r.scope WHERE p.available=1",
                tuple(chain.from_iterable(batch)),
            )
            for row in rows:
                result.setdefault((row["scope"], row["kind"], row["value"]), []).append(row["id"])
        return result
