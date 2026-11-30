from datetime import date
from decimal import Decimal

from app.core.exceptions import InputError
from app.shared.exchange import ExchangeError, Snapshot
from app.shared.export_names import export_name, report_day

from .analytics import analyze
from .importers import FILENAME, parse
from .operations import TITLE
from .reporting import word, workbook


def saved_analysis(directory, options):
    try:
        snapshot = Snapshot(FILENAME, (directory / "source.json").read_bytes(), 0)
        if snapshot.digest != options["version"]:
            raise InputError("Контрольная сумма сохранённого снимка не совпадает.")
        source = parse(snapshot)
    except ExchangeError as exc:
        raise InputError(exc.message) from None
    except OSError:
        raise InputError("Сохранённый снимок выгрузки недоступен.") from None
    chosen = (
        {
            "base": date.fromisoformat(options["base"]),
            "reductions": (Decimal(options["min_reduction"]), Decimal(options["max_reduction"])),
        }
        if source.data.schema_version == 2
        else {}
    )
    return source, analyze(
        source, date.fromisoformat(options["first"]), date.fromisoformat(options["last"]), **chosen
    )


def run(files, options, directory, progress, sessions):
    progress(15, "Проверяем снимок и рассчитываем TIM")
    source, result = saved_analysis(directory, options)
    day = report_day()
    reports = {ext: export_name(TITLE, day, ext) for ext in ("xlsx", "docx")}
    progress(55, "Формируем Excel")
    workbook(directory / "report.xlsx", source, result)
    progress(80, "Формируем Word")
    word(directory / "report.docx", result, reports["xlsx"])
    return (
        {
            "title": TITLE,
            "reports": reports,
            "version": options["version"],
            "period": {key: options[key] for key in ("first", "last")},
        },
        {},
        directory / "report.xlsx",
        reports["xlsx"],
        [],
    )
