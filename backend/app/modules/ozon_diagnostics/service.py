import json
import re
from collections import Counter
from datetime import date, datetime, timedelta
from hashlib import sha256

from app.modules.wildberries_diagnostics.service import (
    discard,
    preview_record,
    write_all,
    write_json,
    write_page,
)
from app.modules.wildberries_diagnostics.storage import storage_error
from app.shared.marketplaces.ozon.client import METHODS, OzonError, deadline_error
from app.shared.marketplaces.ozon.sources import (
    ANALYTICS_DIMENSIONS,
    DATED,
    LABELS,
    METHOD_GROUPS,
    METRICS,
    UNREQUESTED_METRICS,
    field,
    incomplete,
    method_paths,
    pages,
    schema_error,
)
from app.shared.marketplaces.wildberries.client import WildberriesError
from app.shared.marketplaces.wildberries.limits import mib_text
from app.shared.models import now

CHECK_LABELS = {
    "authorization": "Общая авторизация",
    "products": "Товары",
    "prices": LABELS["prices"],
    "stocks": "Остатки",
    "fbo": LABELS["fbo"],
    "fbs": LABELS["fbs"],
    "returns": LABELS["returns"],
    "finance": "Финансы",
    "analytics": "Аналитика",
}
DISPLAY_METHODS = {**METHOD_GROUPS, "stocks": ("stocks", "stocks_ozon", "stocks_seller")}
SAFE_ROLE = re.compile(r"[\w .&+/-]{1,80}")
PREVIEW_FIELDS = {
    "product_id",
    "offer_id",
    "sku",
    "id",
    "price",
    "old_price",
    "currency_code",
    "status",
    "present",
    "reserved",
    "quantity",
    "accrual_id",
    "accrued_category",
    "type_id",
    "delivery_schema",
    "warehouse_id",
    "created_at",
    "accrual_date",
}
MAX_PREVIEW_CHARS = 10000
MAX_SAVED_PAGES = 25000


def mark(code, message, status=None):
    return {"code": code, "message": message, "http_status": status, "checked_at": now().isoformat()}


def connection(client, credentials, progress):
    categories = {key: mark("unverified", "Доступ не проверен.") for key in CHECK_LABELS}
    result = {
        "kind": "connection",
        "title": "Проверка подключения Ozon",
        "categories": categories,
        "roles": [],
        "expires_at": None,
        "outcome": "failed",
        "key_state": "unknown",
    }
    deadline = client.limiter.clock() + 90
    progress(5, "Проверка ролей ключа Ozon")
    try:
        response = client.read(
            credentials, "roles", {}, deadline, lambda: progress(5, "Ожидание лимита Ozon"), lambda _: None
        )
        role_rows = field(response.body, "roles", list)
        names, granted, access_known = set(), set(), bool(role_rows)
        for role in role_rows:
            if not isinstance(role, dict):
                raise schema_error()
            name = field(role, "name", str)
            if (
                SAFE_ROLE.fullmatch(name)
                and credentials.api_key not in name
                and credentials.client_id != name
            ):
                names.add(name)
            methods = role.get("methods")
            if isinstance(methods, list) and all(isinstance(method, str) for method in methods):
                granted.update(methods)
            else:
                access_known = False
        expiration = response.body.get("expires_at")
        if isinstance(expiration, str):
            try:
                instant = datetime.fromisoformat(expiration)
                if instant.tzinfo is not None:
                    result["expires_at"] = instant.isoformat()
                    delta = instant - now()
                    result["key_state"] = (
                        "expired"
                        if delta <= timedelta()
                        else "expiring"
                        if delta <= timedelta(days=7)
                        else "active"
                    )
            except ValueError:
                pass
        result["roles"] = sorted(names)
        categories["authorization"] = mark("connected", "Реквизиты подтверждены.", 200)
        if access_known:
            for key, methods in DISPLAY_METHODS.items():
                paths = {METHODS[method] for method in methods}
                found = granted & paths
                if found == paths:
                    categories[key] = mark("declared", "Право заявлено в ролях ключа.")
                elif found:
                    categories[key] = mark(
                        "partly_declared", f"Право заявлено для {len(found)} из {len(paths)} методов."
                    )
                else:
                    categories[key] = mark("missing_permission", "В ролях ключа право не найдено.")
        result.update(outcome="complete", message="Реквизиты подтверждены. Проверены роли ключа Ozon.")
    except OzonError as error:
        categories["authorization"] = {**error.diagnostic(), "checked_at": now().isoformat()}
        result["message"] = str(error)
    return result


def preview_rows(page):
    for record in page.records:
        selected = {
            key: value
            for key, value in record.items()
            if key in PREVIEW_FIELDS and isinstance(value, (str, int, type(None)))
        }
        if page.method == "analytics":
            selected["metrics"] = record["metrics"]
            selected["measurements"] = len(record.get("dimensions", []))
        if selected:
            yield selected


def period_for(source, options):
    if source not in DATED:
        return None
    return {
        "start": options["end"] if options["mode"] == "trial" and source != "analytics" else options["start"],
        "end": options["end"],
    }


def budget_seconds(source, period, limits, seller_seconds, analytics_seconds):
    if source == "stocks_seller":
        return seller_seconds
    if period is None:
        return 18 * 60
    days = (date.fromisoformat(period["end"]) - date.fromisoformat(period["start"])).days + 1
    if source == "finance":
        return min(limits.finance_seconds, 180 + days * 90)
    if source == "analytics":
        return analytics_seconds
    return min(3 * 3600, 180 + days * 45)


def window_for(params):
    filters = params.get("filter", {})
    if "since" in filters:
        return (filters["since"], filters["to"])
    if "logistic_return_date" in filters:
        dates = filters["logistic_return_date"]
        return (dates["time_from"], dates["time_to"])
    if "date" in params:
        return (params["date"], params["date"])
    if "date_from" in params:
        return (params["date_from"], params["date_to"])
    return None


def collect(client, credentials, source, options, folder, budget, update, source_seconds):
    trial = options["mode"] == "trial"
    period = period_for(source, options)
    attempts, counts, records_by_method = Counter(), Counter(), Counter()
    saved_windows = set()
    fingerprints = set()
    resize_counts = Counter()
    statuses = Counter()
    summary = {
        "source": source,
        "period": period,
        "methods": method_paths(source),
        "records": 0,
        "pages": 0,
        "saved_responses": 0,
        "saved_windows": [],
        "processed_windows": [],
        "counts_by_method": counts,
        "records_by_method": records_by_method,
        "http_attempts": attempts,
        "http_statuses": statuses,
        "page_reductions": resize_counts,
        "status": "failed",
        "completeness": "incomplete",
        "download": False,
        "started_at": now().isoformat(),
        "pagination_details": "parameters каждого сохраненного ответа",
        "period_kind": "moscow_to_utc"
        if source in {"fbo", "fbs", "returns"}
        else "api_date"
        if period
        else "snapshot",
    }
    if source == "analytics":
        summary["metrics"] = {
            "requested": list(METRICS),
            "units": METRICS,
            "dimensions": list(ANALYTICS_DIMENSIONS),
            "confirmed": [],
            "not_requested": UNREQUESTED_METRICS,
        }
    source_budget = budget_seconds(source, period, budget.storage.limits, *source_seconds)
    summary["budget_seconds"] = source_budget
    deadline = client.limiter.clock() + source_budget
    terminal_windows = set()
    last_request = {}
    if source in {"stocks_ozon", "stocks_seller"}:
        summary["completed_batches"] = 0

    def read(method, params):
        path = METHODS[method]
        last_request.clear()
        last_request.update(
            method=path,
            **{key: params[key] for key in ("limit", "offset") if key in params},
        )
        identifiers = params.get("sku", params.get("skus", params.get("product_id")))
        if identifiers is not None:
            last_request["identifier_count"] = len(identifiers)
        if window := window_for(params):
            last_request["window"] = {"start": window[0], "end": window[1]}
        return client.read(
            credentials,
            method,
            params,
            deadline,
            lambda: update(summary, True),
            lambda key: attempts.update([METHODS[key]]),
            on_status=lambda status: statuses.update([f"{path} HTTP {status}"]),
        )

    def resize(method, original, reduced):
        resize_counts[f"{METHODS[method]} {original} → {reduced}"] += 1

    def fail(error):
        summary.update(
            diagnostic={**error.diagnostic(), "request": last_request.copy()},
            status="partial" if summary["saved_responses"] else "failed",
            completeness="incomplete",
            termination=error.code,
        )

    stream_pages = pages(read, source, options, resize, budget.storage.limits.finance_pages)
    output = folder / f"{source}.json"
    temporary = output.with_suffix(".tmp")
    preview, preview_chars = [], 0
    digest = sha256(b"[")
    try:
        with temporary.open("xb", buffering=0) as stream:
            write_all(stream, b"[")
            try:
                for page in stream_pages:
                    if summary["saved_responses"] >= MAX_SAVED_PAGES:
                        raise incomplete("Достигнут защитный лимит сохраненных ответов источника.")
                    method = METHODS[page.method]
                    if page.records:
                        signature = sha256()
                        for row in page.records:
                            signature.update(repr(row).encode())
                            signature.update(b"\n")
                        fingerprint = (method, signature.digest())
                        if fingerprint in fingerprints:
                            raise incomplete("Ozon повторно вернул уже сохраненную страницу данных.")
                        fingerprints.add(fingerprint)
                    header = json.dumps(
                        {
                            "method": method,
                            "parameters": page.params,
                            "http_status": page.response.status,
                            "received_at": now().isoformat(),
                            "records": len(page.records),
                            "primary": page.primary,
                            "terminal": page.terminal,
                        },
                        ensure_ascii=False,
                    ).encode()[:-1]
                    prefix = (b",\n" if summary["saved_responses"] else b"\n") + header + b', "response": '
                    parts = (prefix, page.response.raw, b"}")
                    write_page(stream, folder, budget, parts)
                    for part in parts:
                        digest.update(part)
                    summary["saved_responses"] += 1
                    counts[method] += 1
                    records_by_method[method] += len(page.records)
                    if page.primary and page.records:
                        summary["pages"] += 1
                        summary["records"] += len(page.records)
                        if source == "analytics":
                            summary["metrics"]["confirmed"] = list(METRICS)
                    if page.primary and page.terminal and "completed_batches" in summary:
                        summary["completed_batches"] += 1
                    if window := window_for(page.params):
                        saved_windows.add(window)
                        if page.terminal:
                            terminal_windows.add(window)
                    summary["bytes"] = stream.tell() + 2
                    if page.primary and len(preview) < 5:
                        for row in preview_rows(page):
                            sample = preview_record(row, MAX_PREVIEW_CHARS - preview_chars)
                            if sample:
                                preview.append(sample)
                                preview_chars += len(sample)
                            if len(preview) == 5:
                                break
                    del page, parts, part
                    update(summary, False)
            except (OzonError, WildberriesError) as error:
                if error.code == "json_finalize":
                    raise
                fail(error)
            else:
                summary.update(
                    status="ok" if summary["records"] else "empty",
                    completeness="trial" if trial else "complete",
                    termination="trial_sample" if trial else "end_of_source",
                )
            if not summary["saved_responses"]:
                return summary
            write_all(stream, b"\n]")
            digest.update(b"\n]")
        try:
            temporary.replace(output)
        except OSError as error:
            summary["staged"] = True
            fail(
                storage_error(
                    error, "json_finalize", "JSON сохранен, публикация под итоговым именем не удалась."
                )
            )
        summary.update(download=True, sha256=digest.hexdigest())
        try:
            write_json(folder / f"{source}.preview.json", preview)
        except OSError as error:
            summary["preview_diagnostic"] = storage_error(
                error, "file_write", "Не удалось сохранить предпросмотр."
            ).diagnostic()
    except WildberriesError as error:
        fail(error)
    except OSError as error:
        fail(storage_error(error, "file_write", "Не удалось сохранить JSON источника."))
    finally:
        stream_pages.close()
        if not summary.get("staged"):
            discard(temporary)
        if not summary["download"]:
            summary.pop("bytes", None)
            summary["status"] = "failed"
        for key, windows in (("processed_windows", terminal_windows), ("saved_windows", saved_windows)):
            summary[key] = [{"start": start, "end": end} for start, end in sorted(windows)]
        summary["received_at"] = now().isoformat()
    return summary


def run(
    client,
    credentials,
    _files,
    options,
    directory,
    progress,
    _sessions,
    *,
    storage,
    seller_seconds=240 * 60,
    analytics_seconds=120 * 60,
):
    if options["kind"] == "connection":
        return connection(client, credentials, progress), {}, None, None, []
    options = {key: value for key, value in options.items() if not key.startswith("_")}
    result = {
        "kind": "download",
        "title": "Получение данных Ozon",
        "marketplace": "ozon",
        "operation_id": directory.name,
        "account_ref": credentials.account_ref,
        "format_version": 1,
        "started_at": now().isoformat(),
        "parameters": options,
        "sources": [],
    }
    try:
        directory.mkdir(mode=0o700, parents=True)
    except OSError as error:
        diagnostic = storage_error(error, "file_write", "Не удалось создать каталог выгрузки.").diagnostic()
        result.update(outcome="failed", message=diagnostic["message"], diagnostic=diagnostic)
        return result, {}, None, None, []
    with storage.operation() as budget:
        source_seconds = (seller_seconds, analytics_seconds)
        for index, source in enumerate(options["sources"], 1):

            def update(row, waiting, source=source, index=index):
                message = f"{LABELS[source]} ({index}/{len(options['sources'])}). Записей: {row['records']}."
                if row["saved_responses"]:
                    message += (
                        f" Страниц с данными: {row['pages']}. Ответов: {row['saved_responses']}."
                        f" Сохранено: {mib_text(row['bytes'])}."
                    )
                if "completed_batches" in row:
                    message += f" Завершено пакетов: {row['completed_batches']}."
                if waiting:
                    message += " Ожидание лимита Ozon."
                progress(0, message)

            progress(0, f"{LABELS[source]} ({index}/{len(options['sources'])}).")
            if source == "finance":
                lock = client.limiter.finance_lock(credentials.account_ref)
                if not lock.acquire(timeout=90):
                    error = deadline_error().diagnostic()
                    result["sources"].append(
                        {
                            "source": source,
                            "status": "failed",
                            "completeness": "incomplete",
                            "diagnostic": error,
                            "period": period_for(source, options),
                            "records": 0,
                            "pages": 0,
                            "download": False,
                            "received_at": now().isoformat(),
                        }
                    )
                    continue
                try:
                    row = collect(
                        client, credentials, source, options, directory, budget, update, source_seconds
                    )
                finally:
                    lock.release()
            else:
                row = collect(client, credentials, source, options, directory, budget, update, source_seconds)
            result["sources"].append(row)
        statuses = {row["status"] for row in result["sources"]}
        if statuses == {"failed"}:
            outcome, message = "failed", "Получить данные Ozon не удалось."
        elif statuses & {"failed", "partial"}:
            outcome, message = "partial", "Данные Ozon получены частично."
        elif options["mode"] == "trial":
            outcome, message = "trial", "Пробное получение данных Ozon завершено."
        else:
            outcome, message = "complete", "Получение данных Ozon завершено."
        result.update(outcome=outcome, message=message, received_at=now().isoformat())
        manifest = directory / "manifest.json"
        try:
            write_json(manifest, result)
        except OSError as error:
            diagnostic = storage_error(error, "json_finalize", "Не удалось сохранить манифест.").diagnostic()
            result.update(
                outcome="partial" if any(row["download"] for row in result["sources"]) else "failed",
                message=diagnostic["message"],
                diagnostic=diagnostic,
            )
            return result, {}, None, None, []
    return result, {}, manifest, manifest.name, []
