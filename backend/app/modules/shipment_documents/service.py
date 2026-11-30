"""Background entry point shared by initial and reviewed shipment checks."""

from datetime import datetime
from hashlib import file_digest

from app.core.exceptions import InputError
from app.modules.shipment_documents import importers, reconciliation, reporting
from app.shared.export_names import MOSCOW, export_name, report_day
from app.shared.models import now

MODULE = "shipment_documents"
TITLE = "Проверка отгрузочных документов"


def validate_files(files):
    for file in files:
        try:
            with open(file.path, "rb") as source:
                valid = file_digest(source, "sha256").hexdigest() == file.sha256
        except OSError as exc:
            raise InputError(f"Исходный файл «{file.original_name}» недоступен.") from exc
        if not valid:
            raise InputError(f"Версия файла «{file.original_name}» изменилась. Загрузите документы заново.")


def run(files, options, output_dir, progress, sessions=None):
    started = datetime.fromisoformat(options["started_at"]) if "started_at" in options else now()
    validate_files(files)
    progress(15, "Определение структуры документов")
    mapping, questions = importers.compile_mapping(files, options.get("decisions", {}))
    if questions:
        return (
            {
                "title": TITLE,
                "questions": questions,
                "revision": options["revision"],
                "started_at": started.isoformat(),
            },
            {},
            None,
            None,
            [],
        )
    progress(50, "Сверка артикулов, размеров и итогов коробок")
    docs = reconciliation.read_documents(mapping)
    summary, sections = reconciliation.reconcile(docs)
    summary.update(
        title=TITLE, started_at=started.isoformat(), message=reporting.VERDICTS[summary["verdict"]][0]
    )
    progress(80, "Формирование и проверка отчётов RU и EN")
    sources = {role: file.original_name for role, (file, _) in mapping.items()}
    day = report_day()
    output = reporting.export_reports(output_dir, summary, sections, sources, started.astimezone(MOSCOW))
    validate_files(files)
    reporting.display_sections(sections)
    summary["reports"] = {
        lang: export_name(TITLE, day, "xlsx", language=lang) for lang in reporting.FILENAMES
    }
    summary["decisions"] = options.get("decisions", {})
    summary["sources"] = sources
    return summary, sections, output, summary["reports"]["ru"], []
