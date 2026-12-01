from app.shared.report_bundle import request_report_bundle

MODULE = "seasonal_gmroi"
TITLE = "GMROI коллекций"
PREFIX = "/api/stock-kpi/seasonal-gmroi"
REPORT_VERSION = 5


def request_bundle(executor, items, issues):
    ordered = sorted(items, key=lambda item: item.data.id)
    sources = {str(item.data.id): item.source.digest for item in ordered}
    snapshots = {f"{item.data.id}.json": item.source.raw for item in ordered}
    return request_report_bundle(
        executor,
        MODULE,
        TITLE,
        {"sources": sources, "report_version": REPORT_VERSION},
        snapshots,
        {"files": {str(item.data.id): item.source.name for item in ordered}, "source_issues": issues},
    )
