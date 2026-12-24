import re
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
from app.shared.administration import NO_STORE, same_origin
from app.shared.api import require_job
from app.shared.export_names import report_day
from app.shared.marketplaces.yandex_market.sources import (
    CHECK_LABELS,
    DATED,
    LABELS,
    applicable,
    shop_available,
)
from app.shared.models import YANDEX_MARKET_DIAGNOSTIC_MODULE as MODULE
from app.shared.models import Job
from app.shared.operation_removal import remove_operations
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from .service import run

router = APIRouter(prefix="/api/yandex-market")
Source = Literal[
    "products",
    "prices",
    "promos",
    "stocks_market",
    "stocks_seller",
    "orders",
    "orders_report",
    "returns",
    "realization",
    "services",
    "payments",
    "analytics",
    "boost",
    "movement",
    "turnover",
]
ARCHIVE = re.compile(r"[a-z_]+-\d{4,6}\.zip\Z")
SHEET = re.compile(r"[a-z_]+-\d{4,6}-sheet-\d{3}\.(?:csv|json|txt|bin)\Z")


def summarize(operation, db, files, *, root):
    result = history_summary(
        operation,
        db,
        files,
        root=root,
        labels=LABELS,
        dated=DATED | {"stocks_market", "realization", "turnover"},
        trial_day=DATED,
        categories=CHECK_LABELS,
    )
    shops = operation.options.get("_shops", [])
    if operation.result and operation.result.get("kind") == "download":
        business_scope = {
            business for row in operation.result["sources"] for business in row.get("business_ids", [])
        }
        effective = {
            campaign
            for row in operation.result["sources"]
            for campaign in row["campaign_ids"]
            if not row.get("business_ids") or row.get("includes_campaign_scope")
        }
        shops = [shop for shop in shops if shop["campaign_id"] in effective]
        if business_scope:
            result["summary"]["shops"] = [f"Кабинет {business}" for business in sorted(business_scope)]
    if shops:
        result["summary"].setdefault("shops", []).extend(
            shop["name"] or str(shop["campaign_id"]) for shop in shops
        )
    return result


class DownloadRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sources: list[Source] = Field(min_length=1, max_length=len(LABELS))
    mode: Literal["trial", "full"] = "trial"
    campaign_ids: list[int] = Field(default_factory=list, max_length=100)
    start: date | None = None
    end: date | None = None
    stocks_date: date | None = None
    report_month: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}$")
    turnover_date: date | None = None

    def options(self, today):
        sources = [key for key in LABELS if key in self.sources]
        result = {"kind": "download", "sources": sources, "mode": self.mode}
        end = self.end or today - timedelta(days=1)
        if DATED.intersection(sources):
            start = self.start or today - timedelta(days=7)
            if not date(2000, 1, 1) <= start <= end < today or (end - start).days >= 366:
                raise HTTPException(422, "Выберите не более 366 завершенных календарных дней.")
            result.update(start=start.isoformat(), end=end.isoformat())
        for source, field in (("stocks_market", "stocks_date"), ("turnover", "turnover_date")):
            if source in sources:
                day = getattr(self, field) or end
                if not date(2000, 1, 1) <= day < today:
                    raise HTTPException(422, "Выберите прошедшую дату.")
                result[field] = day.isoformat()
        if "realization" in sources:
            month = self.report_month or last_month(today)
            try:
                day = date.fromisoformat(month + "-01")
            except ValueError:
                raise HTTPException(422, "Выберите корректный отчетный месяц.") from None
            if not date(2000, 1, 1) <= day < today.replace(day=1):
                raise HTTPException(422, "Выберите завершенный отчетный месяц.")
            result["report_month"] = month
        return result


def last_month(today):
    return (today.replace(day=1) - timedelta(days=1)).strftime("%Y-%m")


def enabled(request: Request, _: None = Depends(same_origin)):
    if not request.app.state.settings.yandex_market_diagnostics:
        raise HTTPException(404)


def last_connection(db, revision):
    if revision is None:
        return None
    return db.scalar(
        select(Job.result)
        .where(
            Job.module == MODULE,
            Job.options["kind"].as_string() == "connection",
            Job.options["_key_revision"].as_string() == revision,
            Job.status.in_(("completed", "failed")),
            Job.result.is_not(None),
        )
        .order_by(Job.created_at.desc(), Job.id.desc())
        .limit(1)
    )


def for_current_key(request, db):
    credentials = request.app.state.connections.yandex_market_credentials()
    return last_connection(db, credentials[1] if credentials else None)


def submit(state, options, requested=None, **admission):
    credentials = state.connections.yandex_market_credentials(create=True)
    if not credentials:
        raise HTTPException(409, "Заполните API-ключ Яндекс Маркета в настройках подключения.")
    key, revision = credentials
    options["_key_revision"] = revision
    if options["kind"] == "download":
        with state.sessions() as db:
            result = last_connection(db, revision)
        if not result or result.get("outcome") != "complete":
            raise HTTPException(409, "Проверьте подключение с действующим ключом.")
        known = [shop for shop in result["shops"] if shop_available(shop)]
        shops = known
        if requested:
            ids = set(requested)
            shops = [shop for shop in shops if shop["campaign_id"] in ids]
            if {shop["campaign_id"] for shop in shops} != ids:
                raise HTTPException(422, "Выбраны магазины, недоступные с действующим ключом.")
        if not shops:
            raise HTTPException(409, "API не обнаружил доступных магазинов.")
        if unsupported := [LABELS[source] for source in options["sources"] if not applicable(source, shops)]:
            raise HTTPException(
                422, "Нет доступных магазинов для источников: " + ", ".join(unsupported) + "."
            )
        options["_shops"] = shops
        if "stocks_seller" in options["sources"]:
            options["_seller_shops"] = applicable("stocks_seller", known)
        options["requested_campaign_ids"] = list(dict.fromkeys(requested or []))
        options["campaign_ids"] = [shop["campaign_id"] for shop in shops]
    runner = partial(run, state.yandex_market, key, storage=state.yandex_market_storage)
    return {
        "id": state.jobs.submit(
            MODULE,
            [],
            options,
            deduplicate=True,
            runner=runner,
            max_active=max(1, min(4, state.settings.workers - 1)),
            **admission,
        )
    }


@router.get("/availability", dependencies=[Depends(same_origin)])
def availability(request: Request):
    return {"enabled": request.app.state.settings.yandex_market_diagnostics}


@router.get("/status", dependencies=[Depends(enabled)])
def status(request: Request):
    today = report_day()
    end = today - timedelta(days=1)
    with request.app.state.sessions() as db:
        return {
            "configured": request.app.state.connections.status()["yandex_market_api_key"],
            "last_connection": for_current_key(request, db),
            "start": today - timedelta(days=7),
            "end": end,
            "stocks_date": end,
            "turnover_date": end,
            "report_month": last_month(today),
        }


@router.get("/shops", dependencies=[Depends(enabled)])
def shops(request: Request):
    with request.app.state.sessions() as db:
        result = for_current_key(request, db)
    return {"shops": result.get("shops", []) if result else []}


@router.post("/connection", status_code=202, dependencies=[Depends(enabled)])
def connection(request: Request):
    return submit(request.app.state, {"kind": "connection"})


@router.post("/downloads", status_code=202, dependencies=[Depends(enabled)])
def download(request: Request, body: DownloadRequest):
    return submit(request.app.state, body.options(report_day()), body.campaign_ids)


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
        raise HTTPException(409, "Дождитесь завершения всех технических операций Яндекс Маркета.")
    with request.app.state.sessions() as db:
        return {**result, "last_connection": for_current_key(request, db)}


@router.post("/history/selection", dependencies=[Depends(enabled)])
def selection(request: Request, selected: HistorySelection):
    with request.app.state.sessions() as db:
        return {"ids": selectable_marketplace_jobs(db, MODULE, selected.unique_ids())}


@router.delete("/history/selection", dependencies=[Depends(enabled)])
def delete_selection(request: Request, selected: HistorySelection):
    result = remove_operations(request.app.state, MODULE, selected.unique_ids())
    with request.app.state.sessions() as db:
        return {**result, "last_connection": for_current_key(request, db)}


@router.get("/jobs/{identifier}", dependencies=[Depends(enabled)])
def job(request: Request, identifier: str):
    return marketplace_job(request, identifier, MODULE, LABELS)


@router.get("/jobs/{identifier}/data/{source}", dependencies=[Depends(enabled)])
def source_json(
    request: Request, identifier: str, source: Source | Literal["manifest"], preview: bool = False
):
    return marketplace_file(request, identifier, source, preview, MODULE)


@router.get("/jobs/{identifier}/archives/{filename}", dependencies=[Depends(enabled)])
def archive(request: Request, identifier: str, filename: str):
    if not ARCHIVE.fullmatch(filename):
        raise HTTPException(404)
    with request.app.state.sessions() as db:
        operation = require_job(db, identifier, MODULE)
        result = operation.result or {}
        if not any(
            item["filename"] == filename
            for row in result.get("sources", [])
            for item in row.get("archives", [])
        ):
            raise HTTPException(404)
        path = request.app.state.settings.data_dir.resolve() / "results" / operation.id / filename
        if path.resolve() != path or not path.is_file():
            raise HTTPException(404)
        return FileResponse(path, media_type="application/zip", filename=filename, headers=NO_STORE)


@router.get("/jobs/{identifier}/sheets/{filename}", dependencies=[Depends(enabled)])
def sheet(request: Request, identifier: str, filename: str, preview: bool = False):
    if not SHEET.fullmatch(filename):
        raise HTTPException(404)
    with request.app.state.sessions() as db:
        operation = require_job(db, identifier, MODULE)
        result = operation.result or {}
        if not any(
            member["filename"] == filename and (not preview or member.get("preview"))
            for row in result.get("sources", [])
            for report in row.get("archives", [])
            for member in report.get("members", [])
        ):
            raise HTTPException(404)
        stored = f"{filename}.preview.json" if preview else filename
        path = request.app.state.settings.data_dir.resolve() / "results" / operation.id / stored
        if path.resolve() != path or not path.is_file():
            raise HTTPException(404)
        return FileResponse(
            path,
            media_type="application/json" if preview else "application/octet-stream",
            filename=None if preview else filename,
            headers=NO_STORE,
        )
