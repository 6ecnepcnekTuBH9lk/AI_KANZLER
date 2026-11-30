from app.shared.report_bundle import request_report_bundle

MODULE = "inventory_months"
PREFIX = "/api/stock-kpi/inventory-months"
TITLE = "Общий запас в месяцах (TIM)"
REPORT_VERSION = 3


def request_bundle(executor, source, body, goal):
    return request_report_bundle(
        executor,
        MODULE,
        TITLE,
        {
            "version": body.version,
            "first": body.first.isoformat(),
            "last": body.last.isoformat(),
            "base": goal.base.isoformat(),
            "min_reduction": format(goal.min_reduction.normalize(), "f"),
            "max_reduction": format(goal.max_reduction.normalize(), "f"),
            "report_version": REPORT_VERSION,
        },
        {"source.json": source.snapshot.raw},
        {},
    )
