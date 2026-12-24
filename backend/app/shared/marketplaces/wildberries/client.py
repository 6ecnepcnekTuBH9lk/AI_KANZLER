import json
import math
import socket
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from decimal import Decimal
from threading import Lock
from time import monotonic, sleep

import httpx
from app.core import telemetry
from app.shared.marketplaces.wildberries.limits import MIB, mib_text
from app.shared.strict_json import finite_json, object_fields

HOSTS = {
    "common": "common-api",
    "content": "content-api",
    "prices": "discounts-prices-api",
    "statistics": "statistics-api",
    "analytics": "seller-analytics-api",
    "finance": "finance-api",
}
MAX_PAGE_BYTES = 32 * MIB
MAX_ATTEMPTS = 3
MAX_RATE_WAIT_SECONDS = 75
REQUEST_TIMEOUT_SECONDS = 25
CONNECT_TIMEOUT_SECONDS = 5


@dataclass(frozen=True)
class Endpoint:
    category: str
    method: str
    path: str
    interval: float
    accepts_204: bool = False


PING = {key: Endpoint(key, "GET", "/ping", 10) for key in HOSTS}
ENDPOINTS = {
    "products": Endpoint("content", "POST", "/content/v2/get/cards/list", 0.6),
    "prices": Endpoint("prices", "GET", "/api/v2/list/goods/filter", 0.6),
    "orders": Endpoint("statistics", "GET", "/api/v1/supplier/orders", 60),
    "sales": Endpoint("statistics", "GET", "/api/v1/supplier/sales", 60),
    "stocks_wb": Endpoint("analytics", "POST", "/api/analytics/v1/stocks-report/wb-warehouses", 20, True),
    "stocks_seller": Endpoint(
        "analytics", "POST", "/api/analytics/v1/stocks-report/seller-warehouses", 20, True
    ),
    "finance": Endpoint("finance", "POST", "/api/finance/v1/sales-reports/detailed", 60, True),
    "settlement": Endpoint("finance", "POST", "/api/finance/v1/sales-reports/list", 60, True),
    "sales_funnel": Endpoint("analytics", "POST", "/api/analytics/v3/sales-funnel/products", 20),
}

MESSAGES = {
    "token_missing": "API-токен Wildberries не настроен.",
    "unauthorized": "Токен недействителен, просрочен или не принят этой категорией.",
    "forbidden": "Нет доступа к категории или методу. Проверьте права токена.",
    "token_type": "Wildberries отклонил тип токена для этого метода.",
    "payment_required": "Wildberries требует оплату для этого метода.",
    "unavailable_method": "Метод Wildberries недоступен.",
    "bad_parameters": "Wildberries отклонил параметры запроса.",
    "rate_limit": "Достигнут лимит запросов Wildberries или допустимого ожидания.",
    "dns": "Не удалось определить адрес API Wildberries.",
    "network": "Ошибка соединения с API Wildberries.",
    "timeout": "Истекло время ожидания ответа Wildberries.",
    "server": "Временная ошибка сервера Wildberries.",
    "invalid_response": "Wildberries вернул ответ неожиданного формата.",
    "upstream_error": "Wildberries вернул ошибку в теле ответа.",
    "time_limit": "Достигнут лимит времени выгрузки.",
    "page_limit": "Достигнут лимит числа страниц.",
    "repeated_page": "Wildberries повторил страницу или не продвинул курсор.",
    "date_mismatch": "Wildberries вернул записи с датами вне запрошенного дня или без даты.",
    "date_out_of_history": "Дата вышла за пределы доступной истории Wildberries.",
    "http_error": "Wildberries отклонил запрос.",
}


class WildberriesError(Exception):
    def __init__(self, code, status=None, *, message=None, **details):
        self.code = code
        self.status = status
        self.details = details
        super().__init__(message or MESSAGES[code])

    def diagnostic(self):
        return {"code": self.code, "message": str(self), "http_status": self.status, **self.details}


class RateLimiter:
    """One limiter per application, using steady spacing without bursts."""

    def __init__(self, clock=monotonic, wait=sleep):
        self.clock, self.wait = clock, wait
        self._lock = Lock()
        self._next = {}
        self._retry = {}

    def acquire(self, key, interval, deadline, on_wait):
        while True:
            with self._lock:
                now = self.clock()
                if now >= deadline:
                    raise WildberriesError("time_limit")
                delay = self._next.get(key, 0) - now
                if delay <= 0:
                    self._next[key] = now + interval
                    self._retry.pop(key, None)
                    return
                if delay > MAX_RATE_WAIT_SECONDS:
                    raise WildberriesError("rate_limit")
                if now + delay >= deadline:
                    raise WildberriesError("time_limit")
                quota = self._retry.get(key, 0) < self._next.get(key, 0)
            on_wait()
            started = self.clock()
            with telemetry.waiting(delay):
                self.wait(delay)
            telemetry.waited(self.clock() - started, quota=quota)

    def defer(self, key, seconds, *, quota=True):
        with self._lock:
            until = self.clock() + seconds
            self._next[key] = max(self._next.get(key, 0), until)
            if not quota:
                self._retry[key] = until
            else:
                self._retry.pop(key, None)


@dataclass(frozen=True)
class ApiResponse:
    body: object
    raw: bytes | bytearray
    status: int


def retry_delay(headers, fallback):
    for header in ("X-Ratelimit-Retry", "Retry-After", "X-Ratelimit-Reset"):
        try:
            seconds = float(headers[header])
        except (KeyError, ValueError):
            continue
        if math.isfinite(seconds) and seconds > 0:
            return seconds
    return fallback


def http_error(status, raw):
    code = {
        400: "bad_parameters",
        401: "unauthorized",
        402: "payment_required",
        403: "forbidden",
        404: "unavailable_method",
        405: "unavailable_method",
    }.get(status, "server" if 500 <= status < 600 else "http_error")
    if status in (400, 401, 403):
        message = raw.decode(errors="replace").casefold()
        if any(hint in message for hint in ("token type", "type of token", "тип токена")):
            code = "token_type"
    return WildberriesError(code, status)


def contains_secret(value, secret):
    if isinstance(value, str):
        return secret in value
    if isinstance(value, dict):
        return any(secret in key or contains_secret(item, secret) for key, item in value.items())
    if isinstance(value, list):
        return any(contains_secret(item, secret) for item in value)
    return False


class WildberriesClient:
    def __init__(self, token, *, transport=None, limiter=None):
        self._fallback = token.strip()
        self._token = ContextVar("wildberries_token", default=None)
        self.limiter = limiter or RateLimiter()
        self._http = httpx.Client(
            transport=transport,
            timeout=httpx.Timeout(REQUEST_TIMEOUT_SECONDS, connect=CONNECT_TIMEOUT_SECONDS),
            follow_redirects=False,
            trust_env=False,
            limits=httpx.Limits(max_connections=10, max_keepalive_connections=6),
        )

    @property
    def configured(self):
        return bool(self._active_token())

    def _active_token(self):
        token = self._token.get()
        return self._fallback if token is None else token

    @contextmanager
    def using_token(self, token):
        previous = self._token.set(token)
        try:
            yield
        finally:
            self._token.reset(previous)

    def close(self):
        self._http.close()

    def ping(self, category, deadline, on_wait):
        response = self._request(PING[category], {}, deadline, on_wait)
        if not isinstance(response.body, dict) or response.body.get("Status") != "OK":
            raise WildberriesError("invalid_response", response.status)
        return response.status

    def read(self, source, parameters, deadline, on_wait):
        try:
            return self._request(ENDPOINTS[source], parameters, deadline, on_wait)
        except WildberriesError as error:
            if error.code != "response_size":
                raise
            limit = (
                parameters.get("settings", {}).get("cursor", {}).get("limit")
                if source == "products"
                else parameters.get("limit")
            )
            if limit is None:
                raise
            raise WildberriesError(
                error.code,
                error.status,
                message=f"{error} Запрошено до {limit} строк.",
                requested_limit=limit,
                **error.details,
            ) from None

    def _request(self, endpoint, parameters, deadline, on_wait):
        if not self.configured:
            raise WildberriesError("token_missing")
        host = HOSTS[endpoint.category]
        url = f"https://{host}.wildberries.ru{endpoint.path}"
        key = f"ping:{host}" if endpoint.path == "/ping" else endpoint.category
        arguments = {"params": parameters} if endpoint.method == "GET" else {"json": parameters}
        for attempt in range(MAX_ATTEMPTS):
            self.limiter.acquire(key, endpoint.interval, deadline, on_wait)
            try:
                telemetry.attempted()
                with self._http.stream(
                    endpoint.method,
                    url,
                    headers={"Authorization": self._active_token(), "Accept-Encoding": "identity"},
                    **arguments,
                ) as response:
                    status = response.status_code
                    telemetry.responded(status)
                    if status == 429:
                        delay = retry_delay(response.headers, max(endpoint.interval, 2 ** (attempt + 1)))
                        self.limiter.defer(key, delay)
                        error = WildberriesError("rate_limit", status, retry_after_seconds=math.ceil(delay))
                        if delay > MAX_RATE_WAIT_SECONDS:
                            raise error
                        if self.limiter.clock() + delay >= deadline:
                            raise WildberriesError("time_limit", status, retry_after_seconds=math.ceil(delay))
                    elif status == 204 and endpoint.accepts_204:
                        return ApiResponse([], b"null", status)
                    elif status == 200:
                        return self._decode(response, deadline)
                    else:
                        details = (
                            next(response.iter_bytes(chunk_size=4096), b"")
                            if status in (400, 401, 403)
                            else b""
                        )
                        error = http_error(status, details)
                        if status < 500 or status >= 600:
                            raise error
            except (httpx.InvalidURL, httpx.LocalProtocolError, UnicodeError):
                raise WildberriesError("unauthorized") from None
            except httpx.TimeoutException:
                error = WildberriesError("timeout")
            except httpx.RequestError as exc:
                cause = exc
                while cause and not isinstance(cause, socket.gaierror):
                    cause = cause.__cause__
                error = WildberriesError("dns" if cause else "network")
            if attempt == MAX_ATTEMPTS - 1:
                raise error from None
            if error.code != "rate_limit":
                self.limiter.defer(key, 2 ** (attempt + 1), quota=False)

    def _decode(self, response, deadline):
        raw = bytearray()
        for chunk in response.iter_bytes(chunk_size=65536):
            if self.limiter.clock() >= deadline:
                raise WildberriesError("time_limit")
            received = len(raw) + len(chunk)
            if received > MAX_PAGE_BYTES:
                raise WildberriesError(
                    "response_size",
                    response.status_code,
                    message=f"HTTP-ответ превысил лимит {mib_text(MAX_PAGE_BYTES)}.",
                    limit_bytes=MAX_PAGE_BYTES,
                    received_at_least_bytes=received,
                )
            raw.extend(chunk)
        try:
            body = json.loads(
                raw.decode("utf-8"),
                parse_float=Decimal,
                parse_constant=finite_json,
                object_pairs_hook=object_fields,
            )
            token = self._active_token()
            if token.encode() in raw or contains_secret(body, token):
                raise WildberriesError("invalid_response", response.status_code)
        except (ValueError, RecursionError):
            raise WildberriesError("invalid_response", response.status_code) from None
        if isinstance(body, dict) and (body.get("error") or body.get("errors") or body.get("errorText")):
            raise WildberriesError("upstream_error", response.status_code)
        if self.limiter.clock() >= deadline:
            raise WildberriesError("time_limit", response.status_code)
        return ApiResponse(body, raw, response.status_code)
