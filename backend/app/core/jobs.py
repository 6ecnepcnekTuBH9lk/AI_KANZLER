import logging
from concurrent.futures import ThreadPoolExecutor

from app.core.exceptions import BusinessError
from app.shared.models import FileRecord, Job, RunRow, WeeklyValue, now
from sqlalchemy import delete, func, select

logger = logging.getLogger(__name__)


class JobExecutor:
    def __init__(self, settings, sessions, services):
        self.settings, self.sessions, self.services = settings, sessions, services
        self.pool = ThreadPoolExecutor(max_workers=settings.workers, thread_name_prefix="kanzler")

    def recover(self):
        with self.sessions.begin() as db:
            for job in db.scalars(select(Job).where(Job.status.in_(["queued", "running"]))):
                job.status, job.message = (
                    "failed",
                    "Выполнение прервано перезапуском. Запустите обработку повторно.",
                )
                job.error = {"message": job.message}
                job.finished_at = now()

    def submit(self, module, files, options, *, identifier=None):
        with self.sessions.begin() as db:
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
                }.get(module, "Анализ коллекции"),
                file_ids=files,
                options=options,
            )
            db.add(job)
            db.flush()
            identifier = job.id
        self.enqueue(identifier)
        return identifier

    def enqueue(self, identifier):
        self.pool.submit(self.execute, identifier)

    def clear_history(self):
        removable = select(Job.id).where(Job.status.in_(["completed", "failed", "awaiting_review"]))
        with self.sessions.begin() as db:
            connection = db.connection()
            if connection.dialect.name == "sqlite":
                # Take the write lock before selecting jobs so a review cannot
                # become queued between selection and deletion.
                connection.exec_driver_sql("BEGIN IMMEDIATE")
            deleted_ids = list(db.scalars(removable.with_for_update()))
            for start in range(0, len(deleted_ids), 500):
                identifiers = deleted_ids[start : start + 500]
                db.execute(delete(RunRow).where(RunRow.job_id.in_(identifiers)))
                db.execute(delete(WeeklyValue).where(WeeklyValue.job_id.in_(identifiers)))
                db.execute(delete(Job).where(Job.id.in_(identifiers)))
            active = db.scalar(
                select(func.count()).select_from(Job).where(Job.status.in_(["queued", "running"]))
            )
        return {"deleted": len(deleted_ids), "deleted_ids": deleted_ids, "active": active}

    def progress(self, identifier, percent, message):
        with self.sessions.begin() as db:
            job = db.get(Job, identifier)
            job.progress, job.message = percent, message

    def execute(self, identifier):
        try:
            with self.sessions.begin() as db:
                job = db.get(Job, identifier)
                job.status = "running"
                files = [db.get(FileRecord, fid) for fid in job.file_ids]
                module, options = job.module, job.options
            result, sections, output, output_name, weekly = self.services[module](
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
                else:
                    job.output_path = str(output)
                    job.status, job.progress, job.message, job.finished_at = "completed", 100, "Готово", now()
                job.title = result.get("title", job.title)
        except Exception as exc:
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
