import json
from hashlib import file_digest
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.core.exceptions import InputError
from app.modules.order_invoice_reconciliation import matching, reporting
from app.shared.models import now

MODULE = "order_invoice_reconciliation"
TITLE = matching.TITLE


def verify_sources(files):
    for file in files:
        try:
            with open(file.path, "rb") as stream:
                valid = file_digest(stream, "sha256").hexdigest() == file.sha256
        except OSError as exc:
            raise InputError(f"Файл «{file.original_name}» недоступен.") from exc
        if not valid:
            raise InputError(f"Версия файла «{file.original_name}» изменилась. Загрузите файлы заново.")


def preview(files, options, *, keep_audit=False):
    verify_sources(files)
    plan = matching.analyze(files, options["groups"], options["decisions"])
    if not keep_audit:
        plan.pop("_audit")
    verify_sources(files)
    for row in plan["rows"]:
        row["status_label"] = matching.LABELS[row["status"]][0]
        row["description"] = reporting.labels(row, 0)
    for row in plan["issues"]:
        row["label"] = matching.LABELS[row["code"]][0]
    return {
        **plan,
        "decisions": options["decisions"],
        "revision": options["revision"],
        "started_at": options["started_at"],
    }


def run(files, options, folder, progress, sessions=None):
    progress(10, "Чтение заказов и инвойсов")
    plan = preview(files, options, keep_audit=options["stage"] == "final")
    if options["stage"] != "final":
        return {"title": TITLE, **plan}, {}, None, None, []
    if not plan["ready"]:
        raise InputError("Сначала разрешите вопросы предварительной сверки.")
    progress(75, "Запись отчётов RU и EN")
    try:
        day = now().astimezone(ZoneInfo("Europe/Moscow")).date().isoformat()
    except ZoneInfoNotFoundError:
        day = now().date().isoformat()
    reports = reporting.export(folder, plan, day)
    verify_sources(files)
    (folder / "audit.json").write_text(
        json.dumps(
            {
                **plan["_audit"],
                "files": [{"name": item.original_name, "sha256": item.sha256} for item in files],
                "decisions": plan["decisions"],
            },
            default=str,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    result = {key: plan[key] for key in ("summary", "verdict", "decisions", "sources", "started_at")}
    result.update(title=TITLE, reports={lang: path.name for lang, path in reports.items()})
    return result, {key: plan[key] for key in ("rows", "issues")}, reports["ru"], reports["ru"].name, []
