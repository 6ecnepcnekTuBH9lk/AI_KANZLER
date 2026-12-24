import json
from hashlib import sha256
from time import monotonic

from app.core import telemetry
from app.modules.yandex_market_diagnostics.service import atomic_json
from app.shared.marketplaces.control import control_budget
from app.shared.marketplaces.lamoda.client import LamodaError
from app.shared.marketplaces.lamoda.sources import BASE, DATED, LABELS, MODELS, batches, pages
from app.shared.marketplaces.wildberries.client import WildberriesError
from app.shared.models import now

SHIPMENT_QUANTITIES = (
    "quantityPlanned",
    "quantityAccepted",
    "quantityReceived",
    "quantityMissing",
    "quantitySurplus",
    "quantityDamaged",
)
PREVIEW = (
    "id",
    "orderId",
    "shipmentId",
    "itemId",
    "sku",
    "externalSku",
    "parentSku",
    "barcode",
    "name",
    "categoryId",
    "status",
    "warehouseCode",
    "quantity",
    "createdAt",
    "plannedDate",
    "updatedAt",
    "returnDate",
    "country",
    "currency",
)
STATUS = {
    "failed": "Получить данные Lamoda не удалось.",
    "partial": "Данные Lamoda получены частично.",
    "trial": "Пробное получение данных Lamoda завершено.",
    "complete": "Получение данных Lamoda завершено.",
}


def check_connection(client, credentials, progress):
    checked = now().isoformat()
    checks, categories = [], {}
    for model in ("fbo", "fbs"):
        credential = credentials.get(model)
        row = {
            "model": model.upper(),
            "configured": bool(credential),
            "checked_at": checked,
            "auth": "not_configured",
            "data": "not_configured",
        }
        checks.append(row)
        if credential:
            row.update(seller_id=credential.seller_id, auth="failed", data="not_checked")
            progress(0, f"Проверка подключения Lamoda {model.upper()}.")
            deadline = monotonic() + 90
            try:
                client.authorize(credential, deadline)
                row.update(auth="ok", data="failed")
                method = BASE["stocks_market" if model == "fbo" else "stocks_seller"]

                def fetch(method, parameters, credential=credential, deadline=deadline):
                    return client.get(credential, method.path, deadline, params=parameters)

                next(pages(fetch, method, {}, trial=True))
                row.update(data="ok", http_status=200)
            except LamodaError as error:
                row["diagnostic"] = error.diagnostic()
                row["http_status"] = error.status
        for stage in ("auth", "data"):
            status = row[stage]
            categories[f"{model}_{stage}"] = {
                "status": status,
                "checked_at": checked,
                "http_status": row.get("http_status") if stage == "data" or status == "failed" else None,
            }
    successes = sum(row["data"] == "ok" for row in checks)
    outcome = "failed" if not successes else "complete" if successes == len(credentials) else "partial"
    return {
        "kind": "connection",
        "outcome": outcome,
        "checks": checks,
        "categories": categories,
        "message": "Проверка подключения Lamoda завершена."
        if successes
        else "Доступ к данным Lamoda не подтвержден.",
    }


def diagnostic(error):
    if isinstance(error, LamodaError):
        return error.diagnostic()
    if isinstance(error, WildberriesError):
        return {"code": error.code, "message": str(error)}
    return {"code": "file_write", "message": "Не удалось записать файл выгрузки Lamoda."}


def scopes(source, credentials):
    groups = {}
    for model, credential in credentials.items():
        if model in MODELS.get(source, ("fbo", "fbs")):
            groups.setdefault(credential.seller_id, []).append(credential)
    return groups.values()


def write_source(client, credentials, options, folder, row, budget, progress):
    source = row["source"]
    target = folder / f"{source}.json"
    staged = folder / f"{source}.tmp"
    index = row["files"]
    preview, digest = [], sha256()
    failures = row["failed_scopes"]
    deadline = monotonic() + control_budget(options, 900 if options["mode"] == "trial" else 90 * 60)

    def count():
        row["http_responses"] += 1

    def message(text):
        progress(f"{LABELS[source]}. {text}")

    try:
        with staged.open("xb") as stream:
            stream.write(b"[")
            digest.update(b"[")
            for group in scopes(source, credentials):
                for credential in group:
                    scope = {
                        "seller_id": credential.seller_id,
                        "model": credential.model.upper(),
                        "requested_models": [c.model.upper() for c in group],
                    }
                    scope_start = row["pages"]
                    endpoint = None

                    def fetch(method, query, credential=credential):
                        nonlocal endpoint
                        endpoint = method.path
                        return client.get(
                            credential,
                            method.path,
                            deadline,
                            params=query,
                            seller=method.seller,
                            count=count,
                            progress=message,
                        )

                    def child_failure(error, path, scope=scope):
                        row["failed_scopes"].append({**scope, "endpoint": path, **error.diagnostic()})

                    try:
                        seen = set()
                        for method, query, records, payload, primary in batches(
                            fetch, source, options, child_failure
                        ):
                            metadata = json.dumps(
                                {
                                    **scope,
                                    "endpoint": method.path,
                                    "query": query,
                                    "records": len(records),
                                    "primary": primary,
                                },
                                ensure_ascii=True,
                                separators=(",", ":"),
                            ).encode()
                            block = (
                                (b",\n" if row["pages"] else b"\n")
                                + b'{"scope":'
                                + metadata
                                + b',"response":'
                                + payload
                                + b"}"
                            )
                            with budget.add_page(
                                folder,
                                row["bytes"] + len(block) + 3,
                                len(block) + (3 if not row["pages"] else 0),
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
                            row["pages"] += 1
                            if primary:
                                row["records"] += len(records)
                            else:
                                row["auxiliary_records"] += len(records)
                            telemetry.counters(records=row["records"], pages=None if source == "stock_summary" else row["pages"])
                            if source in {"fbo_shipments", "fbs_shipments"} and method.path.endswith(
                                "/items"
                            ):
                                detail = row.setdefault("shipment_items", {"rows": 0, "quantities": {}})
                                detail["rows"] += len(records)
                                if source == "fbo_shipments":
                                    for name in SHIPMENT_QUANTITIES:
                                        amounts = [
                                            record[name]
                                            for record in records
                                            if type(record.get(name)) is int
                                        ]
                                        if amounts:
                                            total = detail["quantities"].setdefault(
                                                name, {"units": 0, "rows": 0}
                                            )
                                            total["units"] += sum(amounts)
                                            total["rows"] += len(amounts)
                            if len(preview) < 5:
                                for record in records:
                                    item = {
                                        key: record[key]
                                        for key in PREVIEW
                                        if isinstance(record.get(key), (str, int, bool))
                                    }
                                    item = {
                                        k: str(v)[:160]
                                        if k.endswith("Id")
                                        or k in {"id", "barcode", "sku", "parentSku", "externalSku"}
                                        else v[:160]
                                        if isinstance(v, str)
                                        else v
                                        for k, v in item.items()
                                    }
                                    marker = tuple(item.items())
                                    if item and marker not in seen:
                                        seen.add(marker)
                                        preview.append({"model": credential.model.upper(), **item})
                                    if len(preview) == 5:
                                        break
                            message(f"Сохранено страниц: {row['pages']}, записей: {row['records']}.")
                        break
                    except LamodaError as error:
                        if (
                            error.status in (401, 403)
                            and row["pages"] == scope_start
                            and credential is not group[-1]
                        ):
                            row["fallbacks"].append({**scope, "endpoint": endpoint, **error.diagnostic()})
                            continue
                        failures.append({**scope, "endpoint": endpoint, **error.diagnostic()})
                        break
            if row["pages"]:
                stream.write(b"\n]")
                digest.update(b"\n]")
    except (OSError, WildberriesError) as error:
        failures.append(diagnostic(error))
        if row["pages"]:
            # A complete page is always flushed before the counters are incremented.
            try:
                with staged.open("ab") as stream:
                    stream.write(b"\n]")
                digest.update(b"\n]")
            except OSError:
                return
    try:
        if row["pages"]:
            staged.replace(target)
            size = row["bytes"] + 3
            signature = digest.hexdigest()
            index.append({"filename": target.name, "bytes": size, "sha256": signature})
            row.update(bytes=size, sha256=signature, download=True)
            index.append(atomic_json(folder / f"{source}.preview.json", preview))
    except OSError as error:
        failures.append(diagnostic(error))
    finally:
        staged.unlink(missing_ok=True)


def run(client, credentials, _files, options, directory, progress, _sessions, *, storage):
    if options["kind"] == "connection":
        return check_connection(client, credentials, progress), {}, None, None, []
    parameters = {key: value for key, value in options.items() if not key.startswith("_")}
    result = {
        "kind": "download",
        "marketplace": "lamoda",
        "operation_id": directory.name,
        "format_version": 1,
        "started_at": now().isoformat(),
        "parameters": parameters,
        "connections": [
            {"model": cred.model.upper(), "seller_id": cred.seller_id} for cred in credentials.values()
        ],
        "sources": [],
    }
    manifest = directory / "manifest.json"
    try:
        directory.mkdir(mode=0o700, parents=True)
        with storage.operation() as budget:
            for index, source in enumerate(options["sources"], 1):
                models = options.get("source_models", {}).get(source, credentials)
                source_credentials = {
                    model: credential for model, credential in credentials.items() if model in models
                }
                period = None
                if source in DATED:
                    period = {
                        "start": options["end"] if options["mode"] == "trial" else options["start"],
                        "end": options["end"],
                    }
                row = {
                    "source": source,
                    "period": period,
                    "records": 0,
                    "pages": 0,
                    "http_responses": 0,
                    "auxiliary_records": 0,
                    "bytes": 0,
                    "download": False,
                    "files": [],
                    "failed_scopes": [],
                    "fallbacks": [],
                    "models": [
                        model.upper()
                        for model in source_credentials
                        if model in MODELS.get(source, ("fbo", "fbs"))
                    ],
                }
                result["sources"].append(row)

                def update(text, position=index):
                    progress((position - 1) * 100 // len(options["sources"]), text)

                update(f"{LABELS[source]}. Начало получения.")
                write_source(client, source_credentials, options, directory, row, budget, update)
                failures = row["failed_scopes"]
                row["ended"] = not failures
                if failures:
                    row.update(
                        status="partial" if row["download"] else "failed",
                        completeness="incomplete",
                        diagnostic=failures[0],
                    )
                else:
                    row.update(
                        status="ok" if row["records"] else "empty",
                        completeness="trial" if options["mode"] == "trial" else "complete",
                    )
                row["received_at"] = now().isoformat()

            statuses = {row["status"] for row in result["sources"]}
            outcome = (
                "failed"
                if statuses == {"failed"}
                else "partial"
                if statuses & {"failed", "partial"}
                else "trial"
                if options["mode"] == "trial"
                else "complete"
            )
            result.update(outcome=outcome, message=STATUS[outcome], received_at=now().isoformat())
            from app.core.telemetry import attach

            attach(result, options)
            atomic_json(manifest, result)
    except OSError as error:
        outcome = "partial" if any(row["download"] for row in result["sources"]) else "failed"
        result.update(outcome=outcome, diagnostic=diagnostic(error), message=STATUS[outcome])
        manifest = None
    result["sources"] = [
        {k: v for k, v in row.items() if k not in {"failed_scopes", "fallbacks"}} for row in result["sources"]
    ]
    return result, {}, manifest, manifest.name if manifest else None, []
