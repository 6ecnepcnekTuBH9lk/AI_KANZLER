"""Source requirements for publication and individual metric families."""

CATALOGS = frozenset({"wb", "ozon", "yandex", "lamoda-fbo", "lamoda-fbs"})
BASE = CATALOGS | frozenset(
    {
        "wb-orders",
        "wb-sales",
        "ozon-fbo",
        "ozon-fbs",
        "ozon-returns",
        "yandex-orders",
        "yandex-returns",
        "lamoda-fbo-orders",
        "lamoda-fbs-orders",
        "lamoda-fbs-returns",
    }
)
FINANCE = frozenset(
    {
        "wb-finance",
        "wb-settlement",
        "ozon-realization_daily",
        "ozon-finance",
        "yandex-realization",
        "yandex-services",
        "yandex-payments",
    }
)
EXPANDED = frozenset(
    {
        "wb-sales_funnel",
        "yandex-analytics",
        "yandex-boost",
        "yandex-promos",
        "lamoda-fbo-fbo_shipments",
        "lamoda-fbs-fbs_transport",
        "lamoda-fbs-fbs_pickups",
        "wb-prices",
        "wb-stocks_wb",
        "wb-stocks_seller",
        "ozon-stocks",
        "ozon-prices",
        "ozon-stocks_seller",
        "yandex-prices",
        "yandex-stocks_seller",
        "lamoda-fbo-prices",
        "lamoda-fbs-prices",
        "lamoda-fbo-stocks_market",
        "lamoda-fbs-stocks_seller",
    }
)
REQUIRED = BASE | FINANCE
MONTHLY = frozenset({"yandex-realization"})


def classification(key):
    if key in BASE:
        return "base"
    if key in FINANCE:
        return "finance"
    if key in EXPANDED:
        return "extended"
    return "additional"


def missing_days(coverage, sources, days):
    return {
        key: sorted(day for day in days if (key, day) not in coverage)
        for key in sorted(set(sources) & (REQUIRED - MONTHLY - CATALOGS))
        if any((key, day) not in coverage for day in days)
    }
