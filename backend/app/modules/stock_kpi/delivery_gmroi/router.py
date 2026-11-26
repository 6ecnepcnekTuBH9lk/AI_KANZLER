from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID

from app.shared.api import require_job
from app.shared.exchange import Exchange
from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse

from .analytics import analyze, warnings
from .importers import discover
from .models import ReportRequest
from .operations import request_bundle
from .service import MODULE, PREFIX

router = APIRouter(prefix=PREFIX)
Kind = Literal["all", "seasonal", "nos"]


def _discover(request):
    settings = request.app.state.settings
    return discover(Exchange(settings.exchange_dir, settings.max_upload_bytes))


def _season(request, identifier, version=None):
    seasons, status = _discover(request)
    season = seasons.get(identifier)
    if season is None:
        raise HTTPException(404, "Сезон недоступен. Обновите список выгрузок.")
    if version is not None and version != season.source.digest:
        raise HTTPException(409, "Выгрузка изменилась. Обновите данные и повторите действие.")
    return season, status


@router.get("/seasons")
def seasons(request: Request):
    available, status = _discover(request)
    return {
        **status,
        "items": [
            item.metadata()
            for item in sorted(
                available.values(),
                key=lambda season: (season.export.calculated, season.export.season),
                reverse=True,
            )
        ],
    }


@router.get("/seasons/{identifier}")
def dashboard(
    request: Request,
    identifier: UUID,
    kind: Kind = "all",
    suppliers: Annotated[list[str] | None, Query(max_length=500)] = None,
):
    season, status = _season(request, identifier)
    _, report = analyze(season, kind, suppliers or (), source_issues=status["issues"], compact_numbers=True)
    return {**report, "source": status}


@router.get("/seasons/{identifier}/deliveries/{delivery_id}")
def detail(request: Request, identifier: UUID, delivery_id: int, version: str):
    season, _ = _season(request, identifier, version)
    deliveries, _ = analyze(season)
    delivery = next((item for item in deliveries if item.id == delivery_id), None)
    if delivery is None:
        raise HTTPException(404, "Поставка не найдена.")
    return {
        **delivery.summary(),
        "points": [point.summary() for point in delivery.points],
        "warnings": warnings(delivery),
    }


@router.post("/runs", status_code=202)
def submit(request: Request, body: ReportRequest):
    season, status = _season(request, body.season_id, body.version)
    known = {point[0].supplier_code for point in season.deliveries.values()}
    if set(body.suppliers) - known:
        raise HTTPException(422, "В выборке содержатся неизвестные коды поставщиков.")
    return {"id": request_bundle(request.app.state.jobs, body, season, status["issues"])}


@router.get("/runs/{identifier}/export/{format}")
def export(request: Request, identifier: str, format: Literal["xlsx", "docx"]):
    with request.app.state.sessions() as db:
        job = require_job(db, identifier, MODULE)
        if job.status != "completed" or not job.output_path:
            raise HTTPException(409, "Отчёт ещё не готов.")
        filename = job.result["reports"].get(format)
        if not filename:
            raise HTTPException(404, "Формат отчёта не выбран для этой операции.")
        folder = Path(job.output_path).parent
        document = folder / f"report.{format}"
        if not document.is_file():
            raise HTTPException(404, "Файл отчёта недоступен в хранилище.")
        return FileResponse(
            document,
            filename=filename,
            media_type={
                "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            }[format],
        )
