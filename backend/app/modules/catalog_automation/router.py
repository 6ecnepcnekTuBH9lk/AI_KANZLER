from datetime import date
from typing import Literal

from app.shared.administration import same_origin
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from .management import bulk_download, bulk_plan, change_connector_time, management_status, toggle_connector
from .service import ALL_SCHEDULES, ANALYTICS_SCHEDULES, SCHEDULES

router = APIRouter(prefix="/api/catalog-automation", dependencies=[Depends(same_origin)])


@router.get("/control")
def control_status(request: Request):
    from .control import status

    return status(request.app.state.catalog_automation)


@router.post("/control", status_code=202)
def start_control(request: Request):
    from .control import start

    return start(request.app.state.catalog_automation)


@router.get("/control/history")
def control_history_page(
    request: Request, offset: int = Query(0, ge=0), limit: int = Query(10, ge=1, le=100)
):
    from .control import history

    with request.app.state.sessions() as db:
        return history(db, offset, limit)


@router.get("/control/{identifier}")
def control_history(request: Request, identifier: str):
    from uuid import UUID

    from app.shared.models import Setting

    from .control import public_record, record_key

    try:
        if UUID(identifier).hex != identifier:
            raise ValueError
    except ValueError:
        raise HTTPException(404, "Контрольный цикл не найден.") from None
    with request.app.state.sessions() as db:
        record = db.get(Setting, record_key(identifier))
        if record is None:
            raise HTTPException(404, "Контрольный цикл не найден.")
        return public_record(record)


@router.post("/control/{identifier}/rebuild", status_code=202)
def rebuild_control(request: Request, identifier: str):
    from .control import rebuild

    return {"id": rebuild(request.app.state.catalog_automation, identifier)}


@router.get("/retention/preview")
def retention_preview(request: Request):
    from app.modules.marketplace_analytics.storage import published

    from .retention import collect_plan

    state = request.app.state
    with state.marketplace_analytics.storage.snapshot() as snapshot:
        publication = published(snapshot)
    with state.sessions() as db:
        return collect_plan(state, db, publication)


@router.get("/cycles/{day}")
def cycle_report(request: Request, day: date):
    from app.shared.models import Setting

    from .cycles import cycle_key

    with request.app.state.sessions() as db:
        report = db.get(Setting, cycle_key(day))
        if report is None:
            raise HTTPException(404, "Отчет цикла еще не сформирован.")
        return report.value


class Toggle(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: StrictBool


class Batch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Literal["trial", "full"] = "full"
    start: date | None = None
    end: date | None = None


class StartTime(BaseModel):
    model_config = ConfigDict(extra="forbid")
    time: str = Field(pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")


@router.get("/connectors/{connector}")
def connector_status(request: Request, connector: str):
    return management_status(request.app.state, connector)


@router.post("/connectors/{connector}")
def connector_toggle(request: Request, connector: str, body: Toggle):
    return toggle_connector(request.app.state, connector, body.enabled)


@router.put("/connectors/{connector}/time")
def connector_time(request: Request, connector: str, body: StartTime):
    return change_connector_time(request.app.state, connector, body.time)


@router.post("/connectors/{connector}/download", status_code=202)
def download(request: Request, connector: str, body: Batch):
    return bulk_download(request.app.state, connector, body.mode, body.start, body.end)


@router.get("/connectors/{connector}/download/preview")
def preview(request: Request, connector: str, mode: Literal["trial", "full"], start: date, end: date):
    _, notices = bulk_plan(request.app.state, connector, mode, start, end)
    return {"notices": notices}


def schedule(key):
    if key not in ALL_SCHEDULES:
        raise HTTPException(404, "Регламентное задание не найдено.")
    return ALL_SCHEDULES[key]


@router.get("/{key}/analytics")
def analytical_sources(key: str):
    if key not in SCHEDULES:
        raise HTTPException(404, "Регламентное задание не найдено.")
    return [
        {"key": spec.key, "label": spec.label} for spec in ANALYTICS_SCHEDULES.values() if spec.parent == key
    ]


@router.get("/{key}")
def status(request: Request, key: str):
    return request.app.state.catalog_automation.status(schedule(key))


@router.post("/{key}")
def toggle(request: Request, key: str, body: Toggle):
    return request.app.state.catalog_automation.toggle(schedule(key), body.enabled)
