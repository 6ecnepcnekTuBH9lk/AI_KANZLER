import os
from zipfile import BadZipFile

from app.core.config import ROOT
from app.core.exceptions import BusinessError
from app.shared import update_kit
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, SecretStr
from sqlalchemy.exc import SQLAlchemyError

NO_STORE = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
router = APIRouter(prefix="/api/settings")


def same_origin(request: Request, response: Response):
    origin = request.headers.get("origin")
    if request.headers.get("sec-fetch-site") == "cross-site" or (
        origin and origin != f"{request.url.scheme}://{request.url.netloc}"
    ):
        raise HTTPException(403)
    response.headers.update(NO_STORE)


class ConnectionPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    paths: dict[str, str] | None = None
    smb_username: SecretStr | None = None
    smb_password: SecretStr | None = None
    wb_token: SecretStr | None = None
    ozon_client_id: SecretStr | None = None
    ozon_api_key: SecretStr | None = None
    ozon_currency: SecretStr | None = None  # Accepted only for legacy clients.
    yandex_market_api_key: SecretStr | None = None
    lamoda_fbo_client_id: SecretStr | None = None
    lamoda_fbo_client_secret: SecretStr | None = None
    lamoda_fbo_seller_id: SecretStr | None = None
    lamoda_fbs_client_id: SecretStr | None = None
    lamoda_fbs_client_secret: SecretStr | None = None
    lamoda_fbs_seller_id: SecretStr | None = None

    def changes(self):
        result = {}
        for key in self.model_fields_set - {"paths", "ozon_currency"}:
            secret = getattr(self, key)
            value = secret.get_secret_value() if secret is not None else ""
            if not value.strip() or len(value) > 4096 or set(value.strip()) <= {"•", "*", "●"}:
                raise BusinessError("Введите непустое значение реквизита без символов маски.")
            if any(char in value for char in "\x00\r\n"):
                raise BusinessError("Реквизиты подключения должны быть одной строкой.")
            if key == "wb_token" and not all(33 <= ord(char) <= 126 for char in value.strip()):
                raise BusinessError("Токен WB должен содержать только печатные символы без пробелов.")
            if key == "ozon_client_id" and (
                not value.strip().isascii() or not value.strip().isdecimal() or not value.strip().lstrip("0")
            ):
                raise BusinessError("Client ID Ozon должен быть положительным целым числом.")
            if key == "ozon_api_key" and not all(33 <= ord(char) <= 126 for char in value.strip()):
                raise BusinessError("API-ключ Ozon должен содержать печатные символы без пробелов.")
            if key == "yandex_market_api_key" and not all(33 <= ord(char) <= 126 for char in value.strip()):
                raise BusinessError("API-ключ Яндекс Маркета должен содержать печатные символы без пробелов.")
            result[key] = value if key == "smb_password" else value.strip()
        return result


@router.get("/source-paths", dependencies=[Depends(same_origin)])
def source_paths(request: Request):
    return request.app.state.connections.sources()["paths"]


@router.get("/connections", dependencies=[Depends(same_origin)])
def connection_status(request: Request):
    return request.app.state.connections.status()


@router.patch("/connections", dependencies=[Depends(same_origin)])
def save_connections(request: Request, body: ConnectionPatch):
    try:
        changes = body.changes()
        status = request.app.state.connections.update(changes, body.paths)
        if body.paths:
            request.app.state.activate_master()
        client = getattr(request.app.state, "lamoda", None)
        if client is not None:
            for model in ("fbo", "fbs"):
                if any(key.startswith(f"lamoda_{model}_") for key in changes):
                    client.invalidate(model)
        return status
    except SQLAlchemyError:
        raise BusinessError("Не удалось сохранить настройки подключения.") from None

@router.post("/update-archive", dependencies=[Depends(same_origin)])
def update_archive(request: Request):
    local = {"127.0.0.1", "localhost", "::1"}
    if not request.headers.get("origin") or (
        os.getenv("KANZLER_ALLOW_UPDATE_EXPORT") != "1"
        and (not request.client or request.client.host not in local or request.url.hostname not in local)
    ):
        raise HTTPException(403, "Скачивание разрешено только администратору на доверенном узле.")
    state = request.app.state
    if not state.release_lock.acquire(blocking=False):
        raise HTTPException(409, "Архив уже формируется. Дождитесь завершения.")
    try:
        if not state.release_list:
            raise update_kit.InvalidKit
        name, content = update_kit.archive(ROOT, state.release_list)
    except (OSError, ValueError, KeyError, TypeError, BadZipFile):
        raise HTTPException(
            503, "Не удалось проверить комплект обновления. Проверьте состав установленной версии."
        ) from None
    finally:
        state.release_lock.release()
    return Response(
        content, media_type="application/zip",
        headers={**NO_STORE, "Content-Disposition": f'attachment; filename="{name}"'},
    )
