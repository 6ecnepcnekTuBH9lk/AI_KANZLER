from fastapi import APIRouter, Request

from app.integrations.onec.service import ConnectionStatus

router = APIRouter(prefix="/api/integrations/1c", tags=["Подключение к 1С"])


@router.get("/status", response_model=ConnectionStatus)
def status(request: Request):
    return request.app.state.onec.status()


@router.post("/check", response_model=ConnectionStatus)
def check(request: Request):
    return request.app.state.onec.check()
