import json
from contextlib import contextmanager
from contextvars import ContextVar
from decimal import Decimal, localcontext

from app.modules.master_data.catalog import text_order

from .cost_audit import coverage_by_operation
from .domain import decimal, finance_metrics
from .operational import LAMODA_KINDS, YANDEX_KINDS
from .wb_controls import compare_wb_reports

REALIZATION = {"wb": "wb-finance", "ozon": "ozon-realization_daily", "yandex": "yandex-realization"}
PROFIT_AREAS = ("wb", "ozon", "yandex")
FINANCIAL_AREAS = (*PROFIT_AREAS, "lamoda-fbo", "lamoda-fbs")
MIN_COVERAGE = Decimal(95)
MAX_COVERAGE_CHANGE = Decimal(5)
COVERAGE_FIELDS = ("line_coverage", "amount_coverage")
COMPONENTS = {
    "commission": "Комиссия",
    "logistics": "Логистика",
    "logistics_rebill": "Перевыставленная логистика",
    "storage": "Хранение",
    "acceptance": "Приемка",
    "acquiring": "Эквайринг",
    "payment_transfer": "Перевод платежей",
    "advertising": "Реклама и продвижение",
    "withholdings": "Удержания",
    "penalties": "Штрафы",
    "compensations": "Компенсации и доплаты",
    "order_processing": "Обработка заказов",
    "other_services": "Прочие услуги",
    "goods_payout": "Начислено за товар",
    "buyer_turnover": "Оборот по ценам покупателя",
    "cash_transactions": "Платежные транзакции",
    "payment_orders": "Платежные поручения",
    "reported_payout": "Итого к оплате по отчету",
    "reported_goods_payout": "Контроль начисления за товар",
    "reported_buyer_turnover": "Контроль оборота по ценам покупателя",
    "payout_detail": "Сверка начислений по детализации",
    "buyer_detail": "Сверка оборота по детализации",
    "wb_fee_adjustment": "Корректировка вознаграждения WB",
    "wb_cashback": "Удержания по программе лояльности",
    "wb_cashback_fee": "Стоимость участия в программе лояльности",
    "wb_cashback_discount": "Скидка по программе лояльности",
    "wb_buyer_basis": "Разница цен продавца и покупателя",
    "wb_pickup_fee": "Возмещение услуг ПВЗ",
    "wb_rounding": "Округление начислений",
    "unclassified_accrual": "Не классифицированные начисления Ozon",
}
EXPENSES = {
    "commission",
    "logistics",
    "storage",
    "acceptance",
    "acquiring",
    "payment_transfer",
    "advertising",
    "withholdings",
    "penalties",
    "order_processing",
    "other_services",
    "wb_cashback",
    "wb_cashback_fee",
    "wb_buyer_basis",
    "wb_pickup_fee",
    "wb_rounding",
}


def wb_reconciliation(db, filters, span, components, net_sales):
    if (
        filters.market != "wb"
        or any(
            getattr(filters, field)
            for field in ("q", "product", "article", "category", "brand", "collection", "size", "shop")
        )
        or completeness(db, "wb-settlement", span) != len(span.days())
    ):
        return None, None, None, None
    checks = compare_wb_reports(db, span)
    amounts = {
        row["metric"]: decimal(row["amount"])
        for row in components
        if row["currency"] == "RUB"
        and row["priced"] == row["lines"]
        and row["source"] in {"wb-finance", "wb-settlement"}
    }
    payout = amounts.get("reported_payout")
    essential = {
        "buyer_detail",
        "payout_detail",
        "commission",
        "acquiring",
        "reported_payout",
        "reported_buyer_turnover",
        "reported_goods_payout",
    }
    if (
        not checks["complete"]
        or net_sales is None
        or not essential.issubset(amounts)
        or any(amounts[metric] is None for metric in essential)
    ):
        return None, None, payout, checks
    if (
        amounts["buyer_detail"] != amounts["reported_buyer_turnover"]
        or amounts["payout_detail"] != amounts["reported_goods_payout"]
    ):
        return None, None, payout, checks
    where, args = filters.where(span)
    if db.execute(f"SELECT 1 FROM events WHERE {where} AND kind='wb_cost_review' LIMIT 1", args).fetchone():
        return None, None, payout, {**checks, "seller_balance_matches": False}
    # Reconcile accruals before applying the payout schedule, which changes payment timing.
    expenses = sum((amounts.get(metric, Decimal(0)) for metric in EXPENSES), Decimal(0))
    compensation = amounts.get("compensations", Decimal(0))
    if (net_sales - expenses + compensation).quantize(Decimal("0.01")) != (
        payout + checks["payment_schedule"]
    ).quantize(Decimal("0.01")):
        return None, None, payout, {**checks, "seller_balance_matches": False}
    return expenses, compensation, payout, {**checks, "seller_balance_matches": True}


def completeness(db, source, span):
    if source is None:
        return 0
    return db.execute(
        "SELECT count(*) FROM coverage WHERE source=? AND day BETWEEN ? AND ?",
        (source, span.start.isoformat(), span.end.isoformat()),
    ).fetchone()[0]


def sufficient_coverage(subset):
    return bool(subset) and all(
        subset.get(field) is not None and decimal(subset[field]) >= MIN_COVERAGE
        for field in COVERAGE_FIELDS
    )


def comparable_coverage(current, previous):
    if current is None and previous is None:
        return True
    return sufficient_coverage(current) and sufficient_coverage(previous) and all(
        abs(decimal(current[field]) - decimal(previous[field])) <= MAX_COVERAGE_CHANGE
        for field in COVERAGE_FIELDS
    )


def finance_kinds(db, market, span):
    if market.startswith("lamoda-"):
        return LAMODA_KINDS
    if market == "yandex":
        full = completeness(db, REALIZATION[market], span) == len(span.days())
        if full:
            full = not db.execute("SELECT 1 FROM events WHERE market='yandex' AND day BETWEEN ? AND ? "
                                  "AND kind IN ('report_sale','report_return') AND (currency<>'RUB' OR amount IS NULL) LIMIT 1",
                                  (span.start.isoformat(), span.end.isoformat())).fetchone()
        if not full and all(completeness(db, source, span) == len(span.days()) for source in ("yandex-orders_report", "yandex-payments")):
            return YANDEX_KINDS
    return ("report_sale", "report_return")


def costed_subset(db, where, args, kinds=("report_sale", "report_return")):
    rows = db.execute(
        "SELECT kind,count(*) lines,decimal_sum(amount) amount,decimal_sum(book_cost) cost FROM events "
        f"WHERE {where} AND currency='RUB' AND amount IS NOT NULL AND book_cost IS NOT NULL "
        "AND kind IN (?,?) GROUP BY kind",
        (*args, *kinds),
    ).fetchall()
    if not rows:
        return None
    return evaluated_totals(rows, kinds)


def evaluated_totals(rows, kinds):
    indexed = {row["kind"]: row for row in rows}
    sold, returned = (indexed.get(kind) for kind in kinds)
    sale_amount = decimal(sold["amount"]) if sold else Decimal(0)
    refunds = decimal(returned["amount"]) if returned else Decimal(0)
    cost = (decimal(sold["cost"]) if sold else Decimal(0)) - (
        decimal(returned["cost"]) if returned else Decimal(0)
    )
    return {
        "lines": sum(row["lines"] for row in rows),
        "sales_lines": sold["lines"] if sold else 0,
        "return_lines": returned["lines"] if returned else 0,
        **finance_metrics(gross=sale_amount, refunds=refunds, cost=cost, expenses=None, compensation=None),
    }


def yandex_expenses(db, filters, span, components):
    if any(getattr(filters, k) for k in ("q", "product", "article", "category", "brand", "collection", "size", "shop")):
        return None
    if completeness(db, "yandex-services", span) != len(span.days()):
        return None
    # These transaction types settle amounts already reflected in sales or service prices.
    # New cash adjustments need a recognition rule before profit can be shown.
    settlements = {
        "Платеж покупателя", "Возврат платежа покупателя", "Оплата услуг Маркета",
        "Баллы за скидку Маркета", "Баллы за скидку Яндекс Плюс",
        "Возврат баллов за скидку Маркета", "Возврат баллов за скидку Яндекс Плюс",
        "Скидка за участие в совместных акциях", "Возврат скидки за участие в совместных акциях",
        "payment_orders",
    }
    recognized = {text_order(label) for label in settlements}
    if any(row["source"] == "yandex-payments" and text_order(row["metric"]) not in recognized
           for row in components):
        return None
    services = [row for row in components if row["source"] == "yandex-services"]
    if not services or any(row["metric"] not in EXPENSES or row["currency"] != "RUB"
                           or row["lines"] != row["priced"] for row in services):
        return None
    where, args = filters.where(span)
    if db.execute(f"SELECT 1 FROM events WHERE {where} AND kind='service_review' LIMIT 1", args).fetchone():
        return None
    return sum(decimal(row["amount"]) for row in services)


def ozon_reconciliation(db, filters, span, components):
    if filters.market != "ozon" or any(getattr(filters, name) for name in ("q", "product", "article", "category", "brand", "collection", "size", "shop")):
        return None
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='ozon_daily_control'").fetchone():
        return None
    start, end = span.start.isoformat(), span.end.isoformat()
    if completeness(db, "ozon-finance", span) != len(span.days()):
        return None
    controls = db.execute("SELECT * FROM ozon_daily_control WHERE day BETWEEN ? AND ?", (start, end)).fetchall()
    if len(controls) != len(span.days()) or len({row["scope"] for row in controls}) != 1:
        return None
    if any(row["currency"] != "RUB" or row["metric"] == "unclassified_accrual" or row["priced"] != row["lines"] for row in components):
        return None
    fields = ("seller_amount", "buyer_amount", "bonus", "coinvestment", "fee", "report_total")
    with localcontext(prec=48):
        daily = {name: sum(decimal(row[name]) for row in controls) for name in fields}
        ledger = db.execute("SELECT decimal_sum(seller_amount),decimal_sum(fee) FROM ozon_posting_movements "
                            "WHERE scope=? AND day BETWEEN ? AND ?", (controls[0]["scope"], start, end)).fetchone()
        amounts = {row["metric"]: decimal(row["amount"]) for row in components if row["source"] == "ozon-finance"}
        commission = amounts.get("commission", Decimal(0))
        compensation = amounts.get("compensations", Decimal(0))
        expenses = sum(value for metric, value in amounts.items() if metric != "compensations")
        accrued = db.execute("SELECT count(*) lines,count(amount) priced,decimal_sum(amount) amount,count(CASE WHEN currency='RUB' THEN 1 END) rub "
                             "FROM events WHERE market='ozon' AND kind='accrual' AND day BETWEEN ? AND ?", (start, end)).fetchone()
        actual = decimal(accrued["amount"])
        before_fee = daily["buyer_amount"] + daily["bonus"] + daily["coinvestment"]
        bridge = daily["seller_amount"] - before_fee
        expected = daily["report_total"] - (expenses - commission) + compensation
        complete = (actual is not None and accrued["lines"] == accrued["priced"] == accrued["rub"]
                    and decimal(ledger[0]) == daily["seller_amount"] and decimal(ledger[1]) == -daily["fee"]
                    and daily["fee"] == commission and daily["buyer_amount"] + daily["bonus"] + daily["coinvestment"] - daily["fee"] == daily["report_total"]
                    and expected == actual)
        credited = None
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='ozon_recognition'").fetchone():
            linked = db.execute(
                "SELECT count(*),count(r.operation),decimal_sum(CASE WHEN e.book_cost IS NOT NULL THEN r.bonus END),"
                "decimal_sum(CASE WHEN e.book_cost IS NOT NULL THEN r.coinvestment END) "
                "FROM events e LEFT JOIN ozon_recognition r ON r.scope=e.scope AND r.operation=e.operation "
                "AND r.day=e.day AND e.state='buyer_amount' WHERE e.market='ozon' "
                "AND e.kind IN ('report_sale','report_return') AND e.day BETWEEN ? AND ?", (start, end)
            ).fetchone()
            if linked[0] and linked[0] == linked[1] and linked[2] is not None:
                credited = decimal(linked[2]) + decimal(linked[3])
        return {**daily, "expenses": expenses, "compensation": compensation, "accrual_total": actual,
                "evaluated_credits": credited, "buyer_with_credits": before_fee,
                "expected_total": expected, "seller_basis_difference": bridge, "complete": complete}


def lamoda_summary(db, where, args):
    rows = [dict(row) for row in db.execute(
        f"SELECT kind,currency,count(*) lines,sum(units) units,count(book_cost) valued_lines,count(amount) priced_lines,decimal_sum(amount) agreed_amount,"
        f"decimal_sum(book_cost) cost,decimal_sum(CASE WHEN book_cost IS NOT NULL THEN amount END) valued_amount "
        f"FROM events WHERE {where} AND kind IN (?,?) GROUP BY kind,currency", (*args, *LAMODA_KINDS)
    )]
    for row in rows:
        amount = decimal(row["agreed_amount"])
        row["line_coverage"] = Decimal(row["valued_lines"]) * 100 / row["lines"]
        row["amount_coverage"] = (decimal(row["valued_amount"]) or Decimal(0)) * 100 / amount if amount and row["priced_lines"] == row["lines"] else None
    return rows


def finance_window(db, market, span):
    source = REALIZATION.get(market)
    required_days = len(span.days())
    covered_days = completeness(db, source, span)
    kinds = finance_kinds(db, market, span)
    lamoda = kinds == LAMODA_KINDS
    if lamoda:
        source = market + "-order_statuses"
        covered_days = min(completeness(db, key, span) for key in (source, market + "-orders"))
    elif kinds == YANDEX_KINDS:
        source = "yandex-orders_report"
        covered_days = min(completeness(db, key, span) for key in (source, "yandex-payments"))
    return kinds, source, covered_days, required_days


# Reuse the same report only inside one publication transaction. Detailed reports
# are computed first and include everything consumed by the KPI projections.
_prepared = ContextVar("prepared_finance", default=None)


@contextmanager
def reuse_reports():
    token = _prepared.set({})
    try:
        yield
    finally:
        _prepared.reset(token)


def report_finance(db, filters, span, *, include_details=True):
    prepared = _prepared.get()
    if prepared is None:
        return _report_finance(db, filters, span, include_details=include_details)
    key = (db, span, tuple(filters.model_dump().items()))
    if key not in prepared:
        prepared[key] = _report_finance(db, filters, span, include_details=True)
    return prepared[key]


def _report_finance(db, filters, span, *, include_details):
    kinds, source, covered_days, required_days = finance_window(db, filters.market, span)
    lamoda = kinds == LAMODA_KINDS
    operational = lamoda or kinds == YANDEX_KINDS
    where, args = filters.where(span)
    rows = db.execute(
        "SELECT kind,currency,count(*) lines,count(amount) priced, count(book_cost) valued,count(nullif(item,'')) mapped,"
        "count(base_units) normalized, count(units) sized, sum(units) units,"
        "decimal_sum(amount) amount,decimal_sum(book_cost) book_cost,"
        "decimal_sum(base_units) base_units FROM events "
        f"WHERE {where} AND kind IN (?,?, 'finance_review') GROUP BY kind,currency",
        (*args, *kinds),
    ).fetchall()
    indexed = {(row["kind"], row["currency"]): row for row in rows}
    sales = indexed.get((kinds[0], "RUB"))
    returns = indexed.get((kinds[1], "RUB"))
    domain_rows = [row for row in rows if row["kind"] in kinds]
    has_unpriced = any(row["currency"] == "" or row["priced"] != row["lines"] for row in domain_rows)
    foreign = any(row["currency"] not in {"", "RUB"} for row in domain_rows)
    has_other_currencies = foreign and not lamoda
    review_needed = any(row["kind"] == "finance_review" for row in rows)
    legacy_prices = filters.market == "ozon" and db.execute(
        f"SELECT 1 FROM events WHERE {where} AND kind IN (?,?) AND state<>'buyer_amount' LIMIT 1",
        (*args, *kinds),
    ).fetchone() is not None
    full = bool(covered_days == required_days and source)
    reasons = []
    if filters.market.startswith("lamoda-"):
        if not full:
            reasons.append(f"Данные о заказах и статусах за {covered_days} из {required_days} дней.")
        reasons.append(
            "Оперативно по выкупам и принятым возвратам доступных заказов. История ранних заказов неполная. "
            "Прибыль и ROS Lamoda недоступны. Расходы площадки не подтверждены."
        )
    elif filters.market == "ozon" and not covered_days:
        reasons.append("За период нет полного дневного отчета о реализации Ozon.")
    elif source is None:
        reasons.append("Для этого охвата нужен отдельный подтвержденный источник реализации.")
    elif not full:
        reasons.append(f"Реализация покрывает {covered_days} из {required_days} дней.")
    if kinds == YANDEX_KINDS:
        reasons.append("Оперативная реализация по доставленным товарам и финансовым возвратам. Требуется сверка после закрытия месяца.")
    if has_unpriced:
        reasons.append("Часть строк реализации без подтвержденной суммы либо валюты.")
    if foreign:
        reasons.append("Обнаружены строки в других валютах. Рублевые суммы показаны в пределах своей валюты.")
    if legacy_prices:
        reasons.append("Для реализации Ozon требуется сумма покупателя в дневном отчете и новая сборка.")
    if review_needed:
        reasons.append("Есть финансовые корректировки без подтвержденного знака или назначения.")
    empty_scope = full and not domain_rows and not review_needed and not filters.shop and not lamoda
    if not any((sales, returns)):
        amounts = (Decimal(0), Decimal(0)) if empty_scope else (None, None)
    else:
        amounts = tuple(
            decimal(row["amount"])
            if row and row["priced"] == row["lines"]
            else Decimal(0)
            if row is None and full and not has_unpriced and not has_other_currencies and not review_needed
            else None
            for row in (sales, returns)
        )
    cost = Decimal(0) if empty_scope else None
    valued = sum(row["valued"] for row in (sales, returns) if row)
    total = sum(row["lines"] for row in (sales, returns) if row)
    if (
        full
        and total
        and valued == total
        and not has_unpriced
        and not has_other_currencies
        and not review_needed
    ):
        cost = (decimal(sales["book_cost"]) if sales else Decimal(0)) - (
            decimal(returns["book_cost"]) if returns else Decimal(0)
        )
    elif total and valued < total:
        reasons.append(
            f"Себестоимость есть у {valued} из {total} рублевых товарных строк. Для возврата нужна исходная продажа."
        )
        if operational:
            reversed_dates = db.execute(f"SELECT count(*) FROM events WHERE {where} AND kind=? AND sale_day>day", (*args, kinds[1])).fetchone()[0]
            if reversed_dates:
                reasons.append(f"У {reversed_dates} строк возврата дата доставки позже даты финансового возврата. Историческая стоимость требует уточнения.")

    detailed_scope = any(getattr(filters, key) for key in (
        "q", "product", "article", "category", "brand", "collection", "size", "shop"
    ))
    components = (
        [
            dict(row)
            for row in db.execute(
                "SELECT source,state metric,currency,count(*) lines,count(amount) priced,decimal_sum(amount) amount "
                f"FROM events WHERE {where} AND kind IN ('report_component','payment_transaction','payment_order','settlement') "
                "GROUP BY source,state,currency ORDER BY state,currency,source",
                args,
            )
        ]
        if include_details or (not detailed_scope and filters.market in {"wb", "ozon", "yandex"})
        else []
    )
    with localcontext(prec=48):
        comparable = full and not has_unpriced and not has_other_currencies and not review_needed and not legacy_prices
        gross, refunds = amounts if comparable else (None, None)
        net = gross - refunds if None not in (gross, refunds) else None
        expenses, compensation, payout, reconciliation = wb_reconciliation(db, filters, span, components, net)
        ozon_check = ozon_reconciliation(db, filters, span, components)
        if ozon_check and ozon_check["complete"] and ozon_check["evaluated_credits"] is not None and net == ozon_check["buyer_amount"]:
            expenses = ozon_check["expenses"]
            compensation = ozon_check["compensation"] + ozon_check["evaluated_credits"]
        if filters.market == "yandex" and comparable and operational:
            expenses = yandex_expenses(db, filters, span, components)
            if expenses is not None:
                # Service prices already reflect netting. Cash transfers and loyalty points are controls only.
                compensation = Decimal(0)
                reasons.append("Расходы по дате услуги с учетом зачета баллов. Требуется сверка с актом.")
        gains = finance_metrics(
            gross=gross, refunds=refunds, cost=cost if comparable else None, expenses=expenses, compensation=compensation
        )
    if ozon_check and expenses is not None:
        reasons.append("Продажи по цене покупателя. Баллы и софинансирование оцененных строк учтены отдельно.")
    elif ozon_check and ozon_check["complete"]:
        reasons.append("Начисления сверены, требуется подтверждение базы реализации.")
    if expenses is None and not filters.market.startswith("lamoda-") and not (ozon_check and ozon_check["complete"]):
        reasons.append(
            "Итог расходов не сверился либо для этого источника или разреза отсутствует подтвержденный состав услуг и НДС."
        )
    if detailed_scope and expenses is None:
        reasons.append("Общие расходы площадки не распределяются по товарам и магазинам. "
                       "Полный состав расходов в выбранном разрезе не подтвержден.")
    net_units = None
    net_market_units = None
    if full and not review_needed and (domain_rows or empty_scope) and all(
        row["sized"] == row["lines"] for row in domain_rows
    ):
        net_market_units = sum((1 if row["kind"] == kinds[0] else -1) * row["units"] for row in domain_rows)
    if (
        full
        and total
        and not review_needed
        and not has_unpriced
        and not has_other_currencies
        and all(row["normalized"] == row["lines"] for row in (sales, returns) if row)
    ):
        net_units = sum(sign * decimal(row["base_units"]) for sign, row in ((1, sales), (-1, returns)) if row)
    subset = costed_subset(db, where, args, kinds) if comparable and valued else None
    if subset:
        absolute = sum(decimal(row["amount"]) for row in domain_rows if row["currency"] == "RUB")
        valued_amount = db.execute("SELECT decimal_sum(amount) FROM events "
                                   f"WHERE {where} AND kind IN (?,?) AND currency='RUB' AND book_cost IS NOT NULL", (*args, *kinds)).fetchone()[0]
        coverage_amount = decimal(valued_amount) or Decimal(0)
        with localcontext(prec=48):
            subset.update(total_lines=total, amount=coverage_amount, total_amount=absolute,
                          line_coverage=Decimal(valued) * 100 / total,
                          amount_coverage=coverage_amount * 100 / absolute if absolute > 0 else None)
            if expenses is not None and compensation is not None:
                subset["profit"] = subset["net_sales"] - subset["cost"] - expenses + compensation
                subset["ros"] = subset["profit"] * 100 / subset["net_sales"] if subset["net_sales"] > 0 else None
    closure_checks = []
    if include_details and filters.market == "yandex" and not any(
        getattr(filters, name) for name in ("q", "product", "article", "category", "brand", "collection", "size", "shop")
    ) and db.execute(
        "SELECT 1 FROM sqlite_master WHERE name='yandex_closure_check'"
    ).fetchone():
        closure_checks = [row for check in db.execute("SELECT payload FROM yandex_closure_check")
                          for row in json.loads(check[0]) if span.start.isoformat() <= row["day"] <= span.end.isoformat()]
    return {
        "gross_sales": gross,
        "refunds": refunds,
        "net_units": net_units,
        "net_market_units": net_market_units,
        "expenses": ozon_check["expenses"] if ozon_check and ozon_check["complete"] else expenses,
        "compensation": compensation,
        "payout": payout,
        **gains,
        "covered_days": covered_days,
        "required_days": required_days,
        "state": "unavailable"
        if lamoda and not domain_rows
        else "preliminary" if operational
        else "reconciled"
        if gains["profit"] is not None
        else "confirmed"
        if gains["mup"] is not None
        else "preliminary"
        if any(amount is not None for amount in amounts)
        else "insufficient",
        "operation_counts": {
            "rub": total, "all": sum(row["lines"] for row in domain_rows),
            "mapped": sum(row["mapped"] for row in domain_rows),
            "sized": sum(row["sized"] for row in domain_rows),
            "priced_rub": sum(row["priced"] for row in (sales, returns) if row),
        },
        "valued_lines": valued,
        "goods_lines": total,
        "missing_cost_lines": total - valued,
        "expense_days": completeness(db, {"wb": "wb-settlement", "ozon": "ozon-finance",
                                         "yandex": "yandex-services"}.get(filters.market), span),
        "reasons": reasons,
        "basis": "operational" if operational else "realization",
        "expense_basis": "service_date" if filters.market == "yandex" and expenses is not None else None,
        "expense_scope": "market" if expenses is not None else None,
        "ozon_reconciliation": ozon_check,
        "yandex_closure_checks": closure_checks,
        "operational_lamoda": lamoda_summary(db, where, args) if filters.market.startswith("lamoda-") else [],
        "components": components,
        "reconciliation": reconciliation,
        "wb_withholdings": [dict(row) for row in db.execute(
            f"SELECT day,operation,state AS label,amount,currency FROM events WHERE {where} "
            "AND kind='wb_withholding_detail' ORDER BY day,operation", args,
        )] if include_details and filters.market == "wb" else [],
        "cost_coverage": coverage_by_operation(db, where, args, kinds) if include_details else [],
        "currencies": [dict(row) for row in domain_rows],
        "subset": subset if valued < total else None,
        "evaluated": subset,
    }
