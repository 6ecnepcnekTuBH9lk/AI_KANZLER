import json
from datetime import date, timedelta
from functools import partial
from typing import Literal
from uuid import UUID

from app.core.jobs import marketplace_active, selectable_wildberries_jobs
from app.shared.administration import NO_STORE, same_origin
from app.shared.api import history_page, job_payload, require_job
from app.shared.export_names import report_day
from app.shared.marketplaces.wildberries.client import HOSTS
from app.shared.marketplaces.wildberries.sources import DATED, LABELS, STATISTICS, statistics_history_floor
from app.shared.models import WB_DIAGNOSTIC_MODULE, Job
from app.shared.operation_removal import remove_operations
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, or_, select

PREFIX = "/api/wildberries"
router = APIRouter(prefix=PREFIX)
Source = Literal[
    "products",
    "prices",
    "orders",
    "sales",
    "stocks_wb",
    "stocks_seller",
    "finance",
    "settlement",
    "sales_funnel",
]


def history_floor(source, today):
    if source in STATISTICS:
        return statistics_history_floor(today)
    if source == "sales_funnel":
        return today - timedelta(days=365)
    return date(2024, 1, 29)


class DownloadRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sources: list[Source] = Field(min_length=1, max_length=len(LABELS))
    mode: Literal["trial", "full"] = "trial"
    start: date | None = None
    end: date | None = None
    finance_period: Literal["daily", "weekly"] = "weekly"

    def options(self, today):
        sources = [key for key in LABELS if key in self.sources]
        result = {"kind": "download", "sources": sources, "mode": self.mode}
        dated = set(sources) & DATED
        if not dated:
            return result
        start = self.start or today - timedelta(days=7)
        end = self.end or today - timedelta(days=1)
        if start > end or end >= today:
            raise HTTPException(422, "Выберите завершенные календарные дни по Москве.")
        for source in (source for source in sources if source in dated):
            floor = history_floor(source, today)
            from_day = end if source in STATISTICS and self.mode == "trial" else start
            if from_day < floor:
                raise HTTPException(422, f"{LABELS[source]}: минимальная дата {floor}.")
        if (end - start).days >= 365:
            raise HTTPException(422, "Выберите период не длиннее 365 календарных дней.")
        result.update(start=start.isoformat(), end=end.isoformat())
        if dated & {"finance", "settlement"}:
            result["finance_period"] = self.finance_period
        return result


def diagnostics_enabled(request: Request, _: None = Depends(same_origin)):
    if not request.app.state.settings.wb_diagnostics:
        raise HTTPException(404)


def configured(request: Request, _: None = Depends(diagnostics_enabled)):
    if not request.app.state.connections.wb_token():
        raise HTTPException(409, "API-токен Wildberries не настроен.")


@router.get("/availability", dependencies=[Depends(same_origin)])
def availability(request: Request):
    return {"enabled": request.app.state.settings.wb_diagnostics}


def last_connection(db, *, current=False, revision=None):
    query = select(Job.result).where(
        Job.module == WB_DIAGNOSTIC_MODULE,
        Job.options["kind"].as_string() == "connection",
        Job.status.in_(("completed", "failed")),
        Job.result.is_not(None),
    )
    if current:
        query = query.where(Job.options["_wb_revision"].as_string() == revision)
    return db.scalar(query.order_by(Job.created_at.desc(), Job.id.desc()).limit(1))


def current_connection(request, db):
    revision = request.app.state.connections.wb_job_options({}).get("_wb_revision")
    return last_connection(db, current=True, revision=revision)


@router.get("/status", dependencies=[Depends(diagnostics_enabled)])
def status(request: Request):
    today = report_day()
    with request.app.state.sessions() as db:
        return {
            "configured": bool(request.app.state.connections.wb_token()),
            "last_connection": last_connection(db),
            "current_connection": current_connection(request, db),
            "start": today - timedelta(days=7),
            "end": today - timedelta(days=1),
        }


@router.post("/connection", status_code=202, dependencies=[Depends(configured)])
def connection(request: Request):
    identifier = request.app.state.jobs.submit(
        WB_DIAGNOSTIC_MODULE,
        [],
        request.app.state.connections.wb_job_options({"kind": "connection"}),
        deduplicate=True,
    )
    return {"id": identifier}


@router.post("/downloads", status_code=202, dependencies=[Depends(configured)])
def download(request: Request, parameters: DownloadRequest):
    return submit_download(request.app.state, parameters.options(report_day()))


def submit_download(state, options, **admission):
    if not state.connections.wb_token():
        raise HTTPException(409, "API-токен Wildberries не настроен.")
    identifier = state.jobs.submit(
        WB_DIAGNOSTIC_MODULE,
        [],
        state.connections.wb_job_options(options),
        deduplicate=True,
        **admission,
    )
    return {"id": identifier}


def history_manifest(root, identifier):
    try:
        if UUID(identifier).hex != identifier:
            return {}
        path = root / identifier / "manifest.json"
        if path.resolve() != path:
            return {}
        with path.open("rb") as stream:
            raw = stream.read(262145)
        if len(raw) <= 262144:
            value = json.loads(raw)
            if isinstance(value, dict):
                return value
    except (OSError, ValueError, RuntimeError):
        pass
    return {}


def history_period(parameters):
    if not isinstance(parameters, dict):
        return None
    try:
        start, end = (date.fromisoformat(parameters[key]) for key in ("start", "end"))
    except (TypeError, ValueError, KeyError):
        return None
    return {"start": start.isoformat(), "end": end.isoformat()} if start <= end else None


def history_summary(
    operation, db, files, *, root, labels=LABELS, dated=DATED, trial_day=STATISTICS, categories=HOSTS
):
    data = job_payload(operation, db, files)
    result = data.pop("result") or (history_manifest(root, operation.id) if operation.output_path else {})
    options = {**(result.get("parameters") or {}), **operation.options}
    kind = options.get("kind") or result.get("kind")
    data["kind"] = kind
    data["trigger"] = options.get("trigger", "manual")
    if options.get("control_cycle"):
        data["control_cycle"] = options["control_cycle"]
    data["mode"] = options.get("mode")
    data["outcome"] = result.get("outcome")
    finished = operation.finished_at
    duration = int((finished - operation.created_at).total_seconds()) if finished else None
    summary = {"duration_seconds": duration if duration is not None and duration >= 0 else None}
    if kind == "connection":
        summary["categories"] = len(result.get("categories") or categories)
    elif kind == "download":
        rows = {
            item["source"]: item
            for item in result.get("sources", [])
            if isinstance(item, dict) and item.get("source") in labels
        }
        source_keys = options.get("sources") or rows.keys()
        sources = [source for source in labels if source in source_keys]
        counts = [rows.get(source, {}).get("records") for source in sources]
        selected_period = history_period(options)
        periods = []
        for source in sources:
            applied = history_period(rows.get(source, {}).get("period"))
            if not applied and source in dated:
                applied = (
                    history_period(options.get("posting_period"))
                    if source == "realization_postings"
                    else None
                )
                applied = applied or selected_period
            if applied and options.get("mode") == "trial" and source in trial_day:
                applied = {"start": applied["end"], "end": applied["end"]}
            if applied and applied not in periods:
                periods.append(applied)
        summary.update(
            sources=sources,
            snapshot=any(source not in dated for source in sources),
            periods=periods,
            selected_period=selected_period,
            records=sum(counts)
            if counts and all(type(count) is int and count >= 0 for count in counts)
            else None,
        )
    data["summary"] = summary
    return data


@router.get("/history", dependencies=[Depends(diagnostics_enabled)])
def history(
    request: Request,
    offset: int = Query(0, ge=0),
    limit: int = Query(10, ge=1, le=50),
    anchor: str | None = Query(None, max_length=64),
):
    return marketplace_history(request, offset, limit, anchor, WB_DIAGNOSTIC_MODULE, history_summary)


def marketplace_history(request, offset, limit, anchor, module, summarize):
    condition = Job.module == module
    if anchor:
        with request.app.state.sessions() as db:
            operation = require_job(db, anchor, module)
            before = db.scalar(
                select(func.count())
                .select_from(Job)
                .where(
                    condition,
                    or_(
                        Job.created_at > operation.created_at,
                        (Job.created_at == operation.created_at) & (Job.id > operation.id),
                    ),
                )
            )
            offset = before // limit * limit
    root = request.app.state.settings.data_dir.resolve() / "results"
    result = history_page(request, offset, limit, condition, serialize=partial(summarize, root=root))
    with request.app.state.sessions() as db:
        return {**result, "offset": offset, "active": marketplace_active(db, module)}


@router.delete("/history", dependencies=[Depends(diagnostics_enabled)])
def clear_history(request: Request):
    result = remove_operations(request.app.state, WB_DIAGNOSTIC_MODULE)
    if result["active"]:
        raise HTTPException(409, "Дождитесь завершения всех технических операций Wildberries.")
    with request.app.state.sessions() as db:
        return {
            **result,
            "last_connection": last_connection(db),
            "current_connection": current_connection(request, db),
        }


class HistorySelection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ids: list[str] = Field(min_length=1, max_length=5000)

    def unique_ids(self):
        return list(dict.fromkeys(self.ids))


@router.post("/history/selection", dependencies=[Depends(diagnostics_enabled)])
def history_selection(request: Request, selection: HistorySelection):
    with request.app.state.sessions() as db:
        return {"ids": selectable_wildberries_jobs(db, selection.unique_ids())}


@router.delete("/history/selection", dependencies=[Depends(diagnostics_enabled)])
def delete_selection(request: Request, selection: HistorySelection):
    result = remove_operations(request.app.state, WB_DIAGNOSTIC_MODULE, selection.unique_ids())
    with request.app.state.sessions() as db:
        return {
            **result,
            "last_connection": last_connection(db),
            "current_connection": current_connection(request, db),
        }


@router.get("/jobs/{identifier}", dependencies=[Depends(diagnostics_enabled)])
def job(request: Request, identifier: str):
    return marketplace_job(request, identifier, WB_DIAGNOSTIC_MODULE, LABELS)


def marketplace_job(request, identifier, module, labels):
    with request.app.state.sessions() as db:
        operation = require_job(db, identifier, module)
        data = job_payload(operation, db)
        if operation.result and operation.result.get("kind") == "download":
            if not operation.output_path:
                data["result"] = {**data["result"], "manifest_available": False}
            filenames = {"manifest.json": "manifest.json"} if operation.output_path else {}
            for row in operation.result["sources"]:
                if row["source"] in labels and row["download"]:
                    source = row["source"]
                    filenames[f"{source}.json"] = f"{source}.tmp" if row.get("staged") else f"{source}.json"
                    filenames[f"{source}.preview.json"] = f"{source}.preview.json"
                for artifact in row.get("files", ()):
                    filename = artifact.get("filename")
                    if filename and Path(filename).name == filename:
                        filenames[filename] = filename
            directory = request.app.state.settings.data_dir / "results" / operation.id
            data["missing_files"] = [
                name for name, stored in filenames.items() if not (directory / stored).is_file()
            ]
        return data


@router.get("/jobs/{identifier}/data/{source}", dependencies=[Depends(diagnostics_enabled)])
def source_json(
    request: Request, identifier: str, source: Source | Literal["manifest"], preview: bool = False
):
    return marketplace_file(request, identifier, source, preview, WB_DIAGNOSTIC_MODULE)


def marketplace_file(request, identifier, source, preview, module):
    with request.app.state.sessions() as db:
        operation = require_job(db, identifier, module)
        if not operation.result or operation.result.get("kind") != "download":
            raise HTTPException(404)
        if source == "manifest":
            if preview or not operation.output_path:
                raise HTTPException(404)
            staged = False
        else:
            row = next((item for item in operation.result["sources"] if item["source"] == source), None)
            if not row or not row["download"]:
                raise HTTPException(404)
            staged = row.get("staged", False)
        filename = f"{source}{'.preview' if preview else ''}.json"
        stored = f"{source}.tmp" if staged and not preview else filename
        path = request.app.state.settings.data_dir.resolve() / "results" / operation.id / stored
        if path.resolve() != path or not path.is_file():
            raise HTTPException(404, "Файл выгрузки отсутствует в хранилище.")
        return FileResponse(
            path, media_type="application/json", filename=None if preview else filename, headers=NO_STORE
        )


from pathlib import Path
