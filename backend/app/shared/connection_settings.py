from dataclasses import dataclass, field
from hmac import digest
from secrets import token_hex
from threading import Lock
from uuid import uuid4

from app.shared.exchange import smb_credential_status
from app.shared.models import Setting

CONNECTION_KEY = "connections"
OZON_NAMESPACE_KEY = "ozon_history_namespace"
YANDEX_MARKET_NAMESPACE_KEY = "yandex_market_history_namespace"
LAMODA_NAMESPACE_KEY = "lamoda_history_namespace"
LAMODA_MODELS = ("fbo", "fbs")
LAMODA_FIELDS = ("client_id", "client_secret", "seller_id")


@dataclass(frozen=True)
class LamodaCredentials:
    model: str
    client_id: str = field(repr=False)
    client_secret: str = field(repr=False)
    seller_id: str
    revision: str = field(repr=False)


@dataclass(frozen=True)
class OzonCredentials:
    client_id: str = field(repr=False)
    api_key: str = field(repr=False)
    account_ref: str
    revision: str = field(repr=False)


class ConnectionSettings:
    def __init__(
        self, sessions, wb_fallback, ozon_client_id="", ozon_api_key="", yandex_market_key="", *, lamoda=None
    ):
        self._sessions = sessions
        self._wb_fallback = wb_fallback
        self._ozon_fallback = (ozon_client_id, ozon_api_key)
        self._yandex_market_fallback = yandex_market_key
        self._lamoda_fallback = lamoda or {}
        self._lock = Lock()

    def saved(self):
        with self._sessions() as db:
            setting = db.get(Setting, CONNECTION_KEY)
            return setting.value if setting else {}

    def wb_token(self):
        return self.saved().get("wb_token", self._wb_fallback).strip()

    def wb_job_options(self, options):
        revision = self.saved().get("_wb_revision")
        return {**options, "_wb_revision": revision} if revision else options

    def smb_overrides(self):
        return {key: value for key, value in self.saved().items() if key.startswith("smb_")}

    def ozon_values(self, saved):
        return tuple(
            saved.get(name, fallback).strip()
            for name, fallback in zip(("ozon_client_id", "ozon_api_key"), self._ozon_fallback, strict=True)
        )

    def ozon_credentials(self, *, create=False):
        client_id, api_key = self.ozon_values(self.saved())
        if not (client_id and api_key):
            return None
        seed = self._namespace_seed(OZON_NAMESPACE_KEY, create)
        if seed is None:
            return None
        account = digest(seed, b"account\0" + client_id.encode(), "sha256").hex()
        revision = digest(seed, f"key\0{client_id}\0{api_key}".encode(), "sha256").hex()
        return OzonCredentials(client_id, api_key, account, revision)

    def _namespace_seed(self, name, create):
        with self._lock, self._sessions.begin() as db:
            namespace = db.get(Setting, name)
            if namespace is None:
                if not create:
                    return None
                namespace = Setting(key=name, value={"seed": token_hex(32)})
                db.add(namespace)
            return bytes.fromhex(namespace.value["seed"])

    def yandex_market_credentials(self, *, create=False):
        saved = self.saved()
        key = saved.get("yandex_market_api_key", self._yandex_market_fallback).strip()
        seed = self._namespace_seed(YANDEX_MARKET_NAMESPACE_KEY, create) if key else None
        if seed is None:
            return None
        revision = saved.get("_yandex_market_revision", "")
        return key, digest(seed, f"{revision}\0{key}".encode(), "sha256").hex()

    def lamoda_credentials(self, *, create=False):
        values = self.lamoda_values(self.saved())
        seed = (
            self._namespace_seed(LAMODA_NAMESPACE_KEY, create)
            if any(all(row) for row in values.values())
            else None
        )
        return {
            model: LamodaCredentials(model, *row, digest(seed, repr((model, row)).encode(), "sha256").hex())
            for model, row in values.items()
            if seed is not None and all(row)
        }

    def lamoda_values(self, saved):
        return {
            model: tuple(
                saved.get(key, self._lamoda_fallback.get(key, "")).strip()
                for field in LAMODA_FIELDS
                if (key := f"lamoda_{model}_{field}")
            )
            for model in LAMODA_MODELS
        }

    def status(self):
        saved = self.saved()
        client_id, api_key = self.ozon_values(saved)
        return {
            **smb_credential_status(saved),
            **{
                f"lamoda_{model}_{field}": bool(value)
                for model, row in self.lamoda_values(saved).items()
                for field, value in zip(LAMODA_FIELDS, row, strict=True)
            },
            "wb_token": bool(saved.get("wb_token", self._wb_fallback).strip()),
            "ozon_client_id": bool(client_id),
            "ozon_api_key": bool(api_key),
            "yandex_market_api_key": bool(
                saved.get("yandex_market_api_key", self._yandex_market_fallback).strip()
            ),
        }

    def update(self, changes):
        if changes:
            if "wb_token" in changes:
                changes = {**changes, "_wb_revision": uuid4().hex}
            if "yandex_market_api_key" in changes:
                changes = {**changes, "_yandex_market_revision": uuid4().hex}
            with self._lock, self._sessions.begin() as db:
                setting = db.get(Setting, CONNECTION_KEY)
                if setting is None:
                    db.add(Setting(key=CONNECTION_KEY, value=changes))
                else:
                    setting.value = {**setting.value, **changes}
        return self.status()
