"""Operation journals. Exclusions are read only for compatibility with earlier versions."""

from typing import Literal

from app.core.exceptions import BusinessError
from app.shared.administration import same_origin
from app.shared.models import (
    MASTER_DATA_MODULE,
    TECHNICAL_MODULES,
    Job,
    Setting,
)
from app.shared.operation_removal import remove_operations
from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import aliased

router = APIRouter(prefix="/api/journals", dependencies=[Depends(same_origin)])


def hidden(scope):
    row = aliased(Setting)
    return select(row.value["id"].as_string()).where(row.key.startswith(f"journal:{scope}:"))


def visible_jobs(scope):
    group = Job.module.not_in(TECHNICAL_MODULES) if scope == "general" else Job.module == MASTER_DATA_MODULE
    return group & Job.id.not_in(hidden(scope))


def started_at(job):
    execution = (job.result or {}).get("_execution") or (job.error or {}).get("execution") or {}
    return job.options.get("_started_at") or execution.get("started_at")


class Selection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    all: Literal[True] | None = None
    ids: list[str] | None = Field(None, min_length=1)

    def selected(self):
        if bool(self.all) == bool(self.ids):
            raise BusinessError("Выберите записи или подтвердите очистку всей истории.")
        return self.ids


@router.delete("/{scope}")
def remove(request: Request, scope: Literal["general", "master", "cycles", "matching"], body: Selection):
    return remove_operations(request.app.state, scope, body.selected())
