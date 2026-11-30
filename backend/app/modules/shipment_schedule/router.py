import json
from pathlib import Path
from typing import Annotated

from app.core.exceptions import InputError
from app.modules.shipment_schedule import importers, service
from app.modules.shipment_schedule.review import Decisions, require_ready
from app.shared.api import export_response, require_job, rows_response
from app.shared.export_names import report_day
from app.shared.models import FileRecord, Job
from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import update

router = APIRouter(prefix="/api/shipment-schedule", tags=[service.TITLE])
MODULE = service.MODULE


@router.post("/suppliers")
async def suppliers(request: Request, file: Annotated[UploadFile, File()]):
    identifier = await request.app.state.files.upload(file, MODULE)
    with request.app.state.sessions() as db:
        record = db.get(FileRecord, identifier)
        records = importers.supplier_records(record.path)
    codes = {importers.key(record["supplier"]): record["supplier"] for record in records}
    return {"id": identifier, "codes": sorted(codes.values(), key=str.casefold)}


@router.post("/runs", status_code=202)
async def create(
    request: Request,
    schedule: Annotated[UploadFile, File()],
    order: Annotated[UploadFile, File()],
    suppliers_id: Annotated[str, Form()],
    supplier: Annotated[str, Form(min_length=1, max_length=80)],
):
    if not importers.key(supplier):
        raise InputError("Укажите точный код поставщика.")
    with request.app.state.sessions() as db:
        registry = db.get(FileRecord, suppliers_id)
        if not registry or registry.module != MODULE:
            raise InputError("Выберите актуальный файл списка поставщиков.")
        if not any(
            importers.key(r["supplier"]) == importers.key(supplier)
            for r in importers.supplier_records(registry.path)
        ):
            raise InputError("Код поставщика не найден в загруженном справочнике.")
    upload = request.app.state.files.upload
    ids = [await upload(schedule, MODULE), await upload(order, MODULE), suppliers_id]
    with request.app.state.sessions() as db:
        hashes = [db.get(FileRecord, identifier).sha256 for identifier in ids]
    options = {
        "stage": "preview",
        "supplier": supplier,
        "hashes": hashes,
        "date": report_day().isoformat(),
        "revision": 0,
    }
    return {"id": request.app.state.jobs.submit(MODULE, ids, options)}


class ReviewRequest(BaseModel):
    revision: int = Field(ge=0)
    decisions: Decisions


class ConfirmRequest(BaseModel):
    revision: int = Field(ge=0)


def current_state(request, identifier):
    with request.app.state.sessions() as db:
        job = require_job(db, identifier, MODULE)
        return job.status, job.options, [db.get(FileRecord, fid) for fid in job.file_ids]


def compare_and_set(request, identifier, revision, values):
    with request.app.state.sessions.begin() as db:
        updated = db.execute(
            update(Job)
            .where(
                Job.id == identifier,
                Job.module == MODULE,
                Job.status == "awaiting_review",
                Job.options["revision"].as_integer() == revision,
            )
            .values(**values)
        )
        return updated.rowcount == 1


@router.get("/runs/{identifier}/preview")
def get_preview(identifier: str, request: Request):
    status, options, files = current_state(request, identifier)
    if status != "awaiting_review":
        raise HTTPException(409, "Предварительная проверка недоступна в текущем состоянии.")
    if options["revision"] == 0:
        path = request.app.state.settings.data_dir / "results" / identifier / "preview.json"
        service.validate_inputs(files, options["hashes"])
        plan = json.loads(path.read_text(encoding="utf-8"))
    else:
        plan = service.public_preview(service.preview(files, options))
    return {"revision": options["revision"], **plan}


@router.post("/runs/{identifier}/review")
def save_review(identifier: str, body: ReviewRequest, request: Request):
    status, options, files = current_state(request, identifier)
    if status != "awaiting_review" or options["revision"] != body.revision:
        raise HTTPException(409, "Решения уже изменились. Откройте актуальную предварительную проверку.")
    options = {**options, "decisions": body.decisions.model_dump(), "revision": body.revision + 1}
    plan = service.preview(files, options)
    if not compare_and_set(request, identifier, body.revision, {"options": options}):
        raise HTTPException(409, "Решения уже изменились. Откройте актуальную предварительную проверку.")
    return {"revision": options["revision"], **service.public_preview(plan)}


@router.post("/runs/{identifier}/confirm", status_code=202)
def confirm(identifier: str, body: ConfirmRequest, request: Request):
    status, options, files = current_state(request, identifier)
    if options.get("stage") == "final":
        return {"id": identifier}
    if status != "awaiting_review" or options["revision"] != body.revision:
        raise HTTPException(409, "Откройте актуальную версию предварительной проверки.")
    require_ready(service.preview(files, options))
    updated = compare_and_set(
        request,
        identifier,
        body.revision,
        {
            "options": {**options, "stage": "final"},
            "status": "queued",
            "progress": 0,
            "message": "Формирование ожидает запуска",
        },
    )
    if updated:
        request.app.state.jobs.enqueue(identifier)
    elif current_state(request, identifier)[1].get("stage") != "final":
        raise HTTPException(409, "Решения изменились. Проверьте актуальную версию.")
    return {"id": identifier}


@router.get("/runs/{identifier}/items")
def items(identifier: str, request: Request, offset: int = 0, limit: int = 100):
    return rows_response(
        request, identifier, MODULE, "items", offset=max(0, offset), limit=max(1, min(5000, limit))
    )


@router.get("/runs/{identifier}/export")
def export(identifier: str, request: Request):
    return export_response(request, identifier, MODULE)


@router.get("/runs/{identifier}/report")
def report(identifier: str, request: Request, detailed: bool = False):
    with request.app.state.sessions() as db:
        job = require_job(db, identifier, MODULE)
        if job.status != "completed":
            raise HTTPException(409, "Контрольный отчёт ещё не готов.")
        extension = "json" if detailed else "csv"
        filename = job.result.get("report_names", {}).get(extension, f"Проверка переноса.{extension}")
        return FileResponse(
            Path(job.output_path).with_name(f"report.{extension}"),
            filename=filename,
            media_type="application/json" if detailed else "text/csv",
        )
