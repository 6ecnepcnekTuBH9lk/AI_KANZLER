"""Administrative API for product matching."""

from datetime import date
from typing import Literal
from uuid import UUID

from app.core.exceptions import BusinessError
from app.shared.administration import NO_STORE, same_origin
from app.shared.journals import Selection, hidden
from app.shared.operation_removal import remove_operations
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from .registry import METHODS, STATUS, WARNINGS
from .run_history import records

Market = Literal["wb", "ozon", "yandex", "lamoda"]
Model = Literal["FBO", "FBS"]
router = APIRouter(prefix="/api/product-matching", dependencies=[Depends(same_origin)])


def service(request):
    value = request.app.state.matching
    if value is None:
        raise HTTPException(503, "Сопоставление доступно после настройки справочника 1С.", headers=NO_STORE)
    return value


class Manual(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=1)
    item: UUID | None = None
    characteristic: UUID | None = None
    reason: str | None = Field(default=None, max_length=500)
    mode: Literal["confirm", "replace", "revoke"]
    confirmed: Literal[True]
    valid_from: date | None = None
    valid_until: date | None = None


class Batch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    keys: list[str] = Field(max_length=50_000)
    revision: int | None = Field(None, ge=0)


@router.get("/status")
def status(request: Request):
    return {
        **service(request).status(),
        "labels": {"statuses": STATUS, "warnings": WARNINGS, "methods": METHODS},
    }


@router.get("/history")
def run_history(request: Request, offset: int = Query(0, ge=0), limit: int = Query(25, ge=1, le=100)):
    with request.app.state.sessions() as db:
        rows = sorted(
            records(request, db), key=lambda row: row.get("created_at") or row["finished_at"], reverse=True
        )
    return {"items": rows[offset : offset + limit], "total": len(rows)}


@router.post("/run", status_code=202)
def run(request: Request):
    return service(request).check()


def validate_model(market, model):
    if model and market != "lamoda":
        raise BusinessError("Модель FBO или FBS в этом фильтре доступна для Lamoda.")


@router.get("/items")
def items(
    request: Request,
    q: str = Query("", max_length=150),
    market: Market | None = None,
    model: Model | None = None,
    scope: str | None = Query(None, max_length=400),
    state: str | None = Query(None, max_length=40),
    method: str | None = Query(None, max_length=30),
    problem: Literal["all", "warnings", "missing"] | None = None,
    sort: Literal["name", "article", "updated"] = "name",
    descending: bool = False,
    offset: int = Query(0, ge=0),
    limit: int = Query(25, ge=1, le=100),
):
    validate_model(market, model)
    return service(request).list_products(
        search=q,
        market=market,
        model=model,
        scope=scope,
        status=state,
        method=method,
        problem=problem,
        sort=sort,
        descending=descending,
        offset=offset,
        limit=limit,
    )


@router.get("/items/{identifier}")
def detail(request: Request, identifier: str):
    matching = service(request)
    record = matching.get_product_record(identifier)
    if not record:
        raise HTTPException(404, "Товар не найден.")
    return record


@router.get("/items/{identifier}/history")
def history(
    request: Request, identifier: str, offset: int = Query(0, ge=0), limit: int = Query(25, ge=1, le=100)
):
    with request.app.state.sessions() as db:
        excluded = set(db.scalars(hidden("decisions")))
    registry = service(request).registry
    return {"items": registry.history(identifier, limit, offset, excluded=excluded)}


@router.delete("/items/{identifier}/history")
def remove_decisions(request: Request, identifier: str, body: Selection):
    service(request)
    return remove_operations(request.app.state, "decisions", body.selected(), product=identifier)


@router.post("/items/{identifier}/decision")
def decision(request: Request, identifier: str, body: Manual):
    reason = (body.reason or "").strip()
    if body.mode == "revoke" and not reason:
        raise BusinessError("Укажите причину решения.")
    if body.mode != "revoke" and body.item is None:
        raise BusinessError("Выберите товар 1С.")
    if body.valid_from and body.valid_until and body.valid_from >= body.valid_until:
        raise BusinessError("Конец периода должен быть позже начала.")
    return service(request).choose(
        identifier,
        str(body.item) if body.item else "",
        str(body.characteristic) if body.characteristic else "",
        body.revision,
        reason,
        body.mode,
        str(body.valid_from) if body.valid_from else None,
        str(body.valid_until) if body.valid_until else None,
    )


@router.get("/one-c/{item}/variants")
def variants(request: Request, item: UUID):
    return {"items": service(request).item_variants(str(item))}


@router.post("/lookup")
def lookup(request: Request, body: Batch):
    if any(len(key) != 64 or not set(key) <= set("0123456789abcdef") for key in body.keys):
        raise BusinessError("Некорректный ключ внешнего товара.")
    return {"items": service(request).get_mappings_batch(body.keys, body.revision)}
