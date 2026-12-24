import json
import logging
import re
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from email.utils import parsedate_to_datetime
from math import ceil
from random import uniform
from threading import Lock
from time import monotonic, sleep, time

import httpx
from app.core import telemetry
from app.shared.strict_json import finite_json, object_fields

HOST = "https://api-seller.ozon.ru"
METHODS = {
    "roles": "/v1/roles",
    "catalog": "/v3/product/list",
    "detail": "/v3/product/info/list",
    "attributes": "/v4/product/info/attributes",
    "prices": "/v5/product/info/prices",
    "stocks": "/v4/product/info/stocks",
    "stocks_ozon": "/v1/analytics/stocks",
    "stocks_seller": "/v2/product/info/stocks-by-warehouse/fbs",
    "fbo": "/v3/posting/fbo/list",
    "fbs": "/v4/posting/fbs/list",
    "returns": "/v1/returns/list",
    "accruals": "/v1/finance/accrual/by-day",
    "accrual_postings": "/v1/finance/accrual/postings",
    "accrual_types": "/v1/finance/accrual/types",
    "realization_daily": "/v1/finance/realization/by-day",
    "realization_numbers": "/v1/report/finance/realization/list",
    "realization_posting": "/v1/report/finance/realization/number/posting/create",
    "report_info": "/v1/report/info",
    "report_list": "/v1/report/list",
    "analytics": "/v1/analytics/data",
}
FINANCE = {
    "accruals",
    "accrual_postings",
    "accrual_types",
    "realization_daily",
    "realization_numbers",
    "realization_posting",
    "report_info",
    "report_list",
}
MAX_PAGE_BYTES = 32 * 1024 * 1024
MAX_ATTEMPTS = 3
MAX_WAIT = 90
ANALYTICS_INTERVAL_SECONDS = 60
SERVER_RETRIES = {500, 502, 503, 504}


class OzonError(Exception):
    def __init__(self, code, message, status=None, **details):
        super().__init__(message)
        self.code, self.status, self.details = code, status, details

    def diagnostic(self):
        return {"code": self.code, "message": str(self), "http_status": self.status, **self.details}


def deadline_error():
    return OzonError("time_limit", "Достигнут лимит времени получения данных Ozon.")


class Limiter:
    def __init__(self, clock=monotonic, pause=sleep):
        self.clock, self.pause = clock, pause
        self.lock = Lock()
        self.next_at = {}
        self.finance = {}
        self.persistence = None

    def configure_persistence(self, directory):
        directory.mkdir(parents=True, exist_ok=True)
        self.persistence = directory / "quota.sqlite3"
        with closing(sqlite3.connect(self.persistence)) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS quota(account TEXT, method TEXT, until REAL, PRIMARY KEY(account,method))"
            )

    def persisted_delay(self, account, method):
        if self.persistence is None:
            return 0
        with closing(sqlite3.connect(self.persistence)) as db:
            row = db.execute(
                "SELECT until FROM quota WHERE account=? AND method=?", (account, method)
            ).fetchone()
        return max(0, row[0] - time()) if row else 0

    def persist(self, account, method, delay):
        if self.persistence is not None:
            with closing(sqlite3.connect(self.persistence)) as db, db:
                db.execute(
                    "INSERT INTO quota VALUES(?,?,?) ON CONFLICT(account,method) DO UPDATE SET until=max(until,excluded.until)",
                    (account, method, time() + delay),
                )

    def wait(self, delay, deadline, on_wait, on_delay=None, *, quota=True):
        if self.clock() + delay >= deadline:
            raise deadline_error()
        if delay > MAX_WAIT:
            raise OzonError(
                "rate_limit",
                "До следующего запроса Ozon требуется длительное ожидание.",
                retry_after_seconds=ceil(delay),
            )
        if delay > 0:
            on_wait()
            started = self.clock()
            with telemetry.waiting(delay):
                self.pause(delay)
            elapsed = self.clock() - started
            if on_delay:
                on_delay(elapsed)
            telemetry.waited(elapsed, quota=quota)

    def finance_lock(self, account):
        with self.lock:
            return self.finance.setdefault(account, Lock())

    def acquire(self, account, method, deadline, on_wait, on_delay=None):
        interval = ANALYTICS_INTERVAL_SECONDS if method == "analytics" else 2 if method in FINANCE else 1
        if method == "analytics" and self.persistence is not None:
            interval += 5  # allow for upstream arrival jitter on the rolling minute limit
        group = "finance" if method in FINANCE else method
        key = (account, group)
        while True:
            with self.lock:
                now = self.clock()
                if now >= deadline:
                    raise deadline_error()
                earliest = max(self.next_at.get(key, now), self.next_at.get((account, None), now))
                if method in {"analytics", "stocks_ozon"} and key not in self.next_at:
                    earliest = max(earliest, now + self.persisted_delay(account, method))
                if earliest <= now:
                    self.next_at[key] = now + interval
                    self.next_at[account, None] = now + 0.2
                    if method in {"analytics", "stocks_ozon"}:
                        self.persist(account, method, interval)
                    return
                self.next_at[key] = earliest
            self.wait(earliest - now, deadline, on_wait, on_delay)

    def defer(self, account, method, delay):
        key = (account, "finance" if method in FINANCE else method)
        with self.lock:
            self.next_at[key] = max(self.next_at.get(key, 0), self.clock() + delay)
            if method in {"analytics", "stocks_ozon"}:
                self.persist(account, method, delay)


@dataclass(frozen=True)
class Response:
    raw: bytes
    body: dict
    status: int
    received_at: str = ""


def retry_after(value, default):
    if value:
        try:
            return max(default, int(value))
        except ValueError:
            try:
                instant = parsedate_to_datetime(value)
                if instant.tzinfo is not None:
                    return max(default, (instant - datetime.now(UTC)).total_seconds())
            except (TypeError, ValueError, OverflowError):
                pass
    return default


def status_error(status):
    return {
        400: ("bad_parameters", "Ozon отклонил параметры запроса."),
        401: ("authentication", "Ozon не подтвердил реквизиты API."),
        403: ("permission", "Ozon отказал в доступе. Проверьте права ключа и подписку."),
        404: ("unavailable", "Метод Ozon недоступен."),
        408: ("timeout", "Истекло время ожидания ответа Ozon."),
        413: ("response_limit", "Ozon отклонил запрос из-за его размера."),
        429: ("rate_limit", "Достигнут лимит запросов Ozon."),
    }.get(
        status,
        ("server", "Ozon вернул ошибку сервера.")
        if status >= 500
        else ("unexpected_status", "Ozon вернул неожиданный HTTP-статус."),
    )


def rejected(response, method):
    status = response.status_code
    if status in (400, 403, 429) or status in SERVER_RETRIES:
        try:
            chunk = next(response.iter_bytes(chunk_size=4096), b"")
            problem = json.loads(chunk)
        except (ValueError, RecursionError, httpx.HTTPError):
            problem = None
        if isinstance(problem, dict):
            upstream_code = problem.get("code")
            details = {"ozon_code": upstream_code} if type(upstream_code) is int else {}
            if status == 400 and problem.get("code") in (5, 16):
                return OzonError(*status_error(401), status, **details)
            message = problem.get("message")
            message = message.casefold() if isinstance(message, str) else ""
            if status == 429 and method == "analytics":
                if any(phrase in message for phrase in ("per day", "daily limit", "daily quota", "суточн")):
                    return OzonError(
                        "analytics_daily_quota",
                        "Ozon сообщил об исчерпании суточной квоты аналитики.",
                        status,
                        **details,
                    )
                if any(phrase in message for phrase in ("per second", "per minute", "в секунду", "в минуту")):
                    return OzonError(
                        "analytics_rate_limit",
                        "Ozon сообщил о превышении частоты запросов аналитики.",
                        status,
                        **details,
                    )
                return OzonError(
                    "rate_limit", "Ozon ограничил запросы аналитики. Вид лимита не указан.", status, **details
                )
            if any(
                keyword in message
                for keyword in ("premium subscription", "subscription is required", "требуется подписка")
            ):
                return OzonError(
                    "subscription", "Для метода или параметров Ozon требуется подписка.", status, **details
                )
            if (
                status == 400
                and method == "stocks_seller"
                and re.search(
                    r'\blimit\b["\s:]*(?:must be|should be|не (?:более|больше)|max(?:imum)?|out of range)',
                    message,
                )
            ):
                return OzonError(
                    "page_limit", "Ozon отклонил размер страницы остатков продавца.", status, **details
                )
            return OzonError(*status_error(status), status, **details)
    if status == 429 and method == "analytics":
        return OzonError("rate_limit", "Ozon ограничил запросы аналитики. Вид лимита не указан.", status)
    return OzonError(*status_error(status), status)


class OzonClient:
    def __init__(self, transport=None, limiter=None):
        self.limiter = limiter or Limiter()
        self.http = httpx.Client(
            base_url=HOST,
            transport=transport,
            trust_env=False,
            follow_redirects=False,
            timeout=httpx.Timeout(25, connect=8),
            limits=httpx.Limits(max_connections=8, max_keepalive_connections=4),
        )
        # httpcore wire diagnostics can include complete upstream header values.
        logging.getLogger("httpcore").setLevel(logging.WARNING)

    def close(self):
        self.http.close()

    def read(
        self,
        credentials,
        method,
        params,
        deadline,
        on_wait,
        on_attempt,
        *,
        on_status=None,
        on_quota_wait=None,
    ):
        path = METHODS[method]
        if (
            not credentials.client_id.isascii()
            or not credentials.client_id.isdecimal()
            or not credentials.client_id.strip("0")
            or not credentials.api_key
            or not all(33 <= ord(char) <= 126 for char in credentials.api_key)
        ):
            raise OzonError("authentication", "Некорректный формат реквизитов Ozon.")
        for attempt in range(MAX_ATTEMPTS):
            self.limiter.acquire(credentials.account_ref, method, deadline, on_wait, on_quota_wait)
            on_attempt(method)
            telemetry.attempted()
            delay = 2 ** (attempt + 1)
            try:
                with self.http.stream(
                    "POST",
                    path,
                    json=params,
                    headers={"Client-Id": credentials.client_id, "Api-Key": credentials.api_key},
                    timeout=httpx.Timeout(min(25, deadline - self.limiter.clock()), connect=8),
                ) as response:
                    status = response.status_code
                    telemetry.responded(status)
                    if on_status is not None:
                        on_status(status)
                    if status == 200:
                        return self.decode(response, credentials, deadline)
                    error = rejected(response, method)
                    if method == "realization_posting" or status not in {408, 429, *SERVER_RETRIES}:
                        raise error
                    if status == 429:
                        advertised = retry_after(response.headers.get("Retry-After"), 0)
                        delay = max(delay, advertised)
                        self.limiter.defer(credentials.account_ref, method, delay)
                        if advertised:
                            error.details["retry_after_seconds"] = int(advertised)
                        if error.code == "analytics_daily_quota":
                            # Ozon did not specify a reset time: a conservative 24-hour delay.
                            self.limiter.defer(credentials.account_ref, method, advertised or 86400)
                            raise error
                    elif status in SERVER_RETRIES:
                        delay += uniform(0.0, 0.4)
            except httpx.TimeoutException:
                error = OzonError("timeout", "Истекло время ожидания ответа Ozon.")
            except httpx.TransportError:
                error = OzonError("network", "Сетевая ошибка при подключении к Ozon.")
            except httpx.HTTPError:
                raise OzonError("protocol", "Ошибка протокола при получении ответа Ozon.") from None
            if method == "realization_posting":
                raise error
            if attempt + 1 == MAX_ATTEMPTS or delay > MAX_WAIT:
                raise error
            self.limiter.wait(
                delay,
                deadline,
                on_wait,
                on_quota_wait if error.status == 429 else None,
                quota=error.status == 429,
            )
        raise AssertionError("Ozon request attempts exhausted")

    def decode(self, response, credentials, deadline):
        raw = bytearray()
        for chunk in response.iter_bytes(chunk_size=65536):
            if self.limiter.clock() >= deadline:
                raise deadline_error()
            if len(raw) + len(chunk) > MAX_PAGE_BYTES:
                raise OzonError("response_limit", "Ответ Ozon превысил 32 МиБ.", 200)
            raw.extend(chunk)
        try:
            key = credentials.api_key.encode("ascii")
            if key in raw:
                raise ValueError
            body = json.loads(
                raw, parse_float=Decimal, parse_constant=finite_json, object_pairs_hook=object_fields
            )
        except (ValueError, RecursionError):
            raise OzonError("invalid_json", "Ozon вернул некорректный или небезопасный JSON.", 200) from None
        if not isinstance(body, dict):
            raise OzonError("invalid_json", "Ozon вернул JSON в неожиданном формате.", 200)
        pending = [iter(body.items())]
        while pending:
            pair = next(pending[-1], None)
            if pair is None:
                pending.pop()
                continue
            name, value = pair
            if isinstance(value, dict):
                pending.append(iter(value.items()))
            elif isinstance(value, list):
                pending.append(enumerate(value))
            elif (isinstance(value, str) and credentials.api_key in value) or (
                isinstance(name, str)
                and name.casefold().replace("-", "_") in ("client_id", "api_key")
                and str(value) in (credentials.client_id, credentials.api_key)
            ):
                raise OzonError("invalid_json", "В ответе Ozon обнаружены реквизиты подключения.", 200)
        return Response(bytes(raw), body, 200)
