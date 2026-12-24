import json
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Annotated

from app.core.exceptions import InputError
from app.modules.merchandise import references
from app.shared.api import export_response, job_payload, require_job, rows_response
from app.shared.exchange import ExchangeError
from fastapi import APIRouter, File, Form, HTTPException, Query, Request, UploadFile
from pydantic import BaseModel, ConfigDict, ValidationError
from starlette.concurrency import run_in_threadpool


class RunOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")
    season: str | None = None
    control_date: date | None = None
    season_start: date | None = None
    season_end: date | None = None


router = APIRouter(prefix="/api/merchandise", tags=["Коммерческая аналитика"])


def reference_root(request, config=None):
    root = request.app.state.settings.data_dir / "reference" / "merchandise"
    config = config or request.app.state.connections.sources()
    if config["paths"]["merchandise"] and (revision := config.get("bundle_revision")):
        # Keep the path short on Windows even when the original workbook name is long.
        return root.with_name(f"sales-{revision}")
    return root


def active_reference(request, snapshot=None):
    connections = request.app.state.connections
    snapshot = snapshot or connections.source_snapshot()
    config = snapshot[0]
    root = reference_root(request, config)
    if (root / "active").is_file() or not config["paths"]["merchandise"]:
        return references.active(root)
    exchange = connections.source("merchandise", references.LIMIT, snapshot=snapshot)
    try:
        names = [name for ext in set(references.EXT.values()) for name in exchange.files("", ext)]
        if len(names) != len(references.EXT):
            return {"version": None, "files": {}}
        root.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=root) as directory:
            files = {}
            for i, name in enumerate(names):
                path = Path(directory) / f"{i}{Path(name).suffix.lower()}"
                path.write_bytes(exchange.read("", name).raw)
                files[name] = path
            return references.publish(root, files, initialize=True)
    except ExchangeError as error:
        raise InputError("Не удалось прочитать комплект справочников анализа продаж.") from error


@router.get("/references")
def get_references(request: Request):
    try:
        return active_reference(request)
    except InputError as exc:
        return {"version": None, "files": {}, "error": exc.message}


def capture_reference(file, path):
    size = 0
    with path.open("wb") as dst:
        while chunk := file.file.read(1024**2):
            size += len(chunk)
            if size > references.LIMIT:
                raise InputError("Справочный файл превышает 80 МБ.")
            dst.write(chunk)


@router.post("/references")
def upload_references(request: Request, file: Annotated[UploadFile, File()]):
    if Path(file.filename or "").suffix.lower() != ".zip":
        raise InputError("Загрузите ZIP с пятью справочниками.")
    root = reference_root(request)
    root.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=root) as directory:
        path = Path(directory) / "bundle.zip"
        capture_reference(file, path)
        return references.bundle(root, path)


@router.put("/references/{role}")
def replace_reference(request: Request, role: str, file: Annotated[UploadFile, File()]):
    name = Path((file.filename or "").replace("\\", "/")).name
    if role not in references.EXT or Path(name).suffix.lower() != references.EXT[role]:
        raise InputError("Тип файла не соответствует выбранной роли справочника.")
    root = reference_root(request)
    root.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=root) as directory:
        path = Path(directory) / ("replacement" + references.EXT[role])
        capture_reference(file, path)
        return references.publish(root, {name: path}, replacement=role)


@router.post("/runs", status_code=202)
async def create(
    request: Request, files: Annotated[list[UploadFile], File()], options: Annotated[str, Form()] = "{}"
):
    if len(files) != 4:
        raise InputError(
            "Загрузите четыре актуальных Excel: FACT, поартикульный план, план WB и категорийный план."
        )
    try:
        settings = RunOptions.model_validate(json.loads(options)).model_dump(mode="json", exclude_none=True)
    except (ValueError, ValidationError) as exc:
        raise InputError("Некорректные уточнения сезона или контрольной даты.") from exc
    snapshot = await run_in_threadpool(request.app.state.connections.source_snapshot)
    active = await run_in_threadpool(active_reference, request, snapshot)
    if not active["version"] or set(active["files"]) != set(references.EXT):
        raise InputError("Сначала сохраните комплект из пяти справочников для анализа продаж.")
    settings["reference_root"] = str(reference_root(request, snapshot[0]))
    settings["reference_version"] = active["version"]
    ids = [await request.app.state.files.upload(f, "merchandise") for f in files]
    return {"id": request.app.state.jobs.submit("merchandise", ids, settings)}


@router.get("/runs/{identifier}")
def get_run(identifier: str, request: Request):
    with request.app.state.sessions() as db:
        return job_payload(require_job(db, identifier, "merchandise"), db)


@router.get("/runs/{identifier}/export")
def export(identifier: str, request: Request):
    return export_response(request, identifier, "merchandise")


@router.get("/runs/{identifier}/summary")
def summary(identifier: str, request: Request):
    with request.app.state.sessions() as db:
        job = require_job(db, identifier, "merchandise")
        return job.result


@router.get("/runs/{identifier}/articles/{article:path}")
def article(identifier: str, article: str, request: Request):
    from app.shared.models import RunRow
    from sqlalchemy import select

    with request.app.state.sessions() as db:
        require_job(db, identifier, "merchandise")
        row = db.scalar(
            select(RunRow).where(
                RunRow.job_id == identifier, RunRow.section == "articles", RunRow.item_key == article
            )
        )
        if not row:
            raise HTTPException(404, "Артикул не найден.")
        return row.data


@router.get("/runs/{identifier}/{section}")
def section(
    identifier: str,
    section: str,
    request: Request,
    q: str = "",
    status: str = "",
    category: str = "",
    sort: str = "id",
    descending: bool = False,
    offset: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=5000),
):
    if section not in (
        "articles",
        "categories",
        "weekly-plan",
        "pricing",
        "second-wave",
        "actions",
        "data-quality",
        "monthly-plan",
        "history",
        "methodology",
    ):
        raise HTTPException(404, "Раздел не найден.")
    return rows_response(
        request, identifier, "merchandise", section, q, status, category, offset, limit, sort, descending
    )
