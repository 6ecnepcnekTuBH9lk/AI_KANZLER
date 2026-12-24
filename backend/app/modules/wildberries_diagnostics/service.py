import json
from datetime import date
from hashlib import sha256
from pathlib import Path

from app.core import telemetry
from app.modules.wildberries_diagnostics.storage import ExportStorage, storage_error
from app.shared.marketplaces.control import control_budget
from app.shared.marketplaces.wildberries.client import (
    CONNECT_TIMEOUT_SECONDS,
    HOSTS,
    MAX_ATTEMPTS,
    MAX_RATE_WAIT_SECONDS,
    REQUEST_TIMEOUT_SECONDS,
    WildberriesError,
)
from app.shared.marketplaces.wildberries.limits import ExportLimits, mib_text
from app.shared.marketplaces.wildberries.sources import (
    DATED,
    FINANCE_PAGE_SIZE,
    LABELS,
    STATISTICS,
    TRIAL_PAGE_SIZE,
    pages,
    statistics_days,
    statistics_history_floor,
)
from app.shared.models import now

MAX_PREVIEW_CHARS = 12000
STATISTICS_DAY_SECONDS = MAX_ATTEMPTS * (
    MAX_RATE_WAIT_SECONDS + CONNECT_TIMEOUT_SECONDS + REQUEST_TIMEOUT_SECONDS
)


def run_with_credentials(client, resolve_token, files, options, directory, progress, sessions, *, storage):
    parameters = {key: value for key, value in options.items() if key != "_wb_revision"}
    with client.using_token(resolve_token()):
        return run(client, files, parameters, directory, progress, sessions, storage=storage)


def discard(path):
    try:
        path.unlink(missing_ok=True)
    except OSError:
        # The temporary file stays in the job directory for history cleanup.
        pass


def write_json(path, payload):
    temporary = path.with_suffix(".tmp")
    try:
        with temporary.open("x", encoding="utf-8") as stream:
            json.dump(payload, stream, ensure_ascii=False)
        temporary.replace(path)
    finally:
        discard(temporary)


def write_all(stream, data):
    if stream.write(data) != len(data):
        raise OSError("Incomplete file write")


def write_page(stream, folder, budget, parts):
    checkpoint = stream.tell()
    extra = sum(map(len, parts))
    # Account for the opening and closing brackets exactly once for this source.
    with budget.add_page(folder, checkpoint + extra + 2, extra + (3 if checkpoint == 1 else 0)):
        try:
            for part in parts:
                write_all(stream, part)
        except OSError as error:
            try:
                stream.seek(checkpoint)
                stream.truncate()
            except OSError:
                raise WildberriesError(
                    "json_finalize", message="Не удалось восстановить JSON после ошибки записи страницы."
                ) from None
            raise storage_error(
                error, "file_write", "Не удалось записать страницу выгрузки на диск."
            ) from None


def preview_record(row, remaining):
    pieces = []
    for part in json.JSONEncoder(ensure_ascii=False, indent=2, default=str).iterencode(row):
        remaining -= len(part)
        if remaining < 0:
            return None
        pieces.append(part)
    return "".join(pieces)


def check_connection(client, progress):
    checked = {}
    deadline = client.limiter.clock() + 90
    for index, category in enumerate(HOSTS):
        percent = index * 100 // len(HOSTS)
        progress(percent, "Проверка подключения к Wildberries")
        try:
            code = client.ping(
                category, deadline, lambda percent=percent: progress(percent, "Ожидание лимита API")
            )
        except WildberriesError as error:
            checked[category] = error.diagnostic()
        else:
            checked[category] = {
                "code": "connected",
                "message": "Подключение подтверждено.",
                "http_status": code,
            }
        checked[category]["checked_at"] = now().isoformat()
    count = sum(item["code"] == "connected" for item in checked.values())
    outcome = "complete" if count == len(checked) else "partial" if count else "failed"
    return {
        "kind": "connection",
        "title": "Проверка подключения Wildberries",
        "categories": checked,
        "outcome": outcome,
        "message": f"Подключение подтверждено для {count} из {len(checked)} категорий.",
    }


def fail_source(summary, error, requested, source_budget):
    diagnostic = error.diagnostic()
    if error.code == "time_limit":
        diagnostic["message"] = f"{error} Бюджет источника: {source_budget / 60:g} мин."
        diagnostic["limit_seconds"] = source_budget
    summary.update(
        diagnostic=diagnostic, completeness="incomplete", status="partial" if summary["pages"] else "failed"
    )
    if days := summary.get("days"):
        pending = requested[len(days["processed"]) :]
        if pending and error.code != "date_out_of_history":
            days["failed"].append({"date": pending.pop(0).isoformat(), "diagnostic": diagnostic})
        floor = statistics_history_floor()
        days["outside_history"] = [day.isoformat() for day in pending if day < floor]
        days["not_processed"] = [day.isoformat() for day in pending if day >= floor]


def collect_source(client, source, options, folder, update, other_budget, budget):
    trial = options["mode"] == "trial"
    start, end = (date.fromisoformat(options[key]) if options.get(key) else None for key in ("start", "end"))
    requested = statistics_days(start, end, trial) if source in STATISTICS else []
    limits = budget.storage.limits
    source_budget = min(13 * 60, max(0, other_budget))
    if requested:
        source_budget = len(requested) * STATISTICS_DAY_SECONDS
    elif source == "finance":
        source_budget = STATISTICS_DAY_SECONDS if trial else limits.finance_seconds
    deadline = client.limiter.clock() + control_budget(options, source_budget)
    applied_start = requested[0] if requested else start
    summary = {
        "source": source,
        "period": {"start": applied_start.isoformat(), "end": end.isoformat()} if source in DATED else None,
        "records": 0,
        "pages": 0,
        "completeness": "incomplete",
        "status": "failed",
        "download": False,
        "started_at": now().isoformat(),
    }
    if requested:
        summary["days"] = {
            "total": len(requested),
            "processed": [],
            "empty": [],
            "failed": [],
            "not_processed": [],
            "outside_history": [],
        }
    days = summary.get("days")
    if source == "finance":
        summary["pagination"] = {
            "initial_limit": TRIAL_PAGE_SIZE if trial else FINANCE_PAGE_SIZE,
            "used_limits": [],
            "adjustments": [],
            "last_rrd_id": None,
            "terminal_http_status": None,
        }
    pagination = summary.get("pagination")
    update(summary, False)

    output = folder / f"{source}.json"
    temporary = output.with_suffix(".tmp")
    preview = []
    preview_chars = 0
    digest = sha256(b"[")
    chunks = pages(
        client,
        source,
        start,
        end,
        trial,
        options.get("finance_period", "weekly"),
        deadline,
        lambda: update(summary, True),
        finance_limit=limits.finance_pages,
        on_resize=pagination["adjustments"].append if pagination else None,
    )
    stage = "file_write"
    try:
        with temporary.open("xb", buffering=0) as stream:
            write_all(stream, b"[")
            try:
                while True:
                    page = next(chunks)
                    header = json.dumps(
                        {
                            "parameters": page.parameters,
                            "http_status": page.response.status,
                            "received_at": now().isoformat(),
                        },
                        ensure_ascii=False,
                    ).encode()[:-1]
                    prefix = (b",\n" if summary["pages"] else b"\n") + header + b', "response": '
                    parts = (prefix, page.response.raw, b"}")
                    write_page(stream, folder, budget, parts)
                    for part in parts:
                        digest.update(part)
                    del part, parts
                    summary["pages"] += 1
                    summary["records"] += len(page.records)
                    telemetry.counters(records=summary["records"], pages=None if source in STATISTICS else summary["pages"])
                    summary["bytes"] = stream.tell() + 2
                    if pagination is not None:
                        limit = page.parameters["limit"]
                        if limit not in pagination["used_limits"]:
                            pagination["used_limits"].append(limit)
                        if page.last_rrd_id is not None:
                            pagination["last_rrd_id"] = page.last_rrd_id
                        if page.response.status == 204:
                            pagination["terminal_http_status"] = 204
                    if days and page.day_complete:
                        day = page.parameters["dateFrom"]
                        days["processed"].append(day)
                        if not page.records:
                            days["empty"].append(day)
                    for row in page.records[: 5 - len(preview)]:
                        sample = preview_record(row, MAX_PREVIEW_CHARS - preview_chars)
                        if sample:
                            preview.append(sample)
                            preview_chars += len(sample)
                    # Drop the last record and page before reading the next HTTP response.
                    row = None
                    del page
                    update(summary, False)
            except StopIteration as end_of_pages:
                summary["completeness"] = end_of_pages.value
                summary["status"] = "ok" if summary["records"] else "empty"
            except WildberriesError as error:
                fail_source(summary, error, requested, source_budget)
            except OSError as error:
                fail_source(
                    summary,
                    storage_error(error, "file_write", "Не удалось записать страницу выгрузки на диск."),
                    requested,
                    source_budget,
                )
            if summary["pages"] and summary.get("diagnostic", {}).get("code") != "json_finalize":
                stage = "json_finalize"
                write_all(stream, b"\n]")
                digest.update(b"\n]")
        if stage == "json_finalize":
            try:
                temporary.replace(output)
            except OSError as error:
                # The file is already complete and closed. Preserve it under its temporary name.
                summary["staged"] = True
                fail_source(
                    summary,
                    storage_error(error, "json_finalize", "Не удалось опубликовать итоговый JSON источника."),
                    requested,
                    source_budget,
                )
            summary.update(download=True, sha256=digest.hexdigest())
            try:
                write_json(folder / f"{source}.preview.json", preview)
            except OSError as error:
                summary["preview_diagnostic"] = storage_error(
                    error, "file_write", "Не удалось сохранить файл предпросмотра."
                ).diagnostic()
    except OSError as error:
        message = (
            "Не удалось сформировать итоговый JSON источника."
            if stage == "json_finalize"
            else "Не удалось открыть файл источника для записи."
        )
        fail_source(summary, storage_error(error, stage, message), requested, source_budget)
    finally:
        chunks.close()
        if not summary.get("staged"):
            discard(temporary)
    if not summary["download"]:
        summary.pop("bytes", None)
        if summary["pages"]:
            summary["status"] = "failed"
    summary["received_at"] = now().isoformat()
    return summary


def run(client, _files, options, directory: Path, progress, _sessions, *, storage=None):
    if options["kind"] == "connection":
        return check_connection(client, progress), {}, None, None, []
    if storage is None:
        storage = ExportStorage(ExportLimits())
    sources = options["sources"]
    summaries = []
    result = {
        "kind": "download",
        "title": "Получение данных Wildberries",
        "parameters": options,
        "sources": summaries,
    }
    try:
        directory.mkdir(mode=0o700, parents=True)
    except OSError as error:
        diagnostic = storage_error(error, "file_write", "Не удалось создать каталог выгрузки.").diagnostic()
        result.update(outcome="failed", message=diagnostic["message"], diagnostic=diagnostic)
        return result, {}, None, None, []

    other_budget = 30 * 60
    with storage.operation() as budget:
        for index, source in enumerate(sources):

            def update(summary, waiting, source=source, index=index):
                message = f"{LABELS[source]} ({index + 1}/{len(sources)})."
                source_percent = 0
                if days := summary.get("days"):
                    processed = len(days["processed"])
                    message += f" Обработано {processed} из {days['total']} дней."
                    source_percent = processed * 100 // days["total"]
                else:
                    message += f" Страниц: {summary['pages']}."
                message += f" Записей: {summary['records']}."
                if summary.get("bytes"):
                    message += f" Сохранено: {mib_text(summary['bytes'])}."
                if waiting:
                    message += " Ожидание лимита API."
                percent = (
                    0 if "finance" in sources else min(99, (index * 100 + source_percent) // len(sources))
                )
                progress(percent, message)

            started = client.limiter.clock()
            source_options = {**options, **options.get("source_periods", {}).get(source, {})}
            summaries.append(
                collect_source(client, source, source_options, directory, update, other_budget, budget)
            )
            if source not in STATISTICS and source != "finance":
                other_budget -= client.limiter.clock() - started
        if all(item["status"] == "failed" for item in summaries):
            outcome, message = "failed", "Получить данные Wildberries не удалось."
        elif any(item["status"] in {"partial", "failed"} for item in summaries):
            outcome, message = "partial", "Данные Wildberries получены частично."
        elif options["mode"] == "trial":
            outcome, message = "trial", "Пробное получение данных завершено."
        else:
            outcome, message = "complete", "Получение данных завершено."
        result.update(outcome=outcome, message=message)
        from app.core.telemetry import attach

        attach(result, options)
        manifest = directory / "manifest.json"
        try:
            write_json(manifest, result)
        except OSError as error:
            diagnostic = storage_error(
                error, "json_finalize", "Не удалось сформировать манифест выгрузки."
            ).diagnostic()
            result.update(
                outcome="partial" if any(item["download"] for item in summaries) else "failed",
                message=diagnostic["message"],
                diagnostic=diagnostic,
            )
            return result, {}, None, None, []
    return result, {}, manifest, manifest.name, []
