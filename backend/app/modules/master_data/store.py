"""Local version registry, cross-process admission, and pinned reader snapshots."""

import json
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path
from uuid import UUID

from app.core.exceptions import BusinessError

REGISTRY = """
CREATE TABLE IF NOT EXISTS control (key TEXT PRIMARY KEY,value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS versions (
 id TEXT PRIMARY KEY, export_id TEXT NOT NULL UNIQUE, sha256 TEXT NOT NULL,
 status TEXT NOT NULL, manifest TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS guard (lock_id INTEGER PRIMARY KEY CHECK(lock_id=1));
"""


def readonly(path):
    return sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, check_same_thread=False)


class Store:
    def __init__(self, root: Path):
        self.root = root
        self.versions = root / "versions"
        self.staging = root / "staging"
        self.imports = root / "imports"
        for directory in (root, self.versions, self.staging, self.imports):
            directory.mkdir(parents=True, exist_ok=True)
        with self.transaction() as db:
            db.executescript(REGISTRY)
        with closing(sqlite3.connect(root / "admission.db")) as db:
            db.execute("CREATE TABLE IF NOT EXISTS admission (id INTEGER PRIMARY KEY)")

    @contextmanager
    def transaction(self, write=False):
        with closing(sqlite3.connect(self.root / "registry.db", timeout=10)) as db, db:
            db.row_factory = sqlite3.Row
            if write:
                db.execute("BEGIN IMMEDIATE")
            yield db

    def acquire(self):
        db = sqlite3.connect(self.root / "admission.db", timeout=0, check_same_thread=False)
        try:
            db.execute("BEGIN EXCLUSIVE")
        except sqlite3.OperationalError as error:
            db.close()
            if error.sqlite_errorcode not in {sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED}:
                raise
            return None
        return db

    @staticmethod
    def get(db, key):
        row = db.execute("SELECT value FROM control WHERE key=?", (key,)).fetchone()
        return json.loads(row["value"]) if row else None

    @staticmethod
    def set(db, key, value):
        db.execute(
            "INSERT INTO control VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, json.dumps(value, ensure_ascii=False)),
        )

    def state(self):
        with self.transaction() as db:
            return {k: json.loads(v) for k, v in db.execute("SELECT key,value FROM control")}

    def update(self, **values):
        with self.transaction(write=True) as db:
            for key, value in values.items():
                self.set(db, key, value)

    def version_path(self, identifier):
        if UUID(identifier).hex != identifier:
            raise ValueError("Invalid version identifier")
        return self.versions / f"{identifier}.sqlite"

    @staticmethod
    def version(db, identifier):
        if identifier is None:
            return None
        row = db.execute("SELECT id,status,manifest FROM versions WHERE id=?", (identifier,)).fetchone()
        return {**json.loads(row["manifest"]), "id": row["id"], "status": row["status"]} if row else None

    def active(self):
        with self.transaction() as db:
            return self.version(db, self.get(db, "active"))

    def prior_export(self, export):
        with self.transaction() as db:
            row = db.execute("SELECT id FROM versions WHERE export_id=?", (export,)).fetchone()
            return self.version(db, row["id"]) if row else None

    @staticmethod
    def activate(db, identifier, at):
        active = Store.get(db, "active")
        if active == identifier:
            return
        version = Store.version(db, identifier)
        if not version or version["status"] not in {"verified", "pending_review"}:
            raise BusinessError("Нет проверенной версии для активации.")
        Store.set(db, "previous", active)
        Store.set(db, "active", identifier)
        manifest = {key: value for key, value in version.items() if key not in {"id", "status"}}
        manifest["activated_at"] = at
        db.execute(
            "UPDATE versions SET status='verified',manifest=? WHERE id=?", (json.dumps(manifest), identifier)
        )

    def publish(self, identifier, snapshot, manifest, at, review, identity):
        target = self.version_path(identifier)
        snapshot.replace(target)
        try:
            with self.transaction(write=True) as db:
                status = "pending_review" if review else "verified"
                db.execute(
                    "INSERT INTO versions VALUES (?,?,?,?,?)",
                    (identifier, manifest["export_id"], manifest["sha256"], status, json.dumps(manifest)),
                )
                previous_review = self.get(db, "pending_review")
                if previous_review:
                    db.execute(
                        "UPDATE versions SET status='superseded' WHERE id=? AND status='pending_review'",
                        (previous_review,),
                    )
                self.set(db, "pending_review", identifier if review else None)
                if not review:
                    self.activate(db, identifier, at)
                self.set(db, "handled_identity", identity)
                self.set(db, "check_status", "review" if review else "active")
                self.set(db, "check_message", None)
        except BaseException:
            target.unlink(missing_ok=True)
            raise

    @contextmanager
    def pinned(self, identifier=None):
        # Acquire the reader lock before releasing the registry write lock. A crashed
        # process releases its SQLite lock, so leases need no stale-PID timeout.
        reader = None
        try:
            with self.transaction(write=True) as db:
                identifier = identifier or self.get(db, "active")
                version = self.version(db, identifier)
                if not version or version["status"] not in {"verified", "pending_review"}:
                    raise BusinessError("Справочник номенклатуры еще не загружен или версия недоступна.")
                path = self.version_path(identifier)
                if not path.is_file():
                    raise BusinessError("Файл выбранной версии недоступен.")
                reader = readonly(path)
                reader.row_factory = sqlite3.Row
                reader.execute("BEGIN")
                reader.execute("SELECT key FROM master_metadata LIMIT 1").fetchone()
            yield version, reader
        finally:
            if reader is not None:
                reader.close()

    @staticmethod
    def try_exclusive(path):
        with closing(sqlite3.connect(path, timeout=0)) as db:
            try:
                db.execute("BEGIN EXCLUSIVE")
            except sqlite3.OperationalError as error:
                if error.sqlite_errorcode not in {sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED}:
                    raise
                return False
            return True

    def clean_versions(self):
        with self.transaction(write=True) as db:
            pinned = {self.get(db, key) for key in ("active", "previous", "pending_review")}
            for path in self.versions.glob("*.sqlite"):
                try:
                    verified = self.version_path(path.stem)
                except ValueError:
                    continue
                if path != verified or path.stem in pinned or path.is_symlink():
                    continue
                try:
                    if self.try_exclusive(path):
                        path.unlink()
                        db.execute("UPDATE versions SET status='archived' WHERE id=?", (path.stem,))
                except OSError:
                    # Windows may retain a handle for a short period after it is closed.
                    continue

    def version_status(self):
        with self.transaction(write=True) as db:
            view = {}
            for name in ("active", "previous", "pending_review"):
                view[name] = self.version(db, self.get(db, name))
            protected = []
            for row in db.execute("SELECT id FROM versions WHERE status IN ('verified','pending_review')"):
                path = self.version_path(row["id"])
                if path.is_file() and not self.try_exclusive(path):
                    protected.append(row["id"])
            view["protected"] = protected
            return view
