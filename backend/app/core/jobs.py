import logging
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from itertools import batched
from shutil import rmtree
from threading import Lock
from uuid import UUID

from app.core.exceptions import BusinessError
from app.shared.models import (
    LAMODA_DIAGNOSTIC_MODULE,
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
    return [
        identifier
        for batch in batched(identifiers, 500)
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


def remove_wildberries_results(data_dir, identifier):
    remove_marketplace_results(data_dir, identifier)


def remove_marketplace_results(data_dir, identifier):
    if UUID(identifier).hex != identifier:
        raise ValueError("Invalid job identifier")
    root = data_dir.resolve() / "results"
    directory = root / identifier
    for path in (root, directory):
        if path.is_symlink() or path.is_junction() or path.resolve() != path:
            raise ValueError("Unsafe results path")
    try:
        directory.lstat()
    except FileNotFoundError:
        return
    rmtree(directory)


class JobExecutor:
    def __init__(self, settings, sessions, services):
        self.settings, self.sessions, self.services = settings, sessions, services
        self.pool = ThreadPoolExecutor(max_workers=settings.workers, thread_name_prefix="kanzler")
        self._submit_lock = Lock()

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
                job.error = {"message": job.message}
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
    ):
        admission_lock = self._submit_lock if deduplicate or max_active is not None else nullcontext()
        with admission_lock, self.sessions.begin() as db:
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
                }.get(module, "Анализ коллекции"),
                file_ids=files,
                options=options,
            )
            db.add(job)
            db.flush()
            identifier = job.id
        if finalizer is not None:
            self.pool.submit(self._execute_with_finalizer, identifier, runner, finalizer)
        elif runner is None:
            self.enqueue(identifier)
        else:
            self.pool.submit(self.execute, identifier, runner)
        return identifier

    def _execute_with_finalizer(self, identifier, runner, finalizer):
        try:
            self.execute(identifier, runner)
        finally:
            finalizer()

    def enqueue(self, identifier):
        self.pool.submit(self.execute, identifier)

    def clear_history(self):
        removable = select(Job.id).where(
            Job.module.not_in(PRIVATE_JOB_MODULES),
            Job.status.in_(["completed", "failed", "awaiting_review"]),
        )
        with self.sessions.begin() as db:
            # Take the write lock before selecting jobs so a review cannot become queued.
            lock_history(db)
            deleted_ids = list(db.scalars(removable.with_for_update()))
            delete_history_jobs(db, deleted_ids)
            active = db.scalar(
                select(func.count())
                .select_from(Job)
                .where(Job.module.not_in(PRIVATE_JOB_MODULES), Job.status.in_(["queued", "running"]))
            )
        return {"deleted": len(deleted_ids), "deleted_ids": deleted_ids, "active": active}

    def clear_wildberries_history(self, selected=None):
        return self.clear_marketplace_history(WB_DIAGNOSTIC_MODULE, selected)

    def clear_marketplace_history(self, module, selected=None):
        if module not in MARKETPLACE_DIAGNOSTICS:
            raise ValueError("Unknown marketplace diagnostics module")
        remove_results = (
            remove_wildberries_results if module == WB_DIAGNOSTIC_MODULE else remove_marketplace_results
        )
        deleted_ids = []
        failed_ids = []
        with self._submit_lock, self.sessions.begin() as db:
            lock_history(db)
            active = marketplace_active(db, module)
            if selected is None:
                if active:
                    return {"deleted_ids": [], "failed": 0, "active": active}
                identifiers = db.scalars(
                    select(Job.id)
                    .where(Job.module == module, Job.status.in_(("completed", "failed")))
                    .with_for_update()
                ).all()
            else:
                identifiers = selectable_marketplace_jobs(db, module, selected)
            for identifier in identifiers:
                try:
                    remove_results(self.settings.data_dir, identifier)
                except (OSError, RuntimeError, ValueError) as error:
                    logger.warning(
                        "Could not remove marketplace job %s files (%s)", identifier, type(error).__name__
                    )
                    failed_ids.append(identifier)
                else:
                    deleted_ids.append(identifier)
            delete_history_jobs(db, deleted_ids)
        eligible = set(identifiers)
        return {
            "deleted_ids": deleted_ids,
            "failed": len(failed_ids),
            "failed_ids": failed_ids,
            "skipped_ids": [identifier for identifier in (selected or ()) if identifier not in eligible],
            "active": active,
        }

    def progress(self, identifier, percent, message):
        with self.sessions.begin() as db:
            job = db.get(Job, identifier)
            job.progress, job.message = percent, message

    def execute(self, identifier, runner=None):
        module = None
        try:
            with self.sessions.begin() as db:
                job = db.get(Job, identifier)
                job.status = "running"
                files = [db.get(FileRecord, fid) for fid in job.file_ids]
                module, options = job.module, job.options
            result, sections, output, output_name, weekly = (runner or self.services[module])(
                files,
                options,
                self.settings.data_dir / "results" / identifier,
                lambda p, m: self.progress(identifier, p, m),
                self.sessions,
            )
            with self.sessions.begin() as db:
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
                    job.status = "failed" if result["outcome"] == "failed" else "completed"
                    job.progress, job.message, job.finished_at = 100, result["message"], now()
                else:
                    job.output_path = str(output)
                    job.status, job.progress, job.message, job.finished_at = "completed", 100, "Готово", now()
                job.title = result.get("title", job.title)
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
            with self.sessions.begin() as db:
                job = db.get(Job, identifier)
                job.status, job.error, job.message, job.finished_at = "failed", error, error["message"], now()

    def close(self):
        self.pool.shutdown(wait=True)
