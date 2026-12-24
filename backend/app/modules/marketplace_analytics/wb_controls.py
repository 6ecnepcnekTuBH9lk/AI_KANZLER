from collections import defaultdict
from decimal import Decimal

from .domain import decimal

DETAIL_CONTROLS = {
    "buyer_detail": "retailAmountSum",
    "payout_detail": "forPaySum",
    "logistics": "deliveryServiceSum",
    "storage": "paidStorageSum",
    "acceptance": "paidAcceptanceSum",
    "penalties": "penaltySum",
    "withholdings": "deductionSum",
    "wb_fee_adjustment": "additionalPaymentSum",
    "wb_cashback": "cashbackAmountSum",
    "wb_cashback_discount": "cashbackDiscountSum",
    "wb_cashback_fee": "cashbackCommissionChangeSum",
}
PAYOUT_DEDUCTIONS = set(DETAIL_CONTROLS) - {"buyer_detail", "payout_detail", "wb_cashback_discount"}
SUMMARY_CONTROLS = {
    **DETAIL_CONTROLS,
    "wb_payment_schedule": "paymentSchedule",
    "reported_payout": "bankPaymentSum",
}
SUMMARY_LABELS = {
    "buyer_detail": "reported_buyer_turnover",
    "payout_detail": "reported_goods_payout",
}
CENT = Decimal("0.01")
ZERO = Decimal(0)


def compare_wb_reports(db, span):
    """Match accounting controls by report, date and currency before totaling the period."""
    start, end = span.start.isoformat(), span.end.isoformat()
    summary, details = defaultdict(dict), defaultdict(dict)
    for row in db.execute(
        "SELECT scope,day,currency,reference,kind,state,count(amount)=count(*) complete,"
        "decimal_sum(amount) amount FROM events WHERE day BETWEEN ? AND ? AND market='wb' AND reference<>'' "
        "AND kind IN ('report_component','settlement','wb_control') "
        "AND ((source='wb-finance' AND kind='report_component') "
        "OR (source='wb-settlement' AND kind IN ('settlement','wb_control'))) "
        "GROUP BY scope,day,currency,reference,kind,state",
        (start, end),
    ):
        is_detail = row["kind"] == "report_component"
        if is_detail and row["state"] not in DETAIL_CONTROLS:
            continue
        target = details if is_detail else summary
        ident = (row["scope"], row["day"], row["currency"], row["reference"])
        target[ident][row["state"]] = decimal(row["amount"]) if row["complete"] else None
    counts = {
        "summary_reports": len(summary),
        "detail_reports": len(details),
        "column_matches": 0,
        "payout_matches": 0,
        "payment_schedule": ZERO,
    }
    for ident, control in summary.items():
        amounts = {name: control.get(SUMMARY_LABELS.get(name, name)) for name in SUMMARY_CONTROLS}
        if ident[2] != "RUB" or None in amounts.values():
            continue
        counts["payment_schedule"] += amounts["wb_payment_schedule"]
        if ident in details and all(
            details[ident].get(name, ZERO) is not None
            and details[ident].get(name, ZERO).quantize(CENT) == amounts[name].quantize(CENT)
            for name in DETAIL_CONTROLS
        ):
            counts["column_matches"] += 1
        payout = (
            amounts["payout_detail"]
            - amounts["wb_payment_schedule"]
            - sum(amounts[name] for name in PAYOUT_DEDUCTIONS)
        )
        if payout.quantize(CENT) == amounts["reported_payout"].quantize(CENT):
            counts["payout_matches"] += 1
    counts["complete"] = bool(
        summary and counts["column_matches"] == len(summary) == len(details) == counts["payout_matches"]
    )
    return counts
