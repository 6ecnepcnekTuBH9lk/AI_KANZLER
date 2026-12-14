from datetime import date, timedelta
from functools import partial
from typing import Literal

from app.core.jobs import selectable_marketplace_jobs
from app.modules.ozon_diagnostics.service import CHECK_LABELS, run
from app.modules.wildberries_diagnostics.router import (
    HistorySelection,
    history_summary,
    marketplace_file,
    marketplace_history,
    marketplace_job,
)
from app.shared.administration import same_origin
from app.shared.export_names import report_day
from app.shared.marketplaces.ozon.sources import DATED, LABELS
from app.shared.models import OZON_DIAGNOSTIC_MODULE as MODULE
from app.shared.models import Job
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

router = APIRouter(prefix="/api/ozon")
Source = Literal[
    "products",
    "prices",
    "stocks",
    "stocks_ozon",
    "stocks_seller",
    "fbo",
    "fbs",
    "returns",
    "finance",
    "analytics",
]
summarize = partial(
    history_summary, labels=LABELS, dated=DATED, trial_day=DATED - {"analytics"}, categories=CHECK_LABELS
)


class DownloadRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sources: list[Source] = Field(min_length=1, max_length=10)
    mode: Literal["trial", "full"] = "trial"
    start: date | None = None
    end: date | None = None

    def options(self, today):
        sources = [source for source in LABELS if source in self.sources]
        result = {"kind": "download", "sources": sources, "mode": self.mode}
        if DATED.intersection(sources):
            start = self.start or today - timedelta(days=7)
            end = self.end or today - timedelta(days=1)
            if start > end or end >= today or start < date(2000, 1, 1):
                raise HTTPException(422, "Выберите завершенные календарные дни.")
            if (end - start).days >= 366:
                raise HTTPException(422, "Выберите период длительностью до 366 дней на одну операцию.")
            result.update(start=start.isoformat(), end=end.isoformat())
        return result


def enabled(request: Request, _: None = Depends(same_origin)):
    if not request.app.state.settings.ozon_diagnostics:
        raise HTTPException(404)


def submit(request, options):
    state = request.app.state
    credentials = state.connections.ozon_credentials(create=True)
    if credentials is None:
        raise HTTPException(409, "Заполните Client ID и API-ключ Ozon в настройках подключения.")
    runner = partial(
        run,
        state.ozon,
        credentials,
        storage=state.ozon_storage,
        seller_seconds=state.settings.ozon_seller_seconds,
        analytics_seconds=state.settings.ozon_analytics_seconds,
    )
    identifier = state.jobs.submit(
        MODULE,
        [],
        {**options, "_account_ref": credentials.account_ref, "_key_revision": credentials.revision},
        deduplicate=True,
        runner=runner,
    )
    return {"id": identifier}


def last_connection(request, db):
    credentials = request.app.state.connections.ozon_credentials()
    if credentials is None:
        return None
    return db.scalar(
        select(Job.result)
        .where(
            Job.module == MODULE,
            Job.options["kind"].as_string() == "connection",
            Job.options["_key_revision"].as_string() == credentials.revision,
            Job.status.in_(("completed", "failed")),
            Job.result.is_not(None),
        )
        .order_by(Job.created_at.desc(), Job.id.desc())
        .limit(1)
    )


@router.get("/availability", dependencies=[Depends(same_origin)])
def availability(request: Request):
    return {"enabled": request.app.state.settings.ozon_diagnostics}


@router.get("/status", dependencies=[Depends(enabled)])
def status(request: Request):
    today = report_day()
    flags = request.app.state.connections.status()
    with request.app.state.sessions() as db:
        return {
            "configured": flags["ozon_client_id"] and flags["ozon_api_key"],
            "client_id_configured": flags["ozon_client_id"],
            "api_key_configured": flags["ozon_api_key"],
            "last_connection": last_connection(request, db),
            "start": today - timedelta(days=7),
            "end": today - timedelta(days=1),
        }


@router.post("/connection", status_code=202, dependencies=[Depends(enabled)])
def check(request: Request):
    return submit(request, {"kind": "connection"})


@router.post("/downloads", status_code=202, dependencies=[Depends(enabled)])
def download(request: Request, parameters: DownloadRequest):
    return submit(request, parameters.options(report_day()))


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
        raise HTTPException(409, "Дождитесь завершения всех технических операций Ozon.")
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
def source_json(
    request: Request, identifier: str, source: Source | Literal["manifest"], preview: bool = False
):
    return marketplace_file(request, identifier, source, preview, MODULE)
