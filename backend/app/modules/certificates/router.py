from typing import Annotated

from app.shared.api import export_response, job_payload, require_job, rows_response
from app.shared.models import RunRow
from fastapi import APIRouter, File, HTTPException, Query, Request, UploadFile
from sqlalchemy import select

router = APIRouter(prefix="/api/certificates", tags=["Сопоставление сертификатов"])


@router.post("/runs", status_code=202)
async def create(
    request: Request,
    orders: Annotated[UploadFile, File()],
    registry: Annotated[UploadFile, File()],
):
    files = request.app.state.files
    fids = [await files.upload(orders, "certificates"), await files.upload(registry, "certificates")]
    return {"id": request.app.state.jobs.submit("certificates", fids, {})}


@router.get("/runs/{identifier}")
def get_run(identifier: str, request: Request):
    with request.app.state.sessions() as db:
        return job_payload(require_job(db, identifier, "certificates"), db)


@router.get("/runs/{identifier}/items")
def items(
    identifier: str,
    request: Request,
    q: str = "",
    status: str = "",
    offset: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=5000),
):
    result = rows_response(
        request, identifier, "certificates", "items", q, status, offset=offset, limit=limit
    )
    result["items"] = [
        {
            key: item.get(key)
            for key in (
                "sheet",
                "row",
                "article",
                "supplier",
                "name",
                "initial",
                "final",
                "status",
                "action",
                "reason",
            )
        }
        for item in result["items"]
    ]
    return result


@router.get("/runs/{identifier}/items/{row}")
def decision(identifier: str, row: int, sheet: str, request: Request):
    with request.app.state.sessions() as db:
        require_job(db, identifier, "certificates")
        item = db.scalar(
            select(RunRow).where(
                RunRow.job_id == identifier,
                RunRow.section == "items",
                RunRow.data["sheet"].as_string() == sheet,
                RunRow.data["row"].as_integer() == row,
            )
        )
        if item is None:
            raise HTTPException(404, "Строка заказа не найдена.")
        return item.data


@router.get("/runs/{identifier}/export")
def export(identifier: str, request: Request):
    return export_response(request, identifier, "certificates")
