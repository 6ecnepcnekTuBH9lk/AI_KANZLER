from app.shared.report_bundle import request_report_bundle

from .service import MODULE, REPORT_TITLE

REPORT_VERSION = 3


def request_bundle(executor, body, season, source_issues):
    identity = {
        "season_id": str(body.season_id),
        "version": body.version,
        "kind": body.kind,
        "suppliers": sorted(set(body.suppliers)),
        "report_version": REPORT_VERSION,
    }
    return request_report_bundle(
        executor,
        MODULE,
        REPORT_TITLE,
        identity,
        {"source.json": season.source.raw},
        {
            "file": season.source.name,
            "modified_ns": season.source.modified_ns,
            "source_issues": source_issues,
        },
    )
