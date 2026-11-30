from app.shared.report_bundle import request_report_bundle

MODULE = "corporate_gmroi"
PREFIX = "/api/stock-kpi/corporate-gmroi"
TITLE = "Корпоративный GMROI"
REPORT_VERSION = 3


def request_bundle(executor, source, body):
    return request_report_bundle(
        executor,
        MODULE,
        TITLE,
        {
            "version": body.version,
            "first": body.first.isoformat(),
            "last": body.last.isoformat(),
            "report_version": REPORT_VERSION,
        },
        {"source.json": source.snapshot.raw},
        {},
    )
