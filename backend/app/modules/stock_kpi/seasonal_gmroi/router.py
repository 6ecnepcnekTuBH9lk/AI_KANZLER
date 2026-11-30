from pathlib import Path
from typing import Literal

from app.core.exceptions import InputError
from app.shared.api import require_job
from app.shared.exchange import Exchange
from fastapi import APIRouter, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import FileResponse

from .analytics import analyze, defaults, sort_key
from .importers import discover
from .models import ReportRequest, Selection
from .operations import MODULE, PREFIX, request_bundle
from .service import read_snapshots

router = APIRouter(prefix=PREFIX)


def load(request):
    settings = request.app.state.settings
    return discover(Exchange(settings.exchange_dir, settings.max_upload_bytes))


@router.get("/collections")
def collections(request: Request):
    items, status = load(request)
    ordered = sorted(items.values(), key=sort_key, reverse=True)
    return jsonable_encoder(
        {**status, "items": [item.metadata() for item in ordered], "defaults": defaults(ordered)}
    )


def selection(request, body, *, for_report=False):
    available, status = load(request)
    ids = set(body.ids)
    if ids - available.keys():
        raise HTTPException(409, "Выгрузка недоступна. Обновите данные и повторите действие.")
    items = [available[i] for i in sorted(ids)]
    if for_report and {item.data.id: item.source.digest for item in items} != body.versions:
        raise HTTPException(409, "Выгрузки изменились. Обновите данные и повторите действие.")
    return items, status["issues"]


@router.post("/analysis")
def analysis(request: Request, body: Selection):
    items, issues = selection(request, body)
    return jsonable_encoder({**analyze(items), "source_issues": issues})


@router.post("/runs", status_code=202)
def submit(request: Request, body: ReportRequest):
    items, issues = selection(request, body, for_report=True)
    return {"id": request_bundle(request.app.state.jobs, items, issues)}


@router.get("/runs/{identifier}")
def saved(request: Request, identifier: str):
    with request.app.state.sessions() as db:
        job = require_job(db, identifier, MODULE)
        if job.status != "completed" or not job.output_path:
            raise HTTPException(409, "Отчёт ещё не готов.")
        directory, options = Path(job.output_path).parent, job.options
    try:
        items = read_snapshots(directory, options)
    except (OSError, ValueError, InputError):
        raise HTTPException(404, "Снимки коллекций недоступны в хранилище.") from None
    return jsonable_encoder({**analyze(items), "source_issues": options.get("source_issues", [])})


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
