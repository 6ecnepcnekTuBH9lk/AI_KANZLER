import json
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from hashlib import sha256
from math import ceil
from random import uniform
from threading import BoundedSemaphore, Lock
from time import monotonic, sleep

import httpx
from app.core import telemetry

API = "https://public-api-seller.lamoda.ru/api"
MAX_RESPONSE = 32 * 1024 * 1024


class LamodaError(Exception):
    def __init__(self, code, message, status=None, *, retry_after_seconds=None):
        super().__init__(message)
        self.code, self.status = code, status
        self.retry_after_seconds = retry_after_seconds

    def diagnostic(self):
        result = {"code": self.code, "message": str(self)}
        if self.status is not None:
            result["http_status"] = self.status
        if self.retry_after_seconds is not None:
            result["retry_after_seconds"] = self.retry_after_seconds
        return result


def remaining(deadline):
    seconds = deadline - monotonic()
    if seconds <= 0:
        raise LamodaError("timeout", "Исчерпан бюджет времени получения данных Lamoda.")
    return seconds


def retry_delay(header, attempt):
    if header:
        try:
            return max(0, int(header))
        except ValueError:
            try:
                reset = parsedate_to_datetime(header)
                return max(
                    0,
                    (
                        (reset if reset.tzinfo else reset.replace(tzinfo=UTC)) - datetime.now(UTC)
                    ).total_seconds(),
                )
            except (TypeError, ValueError, OverflowError):
                pass
    return 2**attempt + uniform(0, 0.25)


@dataclass(eq=False)
class Token:
    value: str = field(repr=False)
    refresh_at: float


def invalid_constant(_):
    raise ValueError("Non-finite JSON number")


class LamodaClient:
    def __init__(self, transport=None):
        self.http = httpx.Client(transport=transport, follow_redirects=False, trust_env=False)
        self.locks = {model: Lock() for model in ("fbo", "fbs")}
        self.tokens = {model: OrderedDict() for model in self.locks}
        self.requests = BoundedSemaphore(4)
        self.seller_guard = Lock()
        self.sellers = {}

    def close(self):
        self.http.close()

    def invalidate(self, model):
        with self.locks[model]:
            self.tokens[model].clear()

    def exchange(
        self, method, path, deadline, *, params=None, body=None, token=None, count=None, progress=None
    ):
        for attempt in range(4):
            status = None
            if not self.requests.acquire(timeout=remaining(deadline)):
                raise LamodaError("timeout", "Исчерпан бюджет ожидания запроса Lamoda.")
            try:
                try:
                    telemetry.attempted()
                    with self.http.stream(
                        method,
                        API + path,
                        params=params,
                        json=body,
                        headers={
                            "Accept": "application/json",
                            **({"Authorization": f"Bearer {token.value}"} if token else {}),
                        },
                        timeout=min(30, remaining(deadline)),
                    ) as response:
                        status = response.status_code
                        telemetry.responded(status)
                        if count is not None:
                            count()
                        if status == 200 or (status == 201 and path == "/v2/auth-token"):
                            data = bytearray()
                            for chunk in response.iter_bytes(65536):
                                remaining(deadline)
                                data.extend(chunk)
                                if len(data) > MAX_RESPONSE:
                                    raise LamodaError(
                                        "response_size", "Ответ Lamoda превышает допустимый размер."
                                    )
                            try:
                                payload = json.loads(
                                    data.decode("utf-8"),
                                    parse_int=int,
                                    parse_float=str,
                                    parse_constant=invalid_constant,
                                )
                            except (ValueError, RecursionError):
                                raise LamodaError("schema", "Ответ Lamoda не удалось прочитать.") from None
                            return payload, bytes(data)
                        if status not in (429, 500, 502, 503, 504) or attempt == 3:
                            raise LamodaError(
                                {
                                    400: "bad_request",
                                    401: "unauthorized",
                                    403: "forbidden",
                                    404: "not_found",
                                    429: "rate_limit",
                                }.get(status, "upstream"),
                                f"Lamoda вернула HTTP {status}.",
                                status,
                                retry_after_seconds=ceil(
                                    retry_delay(response.headers.get("Retry-After"), attempt)
                                )
                                if status == 429
                                else None,
                            )
                        delay = retry_delay(response.headers.get("Retry-After"), attempt)
                except httpx.HTTPError:
                    if attempt == 3:
                        raise LamodaError("transport", "Lamoda не ответила на запрос.") from None
                    delay = retry_delay(None, attempt)
            finally:
                self.requests.release()
            if delay >= remaining(deadline):
                raise LamodaError(
                    "timeout",
                    "Повтор запроса Lamoda выходит за бюджет времени.",
                    retry_after_seconds=ceil(delay),
                )
            if progress:
                progress("Ожидание повторного запроса Lamoda.")
            started = monotonic()
            with telemetry.waiting(delay):
                sleep(delay)
            telemetry.waited(monotonic() - started, quota=status == 429)
        raise AssertionError("unreachable")

    def authorize(self, credentials, deadline, *, rejected=None, count=None, progress=None):
        model = credentials.model
        lock = self.locks[model]
        if not lock.acquire(timeout=remaining(deadline)):
            raise LamodaError("timeout", "Истекло время ожидания авторизации Lamoda.")
        try:
            cache = self.tokens[model]
            cached = cache.get(credentials.revision)
            if cached is not None and cached is not rejected and monotonic() < cached.refresh_at:
                return cached
            cache.pop(credentials.revision, None)
            value, _ = self.exchange(
                "POST",
                "/v2/auth-token",
                deadline,
                body={
                    "grant_type": "client_credentials",
                    "client_id": credentials.client_id,
                    "client_secret": credentials.client_secret,
                },
                count=count,
                progress=progress,
            )
            if not isinstance(value, dict):
                raise LamodaError("auth_schema", "Lamoda вернула некорректный ответ авторизации.")
            access = value.get("access_token")
            expires = value.get("expires_in")
            kind = value.get("token_type")
            if (
                not isinstance(access, str)
                or not access
                or not all(33 <= ord(c) <= 126 for c in access)
                or not isinstance(kind, str)
                or kind.casefold() != "bearer"
                or type(expires) is not int
                or expires <= 0
                or expires > 2**53
            ):
                raise LamodaError("auth_schema", "Lamoda вернула некорректный токен или срок его действия.")
            entry = Token(access, monotonic() + expires - min(30, expires * 0.1))
            cache[credentials.revision] = entry
            if len(cache) > 8:
                cache.popitem(last=False)
            return entry
        finally:
            lock.release()

    def get(self, credentials, path, deadline, *, params=None, seller=True, count=None, progress=None):
        seller_id = credentials.seller_id
        with self.seller_guard:
            if seller_id not in self.sellers:
                self.sellers[seller_id] = [Lock(), 0]
            slot = self.sellers[seller_id]
            slot[1] += 1
        try:
            if not slot[0].acquire(timeout=remaining(deadline)):
                raise LamodaError("timeout", "Истекло время ожидания запроса продавца Lamoda.")
            try:
                return self.get_for_seller(credentials, path, deadline, params, seller, count, progress)
            finally:
                slot[0].release()
        finally:
            with self.seller_guard:
                slot[1] -= 1
                if not slot[1]:
                    del self.sellers[seller_id]

    def get_for_seller(self, credentials, path, deadline, params, seller, count, progress):
        query = {"sellerId": credentials.seller_id, **(params or {})} if seller else params
        token = self.authorize(credentials, deadline, count=count, progress=progress)
        try:
            return self.exchange(
                "GET", path, deadline, params=query, token=token, count=count, progress=progress
            )
        except LamodaError as error:
            if error.status != 401:
                raise
        token = self.authorize(credentials, deadline, rejected=token, count=count, progress=progress)
        return self.exchange("GET", path, deadline, params=query, token=token, count=count, progress=progress)


def fingerprint(rows):
    return sha256(
        json.dumps(rows, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode()
    ).digest()
