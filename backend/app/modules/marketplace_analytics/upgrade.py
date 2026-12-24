"""Transactional analytics upgrades. Private release data is never fetched at runtime."""

import json
import sqlite3
import zlib
from contextlib import closing
from decimal import localcontext
from hashlib import sha256
from pathlib import Path
from shutil import disk_usage
from uuid import uuid4

from app.core.exceptions import BusinessError

from .lamoda_history import remember_events
from .ozon_history import merge_verified

VERSION = 1
RESOURCE = Path(__file__).resolve().parents[2] / "private" / "marketplace-v1.bundle"
RESOURCE_SHA256 = "2c5f688ed27998292485ff90dec22cba295e5dc2e65d4a9ceb0b47e320860bf9"
SCOPE_SHA256 = "ac7a2169d7a30b522c286a4a9eb0bb1e0ecfbe8616fc0740210f8570375f52d4"


def check(db):
    if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
        raise BusinessError("Хранилище аналитики не прошло проверку целостности.")


def backup(db, path):
    directory = path.parent / "backups"
    directory.mkdir(exist_ok=True)
    if directory.resolve() != directory:
        raise BusinessError("Недопустимый каталог резервных копий аналитики.")
    size = db.execute("PRAGMA page_size").fetchone()[0] * db.execute("PRAGMA page_count").fetchone()[0]
    if disk_usage(directory).free < size:
        raise BusinessError("Недостаточно места для резервной копии аналитики. Освободите место на диске.")
    target = directory / f"v{VERSION}-{uuid4().hex[:16]}.sqlite3"
    partial = target.with_suffix(".partial")
    partial.touch(exist_ok=False)
    with closing(sqlite3.connect(partial)) as copy:
        db.backup(copy)
        copy.execute("PRAGMA journal_mode=DELETE")
        check(copy)
    partial.rename(target)
    return target.name


def seed(db, schema):
    scopes = db.execute("SELECT DISTINCT scope FROM ozon_posting_movements")
    applicable = any(sha256(row[0].encode()).hexdigest() == SCOPE_SHA256 for row in scopes)
    if not applicable:
        return {}
    if not RESOURCE.is_file() or RESOURCE.is_symlink():
        raise BusinessError("Внутренняя поставка неполная. Нужен пакет истории маркетплейсов версии 1.")
    raw = RESOURCE.read_bytes()
    if sha256(raw).hexdigest() != RESOURCE_SHA256:
        raise BusinessError("Поврежден пакет истории маркетплейсов. Проверьте поставку приложения.")
    package = json.loads(zlib.decompress(raw))
    origin = f"release-v1-{RESOURCE_SHA256}"
    with closing(sqlite3.connect(":memory:")) as donor, localcontext(prec=48):
        donor.row_factory = sqlite3.Row
        donor.executescript(schema)
        for name in ("ozon_posting_basis", "ozon_posting_movements", "ozon_return_links", "events"):
            rows = package["tables"][name]
            marks = ",".join("?" for _ in rows[0])
            donor.executemany(f"INSERT INTO {name} VALUES({marks})", rows)
        results = merge_verified(db, donor, origin, None)
        # A more recent status already recorded locally always wins.
        from .storage import published

        remember_events(db, db, published(db))
        for row in donor.execute("SELECT DISTINCT scope FROM events").fetchall():
            if not db.execute("SELECT 1 FROM events WHERE scope=? LIMIT 1", (row[0],)).fetchone():
                donor.execute("DELETE FROM events WHERE scope=?", (row[0],))
        retained = remember_events(db, donor, {"id": origin})
    evidence = package["evidence"]
    db.execute("INSERT OR IGNORE INTO seller_currency VALUES(?,?,?)",
               (evidence["account_sha256"], evidence["currency"], origin))
    return {"origin": origin, "lamoda": retained,
            "restored": sum(r["status"] == "restored" for r in results),
            "conflicts": sum(r["status"] == "conflict" for r in results)}


def validate_schema(db, schema):
    # Positional ledger inserts require the same columns, order, types and primary key.
    with closing(sqlite3.connect(":memory:")) as expected:
        expected.executescript(schema)
        for (name,) in expected.execute("SELECT name FROM sqlite_master WHERE type='table'"):
            query = "SELECT name,type,pk FROM pragma_table_info(?) ORDER BY cid"
            if [tuple(row) for row in db.execute(query, (name,))] != expected.execute(query, (name,)).fetchall():
                raise BusinessError("Структура хранилища аналитики несовместима с установленной версией.")


def upgrade(db, path, schema):
    current = db.execute("PRAGMA user_version").fetchone()[0]
    if current > VERSION:
        raise BusinessError("Хранилище создано более новой версией приложения.")
    if current == VERSION:
        return
    existing = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' LIMIT 1").fetchone()
    copy = backup(db, path) if existing else None
    with db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("PRAGMA user_version").fetchone()[0] != current:
            raise BusinessError("Версия аналитики изменилась во время подготовки. Повторите обновление.")
        for statement in schema.split(";"):
            if statement.strip():
                db.execute(statement)
        validate_schema(db, schema)
        details = seed(db, schema) if existing else {}
        db.execute("INSERT INTO analytics_upgrades VALUES(?,CURRENT_TIMESTAMP,?,?)",
                   (VERSION, copy, json.dumps(details)))
        db.execute(f"PRAGMA user_version={VERSION}")
        if existing:
            check(db)
