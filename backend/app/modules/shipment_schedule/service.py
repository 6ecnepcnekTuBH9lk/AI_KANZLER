"""Shared background-job entry point for preview and final export."""

import csv
import json
from collections import Counter, defaultdict
from decimal import Decimal
from hashlib import file_digest
from pathlib import Path

from app.core.exceptions import InputError
from app.modules.shipment_schedule import reporting, review
from app.shared.export_names import export_name, report_day
from app.shared.models import now

MODULE = "shipment_schedule"
TITLE = "График отгрузок"
LABELS = {
    "add": "Добавлено",
    "update": "Обновлено",
    "skip": "Пропущено",
    "defer": "Отложено",
    "excluded": "Лист не выбран",
}


def validate_inputs(files, hashes):
    if len(files) != 3 or any(f is None or f.module != MODULE for f in files):
        raise InputError("Требуются три исходные книги этого запуска.")
    try:
        for file, expected in zip(files, hashes, strict=True):
            with Path(file.path).open("rb") as stream:
                actual = file_digest(stream, "sha256").hexdigest()
            if actual != expected or actual != file.sha256:
                raise InputError("Исходный файл изменился. Загрузите актуальные книги в новом запуске.")
    except OSError as exc:
        raise InputError("Исходный файл задания недоступен.") from exc


def preview(files, options):
    validate_inputs(files, options["hashes"])
    plan = review.build(
        files,
        options["supplier"],
        review.Decisions.model_validate(options.get("decisions", {})),
        options["date"],
    )
    if plan["ready"]:
        try:
            _, _, positions, _ = reporting.prepare_patch(files[0].path, plan)
            for row in plan["rows"]:
                row["schedule_row"] = positions.get(row["id"])
        except InputError as exc:
            plan["issues"].append(
                {"file": plan["master"], "sheet": plan["destination"], "message": exc.message}
            )
            plan["ready"] = False
    return plan


def public_preview(plan):
    return {k: v for k, v in plan.items() if k != "table"}


def run(files, options, output_dir, progress, sessions=None):
    started = now().isoformat()
    progress(12, "Чтение графика, заказа и справочника поставщиков")
    plan = preview(files, options)
    output_dir.mkdir(parents=True, exist_ok=True)
    if options.get("stage") == "preview":
        (output_dir / "preview.json").write_text(
            json.dumps(public_preview(plan), ensure_ascii=False), encoding="utf-8"
        )
        return {"title": TITLE, "preview_rows": len(plan["rows"])}, {}, None, None, []

    review.require_ready(plan)
    progress(65, "Формирование и проверка Excel")
    day = report_day()
    name = export_name(TITLE, day, "xlsx")
    target = output_dir / name
    if target.exists():
        raise InputError("В этом задании уже создан результат. Откройте его из истории.")
    positions = reporting.export(files[0].path, target, plan)
    validate_inputs(files, options["hashes"])
    counts = Counter(row["action"] for row in plan["rows"])
    totals = defaultdict(Decimal)
    quantity = 0
    for row in plan["rows"]:
        row["schedule_row"] = positions.get(row["id"])
        row["status"] = LABELS[row["action"]]
        if row["action"] == "add":
            quantity += row["values"]["quantity"]
            if row["currency"] and row["price"] is not None:
                totals[row["currency"]] += review.amount(
                    Decimal(row["values"]["quantity"]), Decimal(str(row["price"]))
                )
    audit = {"source_sha256": options["hashes"], **public_preview(plan)}
    (output_dir / "report.json").write_text(json.dumps(audit, ensure_ascii=False), encoding="utf-8")
    with (output_dir / "report.csv").open("w", newline="", encoding="utf-8-sig") as stream:
        writer = csv.writer(stream, delimiter=";")
        writer.writerow(
            [
                "Артикул",
                "Лист заказа",
                "Строка заказа",
                "Коллекция",
                "Поставщик",
                "Лист графика",
                "Строка графика",
                "Количество заказа",
                "Валюта",
                "Цена",
                "Действие",
                "Предупреждения",
            ]
        )
        for row in plan["rows"]:
            values = (
                row["article"],
                row["sheet"],
                row["row"],
                row["collection"],
                row["supplier"],
                plan["destination"],
                row["schedule_row"],
                row["values"]["quantity"],
                row["currency"],
                row["price"],
                row["status"],
                " · ".join(row["warnings"]),
            )
            writer.writerow(
                [
                    f"'{v}" if isinstance(v, str) and v.lstrip().startswith(("=", "+", "-", "@")) else v
                    for v in values
                ]
            )
    result = {
        "title": TITLE,
        "started_at": started,
        "report_names": {ext: export_name("Проверка переноса", day, ext) for ext in ("csv", "json")},
        "counts": dict(counts),
        "total": len(plan["rows"]),
        "quantity_added": quantity,
        "amounts_added": {k: str(v) for k, v in totals.items()},
        "supplier": plan["supplier"]["supplier"],
        "destination": plan["destination"],
        "warnings": sum(len(row["warnings"]) for row in plan["rows"] if row["included"]),
    }
    return result, {"items": plan["rows"]}, target, name, []
