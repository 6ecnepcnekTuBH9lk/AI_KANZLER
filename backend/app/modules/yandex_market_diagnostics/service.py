import json
import re
from datetime import date
from hashlib import sha256
from time import monotonic

from app.core import telemetry
from app.modules.wildberries_diagnostics.storage import storage_error
from app.shared.marketplaces.control import control_budget
from app.shared.marketplaces.wildberries.client import WildberriesError
from app.shared.marketplaces.yandex_market.archive import extract_verified, inspect_zip
from app.shared.marketplaces.yandex_market.client import MarketError, wait
from app.shared.marketplaces.yandex_market.sources import (
    BUSINESS_CATALOG,
    LABELS,
    REPORTS,
    applicable,
    businesses,
    period_for,
    report_requests,
)
from app.shared.models import now

from .api_data import batches, check_connection, object_value

REPORT_ID = re.compile(r"[A-Za-z0-9_-]{1,128}\Z")
SPLITTABLE = {"orders_report", "returns", "services", "movement"}
GENERATION_RETRIES = 2
SAFE_FIELDS = (
    "id",
    "offerId",
    "shopSku",
    "marketSku",
    "campaignId",
    "orderId",
    "programType",
    "status",
    "creationDate",
    "updatedAt",
    "archived",
    "partnerWarehouseId",
    "warehouseId",
)


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def atomic_json(path, value):
    temporary = path.with_name(path.name + ".tmp")
    content = encode(value)
    try:
        temporary.write_bytes(content)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
    return {"filename": path.name, "bytes": len(content), "sha256": sha256(content).hexdigest()}


def safe_preview(rows):
    for row in rows:
        if isinstance(row.get("offer"), dict):
            row = row["offer"]
        preview = {
            name: row[name][:160] if isinstance(row[name], str) else row[name]
            for name in SAFE_FIELDS
            if name in row and isinstance(row[name], (str, int, float, bool))
        }
        if preview:
            yield preview


def write_pages(client, key, source, shops, options, folder, budget, row, deadline, progress, *, known_shops):
    temporary = folder / f"{source}.json.tmp"
    preview, digest = [], sha256()
    try:
        with temporary.open("wb") as stream:
            stream.write(b"[")
            digest.update(b"[")
            for context, page, original in batches(
                client, key, source, shops, options, deadline, known_shops=known_shops
            ):
                try:
                    block = (
                        (b",\n" if row["pages"] else b"\n")
                        + b'{"scope":'
                        + encode(context)
                        + b',"response":'
                        + original
                        + b"}"
                    )
                    with budget.add_page(
                        folder, row["bytes"] + len(block) + 3, len(block) + (3 if not row["pages"] else 0)
                    ):
                        before = stream.tell()
                        try:
                            stream.write(block)
                            stream.flush()
                        except OSError:
                            stream.seek(before)
                            stream.truncate()
                            raise
                    digest.update(block)
                    row["bytes"] += len(block)
                    if context.get("type") in {"content_status", "promos"}:
                        row["auxiliary_records"] = row.get("auxiliary_records", 0) + len(page)
                    else:
                        row["records"] += len(page)
                    row["pages"] += 1
                    telemetry.counters(records=row["records"], pages=row["pages"])
                    if context not in row["scopes"]:
                        row["scopes"].append(context)
                    for item in safe_preview(page):
                        if len(preview) == 5:
                            break
                        preview.append(item)
                    progress(
                        f"Сохранено страниц: {row['pages']}, записей: {row['records']}, байт: {row['bytes']}."
                    )
                except UnicodeError:
                    raise MarketError("schema", "JSON содержит недопустимые символы.") from None
            row["ended"] = True
    except (MarketError, WildberriesError, OSError) as error:
        row["diagnostic"] = diagnostic(error)
    try:
        if row["pages"]:
            with temporary.open("ab") as stream:
                stream.write(b"\n]")
            digest.update(b"\n]")
            temporary.replace(folder / f"{source}.json")
            row.update(download=True, bytes=row["bytes"] + 3, sha256=digest.hexdigest())
            row["files"] = [{"filename": f"{source}.json", "bytes": row["bytes"], "sha256": row["sha256"]}]
            row["files"].append(atomic_json(folder / f"{source}.preview.json", preview))
    finally:
        temporary.unlink(missing_ok=True)


def diagnostic(error):
    if isinstance(error, OSError):
        error = storage_error(error, "file_write", "Не удалось сохранить файл выгрузки.")
    return error.diagnostic()


def poll(client, key, report_id, deadline, progress, report):
    while True:
        result = object_value(client.api(key, "GET", f"/v2/reports/info/{report_id}", deadline), "result")
        status, substatus = result.get("status"), result.get("subStatus")
        report["generation_status"] = (
            status if status in ("PENDING", "PROCESSING", "DONE", "FAILED") else "UNKNOWN"
        )
        report["generation_substatus"] = (
            substatus if substatus in ("NO_DATA", "TOO_LARGE", "RESOURCE_NOT_FOUND") else None
        )
        if status in ("PENDING", "PROCESSING"):
            progress("Отчет формируется.")
            wait(5, deadline)
        elif status in ("DONE", "FAILED"):
            if substatus == "NO_DATA":
                return None
            if substatus == "TOO_LARGE":
                raise MarketError("report_too_large", "Маркет сообщил, что отчет слишком большой.")
            if substatus == "RESOURCE_NOT_FOUND":
                raise MarketError("report_not_found", "Маркет не нашел ресурс для отчета.")
            if status == "DONE" and isinstance(result.get("file"), str) and result["file"]:
                return result["file"]
            if status == "DONE":
                raise MarketError("report_missing_file", "Маркет завершил генерацию без ссылки на файл.", 200)
            raise MarketError("report_failed", "Маркет не сформировал доступный для скачивания отчет.")
        else:
            raise MarketError("report_schema", "API вернул неизвестное состояние отчета.")


def save_report(client, url, folder, filename, budget, row, deadline, progress, *, source):
    digest, size = sha256(), 0
    temporary = folder / (filename + ".tmp")
    try:
        with temporary.open("wb") as stream:
            for chunk in client.report_chunks(url, deadline):
                with budget.add_page(folder, row["bytes"] + size + len(chunk), len(chunk)):
                    stream.write(chunk)
                size += len(chunk)
                digest.update(chunk)
                if size % (4 * 1024**2) < len(chunk):
                    progress(f"Скачано {size // 1024**2} МиБ.")
        progress("Проверка ZIP и структуры листов.")
        sheets = inspect_zip(temporary, deadline, source=source)
        original = folder / filename
        temporary.replace(original)
        artifact = {"filename": filename, "bytes": size, "sha256": digest.hexdigest(), "sheets": sheets}
        try:
            artifact["extracted_bytes"] = extract_verified(
                original, folder, sheets, filename, budget, row["bytes"] + size, deadline
            )
        except (OSError, MarketError, WildberriesError) as error:
            artifact["extraction_diagnostic"] = diagnostic(error)
        return artifact
    finally:
        temporary.unlink(missing_ok=True)


def collect_reports(client, key, source, shops, options, folder, budget, row, deadline, progress, checkpoint):
    name, pause = REPORTS[source]
    endpoint = f"/v2/reports/{name}/generate"
    pending = list(report_requests(source, shops, options))
    total = len(pending)
    split_count = 0
    downloaded = 0
    while pending:
        parameters = pending.pop(0)
        report = {"parameters": parameters, "state": "generating"}
        row["reports"].append(report)

        def waiting(delay, report=report, downloaded=downloaded):
            report.setdefault("planned_wait_seconds", []).append(round(delay, 1))
            progress(
                f"Получено {downloaded} из {total} отчетов. Ожидание освобождения лимита Яндекс Маркета."
            )
            checkpoint()
            started = monotonic()
            try:
                wait(delay, deadline)
            finally:
                report.setdefault("waited_seconds", []).append(round(monotonic() - started, 1))

        try:
            for attempt in range(1, GENERATION_RETRIES + 2):
                with (
                    client.report_generation(endpoint, deadline, waiting),
                    client.report_slot(source, deadline),
                ):
                    progress("Запуск генерации отчета.")
                    report["generation_attempts"] = attempt
                    try:
                        payload = client.api(
                            key,
                            "POST",
                            endpoint,
                            deadline,
                            params={"format": "CSV"},
                            body=parameters,
                            generate=True,
                        )
                    except MarketError as error:
                        if error.status not in (420, 429):
                            client.defer_generation(endpoint, pause)
                            raise
                        limits = error.details["rate_limit"]
                        client.defer_generation(endpoint, limits.get("retry_after_seconds", pause))
                        report.setdefault("generation_limits", []).append(error.diagnostic())
                        if attempt > GENERATION_RETRIES:
                            error.message = f"{error.message} Исчерпаны попытки генерации."
                            raise
                        continue
                    client.defer_generation(endpoint, pause)
                    result = object_value(payload, "result")
                    report_id = result.get("reportId")
                    if not isinstance(report_id, str) or not REPORT_ID.fullmatch(report_id):
                        raise MarketError("report_id", "API не вернул корректный идентификатор отчета.")
                    report.update(report_id=report_id, state="processing")
                    checkpoint()
                    estimate = result.get("estimatedGenerationTime")
                    if type(estimate) is int and estimate > 0:
                        progress("Отчет формируется.")
                        wait(min(15, max(2, estimate / 1000)), deadline)
                    url = poll(client, key, report_id, deadline, progress, report)
                    break
            if url is None:
                report["state"] = "empty"
                continue
            filename = f"{source}-{len(row['reports']):04d}.zip"
            progress("Скачивание исходного архива.")
            try:
                artifact = save_report(
                    client, url, folder, filename, budget, row, deadline, progress, source=source
                )
            except MarketError as error:
                if error.code != "download_http" or error.status not in (401, 403, 404, 410):
                    raise
                url = poll(client, key, report_id, deadline, progress, report)
                if url is None:
                    raise MarketError("report_failed", "Маркет больше не возвращает готовый файл.") from None
                artifact = save_report(
                    client, url, folder, filename, budget, row, deadline, progress, source=source
                )
            row["bytes"] += artifact["bytes"] + artifact.get("extracted_bytes", 0)
            counts = [sheet["records"] for sheet in artifact["sheets"]]
            artifact["records"] = sum(counts) if all(count is not None for count in counts) else None
            report.update(state="saved", **artifact)
            saved_counts = [item["records"] for item in row["reports"] if item["state"] == "saved"]
            telemetry.counters(records=sum(saved_counts) if all(count is not None for count in saved_counts) else None)
            downloaded += 1
            checkpoint()
        except (MarketError, WildberriesError, OSError) as error:
            report.update(state="failed", diagnostic=diagnostic(error))
            if (
                isinstance(error, MarketError)
                and error.code == "report_too_large"
                and source in SPLITTABLE
                and split_count < 12
            ):
                start, end = (date.fromisoformat(parameters[key]) for key in ("dateFrom", "dateTo"))
                if start < end:
                    middle = start + (end - start) // 2
                    pending[0:0] = [
                        {**parameters, "dateTo": middle.isoformat()},
                        {**parameters, "dateFrom": date.fromordinal(middle.toordinal() + 1).isoformat()},
                    ]
                    report["state"] = "split"
                    split_count += 1
                    continue
            row["diagnostic"] = report["diagnostic"]
            if report["diagnostic"]["code"] in {
                "timeout",
                "source_size",
                "job_size",
                "active_size",
                "disk_space",
                "rate_limit",
            }:
                break
    unprocessed = [report["parameters"] for report in row["reports"] if report["state"] == "failed"] + pending
    if unprocessed:
        row["unprocessed_report_scopes"] = unprocessed
        row["unprocessed_campaign_ids"] = list(
            dict.fromkeys(
                campaign
                for scope in unprocessed
                for campaign in (
                    [scope["campaignId"]] if "campaignId" in scope else scope.get("campaignIds", ())
                )
            )
        )
    row["ended"] = not any(report["state"] == "failed" for report in row["reports"])
    saved = [report for report in row["reports"] if report["state"] == "saved"]
    for report in saved:
        if "extraction_diagnostic" in report:
            row.update(ended=False, diagnostic=report["extraction_diagnostic"])
    row["records"] = (
        sum(report["records"] for report in saved)
        if all(report["records"] is not None for report in saved)
        else None
    )
    row["reports_created"] = sum("report_id" in report for report in row["reports"])
    row["reports_downloaded"] = len(saved)
    if row["records"] is None and row["ended"]:
        row["diagnostic"] = {
            "code": "unknown_sheets",
            "message": "Структура одного или нескольких листов не подтверждена.",
        }
        row["ended"] = False

    # Keep the technical history compact. The manifest below holds individual sheets and checksums.
    preview = []
    for report in saved:
        for sheet in report["sheets"]:
            sample = sheet.pop("preview", None)
            if sample is not None and "filename" in sheet:
                try:
                    sheet["preview_file"] = atomic_json(
                        folder / (sheet["filename"] + ".preview.json"), sample
                    )
                except OSError as error:
                    row.update(ended=False, diagnostic=diagnostic(error))
            if sample is not None and len(preview) < 5:
                preview.append({"file": report["filename"], "sheet": sheet["name"], "records": sample})
    row["archives"] = [
        {
            "filename": report["filename"],
            "records": report["records"],
            "bytes": report["bytes"],
            "members": [
                {"filename": sheet["filename"], "name": sheet["name"], "preview": "preview_file" in sheet}
                for sheet in report["sheets"]
                if "filename" in sheet
            ],
        }
        for report in saved
    ]
    if saved or row["ended"]:
        index = {"reports": row["reports"], "period": row["period"], "records": row["records"]}
        files = [atomic_json(folder / f"{source}.json", index)]
        row["download"] = True
        row["files"] = files
        files.append(atomic_json(folder / f"{source}.preview.json", preview))


def run(client, key, _files, options, directory, progress, _sessions, *, storage):
    if options["kind"] == "connection":
        return check_connection(client, key, progress), {}, None, None, []
    shops = options["_shops"]
    known_seller_shops = options.get("_seller_shops", shops)
    options = {key: value for key, value in options.items() if not key.startswith("_")}
    result = {
        "kind": "download",
        "marketplace": "yandex_market",
        "operation_id": directory.name,
        "format_version": 1,
        "started_at": now().isoformat(),
        "parameters": options,
        "shops": shops,
        "sources": [],
    }
    try:
        directory.mkdir(mode=0o700, parents=True)
    except OSError as error:
        result.update(outcome="failed", diagnostic=diagnostic(error))
        return result, {}, None, None, []
    with storage.operation() as budget:
        manifest = directory / "manifest.json"

        def checkpoint():
            atomic_json(manifest, result)

        for index, source in enumerate(options["sources"], 1):

            def update(message, source=source, index=index):
                progress(0, f"{LABELS[source]} ({index}/{len(options['sources'])}). {message}")

            update("Начало получения.")
            candidates = applicable(source, shops)
            row = {
                "source": source,
                "period": period_for(source, options),
                "records": 0,
                "pages": 0,
                "http_responses": 0,
                "bytes": 0,
                "download": False,
                "ended": False,
                "scopes": [],
                "reports": [],
                "archives": [],
            }
            row["campaign_ids"] = [shop["campaign_id"] for shop in candidates]
            if source in BUSINESS_CATALOG:
                row["business_ids"] = list(businesses(candidates))
                if source == "prices" and options["mode"] == "full":
                    row["includes_campaign_scope"] = True
            result["sources"].append(row)
            try:
                seconds = 15 * 60 if options["mode"] == "trial" else 90 * 60
                if source in REPORTS:
                    requests = sum(1 for _ in report_requests(source, candidates, options))
                    seconds += REPORTS[source][1] * (requests + GENERATION_RETRIES)
                deadline = monotonic() + control_budget(options, seconds)
                if not candidates:
                    raise MarketError(
                        "not_applicable", "Источник не применяется к выбранным моделям магазинов."
                    )
                with client.count_responses(row):
                    if source in REPORTS:
                        collect_reports(
                            client,
                            key,
                            source,
                            candidates,
                            options,
                            directory,
                            budget,
                            row,
                            deadline,
                            update,
                            checkpoint,
                        )
                    else:
                        write_pages(
                            client,
                            key,
                            source,
                            candidates,
                            options,
                            directory,
                            budget,
                            row,
                            deadline,
                            update,
                            known_shops=known_seller_shops,
                        )
            except (MarketError, WildberriesError, OSError) as error:
                row.update(ended=False, diagnostic=diagnostic(error))
            if row.get("diagnostic"):
                row["diagnostic"].setdefault("source", source)
                row["diagnostic"].setdefault("campaign_ids", row["campaign_ids"])
            has_data = row["download"] or bool(row["archives"])
            row["status"] = (
                ("ok" if row["records"] != 0 else "empty")
                if row["ended"]
                else ("partial" if has_data else "failed")
            )
            row["completeness"] = (
                ("trial" if options["mode"] == "trial" else "complete") if row["ended"] else "incomplete"
            )
            row["received_at"] = now().isoformat()

        statuses = {row["status"] for row in result["sources"]}
        outcome = (
            "failed"
            if statuses == {"failed"}
            else "partial"
            if statuses & {"partial", "failed"}
            else "trial"
            if options["mode"] == "trial"
            else "complete"
        )
        result.update(
            outcome=outcome,
            received_at=now().isoformat(),
            message={
                "failed": "Получить данные Яндекс Маркета не удалось.",
                "partial": "Данные Яндекс Маркета получены частично.",
                "trial": "Пробное получение данных Яндекс Маркета завершено.",
                "complete": "Получение данных Яндекс Маркета завершено.",
            }[outcome],
        )
        from app.core.telemetry import attach

        attach(result, options)
        try:
            checkpoint()
        except OSError as error:
            result.update(
                outcome="partial"
                if any(row["download"] or row["archives"] for row in result["sources"])
                else "failed",
                diagnostic=diagnostic(error),
            )
            manifest = None
    result["sources"] = [
        {k: v for k, v in row.items() if k not in {"scopes", "reports"}} for row in result["sources"]
    ]
    return result, {}, manifest, manifest.name if manifest else None, []
