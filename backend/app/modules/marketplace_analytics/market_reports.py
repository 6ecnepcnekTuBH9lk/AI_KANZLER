import csv
import io
import zipfile
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from hashlib import file_digest
from pathlib import PurePosixPath

from app.modules.product_matching.sources import Scope, code
from app.shared.export_names import MOSCOW

from .adapters import Event, key, price_sample
from .domain import currency, decimal, moscow_day

SERVICE_TYPES = {
    "placement": ("commission", "TOTAL_AMOUNT"),
    "boost": ("advertising", "SERVICE_PRICE"),
    "delivery": ("logistics", "SERVICE_PRICE"),
    "crossregional_delivery": ("logistics", "SERVICE_PRICE"),
    "express_delivery": ("logistics", "SERVICE_PRICE"),
    "payment_accepting": ("acquiring", "SERVICE_PRICE"),
    "payment_transfer": ("payment_transfer", "SERVICE_PRICE"),
    "storage": ("storage", "SERVICE_PRICE"),
    "order_processing": ("order_processing", "SERVICE_PRICE"),
    "order_intake": ("acceptance", "SERVICE_PRICE"),
    "paid_storage_after_01-09-26": ("storage", "SERVICE_PRICE"),
    "storage_of_returns": ("storage", "SERVICE_PRICE"),
}
FUNNEL_FIELDS = {
    "SHOWS": "impressions",
    "CLICKS": "clicks",
    "TO_CART": "carts",
    "ORDER_ITEMS": "orders",
    "ORDER_ITEMS_DELIVERED_FROM_ORDERED_COUNT": "delivered_from_orders",
}
REALIZATION_FIELDS = {
    "delivered": (
        "report_sale",
        "DELIVERY_DATE",
        "DELIVERED_COUNT",
        "DELIVERED_PRICE_SUM_WITH_VAT_AND_DISCOUNTS",
    ),
    "returned": (
        "report_return",
        "RETURN_WAREHOUSE_OR_SC_ACCEPT_DATE",
        "RETURNED_COUNT",
        "RETURN_PRICE_SUM_WITH_VAT_AND_DISCOUNTS",
    ),
}


@dataclass(frozen=True)
class ClosureCurrency:
    """Currency verified from the accounting documents of one campaign and month."""

    campaign: str
    month: str
    key_revision: str
    document_sha256: str
    iso: str

    def matches(self, campaign, day, revision):
        return (
            self.campaign == campaign
            and self.month == day[:7]
            and self.key_revision == revision
            and len(self.document_sha256) == 64
        )


def verified_currency(source, campaign, day, native):
    explicit = currency(native)
    if explicit:
        return explicit
    matching = {
        currency(proof.iso)
        for proof in source.currency_evidence
        if proof.matches(campaign, day, source.options.get("_key_revision"))
    }
    return matching.pop() if len(matching) == 1 else ""


def report_day(value):
    text = (value or "").strip()
    if day := moscow_day(text):
        return day.isoformat()
    for pattern in ("%d.%m.%Y", "%d-%m-%Y", "%d.%m.%Y %H:%M:%S", "%d.%m.%Y %H:%M"):
        try:
            return datetime.strptime(text, pattern).replace(tzinfo=MOSCOW).date().isoformat()
        except ValueError:
            continue
    return ""


def money(value):
    return decimal((value or "").strip().replace("\u00a0", "").replace(" ", "").replace(",", "."))


def quantity(value):
    parsed = money(value)
    return (
        int(parsed)
        if parsed is not None and 0 <= parsed <= 10**9 and parsed == parsed.to_integral_value()
        else None
    )


def sheets(directory, report):
    filename = report["filename"]
    if PurePosixPath(filename).name != filename or "\\" in filename:
        raise ValueError("Invalid report name")
    path = directory / filename
    if path.resolve() != path or path.stat().st_size != report["bytes"]:
        raise ValueError("Invalid report path or size")
    with path.open("rb") as stream:
        if file_digest(stream, "sha256").hexdigest() != report["sha256"]:
            raise ValueError("Report hash mismatch")
        stream.seek(0)
        try:
            with zipfile.ZipFile(stream) as archive:
                for sheet in report["sheets"]:
                    member = sheet["name"]
                    if not member.endswith(".csv"):
                        continue
                    with (
                        archive.open(member) as raw,
                        io.TextIOWrapper(raw, encoding="utf-8-sig", newline="") as data,
                    ):
                        header = data.readline(65536)
                        data.seek(0)
                        delim = ";" if header.count(";") > header.count(",") else ","
                        table = csv.DictReader(data, delimiter=delim)
                        if not table.fieldnames or len(set(table.fieldnames)) != len(table.fieldnames):
                            raise ValueError("Invalid report header")
                        yield PurePosixPath(member).stem, table
        except (csv.Error, zipfile.BadZipFile, UnicodeError) as error:
            raise ValueError("Cannot read source report") from error


def realized_partner_scopes(sources):
    """Bind the report's PARTNER_ID to the authorization ID of its single-shop realization."""
    links = defaultdict(set)
    for source in sources:
        if source.key != "yandex-realization":
            continue
        revision = source.options.get("_key_revision")
        if not revision:
            continue
        for report in source.reports:
            if report.get("state") != "saved":
                continue
            campaign = code(report["parameters"].get("campaignId"))
            if not campaign:
                continue
            try:
                partners = {
                    code(row["PARTNER_ID"])
                    for name, table in sheets(source.path, report)
                    if name in REALIZATION_FIELDS
                    for row in table
                    if row.get("PARTNER_ID")
                }
            except (OSError, KeyError, TypeError, ValueError):
                continue
            if len(partners) == 1:
                links[revision, partners.pop()].add(campaign)
    return {key: next(iter(campaigns)) for key, campaigns in links.items() if len(campaigns) == 1}


def realization(sheet, row):
    if chart := REALIZATION_FIELDS.get(sheet):
        kind, field, units, amount = chart
        yield kind, report_day(row[field]), quantity(row[units]), money(row[amount]), ""
    elif sheet == "lost_items":
        for prefix, sign in (("COMPENSATION", 1), ("DECOMPENSATION", -1)):
            if day := report_day(row[f"{prefix}_DATE"]):
                value = money(row[f"{prefix}_AMOUNT"])
                yield (
                    "report_component",
                    day,
                    None,
                    sign * abs(value) if value is not None else None,
                    "compensations",
                )


def measures(flow, sheet, row, params):
    if flow == "realization":
        yield from realization(sheet, row)
    elif flow == "services":
        if sheet not in SERVICE_TYPES:
            yield "service_review", report_day(row.get("SERVICE_DATE_TIME") or row.get("SERVICE_DATE")), None, None, sheet
            return
        label, column = SERVICE_TYPES[sheet]
        if column not in row:
            raise ValueError("Missing service amount")
        yield (
            "report_component",
            report_day(row.get("SERVICE_DATE_TIME") or row.get("SERVICE_DATE")),
            None,
            money(row[column]),
            label,
        )
    elif flow == "payments" and sheet == "transaction_date":
        transaction = (row.get("TRANSACTION_SOURCE") or "").strip()
        yield (
            "payment_transaction",
            report_day(row["TRANSACTION_DATE"]),
            None,
            money(row["TRANSACTION_SUM"]),
            transaction[:100] or "cash_transactions",
        )
    elif flow == "analytics" and sheet == "sales_funnel_report":
        day = report_day(row["DAY"])
        if day:
            for name, label in FUNNEL_FIELDS.items():
                yield "funnel", day, quantity(row[name]), None, label
    elif flow == "returns" and sheet == "returns_for_selected_range":
        yield (
            "return_flow",
            report_day(row["DATE_OF_RETURN_CREATION"]),
            quantity(row["COUNT"]),
            None,
            (row.get("RETURN_REASON") or "")[:100],
        )
    elif flow == "boost" and sheet == "business_boost_consolidated":
        for field, label in (
            ("SHOWS_WITH_FEE", "impressions"),
            ("CLICKS_VENDOR_WITH_FEE", "clicks"),
            ("ORDER_ITEMS_WITH_FEE", "orders"),
        ):
            yield "boost", params["dateTo"], quantity(row[field]), None, label
        for field, label in (
            ("BILLED_AMOUNT", "spend"),
            ("ORDERS_GVM_DELIVERED_WITH_FEE", "attributed_sales"),
        ):
            yield "boost", params["dateTo"], None, money(row[field]), label


def market_report_events(source, flow):
    shops = {code(shop["campaign_id"]): shop for shop in source.options.get("_shops", ())}
    for report in source.reports:
        if report.get("state") == "empty":
            continue
        params = report["parameters"]
        matched = set()
        for sheet, table in sheets(source.path, report):
            matched.add(sheet)
            for index, row in enumerate(table, 1):
                partner = code(row.get("PARTNER_ID"))
                campaign = code(params.get("campaignId")) or source.market_partners.get(
                    (source.options.get("_key_revision"), partner), partner
                )
                shop = shops.get(campaign, {})
                business = code(params.get("businessId") or row.get("BUSINESS_ID") or shop.get("business_id"))
                sku = row.get("YOUR_SKU") or row.get("SHOP_SKU") or row.get("OFFER_ID") or ""
                order = row.get("ORDER_ID") or ""
                if flow == "payments" and sheet == "transaction_date":
                    bank_date = report_day(row.get("BANK_ORDER_DATE"))
                    bank_id = code(row.get("BANK_ORDER_ID"))
                    bank_amount = money(row.get("BANK_SUM"))
                    if bank_date and bank_id and bank_amount is not None and business:
                        yield Event(
                            bank_date,
                            "payment_order",
                            key(bank_id, bank_date),
                            "",
                            Scope("yandex", business),
                            None,
                            bank_amount,
                            currency(row.get("CURRENCY")),
                            (),
                            status="payment_orders",
                        )
                # Ordinals preserve distinct, equal-valued legitimate charges in the same document.
                for kind, day, units, amount, label in measures(flow, sheet, row, params):
                    if not day or not business:
                        if kind == "funnel" or (kind == "report_component" and amount is None):
                            continue
                        raise ValueError("Report row lacks an event date or business scope")
                    scope = Scope("yandex", business)
                    original_day = (
                        params["dateFrom"] if flow == "boost" else report_day(row.get("DELIVERY_DATE"))
                    )
                    original = (
                        key(campaign, order, sku, original_day)
                        if campaign and order and sku and original_day
                        else ""
                    )
                    stable = row.get("TRANSACTION_ID") if kind == "payment_transaction" else ""
                    if stable:
                        identity = key(flow, campaign or "business", stable)
                    elif kind == "boost":
                        identity = key(flow, sheet, original_day, day, index, label)
                    else:
                        identity = key(flow, campaign or "business", sheet, day, index, label or kind)
                    denomination = verified_currency(source, campaign, day, row.get("CURRENCY"))
                    if flow in {"services", "payments"} and not denomination and not row.get("CURRENCY") and shop:
                        denomination = source.business_currencies.get((source.options.get("_key_revision"), business), "")
                    event = Event(
                        day,
                        kind,
                        identity,
                        "",
                        scope,
                        units,
                        amount,
                        denomination,
                        (("offerId", sku),),
                        article=sku,
                        name=row.get("OFFER_NAME") or row.get("PRODUCT_NAME") or "",
                        category=row.get("CATEGORY_NAME") or "",
                        brand=row.get("BRAND_NAME") or "",
                        shop=code(shop.get("name")),
                        status=label,
                        original=original,
                        sale_day=original_day,
                    )
                    yield event
                    if kind == "report_sale" and event.currency:
                        yield from price_sample(
                            event, money(row.get("DELIVERED_PRICE_SUM_WITH_VAT_AND_NO_DISCOUNTS")), amount
                        )
        if flow == "realization" and not set(REALIZATION_FIELDS).issubset(matched):
            raise ValueError("Realization report lacks delivered or returned sheet")
