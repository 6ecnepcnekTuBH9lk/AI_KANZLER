import logging
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from datetime import UTC
from itertools import batched
from threading import Lock

from app.core.exceptions import BusinessError
from app.core.telemetry import CURRENT, attach, execution_snapshot, track
from app.modules.product_matching.sources import record_catalog_versions
from app.shared.models import (
    LAMODA_DIAGNOSTIC_MODULE,
    MARKETPLACE_ANALYTICS_MODULE,
    MARKETPLACE_ANALYTICS_TITLE,
    MARKETPLACE_DIAGNOSTICS,
    MASTER_DATA_MODULE,
    OZON_DIAGNOSTIC_MODULE,
    PRIVATE_JOB_MODULES,
    PRODUCT_MATCHING_MODULE,
    WB_DIAGNOSTIC_MODULE,
    YANDEX_MARKET_DIAGNOSTIC_MODULE,
    FileRecord,
    Job,
    RunRow,
    WeeklyValue,
    now,
)
from sqlalchemy import delete, func, select

logger = logging.getLogger(__name__)
MASTER_DATA_TITLE = "Справочник номенклатуры 1С"


class CatalogBusy(BusinessError):
    pass


def catalog_download(options):
    return options.get("kind") == "download" and "products" in options.get("sources", ())


def lock_history(db):
    connection = db.connection()
    if connection.dialect.name == "sqlite":
        connection.exec_driver_sql("BEGIN IMMEDIATE")


def delete_history_jobs(db, deleted_ids):
    for identifiers in batched(deleted_ids, 500):
        db.execute(delete(RunRow).where(RunRow.job_id.in_(identifiers)))
        db.execute(delete(WeeklyValue).where(WeeklyValue.job_id.in_(identifiers)))
        db.execute(delete(Job).where(Job.id.in_(identifiers)))


def wildberries_active(db):
    return marketplace_active(db, WB_DIAGNOSTIC_MODULE)


def marketplace_active(db, module):
    return db.scalar(
        select(func.count())
        .select_from(Job)
        .where(Job.module == module, Job.status.in_(("queued", "running")))
    )


def selectable_wildberries_jobs(db, identifiers):
    return selectable_marketplace_jobs(db, WB_DIAGNOSTIC_MODULE, identifiers)


def selectable_marketplace_jobs(db, module, identifiers):
    pinned = {
        identifier
        for options in db.scalars(
            select(Job.options).where(
                Job.module == MARKETPLACE_ANALYTICS_MODULE, Job.status.in_(("queued", "running"))
            )
        )
        for identifier in options.get("_input_jobs", ())
    }
    from app.modules.catalog_automation.control import active_cycle_jobs

    pinned.update(active_cycle_jobs(db))
    return [
        identifier
        for batch in batched((identifier for identifier in identifiers if identifier not in pinned), 500)
        for identifier in db.scalars(
            select(Job.id)
            .where(
                Job.module == module,
                Job.status.in_(("completed", "failed")),
                Job.id.in_(batch),
            )
            .with_for_update()
        )
    ]


class JobExecutor:
    def __init__(self, settings, sessions, services):
        self.settings, self.sessions, self.services = settings, sessions, services
        self.pool = ThreadPoolExecutor(max_workers=settings.workers, thread_name_prefix="kanzler")
        self.marketplace_pools = {
            module: ThreadPoolExecutor(max_workers=1, thread_name_prefix=f"kanzler-{module}")
            for module in MARKETPLACE_DIAGNOSTICS
        }
        self._submit_lock = Lock()

    def pool_for(self, module):
        return self.marketplace_pools.get(module, self.pool)

    def recover(self, *, module=None):
        target = (
            Job.module == module
            if module
            else Job.module.not_in((MASTER_DATA_MODULE, PRODUCT_MATCHING_MODULE))
        )
        with self.sessions.begin() as db:
            for job in db.scalars(select(Job).where(target, Job.status.in_(["queued", "running"]))):
                job.status, job.message = (
                    "failed",
                    "Выполнение прервано перезапуском. Запустите обработку повторно.",
                )
                job.error = {"message": job.message, "interrupted": True}
                if (job.result or {}).get("_execution"):
                    job.error = {**job.error, "execution": job.result["_execution"]}
                    if set(job.result) == {"_execution"}:
                        job.result = None
                job.finished_at = now()

    def submit(
        self,
        module,
        files,
        options,
        *,
        identifier=None,
        deduplicate=False,
        runner=None,
        max_active=None,
        finalizer=None,
        claim=None,
        on_terminal=None,
    ):
        marketplace = module in MARKETPLACE_DIAGNOSTICS
        admission_lock = (
            self._submit_lock if marketplace or deduplicate or max_active is not None else nullcontext()
        )
        with admission_lock, self.sessions.begin() as db:
            if module in MARKETPLACE_DIAGNOSTICS or module == MARKETPLACE_ANALYTICS_MODULE:
                lock_history(db)
                from app.modules.catalog_automation.control import RUNNING, current
                from app.modules.catalog_automation.service import ALL_SCHEDULES

                control = current(db)
                if (
                    control
                    and control.value["state"] in RUNNING
                    and options.get("control_cycle") != control.value["id"]
                    and (
                        module == MARKETPLACE_ANALYTICS_MODULE
                        or control.value["state"] == "publishing"
                        or any(
                            spec.module == module and key in control.value["sources"]
                            for key, spec in ALL_SCHEDULES.items()
                        )
                    )
                ):
                    raise CatalogBusy("Дождитесь завершения текущего цикла получения данных.")
            if marketplace:
                for other in db.scalars(
                    select(Job).where(Job.module == module, Job.status.in_(("queued", "running")))
                ):
                    if deduplicate and other.options == options and other.file_ids == files:
                        return other.id
                    raise CatalogBusy("Операция этого маркетплейса уже выполняется.")
            if deduplicate or max_active is not None:
                active = db.scalars(
                    select(Job).where(Job.module == module, Job.status.in_(("queued", "running")))
                ).all()
                for job in active:
                    if deduplicate and job.options == options and job.file_ids == files:
                        return job.id
                if max_active is not None and len(active) >= max_active:
                    raise BusinessError("Дождитесь завершения одной из операций этого инструмента.")
            job = Job(
                id=identifier,
                module=module,
                title={
                    "tnved": "Классификация ТН ВЭД",
                    "certificates": "Сопоставление сертификатов",
                    "shipment_schedule": "График отгрузок",
                    "shipment_documents": "Проверка отгрузочных документов",
                    "order_invoice_reconciliation": "Сверка заказов и инвойсов",
                    "delivery_gmroi": "GMROI поставок и партий",
                    WB_DIAGNOSTIC_MODULE: "Wildberries",
                    OZON_DIAGNOSTIC_MODULE: "Ozon",
                    YANDEX_MARKET_DIAGNOSTIC_MODULE: "Яндекс Маркета",
                    LAMODA_DIAGNOSTIC_MODULE: "Lamoda",
                    MASTER_DATA_MODULE: MASTER_DATA_TITLE,
                    PRODUCT_MATCHING_MODULE: "Сопоставление номенклатуры",
                    MARKETPLACE_ANALYTICS_MODULE: MARKETPLACE_ANALYTICS_TITLE,
                }.get(module, "Анализ коллекции"),
                file_ids=files,
                options=options,
            )
            db.add(job)
            db.flush()
            identifier = job.id
            if claim is not None:
                claim(db, identifier)
        pool = self.pool_for(module)
        if finalizer is not None:
            pool.submit(self._execute_with_finalizer, identifier, runner, finalizer, on_terminal)
        elif runner is None and on_terminal is None:
            self.enqueue(identifier, module=module)
        elif on_terminal is None:
            pool.submit(self.execute, identifier, runner)
        else:
            pool.submit(self.execute, identifier, runner, on_terminal)
        return identifier

    def _execute_with_finalizer(self, identifier, runner, finalizer, on_terminal):
        try:
            self.execute(identifier, runner, on_terminal)
        finally:
            finalizer()

    def enqueue(self, identifier, *, module=None):
        if module is None:
            with self.sessions() as db:
                module = db.get(Job, identifier).module
        self.pool_for(module).submit(self.execute, identifier)

    def progress(self, identifier, percent, message):
        with self.sessions.begin() as db:
            job = db.get(Job, identifier)
            job.progress, job.message = percent, message
            if job.options.get("trigger") in {"automatic", "control"} and (execution := execution_snapshot()):
                job.result = {"_execution": execution}

    def execute(self, identifier, runner=None, on_terminal=None):
        with track(identifier):
            self._execute_tracked(identifier, runner, on_terminal)

    def _execute_tracked(self, identifier, runner, on_terminal):
        module = None
        options = {}
        execution = {
            "http_attempts": 0,
            "http_statuses": {},
            "quota_wait_seconds": 0.0,
            "retry_wait_seconds": 0.0,
        }
        token = CURRENT.set(execution)
        try:
            with self.sessions.begin() as db:
                if on_terminal is not None:
                    lock_history(db)
                job = db.get(Job, identifier)
                if job is None or job.status != "queued":
                    return
                job.status = "running"
                started = now()
                execution["started_at"] = started.isoformat()
                execution["queue_wait_seconds"] = max(
                    0, (started - job.created_at.replace(tzinfo=job.created_at.tzinfo or UTC)).total_seconds()
                )
                files = [db.get(FileRecord, fid) for fid in job.file_ids]
                module, options = job.module, job.options
                if module in {MASTER_DATA_MODULE, PRODUCT_MATCHING_MODULE}:
                    job.options = {**options, "_started_at": started.isoformat()}
                if options.get("trigger") in {"automatic", "control"}:
                    job.result = {"_execution": execution_snapshot()}
            directory = self.settings.data_dir / "results" / identifier
            result, sections, output, output_name, weekly = (runner or self.services[module])(
                files,
                options,
                directory,
                lambda p, m: self.progress(identifier, p, m),
                self.sessions,
            )
            if module in MARKETPLACE_DIAGNOSTICS and catalog_download(options):
                record_catalog_versions(module, result, options, directory, self.sessions)
            if module in MARKETPLACE_DIAGNOSTICS or module in {
                PRODUCT_MATCHING_MODULE,
                MASTER_DATA_MODULE,
                MARKETPLACE_ANALYTICS_MODULE,
            }:
                attach(result, options)
            with self.sessions.begin() as db:
                if on_terminal is not None:
                    lock_history(db)
                for section, rows in sections.items():
                    for i, row in enumerate(rows):
                        db.add(
                            RunRow(
                                job_id=identifier,
                                section=section,
                                item_key=str(row.get("article", row.get("id", i))),
                                data=row,
                            )
                        )
                for row in weekly:
                    db.add(WeeklyValue(job_id=identifier, **row))
                job = db.get(Job, identifier)
                job.result, job.output_name = result, output_name
                waiting = output is None and (
                    module == "shipment_schedule"
                    and options.get("stage") == "preview"
                    or module == "shipment_documents"
                    and result.get("questions")
                    or module == "order_invoice_reconciliation"
                    and options.get("stage") == "preview"
                )
                if waiting:
                    job.status, job.progress, job.message = (
                        "awaiting_review",
                        100,
                        "Проверьте предварительный перенос"
                        if module == "shipment_schedule"
                        else "Уточните структуру документов",
                    )
                elif module in PRIVATE_JOB_MODULES or module == PRODUCT_MATCHING_MODULE:
                    job.output_path = str(output) if output else None
                    job.status = "failed" if result["outcome"] in {"failed", "blocked"} else "completed"
                    job.progress, job.message, job.finished_at = 100, result["message"], now()
                else:
                    job.output_path = str(output)
                    job.status, job.progress, job.message, job.finished_at = "completed", 100, "Готово", now()
                job.title = result.get("title", job.title)
                if on_terminal is not None:
                    on_terminal(db, job)
        except Exception as exc:
            if module in PRIVATE_JOB_MODULES or module == PRODUCT_MATCHING_MODULE:
                logger.error("Data job %s failed (%s)", identifier, type(exc).__name__)
            else:
                logger.exception("Job %s failed", identifier)
            error = (
                {"message": exc.message, "details": exc.details}
                if isinstance(exc, BusinessError)
                else {
                    "message": "Не удалось выполнить обработку. Подробности сохранены в журнале приложения."
                }
            )
            if (
                module in MARKETPLACE_DIAGNOSTICS
                or module
                in {
                    PRODUCT_MATCHING_MODULE,
                    MASTER_DATA_MODULE,
                    MARKETPLACE_ANALYTICS_MODULE,
                }
            ) and options.get("trigger") in {"automatic", "control"}:
                error["execution"] = execution_snapshot() or execution
            with self.sessions.begin() as db:
                if on_terminal is not None:
                    lock_history(db)
                job = db.get(Job, identifier)
                job.status, job.error, job.message, job.finished_at = "failed", error, error["message"], now()
                if job.result and set(job.result) == {"_execution"}:
                    job.result = None
                if on_terminal is not None:
                    on_terminal(db, job)
        finally:
            CURRENT.reset(token)

    def close(self):
        for pool in self.marketplace_pools.values():
            pool.shutdown(wait=True)
        self.pool.shutdown(wait=True)
