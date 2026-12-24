"""Administrative API. The platform currently has no application user roles."""

import csv
from typing import Literal

from app.core.jobs import MASTER_DATA_TITLE
from app.shared.administration import NO_STORE, same_origin
from app.shared.api import history_page, job_payload, require_job
from app.shared.journals import started_at, visible_jobs
from app.shared.models import MASTER_DATA_MODULE as MODULE
from app.shared.models import Job, now
from app.shared.source_paths import MASTER, resolve
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict

from .catalog import MasterData
from .schema import LABELS
from .service import CHECK_SECONDS, MOSCOW, exchange_time

Section = Literal["characteristics", "barcodes", "packages", "properties", "costs", "issues"]
Severity = Literal["critical", "local", "warning"]


def require_source(request: Request):
    if request.app.state.master is None:
        raise HTTPException(503, "Источник справочника номенклатуры не настроен.", headers=NO_STORE)


router = APIRouter(prefix="/api/master-data", dependencies=[Depends(same_origin), Depends(require_source)])


class Confirm(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirmed: Literal[True]


def catalog(request):
    return MasterData(request.app.state.master.store)


def operation_payload(job, db, files=None):
    data = job_payload(job, db, files)
    # Older jobs keep their original presentation strings in SQLite.
    if data["title"] == "Мастер-справочник 1С":
        data["title"] = MASTER_DATA_TITLE
    legacy_messages = {
        "Мастер-справочник обновлен.": "Справочник номенклатуры обновлен.",
        "Переключение версии мастер-справочника.": "Переключение версии справочника номенклатуры.",
    }
    data["message"] = legacy_messages.get(data["message"], data["message"])
    result = data["result"]
    if result and result.get("message") in legacy_messages:
        data["result"] = {**result, "message": legacy_messages[result["message"]]}
    return data


@router.get("/status")
def status(request: Request):
    master = request.app.state.master
    state = master.store.state()
    safe = {
        key: state.get(key)
        for key in ("last_check_at", "next_check_at", "check_status", "check_message", "source_status")
    }
    versions = master.store.version_status()
    if versions["active"] and not safe["check_message"] and safe["check_status"] in {"unchanged", "active"}:
        formed = exchange_time(versions["active"]["formed_at"])
        age = (now().astimezone(MOSCOW).date() - formed.date()).days
        if age > 0:
            safe["check_message"] = (
                f"Используется выгрузка 1С от {formed:%d.%m.%Y %H:%M}. Более свежий файл пока не получен."
            )
    identifier = master.active_job()
    current = None
    if identifier:
        with master.jobs.sessions() as db:
            job = db.get(Job, identifier)
            if job:
                current = operation_payload(job, db)
    return {
        **safe,
        **versions,
        "automatic": master.settings.master_auto,
        "interval_seconds": CHECK_SECONDS,
        "source": str(resolve(master.connections.sources()["paths"], MASTER) or ""),
        "operation": current,
    }


@router.post("/check", status_code=202)
def check(request: Request):
    return request.app.state.master.check("manual")


@router.post("/rollback", status_code=202)
def rollback(request: Request, confirmation: Confirm):
    return request.app.state.master.switch("rollback")


@router.post("/approve", status_code=202)
def approve(request: Request, confirmation: Confirm):
    return request.app.state.master.switch("approve")


@router.get("/history")
def history(request: Request, offset: int = Query(0, ge=0), limit: int = Query(25, ge=1, le=100)):
    master = request.app.state.master

    def serialize(job, db, files):
        data = operation_payload(job, db, files)
        with master.store.transaction() as versions:
            identifier = (job.result or {}).get("version")
            version = master.store.version(versions, identifier)
        return {
            **data,
            "started_at": started_at(job),
            "action": job.options.get("action"),
            "trigger": job.options.get("trigger"),
            "version": version,
        }

    return history_page(request, offset, limit, visible_jobs("master"), serialize=serialize)


@router.get("/history/{identifier}")
def operation(identifier: str, request: Request):
    master = request.app.state.master
    with master.jobs.sessions() as db:
        job = require_job(db, identifier, MODULE)
        payload = operation_payload(job, db)
        version = (job.result or {}).get("version")
        with master.store.transaction() as versions:
            return {
                **payload,
                "trigger": job.options.get("trigger"),
                "action": job.options.get("action"),
                "version": master.store.version(versions, version),
            }


@router.get("/filters")
def filters(request: Request):
    with catalog(request).snapshot() as view:
        return view.filter_values()


@router.get("/items")
def items(
    request: Request,
    q: str = Query("", max_length=150),
    kind: str | None = Query(None, max_length=120),
    category: str | None = Query(None, max_length=120),
    collection: str | None = Query(None, max_length=120),
    brand: str | None = Query(None, max_length=120),
    quality: str | None = Query(None, max_length=120),
    deleted: bool | None = None,
    sort: Literal["code", "article", "name", "id", "brand", "collection"] = "code",
    descending: bool = False,
    offset: int = Query(0, ge=0),
    limit: int = Query(25, ge=1, le=100),
):
    with catalog(request).snapshot() as view:
        return view.list_items(
            q.strip(),
            {
                "kind": kind,
                "category": category,
                "collection": collection,
                "brand": brand,
                "quality": quality,
                "deleted": deleted,
            },
            sort,
            descending,
            offset,
            limit,
        )


@router.get("/items/{item}")
def item_details(item: str, request: Request):
    with catalog(request).snapshot() as view:
        value = view.get_item(item)
        if value is None:
            raise HTTPException(404, "Товар не найден.")
        return {"item": value, "version": view.version["id"]}


@router.get("/items/{item}/{section}")
def item_children(
    item: str,
    section: Section,
    request: Request,
    characteristic: str | None = None,
    offset: int = Query(0, ge=0),
    limit: int = Query(25, ge=1, le=100),
):
    with catalog(request).snapshot() as view:
        return view.children(item, section, offset, limit, characteristic)


@router.get("/issues")
def issues(
    request: Request,
    severity: Severity | None = None,
    code: str | None = Query(None, max_length=100),
    item: str | None = Query(None, max_length=40),
    offset: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=100),
):
    with catalog(request).snapshot() as view:
        return view.issues(severity, code, item, offset, limit)


def safe_cell(value):
    return (
        "'" + value
        if isinstance(value, str) and value.startswith(("=", "+", "-", "@", "\t", "\r"))
        else value
    )


@router.get("/issues-export")
def issues_export(
    request: Request, severity: Severity | None = None, code: str | None = Query(None, max_length=100)
):
    source = catalog(request)
    active = source.get_active_version()
    if not active:
        raise HTTPException(409, "Нет активной версии для экспорта.")

    class Line:
        def write(self, value):
            return value

    def export():
        with source.snapshot(active["id"]) as view:
            writer = csv.writer(Line(), delimiter=";")
            yield "\ufeff" + writer.writerow(
                [
                    "Уровень",
                    "Код",
                    "Раздел",
                    "Строка",
                    "Товар",
                    "Характеристика",
                    "Штрихкод",
                    "Использование",
                    "Описание",
                ]
            )
            for row in view.issue_rows(severity, code):
                yield writer.writerow([*map(safe_cell, row), LABELS.get(row["code"], row["code"])])

    return StreamingResponse(
        export(),
        media_type="text/csv; charset=utf-8",
        headers={**NO_STORE, "Content-Disposition": 'attachment; filename="one-c-issues.csv"'},
    )
