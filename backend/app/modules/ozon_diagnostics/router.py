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
from app.shared.administration import NO_STORE, same_origin
from app.shared.api import require_job
from app.shared.export_names import report_day
from app.shared.marketplaces.ozon.sources import ACTIVE_LABELS as LABELS
from app.shared.marketplaces.ozon.sources import DATED
from app.shared.marketplaces.ozon.sources import LABELS as HISTORY_LABELS
from app.shared.models import OZON_DIAGNOSTIC_MODULE as MODULE
from app.shared.models import Job
from app.shared.operation_removal import remove_operations
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

router = APIRouter(prefix="/api/ozon")
Source = Literal[
    "products",
    "prices",
    "stocks",
    "stocks_seller",
    "fbo",
    "fbs",
    "returns",
    "finance",
    "realization_daily",
    "realization_postings",
]
summarize = partial(
    history_summary, labels=HISTORY_LABELS, dated=DATED, trial_day=DATED - {"analytics", "realization_postings"}, categories=CHECK_LABELS
)


def realization_history_floor(today):
    return today - timedelta(days=32)


class DownloadRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sources: list[Source] = Field(min_length=1, max_length=len(LABELS))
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
            if "realization_daily" in sources and (
                end if self.mode == "trial" else start
            ) < realization_history_floor(today):
                raise HTTPException(422, "Дневной отчет реализации Ozon доступен за последние 32 дня.")
            if "realization_postings" in sources and (end - start).days >= 31:
                raise HTTPException(422, "Для позаказного отчета Ozon выберите период до 31 дня.")
            result.update(start=start.isoformat(), end=end.isoformat())
        return result


def enabled(request: Request, _: None = Depends(same_origin)):
    if not request.app.state.settings.ozon_diagnostics:
        raise HTTPException(404)


def submit(state, options, **admission):
    if set(options.get("sources", ())) - LABELS.keys():
        raise HTTPException(422, "Выбран недоступный источник Ozon.")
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
        **admission,
    )
    return {"id": identifier}


def last_connection(request, db):
    return connection_result(request.app.state, db)


def connection_result(state, db):
    credentials = state.connections.ozon_credentials(create=False)
    if credentials is None:
        return None
    result = db.scalar(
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
    if result and "permitted_sources" in result:
        return {**result, "permitted_sources": [source for source in result["permitted_sources"] if source in LABELS]}
    return result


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
    return submit(request.app.state, {"kind": "connection"})


@router.post("/downloads", status_code=202, dependencies=[Depends(enabled)])
def download(request: Request, parameters: DownloadRequest):
    return submit(request.app.state, parameters.options(report_day()))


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
    result = remove_operations(request.app.state, MODULE)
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
    result = remove_operations(request.app.state, MODULE, selected.unique_ids())
    with request.app.state.sessions() as db:
        return {**result, "last_connection": last_connection(request, db)}


@router.get("/jobs/{identifier}", dependencies=[Depends(enabled)])
def job(request: Request, identifier: str):
    return marketplace_job(request, identifier, MODULE, HISTORY_LABELS)


@router.get("/jobs/{identifier}/data/{source}", dependencies=[Depends(enabled)])
def source_json(
    request: Request, identifier: str, source: Source | Literal["manifest", "stocks_ozon", "analytics"], preview: bool = False
):
    return marketplace_file(request, identifier, source, preview, MODULE)


@router.get("/jobs/{identifier}/realization-postings/{position}", dependencies=[Depends(enabled)])
def posting_file(request: Request, identifier: str, position: int):
    if not 1 <= position <= 999:
        raise HTTPException(404)
    with request.app.state.sessions() as db:
        operation = require_job(db, identifier, MODULE)
        item = next(
            (
                row
                for row in (operation.result or {}).get("sources", ())
                if row.get("source") == "realization_postings"
            ),
            {},
        )
        filename = f"realization_postings.{position:03d}.csv"
        declared = any(row.get("filename") == filename for row in item.get("files", ()))
        path = request.app.state.settings.data_dir.resolve() / "results" / operation.id / filename
        if not declared or path.resolve() != path or not path.is_file():
            raise HTTPException(404, "Файл позаказного отчета отсутствует.")
        return FileResponse(path, media_type="text/csv", filename=filename, headers=NO_STORE)
