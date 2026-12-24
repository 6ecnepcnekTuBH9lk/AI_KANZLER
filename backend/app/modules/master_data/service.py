"""Coordinate source checks and imports through the existing JobExecutor."""

import logging
import sqlite3
from datetime import datetime, timedelta
from functools import partial
from hashlib import sha256
from shutil import disk_usage
from threading import Event, Thread
from time import perf_counter, sleep
from uuid import UUID, uuid4

from app.core.exceptions import BusinessError
from app.shared.exchange import ExchangeError
from app.shared.export_names import MOSCOW
from app.shared.models import MASTER_DATA_MODULE as MODULE
from app.shared.models import Job, now
from app.shared.source_paths import MASTER as DIRECTORY
from app.shared.source_paths import MASTER_FILE as FILENAME
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from .importer import build, guid
from .metrics import peak_working_set
from .store import Store
from .stream import InvalidSnapshot

CHECK_SECONDS = 15 * 60
MAX_BYTES = 8 * 1024**3
log = logging.getLogger(__name__)


def exchange_time(value):
    parsed = datetime.fromisoformat(value)
    return parsed.astimezone(MOSCOW) if parsed.tzinfo else parsed.replace(tzinfo=MOSCOW)


def result(outcome, message, **values):
    return {"outcome": outcome, "message": message, **values}, {}, None, None, []


def dirty_changes(current, previous):
    last = (previous or {}).get("summary", {})
    before, after = last.get("counts", {}), current["counts"]
    old_issues = last.get("issues", {})
    drop = {
        key: round(100 * (before[key] - count) / before[key], 4)
        for key, count in after.items()
        if before.get(key)
    }
    changes = {}
    for key in current["issues"].keys() | old_issues.keys():
        section = key.rsplit(":", 1)[-1]
        a, b = current["issues"].get(key, 0), old_issues.get(key, 0)
        rate_a = round(100 * a / after[section], 4) if after.get(section) else None
        rate_b = round(100 * b / before[section], 4) if before.get(section) else None
        changes[key] = {
            "count": a,
            "previous": b,
            "delta": a - b,
            "rate": rate_a,
            "previous_rate": rate_b,
            "growth_pp": round(rate_a - rate_b, 4) if rate_a is not None and rate_b is not None else None,
            "new": not b and bool(a),
        }
    return {"drop_pct": drop, "issues": changes}


class MasterService:
    def __init__(self, settings, jobs, connections):
        self.settings, self.jobs = settings, jobs
        self.store = Store(settings.data_dir / "master_data")
        self.connections = connections
        self.stop = Event()
        self.worker = None

    def startup(self):
        lock = self.store.acquire()
        if lock is not None:
            try:
                self.recover()
                # A legacy metadata fingerprint had no location. Bind it once under the import guard.
                state = self.store.state()
                for key in ("handled_identity", "rejected_identity"):
                    previous = state.get(key)
                    if isinstance(previous, list) and len(previous) == 6:
                        exchange = self.connections.source(DIRECTORY, MAX_BYTES)
                        self.store.update(**{key: self.fingerprint(exchange, previous)})
            finally:
                lock.close()
        if self.settings.master_auto:
            self.worker = Thread(target=self._watch, name="master-data-smb", daemon=True)
            self.worker.start()

    def close(self):
        self.stop.set()
        if self.worker is not None:
            self.worker.join()

    def _watch(self):
        while not self.stop.is_set():
            try:
                self.check("automatic")
            except (OSError, RuntimeError, sqlite3.Error, SQLAlchemyError, BusinessError) as error:
                log.warning("Master data check failed (%s)", type(error).__name__)
            self.stop.wait(CHECK_SECONDS)

    def recover(self):
        self.jobs.recover(module=MODULE)
        for directory, suffix in ((self.store.staging, ".sqlite"), (self.store.imports, ".json")):
            for path in directory.glob(f"*{suffix}"):
                try:
                    if UUID(path.stem).hex == path.stem and not path.is_symlink():
                        path.unlink()
                except (OSError, ValueError):
                    continue
        self.store.clean_versions()

    def active_job(self):
        with self.jobs.sessions() as db:
            return db.scalar(
                select(Job.id)
                .where(Job.module == MODULE, Job.status.in_(("queued", "running")))
                .order_by(Job.created_at.desc())
                .limit(1)
            )

    @staticmethod
    def fingerprint(exchange, identity):
        location = (str(exchange.root), exchange.folder, exchange.filename)
        return [*identity, sha256(repr(location).encode()).hexdigest()]

    def record_check(self, trigger, checked, outcome, message):
        with self.jobs.sessions.begin() as db:
            db.add(
                Job(
                    module=MODULE,
                    title="Справочник номенклатуры 1С",
                    file_ids=[],
                    options={"trigger": trigger, "action": "check", "_started_at": checked.isoformat()},
                    status="failed" if outcome == "failed" else "completed",
                    progress=100,
                    created_at=checked,
                    finished_at=now(),
                    message=message,
                    result={"outcome": outcome, "message": message},
                )
            )

    def check(self, trigger):
        lock = self.store.acquire()
        if lock is None:
            return {"state": "busy", "id": self.active_job()}
        submitted = False
        try:
            # If a different backend exited while holding the guard, its job is
            # abandoned. The owner releases the guard after final history commit.
            if self.active_job():
                self.recover()
            checked = now()
            self.store.update(
                last_check_at=checked.isoformat(),
                next_check_at=(checked + timedelta(seconds=CHECK_SECONDS)).isoformat()
                if self.settings.master_auto
                else None,
            )
            exchange = self.connections.source(DIRECTORY, MAX_BYTES)
            try:
                identity = exchange.file_metadata(DIRECTORY, exchange.filename or FILENAME)
            except ExchangeError as error:
                self.store.update(
                    source_status=error.code, check_status="unavailable", check_message=error.message
                )
                self.record_check(trigger, checked, "failed", error.message)
                return {"state": "unavailable", "message": error.message}
            state = self.store.state()
            fingerprint = self.fingerprint(exchange, identity)
            if fingerprint == state.get("handled_identity"):
                if state.get("check_status") not in {"review", "failed", "rolled_back"}:
                    self.store.update(source_status="available", check_status="unchanged", check_message=None)
                if trigger == "manual":
                    self.record_check(trigger, checked, "unchanged", "Новая выгрузка не обнаружена.")
                return {"state": self.store.state().get("check_status")}
            if fingerprint == state.get("rejected_identity"):
                self.store.update(
                    source_status="available",
                    check_status="failed",
                    check_message=state.get("rejected_message"),
                )
                if trigger == "manual":
                    self.record_check(
                        trigger, checked, "failed", state.get("rejected_message") or "Ошибка выгрузки."
                    )
                return {"state": "failed", "message": state.get("rejected_message")}
            self.store.update(source_status="available", check_status="detected", check_message=None)
            identifier = uuid4().hex
            runner = partial(self.run, exchange, identity, identifier, checked.isoformat())
            job = self.jobs.submit(
                MODULE,
                [],
                {"trigger": trigger, "action": "import"},
                identifier=identifier,
                runner=runner,
                finalizer=lock.close,
            )
            submitted = True
            return {"state": "queued", "id": job}
        finally:
            if not submitted:
                lock.close()

    def space(self, needed=0):
        if disk_usage(self.store.root).free < needed:
            raise BusinessError("Недостаточно свободного места для безопасного импорта.")

    def run(self, exchange, identity, identifier, detected_at, files, options, directory, progress, sessions):
        copied = self.store.imports / f"{identifier}.json"
        staging = self.store.staging / f"{identifier}.sqlite"
        start = perf_counter()
        temporary = {"sqlite_bytes": 0, "journal_bytes": 0, "total_bytes": 0}

        def sample_files():
            def length(path):
                return path.stat().st_size if path.is_file() else 0

            sizes = (length(copied), length(staging), length(staging.with_suffix(".sqlite-journal")))
            temporary["sqlite_bytes"] = max(temporary["sqlite_bytes"], sizes[1])
            temporary["journal_bytes"] = max(temporary["journal_bytes"], sizes[2])
            temporary["total_bytes"] = max(temporary["total_bytes"], sum(sizes))
            self.space(64 * 1024**2)

        try:
            self.store.update(check_status="importing")
            progress(2, "Проверка готовности источника.")
            sleep(0.15)
            if exchange.file_metadata(DIRECTORY, exchange.filename or FILENAME) != identity:
                raise ExchangeError("unstable_file", "Источник меняется. Проверка будет повторена.")
            if not 0 < identity[2] <= MAX_BYTES:
                raise InvalidSnapshot("Размер файла вне допустимого диапазона.")
            active = self.store.active()
            reserve = max(64, self.settings.master_reserve_mib) * 1024**2
            self.space(identity[2] + max(reserve, (active or {}).get("sqlite_bytes", 0)))
            progress(8, "Копирование готового снимка 1С.")
            begin = perf_counter()
            signature = exchange.copy_file(DIRECTORY, exchange.filename or FILENAME, copied, identity)
            copying = round(perf_counter() - begin, 3)
            progress(25, "Чтение метаданных и потоковый импорт.")
            metadata, summary = build(copied, staging, progress, sample_files, signature)
            sample_files()
            export = guid(metadata["metadata"]["ИдентификаторВыгрузки"])
            existing = self.store.prior_export(export)
            if existing:
                if existing["sha256"] != signature["sha256"]:
                    raise InvalidSnapshot("Один идентификатор выгрузки соответствует разным SHA-256.")
                state = "review" if existing["status"] == "pending_review" else "unchanged"
                self.store.update(
                    handled_identity=self.fingerprint(exchange, identity),
                    check_status=state,
                    check_message=None,
                )
                return result("unchanged", "Этот снимок уже обработан.", version=existing["id"])
            formed = exchange_time(metadata["metadata"]["ДатаВыгрузки"])
            if active and formed < exchange_time(active["formed_at"]):
                raise InvalidSnapshot(
                    "Файл 1С старше действующей версии. Сохранен последний проверенный справочник."
                )
            if exchange_time(metadata["diagnostics"]["ДатаОкончания"]) < formed:
                raise InvalidSnapshot("Окончание обмена 1С указано раньше начала выгрузки.")
            summary["resources"] = {
                **temporary,
                "peak_process_working_set_bytes": peak_working_set(),
                "wal_bytes": 0,
            }
            summary["timings"]["copy"] = copying
            summary["timings"]["before_activation"] = round(perf_counter() - start, 3)
            changes = dirty_changes(summary, active)
            threshold = self.settings.master_review_drop_pct
            growth = self.settings.master_review_issue_growth_pp
            review = bool(
                active
                and (
                    threshold is not None
                    and any(p >= threshold for p in changes["drop_pct"].values())
                    or growth is not None
                    and any(
                        item["growth_pp"] is not None and item["growth_pp"] >= growth
                        for key, item in changes["issues"].items()
                        if key.startswith("local:")
                    )
                )
            )
            manifest = {
                "export_id": export,
                "schema": 1,
                "source": metadata["metadata"]["Источник"],
                "formed_at": metadata["metadata"]["ДатаВыгрузки"],
                "completed_at": metadata["diagnostics"]["ДатаОкончания"],
                "detected_at": detected_at,
                "imported_at": now().isoformat(),
                "trigger": options["trigger"],
                "job_id": identifier,
                "summary": summary,
                "sqlite_bytes": staging.stat().st_size,
                **signature,
                "comparison": changes,
            }
            progress(95, "Публикация проверенного снимка.")
            begin = perf_counter()
            self.store.publish(
                identifier, staging, manifest, now().isoformat(), review, self.fingerprint(exchange, identity)
            )
            timing = round(perf_counter() - begin, 3)
            state = "review" if review else "active"
            progress(99, "Очистка временных ресурсов.")
            self.prune()
            return result(
                state,
                "Версия требует проверки." if review else "Справочник номенклатуры обновлен.",
                version=identifier,
                export_id=export,
                counts=summary["counts"],
                timings={**summary["timings"], "publish": timing},
            )
        except InvalidSnapshot as error:
            # Syntax, schema and count errors are deterministic for a stable fingerprint.
            self.store.update(
                check_status="failed",
                check_message=str(error),
                rejected_identity=self.fingerprint(exchange, identity),
                rejected_message=str(error),
            )
            return result("failed", str(error), severity="critical")
        except (ExchangeError, BusinessError, sqlite3.Error, OSError) as error:
            message = (
                error.message
                if isinstance(error, (ExchangeError, BusinessError))
                else "Не удалось завершить локальное хранение снимка."
            )
            self.store.update(check_status="failed", check_message=message)
            return result("failed", message, severity="critical")
        finally:
            for path in (copied, staging, staging.with_suffix(".sqlite-journal")):
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    log.warning("Could not remove master-data work file for %s", identifier)

    def prune(self):
        try:
            self.store.clean_versions()
        except (OSError, sqlite3.Error) as error:
            log.warning("Master-data retention will retry (%s)", type(error).__name__)

    def switch(self, action):
        lock = self.store.acquire()
        if lock is None:
            return {"state": "busy", "id": self.active_job()}
        submitted = False
        try:
            field = "previous" if action == "rollback" else "pending_review"
            version = self.store.state().get(field)
            if not version or not self.store.version_path(version).is_file():
                raise BusinessError("Нет проверенной версии для выбранного действия.")

            def activate(files, options, directory, progress, sessions):
                progress(50, "Переключение версии справочника номенклатуры.")
                with self.store.transaction(write=True) as db:
                    if self.store.get(db, field) != version:
                        raise BusinessError("Указатель версии изменился. Обновите страницу.")
                    self.store.activate(db, version, now().isoformat())
                    if action != "rollback":
                        self.store.set(db, "pending_review", None)
                    self.store.set(db, "check_status", "rolled_back" if action == "rollback" else "active")
                self.prune()
                return result("active", "Активная версия изменена.", version=version)

            job = self.jobs.submit(
                MODULE, [], {"trigger": "manual", "action": action}, runner=activate, finalizer=lock.close
            )
            submitted = True
            return {"state": "queued", "id": job}
        finally:
            if not submitted:
                lock.close()
