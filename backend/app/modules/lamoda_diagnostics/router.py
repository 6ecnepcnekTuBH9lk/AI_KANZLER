from datetime import date, timedelta
from functools import partial
from typing import Literal

from app.core.jobs import selectable_marketplace_jobs
from app.modules.wildberries_diagnostics.router import (
    HistorySelection,
    history_summary,
    marketplace_file,
    marketplace_history,
    marketplace_job,
)
from app.shared.administration import same_origin
from app.shared.connection_settings import LAMODA_FIELDS, LAMODA_MODELS
from app.shared.export_names import report_day
from app.shared.marketplaces.lamoda.sources import CHECK_LABELS, DATED, LABELS, MODELS
from app.shared.models import LAMODA_DIAGNOSTIC_MODULE as MODULE
from app.shared.models import Job
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from .service import run

router = APIRouter(prefix="/api/lamoda")


class DownloadRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sources: list[str] = Field(min_length=1, max_length=len(LABELS))
    models: list[Literal["fbo", "fbs"]] = Field(default_factory=list, max_length=2)
    mode: Literal["trial", "full"] = "trial"
    start: date | None = None
    end: date | None = None

    def options(self, models):
        if set(self.sources) - LABELS.keys():
            raise HTTPException(422, "Выбран неизвестный источник Lamoda.")
        if any(not set(MODELS.get(source, LAMODA_MODELS)).intersection(models) for source in self.sources):
            raise HTTPException(422, "Источник недоступен для выбранных моделей Lamoda.")
        options = {
            "kind": "download",
            "mode": self.mode,
            "models": list(models),
            "sources": [source for source in LABELS if source in self.sources],
        }
        if DATED.intersection(self.sources):
            today = report_day()
            start, end = self.start or today - timedelta(days=7), self.end or today - timedelta(days=1)
            if not date(2000, 1, 1) <= start <= end < date.max or end > today:
                raise HTTPException(422, "Выберите корректный календарный период.")
            options.update(start=start.isoformat(), end=end.isoformat())
        return options


def enabled(request: Request, _: None = Depends(same_origin)):
    if not request.app.state.settings.lamoda_diagnostics:
        raise HTTPException(404)


def revisions(credentials):
    return {model: cred.revision for model, cred in credentials.items()}


def last_connection(request, db):
    expected = revisions(request.app.state.connections.lamoda_credentials())
    if not expected:
        return None
    return db.scalar(
        select(Job.result)
        .where(
            Job.module == MODULE,
            Job.options["kind"].as_string() == "connection",
            *(Job.options["_revisions"][model].as_string() == expected.get(model) for model in LAMODA_MODELS),
            Job.status.in_(("completed", "failed")),
            Job.result.is_not(None),
        )
        .order_by(Job.created_at.desc(), Job.id.desc())
        .limit(1)
    )


def submit(request, body=None):
    state = request.app.state
    credentials = state.connections.lamoda_credentials(create=True)
    if body and body.models:
        if set(body.models) - credentials.keys():
            raise HTTPException(409, "Заполните реквизиты выбранных моделей Lamoda.")
        credentials = {model: cred for model, cred in credentials.items() if model in body.models}
    if not credentials:
        raise HTTPException(409, "Заполните реквизиты Lamoda хотя бы для одной модели.")
    options = body.options(credentials) if body else {"kind": "connection"}
    options["_revisions"] = revisions(credentials)
    runner = partial(run, state.lamoda, credentials, storage=state.lamoda_storage)
    return {
        "id": state.jobs.submit(
            MODULE,
            [],
            options,
            deduplicate=True,
            runner=runner,
            max_active=max(1, min(4, state.settings.workers - 1)),
        )
    }


def summarize(operation, db, files, *, root):
    result = history_summary(
        operation, db, files, root=root, labels=LABELS, dated=DATED, trial_day=DATED, categories=CHECK_LABELS
    )
    rows = (operation.result or {}).get("sources", [])
    if any("models" in row for row in rows):
        models = {model.lower() for row in rows for model in row.get("models", [])}
    else:
        selected = set(operation.options.get("models", []))
        models = {
            model
            for source in operation.options.get("sources", [])
            for model in (("fbs",) if source == "fbs_shipments" else MODELS.get(source, LAMODA_MODELS))
            if model in selected
        }
    if models:
        result["summary"]["shops"] = [model.upper() for model in LAMODA_MODELS if model in models]
    return result


@router.get("/availability", dependencies=[Depends(same_origin)])
def availability(request: Request):
    return {"enabled": request.app.state.settings.lamoda_diagnostics}


@router.get("/status", dependencies=[Depends(enabled)])
def status(request: Request):
    today = report_day()
    state = request.app.state
    flags = state.connections.status()
    configured = {
        model: all(flags[f"lamoda_{model}_{field}"] for field in LAMODA_FIELDS) for model in LAMODA_MODELS
    }
    with state.sessions() as db:
        return {
            "configured": any(configured.values()),
            "models": configured,
            "last_connection": last_connection(request, db),
            "start": today - timedelta(days=7),
            "end": today - timedelta(days=1),
        }


@router.post("/connection", status_code=202, dependencies=[Depends(enabled)])
def connection(request: Request):
    return submit(request)


@router.post("/downloads", status_code=202, dependencies=[Depends(enabled)])
def download(request: Request, body: DownloadRequest):
    return submit(request, body)


@router.get("/history", dependencies=[Depends(enabled)])
def history(
    request: Request,
    offset: int = Query(0, ge=0),
    limit: int = Query(10, ge=1, le=50),
    anchor: str | None = Query(None, max_length=64),
):
    return marketplace_history(request, offset, limit, anchor, MODULE, summarize)


@router.delete("/history", dependencies=[Depends(enabled)])
def clear_history(request: Request):
    result = request.app.state.jobs.clear_marketplace_history(MODULE)
    if result["active"]:
        raise HTTPException(409, "Дождитесь завершения технических операций Lamoda.")
    with request.app.state.sessions() as db:
        return {**result, "last_connection": last_connection(request, db)}


@router.post("/history/selection", dependencies=[Depends(enabled)])
def selection(request: Request, selected: HistorySelection):
    with request.app.state.sessions() as db:
        return {"ids": selectable_marketplace_jobs(db, MODULE, selected.unique_ids())}


@router.delete("/history/selection", dependencies=[Depends(enabled)])
def delete_selection(request: Request, selected: HistorySelection):
    result = request.app.state.jobs.clear_marketplace_history(MODULE, selected.unique_ids())
    with request.app.state.sessions() as db:
        return {**result, "last_connection": last_connection(request, db)}


@router.get("/jobs/{identifier}", dependencies=[Depends(enabled)])
def job(request: Request, identifier: str):
    return marketplace_job(request, identifier, MODULE, LABELS)


@router.get("/jobs/{identifier}/data/{source}", dependencies=[Depends(enabled)])
def source_json(request: Request, identifier: str, source: str, preview: bool = False):
    if source != "manifest" and source not in LABELS:
        raise HTTPException(404)
    return marketplace_file(request, identifier, source, preview, MODULE)
