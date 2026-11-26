import re
from hashlib import sha256

from app.core.exceptions import InputError
from app.shared.exchange import ExchangeError, Snapshot
from fastapi.encoders import jsonable_encoder

from .analytics import analyze
from .importers import parse
from .reporting import word, workbook

MODULE = "delivery_gmroi"
REPORT_TITLE = "GMROI поставок и партий"
PREFIX = "/api/stock-kpi/delivery-gmroi"
FORMATS = {"xlsx", "docx"}


def run(files, options, out_dir, progress, sessions):
    progress(15, "Проверяем снимок выгрузки")
    raw = (out_dir / "source.json").read_bytes()
    if sha256(raw).hexdigest() != options["version"]:
        raise InputError("Контрольная сумма снимка не совпадает.")
    try:
        season = parse(Snapshot(options["file"], raw, options["modified_ns"]))
    except ExchangeError as error:
        raise InputError(error.message) from None
    if str(season.export.id) != options["season_id"]:
        raise InputError("Сезон сохранённого снимка не совпадает с параметрами операции.")
    deliveries, report = analyze(
        season, options["kind"], options["suppliers"], source_issues=options.get("source_issues", ())
    )
    stem = re.sub(r"[^\w .()-]+", "_", season.export.season)[:100].strip(" .") or "Сезон"
    name = f"GMROI_поставок_{stem}_{season.export.calculated:%d.%m.%Y}"
    progress(50, "Формируем отчёты")
    selected = FORMATS if options["format"] == "both" else {options["format"]}
    reports = {ext: f"{name}.{ext}" for ext in sorted(selected)}
    if "xlsx" in reports:
        workbook(out_dir / "report.xlsx", report, deliveries)
    if "docx" in reports:
        word(out_dir / "report.docx", report, reports.get("xlsx"))
    primary = "xlsx" if "xlsx" in reports else "docx"
    result = {
        "title": REPORT_TITLE,
        "season": report["season"],
        "summaries": report["summaries"],
        "kind": options["kind"],
        "suppliers": options["suppliers"],
        "reports": reports,
    }
    return jsonable_encoder(result), {}, out_dir / f"report.{primary}", reports[primary], []
