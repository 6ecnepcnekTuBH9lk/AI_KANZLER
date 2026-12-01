from app.shared.report_bundle import request_report_bundle

MODULE = "aged_stock"
PREFIX = "/api/stock-kpi/aged-stock"
TITLE = "Доля старого запаса"
REPORT_VERSION = 1


def request_bundle(executor, source, body, applied):
    return request_report_bundle(
        executor,
        MODULE,
        TITLE,
        {
            "version": source.snapshot.digest,
            "first": body.first.isoformat(),
            "last": body.last.isoformat(),
            "applied": applied,
            "report_version": REPORT_VERSION,
        },
        {"source.json": source.snapshot.raw},
        {},
        result_files=("analysis.json",),
    )
