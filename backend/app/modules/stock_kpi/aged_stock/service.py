import json
from datetime import date

from app.core.exceptions import InputError
from app.shared.exchange import ExchangeError, Snapshot
from app.shared.export_names import export_name, report_day
from fastapi.encoders import jsonable_encoder

from .analytics import analyze
from .importers import FILENAME, parse
from .operations import TITLE
from .reporting import word, workbook


def run(files, options, directory, progress, sessions):
    progress(15, "Проверяем снимок и рассчитываем долю старого запаса")
    try:
        snapshot = Snapshot(FILENAME, (directory / "source.json").read_bytes(), 0)
        if snapshot.digest != options["version"]:
            raise InputError("Контрольная сумма сохранённого снимка не совпадает.")
        source = parse(snapshot)
    except ExchangeError as exc:
        raise InputError(exc.message) from None
    except OSError:
        raise InputError("Сохранённый снимок выгрузки недоступен.") from None
    result = analyze(
        source, date.fromisoformat(options["first"]), date.fromisoformat(options["last"]), options["applied"]
    )
    result["report_version"] = options["report_version"]
    day = report_day()
    reports = {ext: export_name(TITLE, day, ext) for ext in ("xlsx", "docx")}
    progress(55, "Формируем Excel")
    workbook(directory / "report.xlsx", source, result)
    progress(80, "Формируем Word")
    word(directory / "report.docx", result, reports["xlsx"])
    (directory / "analysis.json").write_text(
        json.dumps(jsonable_encoder(result), ensure_ascii=False, allow_nan=False), encoding="utf-8"
    )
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
