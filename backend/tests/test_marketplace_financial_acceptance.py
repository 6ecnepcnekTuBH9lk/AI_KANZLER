import json
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest
from app.modules.marketplace_analytics import operational, ozon_costs
from app.modules.marketplace_analytics.domain import Window
from app.modules.marketplace_analytics.finance import sufficient_coverage, yandex_expenses
from app.modules.marketplace_analytics.overview import KEYS, comparison
from app.modules.marketplace_analytics.ozon_accruals import TYPES
from app.modules.marketplace_analytics.ozon_history import restore_history
from app.modules.marketplace_analytics.queries import Filters
from app.modules.marketplace_analytics.storage import Storage


@pytest.mark.parametrize("model", ["FBO", "FBS"])
def test_item_buyout_only_once_and_partial_returns(monkeypatch, model):
    item = {"sku": "A", "id": "a", "sellerAgreedPrice": {"amount": 12345, "currency": "RUB"}}
    items = [item, {**item, "sku": "B", "id": "b"}, {**item, "sku": "C", "id": "c"}]
    statuses = [
        {"createdAt": f"2026-12-{day}T10:00:00Z", "sku": sku, "status": {"description": state}}
        for day, sku, state in [
            (10, "A", "Delivered"), (10, "A", "Delivered"), (11, "A", "Claimed used"),
            (17, "A", "Claimed ok"), (18, "A", "Refunded"), (10, "B", "Cancelled"),
            (10, "C", "Not purchased"),
        ]
    ]
    scope = {"seller_id": "seller", "model": model, "primary": False}
    key = "lamoda-" + model.lower()
    orders = SimpleNamespace(key=key + "-orders")
    history = SimpleNamespace(key=key + "-order_statuses")
    pages = [
        {"scope": {**scope, "endpoint": "/v2/orders/order"}, "response": {"items": items}},
        {"scope": {**scope, "endpoint": "/v2/orders/order/item-statuses"}, "response": {"statuses": statuses}},
    ]
    monkeypatch.setattr(operational, "pages", lambda source: [pages[int(source is history)]])
    days = ["2026-12-10", "2026-12-17", "2026-12-18"]
    events = operational.lamoda_operational([orders, history], days)[0].records
    assert [(e.day, e.kind, e.amount) for e in events] == [
        (days[0], "lamoda_buyout", Decimal("123.45")), (days[1], "lamoda_claim_return", Decimal("123.45")),
    ]
    assert events[1].sale_day == days[0]
    assert operational.lamoda_operational([orders, history], days[1:])[0].records == events[1:]
    items.append({**item, "id": "duplicate"})
    assert operational.lamoda_operational([orders, history], days) == []


def test_no_currency_inference():
    row = {"sellerAgreedPrice": {"amount": 90000, "currency": "KZT"}}
    assert operational.agreed_price(row) == ("KZT", Decimal(900))
    row["sellerAgreedPriceRub"] = {"amount": 10025, "currency": "RUB"}
    assert operational.agreed_price(row) == ("RUB", Decimal("100.25"))


@pytest.mark.parametrize("bonus,total,valid", [(None, 95, True), (15, 110, True), (15, 95, False)])
def test_daily_settlement_schema_and_fee(tmp_path, monkeypatch, bonus, total, valid):
    detail = {"quantity": 1, "amount": 100, "standard_fee": 5, "total": total}
    if bonus is not None:
        detail["bonus"] = bonus
    row = {"rowNumber": 1, "seller_price_per_instance": 170, "delivery_commission": detail}
    page = {"parameters": {"year": 2026, "month": 12, "day": 2}, "response": {"rows": [row]}}
    source = SimpleNamespace(key="ozon-realization_daily", ozon_realization_currency="RUB",
                             options={"_account_ref": "test"}, days=["2026-12-02"])
    monkeypatch.setattr(ozon_costs, "pages", lambda _: [page])
    with Storage(tmp_path).snapshot(write=True) as db:
        ozon_costs.daily_controls(db, [source])
        result = db.execute("SELECT buyer_amount,fee,report_total FROM ozon_daily_control").fetchone()
        assert bool(result) == valid
        if valid:
            assert tuple(result) == ("100", "5", str(total))
        del detail["amount"]
        ozon_costs.daily_controls(db, [source])
        assert not db.execute("SELECT * FROM ozon_daily_control").fetchall()
    assert TYPES["TemporaryPlacementsAgent"] == "storage"
    assert TYPES["VolumeWeightCharacteristicsProcessing"] == "order_processing"


@pytest.mark.parametrize("conflict", [False, True])
def test_restore_requires_exact_match_and_no_reuse(tmp_path, conflict):
    donor, target = Storage(tmp_path / "previous"), Storage(tmp_path / "next")
    sql = "INSERT INTO ozon_posting_movements VALUES('scope',?,0,'posting','sku',?,1,?,?)"
    with donor.snapshot(write=True) as db:
        db.execute("INSERT INTO publication VALUES(1,?)", (json.dumps({"id": "old"}),))
        db.execute(sql, ("sale", "2026-11-30", "100", "-5"))
        db.execute(sql, ("refund", "2026-12-08", "-100", "5"))
        db.execute("INSERT INTO ozon_posting_basis VALUES('scope','posting','sku','2026-11-30','i',1,'100','40','m',1)")
        db.execute("INSERT INTO ozon_return_links VALUES('scope','refund',0,'posting','sku','2026-11-30',1,'40')")
    with target.snapshot(write=True) as db:
        db.execute(sql, ("refund", "2026-12-08", "-100", "5"))
        if conflict:
            db.execute(sql, ("another", "2026-12-09", "-100", "5"))
        assert restore_history(db, donor.path, approved_keys=set()) == []
        assert db.execute("SELECT count(*) FROM ozon_return_links").fetchone()[0] == 0
        rows = restore_history(db, donor.path, approved_keys={("scope", "refund", 0)})
        assert rows[0]["status"] == ("conflict" if conflict else "restored")
    with target.snapshot(write=True) as db:
        assert not any(r["status"] == "restored" for r in restore_history(db, donor.path))
        assert db.execute("SELECT count(*) FROM ozon_return_links").fetchone()[0] == int(not conflict)


def test_service_date_and_unidentified_payments(tmp_path):
    span = Window(date(2026, 12, 10), date(2026, 12, 10))
    scope = Filters(market="yandex")
    rows = [{"source": "yandex-services", "metric": "commission", "lines": 1, "priced": 1, "currency": "RUB", "amount": "90"}]
    with Storage(tmp_path).snapshot(write=True) as db:
        assert yandex_expenses(db, scope, span, rows) is None
        db.execute("INSERT INTO coverage VALUES('yandex-services','2026-12-10','job','digest')")
        assert yandex_expenses(db, scope, span, rows) == 90
        rows.append({"source": "yandex-payments", "metric": "Оплата услуг Маркета", "amount": "-55"})
        assert yandex_expenses(db, scope, span, rows) == 90
        assert yandex_expenses(db, Filters(market="yandex", category="shirts"), span, rows) is None
        rows.append({"source": "yandex-payments", "metric": "Unknown adjustment", "amount": "100"})
        assert yandex_expenses(db, scope, span, rows) is None


def test_comparable_partial_results_and_sign_change():
    assert sufficient_coverage({"line_coverage": 98, "amount_coverage": 99})
    assert not sufficient_coverage({"line_coverage": 98, "amount_coverage": 60})
    status = {key: {"included": ["wb"], "comparable": ["wb"]} for key in KEYS}
    previous = dict.fromkeys(KEYS, 100) | {"metric_status": status}
    current = {**previous, "profit": -50, "ros": -3}
    delta = comparison(current, previous, True)
    assert delta["profit"]["absolute"] == -150 and delta["profit"]["relative"] is None
    assert delta["ros"]["absolute"] == -103
    assert comparison(current, {**previous, "net_sales": 0}, True)["net_sales"]["relative"] is None
    assert comparison(current, previous, False)["mup"]["reason"]


def test_partial_operational_signals_are_explicit():
    from app.modules.marketplace_analytics.recommendations import finance_signals

    now = {"profit": -5, "ros": -10, "basis": "operational",
           "financial_coverage": {"line_coverage": 98, "amount_coverage": 99}}
    before = {"profit": 30, "ros": 10, "basis": "realization"}
    row = {"market": "yandex", "title": "Маркет", "current": now, "previous": before}
    signals = finance_signals([row], True)
    assert len(signals) == 1 and signals[0]["previous"] is None
    assert signals[0]["quality"] == ["operational", "partial"]
    assert "98.00%" in signals[0]["limit"]
    now["profit"] = None
    assert finance_signals([row], True) == []


def test_ratio_composition_and_negative_contributor():
    from app.modules.marketplace_analytics.overview import combine

    def area(name, sales, cost, profit):
        state = {
            "complete": [name], "comparable": [name], "reasons": [],
            "operations": {"total": 1, "included": 1, "excluded": 0},
        }
        return {
            **dict.fromkeys(KEYS, 1),
            "net_sales": sales + 10, "profit": profit, "cost": cost,
            "mup": None if cost <= 0 else Decimal(sales) / cost,
            "ros": None if sales <= 0 else Decimal(profit) * 100 / sales,
            "finance_basis": "operational" if name.startswith("lamoda") else "realization",
            "costed_subset": {"net_sales": sales, "lines": 1, "total_lines": 1,
                              "amount": abs(sales), "total_amount": abs(sales)},
            "metric_status": dict.fromkeys(KEYS, state),
        }

    values = {
        "wb": area("wb", 300, 100, 75), "ozon": area("ozon", -50, -20, -25),
        "yandex": area("yandex", 150, 70, 30),
        "lamoda-fbo": area("lamoda-fbo", 300, 100, 200),
        "lamoda-fbs": area("lamoda-fbs", 200, 50, 150),
    }
    result = combine(list(values), values)
    assert result["cost"] == "300" and Decimal(result["mup"]) == 3
    assert result["profit"] == "80" and Decimal(result["ros"]) == 20
    assert result["metric_status"]["ros"]["denominator"] == 400
    assert result["metric_status"]["ros"]["included"] == ["wb", "ozon", "yandex"]
    assert result["metric_status"]["ros"]["operations"]["included"] == 3
    assert result["metric_status"]["mup"]["operations"]["included"] == 5
    lamoda = combine(["lamoda-fbo", "lamoda-fbs"], values)
    assert lamoda["profit"] is None and lamoda["ros"] is None
    assert lamoda["metric_status"]["profit"]["quality"] == ["unavailable"]


def test_financial_comparison_and_signals_use_same_thresholds():
    from app.modules.marketplace_analytics.finance import comparable_coverage
    from app.modules.marketplace_analytics.recommendations import finance_signals

    full = {"line_coverage": 100, "amount_coverage": 100}
    floor = {"line_coverage": 95, "amount_coverage": 95}
    assert comparable_coverage(floor, full)
    now = {"profit": -10, "ros": -1, "financial_coverage": floor}
    old = {"profit": 40, "ros": 20, "financial_coverage": full}
    row = {"market": "wb", "title": "WB", "current": now, "previous": old}
    assert len(finance_signals([row], True)) == 2
    assert finance_signals([{**row, "market": "lamoda-fbo"}], True) == []
    for field in floor:
        low = {**floor, field: Decimal("94.9999")}
        assert not comparable_coverage(low, full)
        assert finance_signals([{**row, "current": {**now, "financial_coverage": low}}], True) == []
        status = {"included": ["wb"], "comparable": ["wb"]}
        a = dict.fromkeys(KEYS, 40) | {"metric_status": {k: {**status, "cost_coverage": full} for k in KEYS}}
        b = dict.fromkeys(KEYS, 20) | {"metric_status": {k: {**status, "cost_coverage": low} for k in KEYS}}
        change = comparison(a, b, True)["profit"]
        assert change["reason"] and change["absolute"] is change["relative"] is None
