import csv
import json
from datetime import date
from decimal import Decimal
from hashlib import sha256
from types import SimpleNamespace
from zipfile import ZipFile

from app.modules.marketplace_analytics.adapters import Event
from app.modules.marketplace_analytics.domain import Window
from app.modules.marketplace_analytics.finance import report_finance
from app.modules.marketplace_analytics.inputs import Input
from app.modules.marketplace_analytics.market_reports import ClosureCurrency, realized_partner_scopes
from app.modules.marketplace_analytics.operational import (
    OperationalInput,
    compare_yandex_closures,
    retain_yandex_operational,
    value_operational_costs,
)
from app.modules.marketplace_analytics.ozon_costs import recover_returns, retain_movements
from app.modules.marketplace_analytics.ozon_postings import (
    PostingAccrual,
    posting_accruals,
    posting_lines,
    posting_models,
)
from app.modules.marketplace_analytics.queries import Filters, snapshot
from app.modules.marketplace_analytics.service import insert_events, link_costs, preserve_wb_originals
from app.modules.marketplace_analytics.storage import Storage
from app.modules.marketplace_analytics.wb_controls import SUMMARY_CONTROLS
from app.modules.product_matching.sources import Scope
from app.shared.marketplaces.ozon.realization import POSTING_REQUIRED
from app.shared.marketplaces.yandex_market.sources import report_requests

SPAN = Window(date(2026, 12, 10), date(2026, 12, 16))
DAYS = tuple(day.isoformat() for day in SPAN.days())


def source(tmp_path, name, payload):
    raw = ("[\n" + json.dumps({"response": payload}, ensure_ascii=False) + "\n]").encode()
    path = tmp_path / (name + ".json")
    path.write_bytes(raw)
    return Input(name, "fixture", {}, path, sha256(raw).hexdigest(), len(raw), DAYS)


def coverage(db, *sources):
    db.executemany(
        "INSERT INTO coverage VALUES(?,?,'fixture','fixture')",
        [(source, day) for source in sources for day in DAYS],
    )


def test_ozon_daily_confirmed_currency_values_sales_without_fictitious_return_link(tmp_path):
    body = {
        "rows": [
            {
                "rowNumber": 1,
                "item": {"sku": 123},
                "seller_price_per_instance": "100",
                "delivery_commission": {"quantity": 2, "amount": "160"},
                "return_commission": {"quantity": 1, "amount": "80"},
            }
        ]
    }
    day = date.fromisoformat(DAYS[0])
    raw = (
        "[\n"
        + json.dumps({"response": body, "parameters": {"year": day.year, "month": day.month, "day": day.day}})
        + "\n]"
    ).encode()
    path = tmp_path / "ozon.json"
    path.write_bytes(raw)
    input = Input(
        "ozon-realization_daily",
        "fixture",
        {"_account_ref": "test"},
        path,
        sha256(raw).hexdigest(),
        len(raw),
        DAYS,
    )
    master = SimpleNamespace(
        version={"id": "master"}, iter_item_costs=lambda _: [("product", "2026-12-01", "2", "40")]
    )
    with Storage(tmp_path).snapshot(write=True) as db:
        coverage(db, "ozon-realization_daily")
        insert_events(db, input, None, None)
        db.execute("UPDATE events SET item='product',base_units=units")
        link_costs(db, master, 1)
        values = {row["kind"]: row["book_cost"] for row in db.execute("SELECT kind,book_cost FROM events")}
        assert Decimal(values["report_sale"]) == 80 and values["report_return"] is None
        assert db.execute("SELECT count(*) FROM return_basis").fetchone()[0] == 0
        result = report_finance(db, Filters(market="ozon"), SPAN)
        assert result["gross_sales"] == 160 and result["refunds"] == 80
        assert result["cost"] is None and result["mup"] is None

        def movement(identifier, posting, day, amount, units=1):
            return {"accrual_id": identifier, "date": day, "accrued_category": "POSTING", "unit_number": posting,
                    "posting": {"products": [{"sku": 123, "quantity": units, "commission": {
                        "seller_price": {"amount": amount, "currency": "RUB"},
                        "commission": {"amount": 0, "currency": "RUB"},
                    }}]}}

        accruals = source(tmp_path, "ozon-finance", {"accruals": [
            movement(1, "original", "2026-12-09", 100), movement(2, "original", DAYS[0], -100),
            movement(3, "new", DAYS[0], 200, 2),
            movement(4, "offset", DAYS[0], 100), movement(5, "offset", DAYS[0], -100),
        ]})
        accruals.options["_account_ref"] = "test"
        accruals.days = ("2026-12-09", *DAYS)
        retain_movements(db, [accruals])
        retain_movements(db, [accruals])
        assert db.execute("SELECT count(*) FROM ozon_posting_movements").fetchone()[0] == 5
        recover_returns(db, [input], master, 1)
        assert db.execute("SELECT count(*) FROM ozon_return_links").fetchone()[0] == 1
        assert report_finance(db, Filters(market="ozon"), SPAN)["cost"] == 40
        # The retained posting basis survives source rotation and a fresh normalization of the daily report.
        db.execute("UPDATE events SET book_cost=NULL WHERE kind='report_return'")
        recover_returns(db, [input], master, 1)
        assert report_finance(db, Filters(market="ozon"), SPAN)["cost"] == 40


def test_ozon_accrual_dictionary_and_current_commission_field(tmp_path):
    path = tmp_path / "accruals.json"
    raw = (
        "[\n"
        + json.dumps(
            {
                "response": {
                    "accrual_types": [
                        {"id": 1, "name": "PackingFee"},
                        {"id": 2, "name": "CourierDeliveryReinvoiceReturn"},
                    ],
                    "accruals": [
                        {
                            "accrual_id": 1,
                            "date": DAYS[0],
                            "accrued_category": "POSTING",
                            "unit_number": "shipment",
                            "total_amount": {"amount": -15, "currency": "RUB"},
                            "posting": {
                                "products": [
                                    {
                                        "sku": 17,
                                        "commission": {
                                            "sale_commission": None,
                                            "commission": {"amount": -10, "currency": "RUB"},
                                        },
                                        "delivery": {
                                            "services": [
                                                {"type_id": 1, "accrued": {"amount": -7, "currency": "RUB"}},
                                                {"type_id": 2, "accrued": {"amount": 2, "currency": "RUB"}},
                                            ]
                                        },
                                    }
                                ]
                            },
                        }
                    ],
                }
            }
        )
        + "\n]"
    ).encode()
    path.write_bytes(raw)
    input = Input(
        "ozon-finance", "fixture", {"_account_ref": "test"}, path, sha256(raw).hexdigest(), len(raw), DAYS
    )
    expenses = {event.status: event.amount for event in input.events() if event.kind == "report_component"}
    assert expenses == {
        "commission": Decimal(10),
        "order_processing": Decimal(7),
        "logistics_rebill": Decimal(-2),
    }


def test_wb_signed_return_cost_and_expense_reconciliation(tmp_path):
    sale = {
        "rrDate": DAYS[0],
        "saleDt": DAYS[0],
        "reportId": 101,
        "rrdId": 1,
        "srid": "operation",
        "docTypeName": "Продажа",
        "sellerOperName": "Продажа",
        "currency": "RUB",
        "quantity": 2,
        "retailPriceWithDisc": "100",
        "retailAmount": "192",
        "forPay": "174",
        "vw": "12",
        "vwNds": "4",
        "ppvzReward": "0",
        "acquiringFee": "2",
        "deliveryService": "5",
    }
    refund = {
        **sale,
        "rrDate": DAYS[1],
        "reportId": 102,
        "rrdId": 2,
        "docTypeName": "Возврат",
        "sellerOperName": "Возврат",
        "quantity": 1,
        "retailAmount": "96",
        "forPay": "87",
        "vw": "6",
        "vwNds": "2",
        "acquiringFee": "1",
        "deliveryService": "0",
    }
    detail = source(tmp_path, "wb-finance", [sale, refund])
    common = {field: "0" for field in SUMMARY_CONTROLS.values()}
    totals = source(
        tmp_path,
        "wb-settlement",
        [
            {
                **common,
                "reportId": 101,
                "dateFrom": DAYS[0],
                "dateTo": DAYS[0],
                "currency": "RUB",
                "bankPaymentSum": "169",
                "forPaySum": "174",
                "retailAmountSum": "192",
                "deliveryServiceSum": "5",
            },
            {
                **common,
                "reportId": 102,
                "dateFrom": DAYS[1],
                "dateTo": DAYS[1],
                "currency": "RUB",
                "bankPaymentSum": "-87",
                "forPaySum": "-87",
                "retailAmountSum": "-96",
            },
        ],
    )
    master = SimpleNamespace(
        version={"id": "master"},
        iter_item_costs=lambda _: [
            ("product", "2026-12-01", "2", "40"),
            ("product", DAYS[1], "10", "100"),
        ],
    )
    with Storage(tmp_path).snapshot(write=True) as db:
        coverage(db, "wb-finance", "wb-settlement")
        insert_events(db, detail, None, None)
        insert_events(db, totals, None, None)
        db.execute(
            "UPDATE events SET item='product',base_units=units WHERE kind IN ('report_sale','report_return')"
        )
        link_costs(db, master, 1)
        result = report_finance(db, Filters(market="wb"), SPAN)
        assert result["refunds"] == 100 and result["net_sales"] == 100
        assert result["cost"] == 40 and result["mup"] == Decimal("2.5")
        assert result["expenses"] == 18 and result["profit"] == 42 and result["ros"] == 42
        assert result["payout"] == 82 and result["state"] == "reconciled"
        assert result["reconciliation"]["column_matches"] == 2
        assert result["reconciliation"]["payout_matches"] == 2
        db.execute("INSERT INTO publication VALUES(1,?)", (json.dumps({
            "published_at": "2026-12-17T00:00:00Z", "current": SPAN.payload(),
            "previous": {"start": "2026-12-03", "end": "2026-12-09"}, "ozon_order_method": "postings_v1",
        }),))
        view = snapshot(db, Filters(), "overview")
        assert view["current"]["net_sales"] == "100" and view["current"]["net_units"] == 1
        assert view["current"]["mup"] == "2.5" and view["current"]["profit"] == "42"
        assert view["current"]["metric_status"]["net_sales"]["included"] == ["wb"]
        assert sum(Decimal(row["net_sales"]) for row in view["categories"] if row["net_sales"] is not None) == 100
        assert view["changes"]["net_sales"] is None
        assert snapshot(db, Filters(market="lamoda"), "overview")["current"]["net_sales"] is None
        db.execute(
            "UPDATE events SET amount=CASE reference WHEN '101' THEN '168' ELSE '-86' END "
            "WHERE state='reported_payout'"
        )
        result = report_finance(db, Filters(market="wb"), SPAN)
        assert result["mup"] == Decimal("2.5") and result["payout"] == 82
        assert result["reconciliation"]["payout_matches"] == 0
        assert result["expenses"] is None and result["profit"] is None and result["ros"] is None
        db.execute("UPDATE events SET book_cost=NULL WHERE kind='report_return'")
        partial = report_finance(db, Filters(market="wb"), SPAN)
        assert partial["mup"] is None and partial["evaluated"]["mup"] == Decimal("2.5")
        assert partial["evaluated"]["net_sales"] == 200 and partial["net_sales"] == 100
        assert partial["evaluated"]["line_coverage"] == 50
        assert round(partial["evaluated"]["amount_coverage"], 2) == Decimal("66.67")
        assert partial["evaluated"]["profit"] is None
        db.execute("UPDATE events SET amount=CASE reference WHEN '101' THEN '169' ELSE '-87' END WHERE state='reported_payout'")
        partial = report_finance(db, Filters(market="wb"), SPAN)
        assert partial["evaluated"]["profit"] == 102
        assert partial["evaluated"]["ros"] == 51
        assert snapshot(db, Filters(market="wb"), "overview")["current"]["profit"] == "102"


def test_wb_withholding_is_exposed_separately_without_second_expense(tmp_path):
    withholding = source(tmp_path, "wb-finance", [{"rrDate": DAYS[0], "reportId": 101, "rrdId": 1,
                                                   "sellerOperName": "Удержание", "currency": "RUB",
                                                   "deduction": "3000000", "bonusTypeName": "Услуга по договору"}])
    with Storage(tmp_path).snapshot(write=True) as db:
        insert_events(db, withholding, None, None)
        result = report_finance(db, Filters(market="wb"), SPAN)
        expenses = [row for row in result["components"] if row["metric"] == "withholdings"]
        assert len(expenses) == 1 and Decimal(expenses[0]["amount"]) == 3000000
        assert result["wb_withholdings"][0]["label"] == "Услуга по договору"
        assert Decimal(result["wb_withholdings"][0]["amount"]) == 3000000


def test_yandex_closing_report_distinguishes_realized_refunds_and_unverified_currency(tmp_path):
    archive = tmp_path / "realization-0001.zip"
    with ZipFile(archive, "w") as file:
        file.writestr(
            "delivered.csv",
            "PARTNER_ID,YOUR_SKU,ORDER_ID,DELIVERY_DATE,DELIVERED_COUNT,DELIVERED_PRICE_SUM_WITH_VAT_AND_DISCOUNTS\n9,TEST,17,10.12.2026,2,101.55\n",
        )
        file.writestr(
            "returned.csv",
            "PARTNER_ID,YOUR_SKU,ORDER_ID,DELIVERY_DATE,RETURN_WAREHOUSE_OR_SC_ACCEPT_DATE,RETURNED_COUNT,RETURN_PRICE_SUM_WITH_VAT_AND_DISCOUNTS\n9,TEST,17,10.12.2026,12.12.2026,1,40.25\n",
        )
        file.writestr("unredeemed.csv", "ORDER_ID\n15\n")
    report = {
        "filename": archive.name,
        "bytes": archive.stat().st_size,
        "sha256": sha256(archive.read_bytes()).hexdigest(),
        "state": "saved",
        "parameters": {"campaignId": 9},
        "sheets": [{"name": name} for name in ("delivered.csv", "returned.csv", "unredeemed.csv")],
    }
    value = Input(
        "yandex-realization",
        "fixture",
        {"_key_revision": "key", "_shops": [{"campaign_id": 9, "business_id": 7}]},
        tmp_path,
        "fixture",
        0,
        DAYS,
        reports=(report,),
    )
    events = list(value.events())
    assert [(row.kind, row.day, row.amount) for row in events] == [
        ("report_sale", DAYS[0], Decimal("101.55")),
        ("report_return", DAYS[2], Decimal("40.25")),
    ]
    assert events[0].original == events[1].original
    with Storage(tmp_path).snapshot(write=True) as db:
        coverage(db, "yandex-realization")
        insert_events(db, value, None, None)
        outcome = report_finance(db, Filters(market="yandex"), SPAN)
        assert outcome["covered_days"] == 7 and outcome["gross_sales"] is None and outcome["ros"] is None
        value.currency_evidence = (ClosureCurrency("9", "2026-12", "old", "a" * 64, "RUB"),)
        assert {row.currency for row in value.events()} == {""}
        value.currency_evidence = (ClosureCurrency("9", "2026-12", "key", "a" * 64, "RUB"),)
        assert realized_partner_scopes([value]) == {("key", "9"): "9"}
        db.execute("DELETE FROM events")
        insert_events(db, value, None, None)
        outcome = report_finance(db, Filters(market="yandex"), SPAN)
        assert outcome["net_sales"] == Decimal("61.30") and outcome["mup"] is None
        coverage(db, "yandex-orders_report", "yandex-payments")
        scope = Scope("yandex", "business")
        insert_events(db, OperationalInput("yandex-orders_report", [
            Event(DAYS[0], "operational_report_sale", "sale", "17", scope, 2, Decimal("101.55"), "RUB", ()),
            Event(DAYS[2], "operational_report_return", "return", "17", scope, 1, Decimal("39.25"), "RUB", ()),
        ]), None, None)
        retain_yandex_operational(db)
        compare_yandex_closures(db, [value])
        comparisons = report_finance(db, Filters(market="yandex"), SPAN)["yandex_closure_checks"]
        assert len(comparisons) == 14
        discrepancy = [row for row in comparisons if Decimal(row["amount_difference"]) != 0]
        assert discrepancy == [{"day": DAYS[2], "kind": "report_return", "units_difference": 0, "amount_difference": "-1.00"}]


def test_yandex_operational_mup_excludes_return_with_future_delivery(tmp_path):
    master = SimpleNamespace(iter_item_costs=lambda _: [("product", "2026-12-01", "2", "40")])
    scope = Scope("yandex", "business")
    operations = OperationalInput("yandex-orders_report", [
        Event(DAYS[2], "operational_report_sale", "sale", "order", scope, 2, Decimal(200), "RUB", (), sale_day=DAYS[2]),
        Event(DAYS[1], "operational_report_return", "return", "order", scope, 1, Decimal(100), "RUB", (), sale_day=DAYS[2]),
    ])
    with Storage(tmp_path).snapshot(write=True) as db:
        coverage(db, "yandex-orders_report", "yandex-payments")
        insert_events(db, operations, None, None)
        db.execute("UPDATE events SET item='product',base_units=units")
        value_operational_costs(db, master)
        outcome = report_finance(db, Filters(market="yandex"), SPAN)
        assert outcome["basis"] == "operational" and outcome["net_sales"] == 100 and outcome["net_market_units"] == 1
        assert outcome["evaluated"]["net_sales"] == 200 and outcome["evaluated"]["mup"] == Decimal("2.5")
        assert outcome["valued_lines"] == 1 and outcome["goods_lines"] == 2
        assert outcome["evaluated"]["profit"] is None


def test_wb_history_only_persists_the_needed_sale_anchor(tmp_path):
    sale = {
        "rrDate": "2026-11-30",
        "saleDt": "2026-11-29",
        "reportId": 4,
        "rrdId": 1,
        "srid": "original",
        "sku": "test",
        "docTypeName": "Продажа",
        "sellerOperName": "Продажа",
        "quantity": 2,
        "retailPriceWithDisc": "120",
        "currency": "RUB",
    }
    old = source(tmp_path, "wb-finance", [sale, {**sale, "rrdId": 2, "srid": "different"}])
    old.days = ("2026-11-30",)
    historic = list(old.events())
    refund = {
        **sale,
        "rrDate": DAYS[0],
        "reportId": 5,
        "rrdId": 3,
        "sellerOperName": "Возврат",
        "docTypeName": "Возврат",
        "quantity": 1,
    }
    body = source(tmp_path, "wb-finance", [refund])
    master = SimpleNamespace(
        version={"id": "master"},
        item_categories=lambda _: [],
        matching_variants=lambda _: [],
        package_ratios=lambda _: [("pack", 2, 1)],
        iter_item_costs=lambda _: [("product", "2026-11-01", "2", "40")],
    )
    target = {"item": "product", "characteristic": "size", "packages": ["pack"]}
    mapping = SimpleNamespace(
        revision=7,
        resolve_external_identifiers_batch=lambda keys: {key: ["test"] for key in keys},
        get_mappings_batch=lambda _: {"test": {"mapping": target, "decision": {"quantity_valid": True}}},
    )
    with Storage(tmp_path).snapshot(write=True) as db:
        insert_events(db, body, mapping, master)
        assert preserve_wb_originals(db, historic, mapping, master, DAYS[0]) == 1
        link_costs(db, master, mapping.revision)
        assert db.execute("SELECT count(*) FROM sale_basis").fetchone()[0] == 1
        assert [
            (r["kind"], Decimal(r["book_cost"]))
            for r in db.execute("SELECT * FROM events WHERE kind IN ('report_sale','report_return')")
        ] == [
            ("report_return", Decimal(80)),
        ]


def test_ozon_postings_only_link_matching_posting_and_sku(tmp_path):
    path = tmp_path / "closed.csv"
    with path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=sorted(POSTING_REQUIRED))
        writer.writeheader()
        common = {
            "posting_posting_number": "test-posting",
            "posting_created_date": "2026-11-1",
            "item_sku": "777",
            "item_offer_id": "ARTICLE",
            "seller_price_per_instance": "70",
        }
        writer.writerow(
            {
                **common,
                "row_number": "1",
                "delivery_commission_quantity": "2",
                "return_commission_quantity": "0",
            }
        )
        writer.writerow(
            {
                **common,
                "row_number": "2",
                "delivery_commission_quantity": "0",
                "return_commission_quantity": "1",
            }
        )
        writer.writerow(
            {
                **common,
                "row_number": "3",
                "item_sku": "888",
                "delivery_commission_quantity": "0",
                "return_commission_quantity": "1",
            }
        )
    reports = list(
        posting_lines(
            path,
            sha256(path.read_bytes()).hexdigest(),
            "account",
            posting_models(
                (),
                [
                    PostingAccrual("account", "test-posting", "777", "55", DAYS[0], "Fbo", "7", None, ""),
                    PostingAccrual("other", "test-posting", "888", "56", DAYS[0], "Fbs", "7", None, ""),
                    PostingAccrual("account", "other", "888", "57", DAYS[0], "Fbo", "7", None, ""),
                ],
            ),
        )
    )
    assert [(row.operation, row.model, row.original) for row in reports] == [
        ("sale", "FBO", ""),
        ("return", "FBO", "1"),
        ("return", "", ""),
    ]


def test_ozon_accrual_link_preserves_scheme_currency_and_accrual_day(tmp_path):
    payload = {
        "accrual_id": 5,
        "date": DAYS[0],
        "unit_number": "test-posting",
        "accrued_category": "POSTING",
        "posting": {
            "delivery_schema": "FboSelect",
            "products": [
                {"sku": 777, "commission": {"sale_commission": {"amount": "-2", "currency": "RUB"}}}
            ],
        },
    }
    input_file = source(
        tmp_path, "ozon-finance", {"accruals": [payload, {**payload, "accrued_category": "ITEM"}]}
    )
    input_file.options["_account_ref"] = "account"
    accruals = list(posting_accruals([input_file]))
    assert accruals == [
        PostingAccrual(
            "account",
            "test-posting",
            "777",
            "5",
            DAYS[0],
            "FboSelect",
            "SaleCommission",
            Decimal(-2),
            "RUB",
        )
    ]
    assert not posting_models((), accruals)


def test_boost_uses_business_and_non_overlapping_intervals():
    rows = list(
        report_requests(
            "boost",
            [{"business_id": 1, "campaign_id": 3}, {"business_id": 1, "campaign_id": 4}],
            {"mode": "full", "start": "2026-12-03", "end": "2026-12-16"},
        )
    )
    assert rows == [
        {"businessId": 1, "dateFrom": "2026-12-03", "dateTo": "2026-12-09"},
        {"businessId": 1, "dateFrom": "2026-12-10", "dateTo": "2026-12-16"},
    ]
