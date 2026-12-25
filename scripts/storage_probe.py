"""Read-only checks for KANZLER storage. Also runs via stdin in a previous image."""

import hashlib
import json
import os
import shutil
import sqlite3
import sys
import tarfile
import tempfile
from contextlib import closing
from pathlib import Path, PurePosixPath

MAIN = "database/platform.db"
ANALYTICS = "marketplace_analytics/analytics.sqlite3"
MASTER = "master_data/registry.db"
MATCHING = "product_matching/registry.db"
DATABASES = (MAIN, ANALYTICS, MASTER, MATCHING)


class StorageError(ValueError):
    """Sanitized operational error."""


def require(condition, message):
    if not condition:
        raise StorageError(message)


def busy(db):
    plan = db.execute("SELECT value FROM app_settings WHERE key='marketplace_control_current'").fetchone()
    if plan:
        plan = db.execute(
            "SELECT value FROM app_settings WHERE key=?",
            ("marketplace_control:" + json.loads(plan[0])["id"],),
        ).fetchone()
    return bool(
        (plan and json.loads(plan[0]).get("state") in {"running", "publishing"})
        or db.execute("SELECT 1 FROM jobs WHERE status IN ('queued','running') LIMIT 1").fetchone()
    )


def read_state(root, *, offline=False):
    state = {}
    for name in DATABASES:
        path = root / name
        if not path.exists() and name != MAIN:
            continue
        require(path.is_file() and path.stat().st_size, "Не найдена рабочая база " + name)
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=10)) as db:
            if offline:
                require(db.execute("PRAGMA quick_check").fetchone() == ("ok",), "Ошибка SQLite " + name)
            if name == MAIN:
                state["busy"] = busy(db)
                for table in ("jobs", "files"):
                    count, last = db.execute(f"SELECT count(*),max(rowid) FROM {table}").fetchone()
                    state[table] = count
                    if count:
                        state[table + "_last"] = db.execute(
                            f"SELECT id FROM {table} WHERE rowid=?", (last,)
                        ).fetchone()[0]
                settings = dict(db.execute("SELECT key,value FROM app_settings"))
                state["settings"] = {
                    k: hashlib.sha256(v.encode()).hexdigest()
                    for k, v in settings.items()
                    if k
                    in (
                        "connections",
                        "external_sources_v1",
                        "marketplace_catalog_schedules",
                        "marketplace_catalog_start_times",
                    )
                }
                state["cycles"] = sum(k.startswith("marketplace_cycle:") for k in settings)
            elif name == ANALYTICS:
                row = db.execute("SELECT payload FROM publication WHERE id=1").fetchone()
                if row:
                    state["publication"] = json.loads(row[0])["published_at"]
                    state["events"] = db.execute("SELECT count(*) FROM events").fetchone()[0]
            elif name == MASTER:
                state["versions"] = db.execute("SELECT count(*) FROM versions").fetchone()[0]
                active = db.execute("SELECT value FROM control WHERE key='active'").fetchone()
                if active:
                    state["master"] = json.loads(active[0])
            else:
                state["products"] = db.execute("SELECT count(*) FROM matching_products").fetchone()[0]
                state["history"] = db.execute("SELECT count(*) FROM matching_history").fetchone()[0]
    return state


def check_previous(root, previous):
    now = read_state(root)
    for key in ("jobs", "files", "cycles", "versions", "products", "history", "events"):
        if key in previous:
            require(now.get(key, -1) >= previous[key], "Не подтверждены данные " + key)
    with closing(sqlite3.connect((root / MAIN).resolve().as_uri() + "?mode=ro", uri=True)) as db:
        for table in ("jobs", "files"):
            last = previous.get(table + "_last")
            if last:
                require(
                    db.execute(f"SELECT 1 FROM {table} WHERE id=?", (last,)).fetchone(), "Нет записи " + table
                )
    for k, v in previous["settings"].items():
        require(now["settings"].get(k) == v, "Изменились настройки " + k)
    if previous.get("master"):
        require(now.get("master") == previous["master"], "Изменилась версия справочника 1С")
    if "publication" in previous:
        require(now.get("publication") == previous["publication"], "Другая публикация аналитики")


def check_access(root):
    for path in (root, root / "database", root / MAIN):
        require(os.access(path, os.R_OK | os.W_OK), "Недостаточно прав на данные")
    for name in DATABASES[1:]:
        path = root / name
        if path.exists():
            require(
                os.access(path, os.R_OK | os.W_OK) and os.access(path.parent, os.W_OK | os.X_OK),
                "Нет прав на хранилище модуля",
            )
    for key, value in os.environ.items():
        if key.startswith("KANZLER_") and value:
            if key.endswith("_FILE"):
                require(
                    Path(value).is_file() and os.access(value, os.R_OK) and Path(value).stat().st_size,
                    "Файл подключения недоступен",
                )
            if key.endswith("_EXCHANGE_DIR") and not value.startswith(("//", "\\\\")):
                require(Path(value).is_dir() and os.access(value, os.R_OK | os.X_OK), "Нет доступа к обмену")


def entries(root):
    for path in root.rglob("*"):
        require(
            not path.is_symlink() and (path.is_file() or path.is_dir()),
            "Ссылка или специальный файл в данных",
        )
        yield path


def write_tar(root, stream):
    with tarfile.open(fileobj=stream, mode="w|", dereference=True) as tar:
        tar.add(root, arcname=".", recursive=False)
        for path in entries(root):
            tar.add(path, arcname=path.relative_to(root).as_posix(), recursive=False)


def validate_member(member):
    if member.name == "." and member.isdir():
        return
    name = PurePosixPath(member.name)
    require(
        name.parts
        and name.as_posix() == member.name
        and not name.is_absolute()
        and ".." not in name.parts
        and (member.isfile() or member.isdir()),
        "Опасный путь в копии",
    )


def verify_tar(path, *, expected=None):
    """Check the copied DBs together with their WAL, without ever opening the originals for writing."""
    names = set()
    with tempfile.TemporaryDirectory(dir=path.parent) as tmp, tarfile.open(path, "r:") as tar:
        for member in tar:
            validate_member(member)
            require(member.name not in names, "Повтор файла в копии")
            names.add(member.name)
            if member.isfile() and member.name.removesuffix("-wal").removesuffix("-journal") in DATABASES:
                target = Path(tmp) / member.name
                target.parent.mkdir(exist_ok=True)
                with tar.extractfile(member) as source, target.open("xb") as out:
                    shutil.copyfileobj(source, out)
        require("." in names, "Нет атрибутов корня /data")
        state = read_state(Path(tmp), offline=True)
        if expected:
            check_previous(Path(tmp), expected)
    require(not state["busy"], "В снимке остались незавершенные операции")
    require(populated(state), "Пустая база в копии")
    return state


def populated(state):
    return any(
        state.get(k) for k in ("jobs", "files", "publication", "products", "history", "versions", "cycles")
    )


def restore_tar(root, stream):
    require(not any(root.iterdir()), "Восстановление возможно только в пустое новое хранилище")
    with tarfile.open(fileobj=stream, mode="r|") as tar:

        def checked(member, destination):
            validate_member(member)
            member.uname = member.gname = ""
            return member

        tar.extractall(root, filter=checked)
    read_state(root, offline=True)


def main(action):
    root = Path("/data")
    if action == "archive":
        output = sys.stdout.buffer
        checksum = hashlib.sha256()

        class Writer:
            def write(self, data):
                checksum.update(data)
                return output.write(data)

        write_tar(root, Writer())
        output.write(checksum.digest())
    elif action == "restore":
        restore_tar(root, sys.stdin.buffer)
    elif action == "external":
        from sqlalchemy import create_engine

        with create_engine(os.environ["KANZLER_DATABASE_URL"]).connect() as connection:
            require(connection.exec_driver_sql("SELECT 1").scalar() == 1, "Ошибка внешней БД")
    elif action == "idle":
        with closing(sqlite3.connect("file:/data/database/platform.db?mode=ro", uri=True)) as db:
            print(json.dumps(not busy(db)))
    elif action == "check":
        check_access(root)
        check_previous(root, json.loads(sys.argv[2]))
    elif action == "state":
        check_access(root)
        state = read_state(root)
        state["bytes"] = sum(p.stat().st_size + 2048 for p in entries(root) if p.exists())
        state["free"] = shutil.disk_usage(root).free
        print(json.dumps(state))
    else:
        raise ValueError("Неизвестная проверка")


if __name__ == "__main__":
    main(sys.argv[1])
