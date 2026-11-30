from pathlib import Path
from typing import Literal

from app.core.exceptions import InputError
from app.shared.api import require_job
from app.shared.exchange import Exchange, ExchangeError
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse

from .analytics import analyze
from .importers import load, parse, read_snapshot
from .metrics import select_goal, selection
from .models import Period, ReportRequest
from .operations import MODULE, PREFIX, request_bundle
from .service import saved_analysis

router = APIRouter(prefix=PREFIX)


def exchange(request):
    settings = request.app.state.settings
    return Exchange(settings.exchange_dir, settings.max_upload_bytes)


@router.get("/source")
def source(request: Request):
    try:
        return load(exchange(request)).metadata()
    except ExchangeError as exc:
        return {"available": False, "code": exc.code, "message": exc.message}


@router.post("/analysis")
def analysis(request: Request, body: Period):
    try:
        current = load(exchange(request))
    except ExchangeError as exc:
        raise InputError(exc.message, {"code": exc.code}) from None
    return analyze(current, body.first, body.last, body.base)


@router.post("/runs", status_code=202)
def submit(request: Request, body: ReportRequest):
    try:
        snapshot = read_snapshot(exchange(request))
        if snapshot.digest != body.version:
            raise HTTPException(409, "Выгрузка изменилась. Нажмите «Обновить данные» и повторите скачивание.")
        current = parse(snapshot, live=True)
    except ExchangeError as exc:
        raise InputError(exc.message, {"code": exc.code}) from None
    selection(current, body.first, body.last)
    goal = select_goal(current, body.last, body.base)
    return {"id": request_bundle(request.app.state.jobs, current, body, goal)}


@router.get("/runs/{identifier}")
def saved(request: Request, identifier: str):
    with request.app.state.sessions() as db:
        job = require_job(db, identifier, MODULE)
        if job.status != "completed" or not job.output_path:
            raise HTTPException(409, "Отчёт ещё не готов.")
        directory, options = Path(job.output_path).parent, job.options
    try:
        return saved_analysis(directory, options)[1]
    except InputError as exc:
        raise HTTPException(404, exc.message) from None


@router.get("/runs/{identifier}/export/{format}")
def export(request: Request, identifier: str, format: Literal["xlsx", "docx"]):
    with request.app.state.sessions() as db:
        job = require_job(db, identifier, MODULE)
        if job.status != "completed" or not job.output_path:
            raise HTTPException(409, "Отчёт ещё не готов.")
        filename = job.result["reports"].get(format)
        file = Path(job.output_path).parent / f"report.{format}"
        if not filename or not file.is_file():
            raise HTTPException(404, "Файл отчёта недоступен в хранилище.")
        kind = "spreadsheetml.sheet" if format == "xlsx" else "wordprocessingml.document"
        return FileResponse(
            file, filename=filename, media_type=f"application/vnd.openxmlformats-officedocument.{kind}"
        )
