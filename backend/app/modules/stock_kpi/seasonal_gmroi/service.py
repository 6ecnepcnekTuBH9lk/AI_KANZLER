from hashlib import sha256
from uuid import UUID

from app.core.exceptions import InputError
from app.shared.exchange import ExchangeError, Snapshot
from app.shared.export_names import export_name, report_day

from .analytics import analyze
from .importers import parse
from .operations import TITLE
from .reporting import word, workbook


def read_snapshots(directory, options):
    items = []
    for identifier, digest in options["sources"].items():
        raw = (directory / f"{UUID(identifier)}.json").read_bytes()
        if sha256(raw).hexdigest() != digest:
            raise InputError("Контрольная сумма снимка коллекции не совпадает.")
        try:
            item = parse(Snapshot(options["files"][identifier], raw, 0))
        except ExchangeError as error:
            raise InputError(error.message) from None
        if str(item.data.id) != identifier:
            raise InputError("UUID коллекции в снимке не совпадает с заданием.")
        items.append(item)
    return items


def run(files, options, directory, progress, sessions):
    progress(15, "Проверяем снимки коллекций")
    items = read_snapshots(directory, options)
    result = analyze(items)
    result["source_issues"] = options.get("source_issues", [])
    day = report_day()
    names = {ext: export_name(TITLE, day, ext) for ext in ("xlsx", "docx")}
    progress(50, "Формируем Excel и Word")
    workbook(directory / "report.xlsx", result, items)
    word(directory / "report.docx", result, names["xlsx"])
    return (
        {"title": TITLE, "reports": names, "versions": result["versions"]},
        {},
        directory / "report.xlsx",
        names["xlsx"],
        [],
    )
