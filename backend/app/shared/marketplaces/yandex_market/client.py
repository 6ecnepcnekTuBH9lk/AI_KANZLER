import json
import re
import socket
from contextlib import closing, contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from decimal import Decimal
from email.utils import parsedate_to_datetime
from ipaddress import ip_address
from threading import BoundedSemaphore, Lock
from time import monotonic, sleep
from urllib.parse import urljoin, urlsplit

import httpx
from app.core import telemetry
from app.shared.strict_json import finite_json, object_fields

API = "https://api.partner.market.yandex.ru"
MAX_RESPONSE = 32 * 1024 * 1024
REPORT_HOSTS = {
    "market-mbi-prod.s3-private.mds.yandex.net",
    "storage.yandexcloud.net",
    "storage.mds.yandex.net",
    "s3.mds.yandex.net",
}
REPORT_HOST_SUFFIXES = (".storage.yandexcloud.net", ".s3.mds.yandex.net")
RESPONSE_STATS = ContextVar("market_response_stats", default=None)
SHARED_REPORT_QUOTA = {"analytics", "orders_report", "returns", "movement", "turnover"}


class MarketError(Exception):
    def __init__(self, code, message, status=None):
        super().__init__(message)
        self.code, self.message, self.status = code, message, status
        self.details = {}

    def diagnostic(self):
        return {"code": self.code, "message": self.message, "http_status": self.status, **self.details}


def remaining(deadline):
    seconds = deadline - monotonic()
    if seconds <= 0:
        raise MarketError("timeout", "Исчерпан бюджет времени для источника.")
    return seconds


def wait(seconds, deadline):
    if seconds >= remaining(deadline):
        raise MarketError("timeout", "Ожидание превышает оставшийся бюджет времени.")
    with telemetry.waiting(seconds):
        sleep(max(0, seconds))


def tracked_wait(seconds, deadline, *, quota):
    started = monotonic()
    wait(seconds, deadline)
    telemetry.waited(monotonic() - started, quota=quota)


def approved_report_url(value):
    host = ""
    try:
        parsed = urlsplit(value)
        host = parsed.hostname or ""
        if (
            parsed.scheme == "https"
            and host
            and parsed.port in (None, 443)
            and parsed.username is None
            and parsed.password is None
            and not parsed.fragment
            and (host in REPORT_HOSTS or host.endswith(REPORT_HOST_SUFFIXES))
            and not any(ord(char) <= 32 or char == "\\" for char in value)
        ):
            return value
    except (TypeError, ValueError, AttributeError):
        pass
    error = MarketError("report_host", "Адрес скачивания отчета не входит в список доверенных.")
    error.details["stage"] = "file_host"
    if re.fullmatch(r"[a-z0-9.-]{1,253}", host):
        error.details["hostname"] = host
    raise error


def retry_delay(header, default=5):
    try:
        return max(1, int(header))
    except (TypeError, ValueError):
        try:
            until = parsedate_to_datetime(header)
            return max(
                1,
                ((until if until.tzinfo else until.replace(tzinfo=UTC)) - datetime.now(UTC)).total_seconds(),
            )
        except (TypeError, ValueError, OverflowError):
            return default


def resource_limit(headers):
    limits = {}
    for header, field in (("Limit", "limit"), ("Remaining", "remaining")):
        value = headers.get(f"X-RateLimit-Resource-{header}", "")
        if re.fullmatch(r"[0-9]{1,10}", value):
            limits[field] = int(value)
    until = retry_delay(headers.get("X-RateLimit-Resource-Until"), None)
    if until is not None:
        limits["resource_reset_seconds"] = until
    return limits


def upstream_error(response, method, path, deadline, params, body, generate):
    status = response.status_code
    code = {
        400: "bad_request",
        401: "unauthorized",
        403: "forbidden",
        404: "not_found",
        420: "rate_limit",
        429: "rate_limit",
    }.get(status, "upstream")
    error = MarketError(code, f"Яндекс Маркет вернул HTTP {status}.", status)
    error.details.update(endpoint=f"{method} {path}", stage="generate" if generate else "api_request")
    safe_params = {key: value for key, value in (params or {}).items() if key in {"limit", "format"}}
    if params and "pageToken" in params:
        safe_params["page_token_present"] = True
    fields = {
        "campaignIds",
        "campaignId",
        "businessId",
        "partnerWarehouseId",
        "archived",
        "grouping",
        "dateFrom",
        "dateTo",
        "reportDate",
        "date",
        "month",
        "year",
    }
    error.details["request"] = {
        "query": safe_params,
        "body": {key: value for key, value in (body or {}).items() if key in fields},
    }
    if status in (420, 429):
        limits = resource_limit(response.headers)
        error.details["rate_limit"] = limits
        retry = retry_delay(response.headers.get("Retry-After"), None)
        if retry is not None:
            limits["retry_after_seconds"] = retry
        until = limits.get("resource_reset_seconds")
        if until is not None and limits.get("remaining", 0) == 0:
            limits["retry_after_seconds"] = max(until, retry or 0)
    try:
        data = bytearray()
        for chunk in response.iter_bytes(4096):
            remaining(deadline)
            data.extend(chunk)
            if len(data) > 16384:
                return error
        first = json.loads(data)["errors"][0]
        api_code, message = first["code"], first["message"]
    except (ValueError, TypeError, KeyError, IndexError, RecursionError, httpx.HTTPError):
        return error
    if api_code in (
        "BAD_REQUEST",
        "LIMIT_EXCEEDED",
        "TOO_MANY_REQUESTS",
        "RESOURCE_LIMIT_EXCEEDED",
        "ENHANCE_YOUR_CALM",
        "UNAUTHORIZED",
        "FORBIDDEN",
        "NOT_FOUND",
    ):
        error.details["api_error_code"] = api_code
    if not isinstance(message, str):
        return error
    if status == 400 and (
        match := re.fullmatch(
            r"Parameter limit must be less than or equal to ([0-9]{1,6}) \(rejected value: ([0-9]{1,6})\)",
            message,
        )
    ):
        error.details["api_message"] = message
        error.message = f"Допустимый размер страницы - {match[1]}. Передано {match[2]}."
    if status in (420, 429):
        for pattern, kind, label in (
            (r"active reports|simultaneous reports", "active_reports", "Достигнут лимит активных отчетов."),
            (
                r"parallel requests|concurrent requests",
                "parallel_requests",
                "Достигнут лимит параллельных запросов.",
            ),
            (r"resource limit|rate limit", "resource", "Достигнут лимит частоты запросов."),
        ):
            if re.search(pattern, message, re.IGNORECASE):
                error.details["rate_limit"]["kind"] = kind
                if kind != "resource":
                    if retry is None:
                        limits.pop("retry_after_seconds", None)
                    else:
                        limits["retry_after_seconds"] = retry
                error.details["api_message"] = label
                error.message = label
                break
    return error


def public_report_address(host):
    try:
        addresses = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP)
    except OSError:
        addresses = []
    if not addresses:
        raise MarketError("report_dns", "Не удалось определить сетевой адрес хранилища отчетов.") from None
    candidates = [ip_address(item[4][0]) for item in addresses]
    checked = [getattr(address, "ipv4_mapped", None) or address for address in candidates]
    if any(
        not address.is_global or address.is_multicast or address.is_reserved or address.is_link_local
        for address in checked
    ):
        raise MarketError("report_address", "Хранилище отчетов разрешилось в недопустимый сетевой адрес.")
    return str(candidates[0])


class YandexMarketClient:
    def __init__(self, transport=None, download_transport=None):
        self.http = httpx.Client(transport=transport, trust_env=False, follow_redirects=False)
        self.download_transport = download_transport or httpx.HTTPTransport(
            trust_env=False, limits=httpx.Limits(max_keepalive_connections=0)
        )
        self.resolve_download_host = download_transport is None
        self.lock = Lock()
        self.report_slots = BoundedSemaphore(4)
        self.shared_report_slot = BoundedSemaphore(1)
        self.generation_slots = {}
        self.generation_at = {}
        self.schedule = {}

    def close(self):
        self.http.close()
        self.download_transport.close()

    @contextmanager
    def report_slot(self, source, deadline):
        slot = self.shared_report_slot if source in SHARED_REPORT_QUOTA else self.report_slots
        if not slot.acquire(timeout=remaining(deadline)):
            raise MarketError("timeout", "Не освободилось место для генерации отчета.")
        try:
            yield
        finally:
            slot.release()

    @contextmanager
    def report_generation(self, name, deadline, wait_for_slot):
        with self.lock:
            if name not in self.generation_slots:
                self.generation_slots[name] = Lock()
            slot = self.generation_slots[name]
        if not slot.acquire(timeout=remaining(deadline)):
            raise MarketError("timeout", "Не освободилась очередь генерации отчета.")
        try:
            delay = self.generation_at.get(name, 0) - monotonic()
            if delay > 0:
                wait_for_slot(delay)
            yield
        finally:
            slot.release()

    def defer_generation(self, name, delay):
        self.generation_at[name] = max(self.generation_at.get(name, 0), monotonic() + delay)

    @contextmanager
    def count_responses(self, row):
        token = RESPONSE_STATS.set(row)
        try:
            yield
        finally:
            RESPONSE_STATS.reset(token)

    def generate_slot(self, source, scope, seconds, deadline):
        with self.lock:
            now = monotonic()
            key = (source, scope)
            planned = max(now, self.schedule.get(key, now))
            remaining(deadline)
            if planned >= deadline:
                raise MarketError(
                    "rate_limit", "Следующая генерация разрешена после окончания бюджета времени."
                )
            self.schedule = {k: v for k, v in self.schedule.items() if v > now}
            self.schedule[key] = planned + seconds
        tracked_wait(planned - now, deadline, quota=True)

    def api(self, key, method, path, deadline, *, params=None, body=None, generate=False, raw=False):
        for attempt in range(4):
            status = None
            if path == "/v2/campaigns":
                self.generate_slot(path, 0, 3.6, deadline)
            elif path.endswith(("/offer-mappings", "/offer-cards")):
                self.generate_slot(path, 0, 0.6, deadline)
            elif path.startswith("/v2/businesses/") and path.endswith("/offer-prices"):
                self.generate_slot(path, 0, 60 * int(params["limit"]) / 5000, deadline)
            timeout = min(30, remaining(deadline))
            try:
                telemetry.attempted()
                with self.http.stream(
                    method,
                    API + path,
                    params=params,
                    json=body,
                    timeout=timeout,
                    headers={"Api-Key": key, "Accept": "application/json"},
                ) as response:
                    status = response.status_code
                    telemetry.responded(status)
                    if (stats := RESPONSE_STATS.get()) is not None:
                        stats["http_responses"] += 1
                    if status in (420, 429) and not generate and attempt < 3:
                        error = upstream_error(response, method, path, deadline, params, body, generate)
                        delay = error.details["rate_limit"].get("retry_after_seconds", 5)
                    elif status >= 500 and not generate and attempt < 3:
                        delay = 2**attempt
                    elif status != 200:
                        raise upstream_error(response, method, path, deadline, params, body, generate)
                    else:
                        if generate:
                            limits = resource_limit(response.headers)
                            if limits.get("remaining") == 0 and "resource_reset_seconds" in limits:
                                self.defer_generation(path, limits["resource_reset_seconds"])
                        data = bytearray()
                        for chunk in response.iter_bytes(65536):
                            remaining(deadline)
                            data.extend(chunk)
                            if len(data) > MAX_RESPONSE:
                                raise MarketError("response_size", "Страница API превышает защитный предел.")
                        try:
                            value = json.loads(
                                data.decode("utf-8"),
                                parse_float=Decimal,
                                parse_constant=finite_json,
                                object_pairs_hook=object_fields,
                            )
                        except (UnicodeError, ValueError, RecursionError):
                            raise MarketError("schema", "Ответ API не удалось прочитать.", status) from None
                        if not isinstance(value, dict) or value.get("status", "OK") != "OK":
                            api_status = (
                                "ERROR"
                                if isinstance(value, dict) and value.get("status") == "ERROR"
                                else "UNKNOWN"
                            )
                            error = MarketError(
                                "api_status", f"{method} {path} - API вернул статус {api_status}.", status
                            )
                            error.details.update(
                                endpoint=f"{method} {path}", stage="parse", api_status=api_status
                            )
                            raise error
                        return (value, bytes(data)) if raw else value
            except httpx.HTTPError:
                if generate or attempt == 3:
                    raise MarketError(
                        "generation_uncertain" if generate else "transport",
                        "Нет подтверждения генерации отчета." if generate else "Яндекс Маркет не ответил.",
                    ) from None
                delay = 2**attempt
            tracked_wait(delay, deadline, quota=status in (420, 429))
        raise AssertionError("unreachable")

    def report_chunks(self, url, deadline):
        for _ in range(4):
            address = approved_report_url(url)
            timeout = min(30, remaining(deadline))
            try:
                target = httpx.URL(address)
                headers = {
                    "Accept": "application/zip, application/octet-stream",
                    "Accept-Encoding": "identity",
                }
                extensions = {"timeout": httpx.Timeout(timeout).as_dict()}
                if self.resolve_download_host:
                    host = target.host
                    # Pin the checked address, while TLS and signed HTTP Host use the original name.
                    target = target.copy_with(host=public_report_address(host))
                    headers["Host"] = host
                    extensions["sni_hostname"] = host
                request = httpx.Request("GET", target, headers=headers, extensions=extensions)
                telemetry.attempted()
                with closing(self.download_transport.handle_request(request)) as response:
                    telemetry.responded(response.status_code)
                    if response.status_code in (301, 302, 303, 307, 308):
                        location = response.headers.get("Location")
                        if not location:
                            raise MarketError(
                                "report_redirect", "Файловый сервер не указал адрес перенаправления."
                            )
                        url = urljoin(address, location)
                        continue
                    if response.status_code != 200:
                        raise MarketError(
                            "download_http", "Не удалось скачать файл отчета.", response.status_code
                        )
                    if response.headers.get("Content-Encoding", "identity").lower() != "identity":
                        raise MarketError("download_format", "Неожиданный способ кодирования файла отчета.")
                    chunks = (
                        response.iter_bytes(65536)
                        if response.is_stream_consumed
                        else response.iter_raw(65536)
                    )
                    for chunk in chunks:
                        remaining(deadline)
                        yield chunk
                    return
            except (httpx.HTTPError, httpx.StreamError, OSError, ValueError):
                raise MarketError("download_transport", "Загрузка отчета прервалась.") from None
        raise MarketError("report_redirect", "Слишком много перенаправлений при скачивании отчета.")
