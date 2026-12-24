from typing import Annotated, Literal

from app.shared.administration import same_origin
from app.shared.api import history_page, job_payload, require_job
from app.shared.models import MARKETPLACE_ANALYTICS_MODULE, Job, Setting
from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import select

from .inputs import SOURCES
from .queries import Filters, PriceFilters, snapshot

router = APIRouter(prefix="/api/marketplace-analytics", dependencies=[Depends(same_origin)])


@router.get("/snapshot/{tab}")
def read(
    request: Request,
    tab: Literal["overview", "assortment", "finance", "extended", "recommendations", "filters"],
    filters: Annotated[Filters, Query()],
):
    from app.modules.catalog_automation.service import ALL_SCHEDULES, SETTINGS_KEY

    with request.app.state.sessions() as db:
        setting = db.get(Setting, SETTINGS_KEY)
        required = [key for key, row in (setting.value if setting else {}).items() if key in ALL_SCHEDULES and row.get("enabled")]
    with request.app.state.marketplace_analytics.storage.snapshot() as db:
        matching = request.app.state.matching
        result = snapshot(db, filters, tab, required_sources=required,
                          master=matching.master if matching else None,
                          assortment_cache=request.app.state.marketplace_analytics.assortment_cache)
    with request.app.state.sessions() as db:
        latest = db.scalar(
            select(Job)
            .where(Job.module == MARKETPLACE_ANALYTICS_MODULE, Job.finished_at.is_not(None))
            .order_by(Job.finished_at.desc(), Job.id.desc())
            .limit(1)
        )
        if latest and (latest.result or {}).get("outcome") == "blocked":
            result["update_attempt"] = {
                "day": latest.options.get("today"),
                "missing_sources": latest.result.get("missing_sources", {}),
            }
    keys = set((result.get("publication") or {}).get("source_failures", ())) | set(
        (result.get("update_attempt") or {}).get("missing_sources", {})
    )
    if keys:
        from app.modules.catalog_automation.service import HISTORY_SCHEDULES

        result["source_labels"] = {
            key: SOURCES[key][1]
            if key in SOURCES
            else (HISTORY_SCHEDULES[key].label or key)
            if key in HISTORY_SCHEDULES
            else key
            for key in sorted(keys)
        }
    return result


@router.get("/price-history")
def prices(request: Request, filters: Annotated[PriceFilters, Query()]):
    with request.app.state.marketplace_analytics.storage.snapshot() as db:
        return snapshot(db, filters, "price_history")


@router.post("/build", status_code=202)
def build(request: Request):
    return {"id": request.app.state.marketplace_analytics.submit()}


@router.get("/operations")
def operations(request: Request, offset: int = Query(0, ge=0), limit: int = Query(20, ge=1, le=100)):
    return history_page(request, offset, limit, Job.module == MARKETPLACE_ANALYTICS_MODULE)


@router.get("/operations/{identifier}")
def operation(request: Request, identifier: str):
    with request.app.state.sessions() as db:
        return job_payload(require_job(db, identifier, MARKETPLACE_ANALYTICS_MODULE), db)
