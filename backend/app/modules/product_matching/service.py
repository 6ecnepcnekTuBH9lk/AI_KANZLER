"""Coordinate marketplace matching as platform jobs."""

import logging
import sqlite3
from datetime import UTC, datetime, timedelta
from functools import partial
from threading import Event, Thread
from time import perf_counter
from uuid import uuid4

from app.core.exceptions import BusinessError
from app.shared.api import job_payload
from app.shared.models import PRODUCT_MATCHING_MODULE, Job, now
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from ..master_data.catalog import MasterData
from ..master_data.metrics import peak_working_set
from ..master_data.service import CHECK_SECONDS
from .algorithm import VERSION, match, pair
from .registry import Registry, digest
from .sources import discover, read_catalog

log = logging.getLogger(__name__)


def catalog_time(value):
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return datetime.min.replace(tzinfo=UTC)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


class MatchingService:
    def __init__(self, settings, jobs, master):
        self.settings, self.jobs = settings, jobs
        self.master = MasterData(master.store)
        self.registry = Registry(settings.data_dir / "product_matching")
        self.stop = Event()
        self.thread = None
        self.next_check = None

    def startup(self):
        if guard := self.registry.acquire():
            try:
                self.jobs.recover(module=PRODUCT_MATCHING_MODULE)
            finally:
                guard.close()
        if self.settings.master_auto:
            last = self.registry.last_check().get("checked")
            current = now()
            base = datetime.fromisoformat(last) if last else current
            latest = self.latest_job()
            interrupted = latest and (latest.get("error") or {}).get("interrupted")
            self.next_check = (
                current if interrupted else max(current, base + timedelta(seconds=CHECK_SECONDS))
            )
            self.thread = Thread(target=self.watch, name="product-matching", daemon=True)
            self.thread.start()

    def close(self):
        self.stop.set()
        if self.thread is not None:
            self.thread.join()

    def watch(self):
        while not self.stop.wait(max(0, (self.next_check - now()).total_seconds())):
            if now() < self.next_check:
                continue  # A manual check moved the deadline while the scheduler was waiting.
            try:
                self.check("automatic")
            except (OSError, sqlite3.Error, SQLAlchemyError) as exc:
                log.warning("Could not record matching check (%s)", type(exc).__name__)
            if now() >= self.next_check:
                self.next_check = now() + timedelta(seconds=CHECK_SECONDS)

    def latest_job(self, *, finished=False):
        with self.jobs.sessions() as db:
            query = select(Job).where(Job.module == PRODUCT_MATCHING_MODULE)
            if finished:
                query = query.where(Job.finished_at.is_not(None))
            job = db.scalar(query.order_by(Job.created_at.desc(), Job.id.desc()).limit(1))
            return job_payload(job, db) if job else None

    def status(self):
        master = self.master.get_active_version()
        master_id = master["id"] if master else ""
        last = self.registry.last_run()
        latest = self.latest_job()
        operation = latest if latest and latest["status"] in {"queued", "running"} else None
        sources, unavailable = self.catalogs(latest)
        check = self.registry.last_check()
        check_failed = check.get("state") == "failed" and (not last or check["checked"] > last["created"])
        error = None
        if operation:
            state = "running"
        elif (
            latest
            and (latest["status"] == "failed" or (latest.get("result") or {}).get("outcome") == "partial")
            and (check.get("state") != "unchanged" or check["checked"] <= (latest["finished_at"] or ""))
        ):
            state, error = "failed", latest["message"]
        elif check_failed:
            state, error = "failed", "Не удалось проверить необходимость сопоставления."
        elif not master:
            state = "master_unavailable"
        elif not sources:
            state = "catalogs_unavailable"
        elif self.registry.pending(sources, master_id):
            state = "detected" if last else "not_run"
        elif not last:
            state = "not_run"
        elif check.get("state") == "unchanged" and check["checked"] > last["created"]:
            state = "unchanged"
        else:
            state = "completed"
        if unavailable and not error and not operation and sources:
            error = "Некоторые каталоги недоступны. Для них показаны результаты предыдущего сопоставления."
        return {
            "master": {"formed_at": master.get("formed_at"), "imported_at": master.get("imported_at")}
            if master
            else None,
            "last": last["created"] if last else None,
            "state": state,
            "error": error,
            "operation": operation,
            "automatic": self.settings.master_auto,
            "interval_seconds": CHECK_SECONDS,
            "last_check_at": check.get("checked"),
            "next_check_at": self.next_check.isoformat()
            if self.settings.master_auto and self.next_check
            else None,
            "sources": [
                {"market": k.market, "account": k.account, "model": k.model, "received": v.received}
                for k, v in sources.items()
            ],
            "summary": self.registry.summary(master_id, unavailable),
        }

    def check(self, trigger="manual", *, inline_operation=None):
        guard = self.registry.acquire()
        if guard is None:
            return {"state": "busy"}
        checked = now()
        if self.settings.master_auto:
            self.next_check = checked + timedelta(seconds=CHECK_SECONDS)
        result = {"state": "failed"}
        transferred = False
        try:
            latest = self.latest_job()
            if latest and latest["status"] in {"queued", "running"}:
                self.jobs.recover(module=PRODUCT_MATCHING_MODULE)
            master = self.master.get_active_version()
            if not master:
                result = {"state": "master_unavailable"}
                return result
            selection_started = perf_counter()
            sources, _ = self.catalogs(latest)
            if not sources:
                result = {"state": "catalogs_unavailable"}
                return result
            failed = self.failed_scopes(latest)
            if not self.registry.pending(sources, master["id"]) and not any(
                scope.key in failed for scope in sources
            ):
                result = {"state": "unchanged"}
                return result
            signature = digest(
                [VERSION, master["id"], sorted((k.key, v.version) for k, v in sources.items())]
            )
            identifier = uuid4().hex
            if inline_operation:
                # Run under the existing registry guard. Waiting on another job deadlocks a one-worker pool.
                started = now()
                with self.jobs.sessions.begin() as db:
                    db.add(
                        Job(
                            id=identifier,
                            module=PRODUCT_MATCHING_MODULE,
                            title="Сопоставление номенклатуры",
                            status="running",
                            created_at=started,
                            file_ids=[],
                            options={
                                "trigger": trigger,
                                "_started_at": started.isoformat(),
                                "inline": inline_operation,
                            },
                            message="Сопоставление при обновлении аналитики",
                        )
                    )
                summary = None
                try:
                    summary = self.run(
                        identifier,
                        master["id"],
                        signature,
                        sources,
                        perf_counter() - selection_started,
                        [],
                        {},
                        None,
                        lambda *_: None,
                        self.jobs.sessions,
                    )[0]
                finally:
                    with self.jobs.sessions.begin() as db:
                        job = db.get(Job, identifier)
                        job.status = "completed" if summary else "failed"
                        job.finished_at, job.progress, job.result = now(), 100, summary
                        job.message = summary["message"] if summary else "Не удалось выполнить сопоставление."
                result = {"state": summary["outcome"], "unavailable": summary["unavailable"]}
                return result
            job = self.jobs.submit(
                PRODUCT_MATCHING_MODULE,
                [],
                {"trigger": trigger},
                identifier=identifier,
                finalizer=guard.close,
                runner=partial(
                    self.run,
                    identifier,
                    master["id"],
                    signature,
                    sources,
                    perf_counter() - selection_started,
                ),
            )
            transferred = True
            result = {"state": "queued", "id": job}
            return result
        except (BusinessError, OSError, sqlite3.Error, RuntimeError, SQLAlchemyError) as exc:
            log.warning("Matching check failed (%s)", type(exc).__name__)
            return result
        finally:
            try:
                self.registry.record_check(checked.isoformat(), result["state"])
            finally:
                if not transferred:
                    guard.close()

    @staticmethod
    def failed_scopes(job):
        if not job:
            return set()
        result = job.get("result") or (job.get("error") or {}).get("details") or {}
        return {entry["scope"] for entry in result.get("unavailable", ()) if "scope" in entry}

    def catalogs(self, latest):
        applied = self.registry.applied_catalogs()
        sources = {}
        for scope, source in discover(self.jobs.sessions, self.settings.data_dir).items():
            old_digest, old_received = applied.get(scope.key, ("", ""))
            if source.matches(old_digest) or catalog_time(source.received) >= catalog_time(old_received):
                sources[scope] = source
        previous = self.latest_job(finished=True) if latest and not latest["finished_at"] else latest
        unavailable = (applied.keys() - {scope.key for scope in sources}) | self.failed_scopes(previous)
        return sources, unavailable

    def current_unavailable_scopes(self):
        return self.catalogs(self.latest_job())[1]

    def run(
        self,
        operation,
        master,
        fingerprint,
        sources,
        selection_time,
        files,
        options,
        directory,
        progress,
        sessions,
    ):
        start = perf_counter()
        progress(5, "Проверка полных каталогов и закрепление справочника 1С")
        groups, normalized = {}, {}
        failed = []
        with self.master.snapshot(master) as view:
            for scope, source in sources.items():
                try:
                    groups[scope] = read_catalog(source)
                except BusinessError as exc:
                    failed.append(
                        {
                            "scope": scope.key,
                            "market": scope.market,
                            "model": scope.model,
                            "reason": exc.message,
                        }
                    )
                else:
                    normalized.update(groups[scope])
            if not groups:
                raise BusinessError("Сохраненные каталоги не прошли проверку.", {"unavailable": failed})
            normalized_at = perf_counter()
            stages = {}
            decisions = match(view, normalized, progress, stages)
            expected = self.registry.target_keys({scope.key for scope in groups})
            valid = {pair(row): row for row in view.matching_variants(expected)}
            matched_at = perf_counter()
            progress(85, "Публикация решений и истории")
            selected = {scope: sources[scope] for scope in groups}
            breakdown = self.registry.publish(
                selected, groups, decisions, valid, master, operation, fingerprint, failed, expected
            )
        end = perf_counter()
        return (
            {
                "outcome": "complete" if not failed else "partial",
                "message": "Сопоставление завершено"
                if not failed
                else "Сопоставление завершено с ограничениями источников",
                "variants": len(normalized),
                "breakdown": breakdown,
                "unavailable": failed,
                "timings": {
                    "discover": selection_time,
                    "normalize": normalized_at - start,
                    **stages,
                    "match": matched_at - normalized_at,
                    "publish": end - matched_at,
                    "total": end - start,
                },
                "peak_memory_bytes": peak_working_set(),
            },
            {},
            None,
            None,
            [],
        )

    def choose(
        self, identifier, item, characteristic, revision, reason, mode, valid_from=None, valid_until=None
    ):
        with self.master.snapshot() as view:
            if mode != "revoke":
                record = self.registry.current(identifier)
                if record and record["scope"] in self.current_unavailable_scopes():
                    raise BusinessError("Каталог недоступен. Дождитесь проверки источника.")
                keys = [(item, characteristic or "")]
                target = next(view.matching_variants(keys), None)
                if not target or (characteristic and target["characteristic_deleted"] is None):
                    raise BusinessError("Характеристика не входит в допустимые варианты выбранного товара.")
            else:
                target = None
            return self.registry.manual(
                identifier, revision, target, reason, mode, view.version["id"], valid_from, valid_until
            )

    def item_variants(self, item):
        with self.master.snapshot() as view:
            variants = list(view.matching_variants([item], by_item=True))
            barcodes = view.get_barcodes(item, limit=100)["items"]
            for row in variants:
                row["barcodes"] = list(
                    dict.fromkeys(barcode["code"] for barcode in barcodes if pair(barcode) == pair(row))
                )
            return variants

    def snapshot(self, revision=None):
        return self.registry.snapshot(
            revision,
            active_master=self.active_master_id(),
            unavailable_scopes=self.current_unavailable_scopes() if revision is None else (),
        )

    def active_master_id(self):
        active = self.master.get_active_version()
        return active["id"] if active else ""

    def get_matching_summary(self):
        return self.registry.summary(self.active_master_id(), self.current_unavailable_scopes())

    def list_products(self, **filters):
        return self.registry.listing(
            active_master=self.active_master_id(),
            unavailable_scopes=self.current_unavailable_scopes(),
            **filters,
        )

    def get_product_record(self, key):
        return self.registry.current(
            key,
            active_master=self.active_master_id(),
            unavailable_scopes=self.current_unavailable_scopes(),
        )

    def get_mapping(self, key):
        with self.snapshot() as view:
            return view.get_mappings_batch([key]).get(key)

    def get_mappings_batch(self, keys, revision=None):
        with self.snapshot(revision) as view:
            return view.get_mappings_batch(keys)

    def get_mapping_candidates(self, key):
        result = self.registry.current(key)
        return result["decision"]["candidates"] if result else []

    def get_mapping_history(self, key, limit=30, offset=0):
        return self.registry.history(key, limit, offset)

    def get_external_product(self, key):
        record = self.registry.current(key)
        return record["product"] if record else None

    def get_matching_issues(self, **filters):
        return self.list_products(problem="all", **filters)

    def resolve_external_identifiers_batch(self, keys):
        with self.snapshot() as view:
            return view.resolve_external_identifiers_batch(keys)
