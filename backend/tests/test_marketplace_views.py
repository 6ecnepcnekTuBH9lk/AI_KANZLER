from decimal import Decimal

from app.modules.marketplace_analytics.assortment import item_finance, page
from app.modules.marketplace_analytics.finance_view import expense_parts, waterfall
from app.modules.marketplace_analytics.insights import price_bands
from app.modules.marketplace_analytics.overview import comparison
from app.modules.marketplace_analytics.queries import Filters


def test_sort_full_filtered_set_before_pagination_and_keep_nulls_last():
    rows = [{"name": str(i), "amount": str(i), "size": str(i)} for i in range(83)]
    rows.insert(0, {"name": "unknown", "amount": None, "size": ""})
    for field in ("size", "amount"):
        for direction, first in (("asc", "30"), ("desc", "52")):
            result = page(rows, Filters(sort=field, direction=direction, offset=30, limit=10))
            assert result["total"] == 84
            assert result["items"][0]["name"] == first
            assert page(rows, Filters(sort=field, direction=direction, offset=83))["items"] == [rows[0]]
    assert page(rows, Filters(sort="name", direction="asc", limit=3))["items"][2]["name"] == "10"


def test_assortment_uses_same_valued_sales_and_returns_for_mup():
    sale = {
        "kind": "report_sale",
        "market": "wb",
        "rub": 3,
        "count_all": 3,
        "sized": 3,
        "units": 4,
        "amount": "150",
        "cost": "80",
        "lines": 2,
        "sales": "190",
        "rub_units": 4,
        "missing": 0,
        "legacy": 0,
    }
    refund = dict(
        sale,
        kind="report_return",
        count_all=1,
        sized=1,
        rub=1,
        lines=1,
        units=1,
        sales="30",
        amount="30",
        cost="20",
    )
    kinds = ("report_sale", "report_return")
    result = item_finance([sale, refund], kinds)
    assert result["sale_price"] == Decimal("47.5")
    assert result["returns"] == 1 and result["net_units"] == 3
    assert result["cost"] == 60 and result["gross_profit"] == 60 and result["net_sales"] == 160
    assert result["mup"] == 2 and result["cost_percent"] == 75
    assert result["turnover_percent"] == Decimal(18000) / 220
    unknown = item_finance([dict(sale, lines=0, amount=None, cost=None)], kinds)
    assert "mup" not in unknown and "cost" not in unknown
    assert unknown["turnover_percent"] == 0 and unknown["net_sales"] == 190
    assert item_finance([refund], kinds)["mup"] is None
    assert "net_sales" not in item_finance([dict(sale, missing=1)], kinds)
    assert item_finance([], kinds) == {}


def test_profit_bridge_uses_evaluated_sales_and_stops_at_gross_profit_for_lamoda():
    report = {
        "net_sales": Decimal(120),
        "evaluated": {"net_sales": Decimal(90), "gross_profit": Decimal(30), "cost": Decimal(60)},
        "expenses": Decimal(40),
        "compensation": Decimal(-3),
    }
    steps = waterfall(report, {"profit": "-13"})
    assert [step["amount"] for step in steps] == ["90", "-60", "30", "-40", "-3", "-13"]
    for step in steps:
        assert Decimal(step["start"]) + Decimal(step["amount"]) == Decimal(step["end"])
    assert waterfall(report, {"profit": None}) == steps[:3]


def test_expense_classification_never_counts_controls_or_duplicates():
    row = {
        "source": "wb-finance",
        "metric": "commission",
        "currency": "RUB",
        "priced": 1,
        "lines": 1,
        "amount": "10",
    }
    report = {
        "expenses": 10,
        "components": [row, dict(row, metric="payout_detail"), dict(row, metric="logistics_rebill")],
    }
    assert expense_parts("wb", report) == [{"label": "Комиссия", "amount": "10", "share": "100"}]
    report["components"].append(row)
    assert expense_parts("wb", report) is None
    report["components"] = [dict(row, source="ozon-finance", metric="logistics_rebill")]
    assert expense_parts("ozon", report)[0]["amount"] == "10"
    report["expenses"] = None
    assert expense_parts("ozon", report) is None


def test_change_of_profit_sign_and_unmatched_scope():
    status = {"included": ["wb"], "comparable": ["wb"]}
    a = {"gross_profit": "-10", "metric_status": {"gross_profit": status}}
    b = {**a, "gross_profit": "25"}
    diff = comparison(a, b, True, ("gross_profit",))["gross_profit"]
    assert diff["absolute"] == -35 and diff["relative"] is None
    assert comparison(a, b, False, ("gross_profit",))["gross_profit"]["absolute"] is None


def test_price_bands_preserve_boundaries_currency_and_missing_values():
    assert price_bands(["2999.99", "3000", "5000", "10000", "20000", None], "RUB")["counts"] == [1] * 5
    assert price_bands(["3000", "20000", "50000"], "KZT")["counts"] == [1, 1, 1, 0, 0]
