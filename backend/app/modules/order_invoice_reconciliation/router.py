from pathlib import Path
from typing import Annotated, Literal

from app.modules.order_invoice_reconciliation import service
from app.shared.api import require_job, rows_response
from app.shared.models import FileRecord, Job, now
from fastapi import APIRouter, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import update

router = APIRouter(prefix="/api/order-invoice-reconciliation", tags=[service.TITLE])
MODULE = service.MODULE
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


@router.post("/runs", status_code=202)
async def create(
    request: Request,
    orders: Annotated[list[UploadFile], File(min_length=1, max_length=12)],
    invoices: Annotated[list[UploadFile], File(min_length=1, max_length=12)],
):
    uploader = request.app.state.files
    identifiers = [await uploader.upload(item, MODULE) for item in orders + invoices]
    options = {
        "groups": ["order"] * len(orders) + ["invoice"] * len(invoices),
        "stage": "preview",
        "decisions": {},
        "revision": 0,
        "started_at": now().isoformat(),
    }
    return {"id": request.app.state.jobs.submit(MODULE, identifiers, options)}


class Revision(BaseModel):
    revision: int = Field(ge=0)


class Review(Revision):
    answers: dict[str, str | list[str]] = Field(max_length=5000)


def state(request, identifier):
    with request.app.state.sessions() as db:
        job = require_job(db, identifier, MODULE)
        return job.status, job.options, job.result, [db.get(FileRecord, item) for item in job.file_ids]


def save(request, identifier, revision, **values):
    with request.app.state.sessions.begin() as db:
        changed = db.execute(
            update(Job)
            .where(
                Job.id == identifier,
                Job.module == MODULE,
                Job.status == "awaiting_review",
                Job.options["revision"].as_integer() == revision,
            )
            .values(**values)
        )
        return changed.rowcount == 1


@router.post("/runs/{identifier}/review")
def review(identifier: str, body: Review, request: Request):
    status, options, _, files = state(request, identifier)
    if status != "awaiting_review" or body.revision != options["revision"]:
        raise HTTPException(409, "Версия сверки изменилась. Откройте актуальное задание.")
    options = {**options, "decisions": body.answers, "revision": body.revision + 1}
    plan = service.preview(files, options)
    if not save(request, identifier, body.revision, options=options, result={"title": service.TITLE, **plan}):
        raise HTTPException(409, "Версия сверки изменилась. Откройте актуальное задание.")
    return plan


@router.post("/runs/{identifier}/confirm", status_code=202)
def confirm(identifier: str, body: Revision, request: Request):
    status, options, plan, files = state(request, identifier)
    if options["stage"] == "final":
        return {"id": identifier}
    if status != "awaiting_review" or body.revision != options["revision"] or not plan["ready"]:
        raise HTTPException(409, "Сохраните актуальные решения по всем обязательным вопросам.")
    service.verify_sources(files)
    options = {**options, "stage": "final"}
    if save(
        request,
        identifier,
        body.revision,
        status="queued",
        progress=0,
        message="Формирование сверки",
        options=options,
    ):
        request.app.state.jobs.enqueue(identifier)
    elif state(request, identifier)[1]["stage"] != "final":
        raise HTTPException(409, "Версия сверки изменилась.")
    return {"id": identifier}


@router.get("/runs/{identifier}/{section}")
def section_rows(
    identifier: str,
    section: Literal["rows", "issues"],
    request: Request,
    offset: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=1000),
):
    return rows_response(request, identifier, MODULE, section, offset=offset, limit=limit)


@router.get("/runs/{identifier}/export/{lang}")
def export(identifier: str, lang: Literal["ru", "en"], request: Request):
    with request.app.state.sessions() as db:
        job = require_job(db, identifier, MODULE)
        if job.status != "completed" or not job.output_path:
            raise HTTPException(409, "Отчёт ещё не готов.")
        name = job.result["reports"][lang]
        path = Path(job.output_path).with_name(name)
        if not path.is_file():
            raise HTTPException(404, "Отчёт недоступен.")
        return FileResponse(path, filename=name, media_type=XLSX)
