"""Shipment document job, revisioned clarification, sections and exports."""

from pathlib import Path
from typing import Annotated, Literal

from app.modules.shipment_documents import reporting, service
from app.shared.api import require_job, rows_response
from app.shared.models import Job
from fastapi import APIRouter, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import update

MODULE = service.MODULE
router = APIRouter(prefix="/api/shipment-documents", tags=[service.TITLE])


@router.post("/runs", status_code=202)
async def create(
    request: Request,
    items: Annotated[UploadFile, File()],
    invoice: Annotated[UploadFile, File()],
    packing: Annotated[UploadFile, File()],
):
    uploader = request.app.state.files
    files = [await uploader.upload(file, MODULE) for file in (items, invoice, packing)]
    return {"id": request.app.state.jobs.submit(MODULE, files, {"revision": 0, "decisions": {}})}


class Answers(BaseModel):
    revision: int = Field(ge=0)
    answers: dict[str, str | list[str]]


@router.post("/runs/{identifier}/review", status_code=202)
def review(identifier: str, body: Answers, request: Request):
    with request.app.state.sessions.begin() as db:
        job = require_job(db, identifier, MODULE)
        if job.status != "awaiting_review" or job.options["revision"] != body.revision:
            raise HTTPException(409, "Проверьте актуальную версию вопросов.")
        questions = {q["id"]: q for q in job.result["questions"]}
        if body.answers.keys() != questions.keys():
            raise HTTPException(422, "Ответьте на все вопросы текущей проверки.")
        for key, value in body.answers.items():
            question = questions[key]
            options = question["options"]
            if question["multiple"]:
                valid = isinstance(value, list) and bool(value) and set(value) <= options.keys()
            else:
                valid = isinstance(value, str) and value in options
            if not valid:
                raise HTTPException(422, "Выберите один из предложенных вариантов.")
        options = {
            "revision": body.revision + 1,
            "decisions": {**job.options["decisions"], **body.answers},
            "started_at": job.result["started_at"],
        }
        changed = db.execute(
            update(Job)
            .where(
                Job.id == identifier,
                Job.status == "awaiting_review",
                Job.options["revision"].as_integer() == body.revision,
            )
            .values(status="queued", progress=0, message="Уточнения приняты", options=options)
        )
        if changed.rowcount != 1:
            raise HTTPException(409, "Состояние операции изменилось. Обновите страницу.")
    request.app.state.jobs.enqueue(identifier)
    return {"id": identifier}


@router.get("/runs/{identifier}/{section}")
def results(
    identifier: str,
    section: Literal["articles", "sizes", "deviations"],
    request: Request,
    offset: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=1000),
):
    return rows_response(request, identifier, MODULE, section, offset=offset, limit=limit)


@router.get("/runs/{identifier}/export/{language}")
def export(identifier: str, language: Literal["ru", "en"], request: Request):
    with request.app.state.sessions() as db:
        job = require_job(db, identifier, MODULE)
        if job.status != "completed" or not job.output_path:
            raise HTTPException(409, "Отчёт ещё не готов.")
        stored_name = reporting.FILENAMES[language]
        path = Path(job.output_path).with_name(stored_name)
        filename = job.result.get("reports", {}).get(language, stored_name)
        if not path.is_file():
            raise HTTPException(404, "Файл отчёта недоступен.")
        return FileResponse(
            path,
            filename=filename,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
