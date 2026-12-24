from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal
from hashlib import file_digest

from app.modules.product_matching.sources import code, raw_pages
from app.shared.marketplaces.ozon.realization import (
    POSTING_AMOUNTS,
    POSTING_REQUIRED,
    POSTING_TRANSACTIONS,
    posting_reader,
    report_date,
)

from .adapters import obj
from .domain import currency, decimal
from .ozon_accruals import leaves

ADJUSTMENTS = ("bank_coinvestment", "pick_up_point_coinvestment", "stars")


@dataclass(frozen=True)
class PostingLine:
    row: str
    posting: str
    created_at: str
    sku: str
    offer: str
    quantity: int
    operation: str
    seller_price: Decimal | None
    amounts: dict[str, Decimal | None]
    model: str
    original: str


@dataclass(frozen=True)
class PostingAccrual:
    account: str
    posting: str
    sku: str
    accrual: str
    accrual_day: str
    scheme: str
    service: str
    amount: Decimal | None
    currency: str


def posting_accruals(sources):
    """Read exact shipment links from verified accrual archives, retaining the accounting date."""
    for source in sources:
        if source.key != "ozon-finance" or not (account := code(source.options.get("_account_ref"))):
            continue
        accepted = set(source.days if source.event_days is None else source.event_days)
        for page in raw_pages(source.path, source.digest):
            for row in page["response"].get("accruals", ()):
                if row.get("accrued_category") != "POSTING":
                    continue
                posting, accrual = code(row.get("unit_number")), code(row.get("accrual_id"))
                day = code(row.get("date"))[:10]
                if day not in accepted or not posting or not accrual:
                    continue
                scheme = code(obj(row.get("posting")).get("delivery_schema"))
                for sku, service, amount in leaves(row):
                    if sku:
                        money = obj(amount)
                        yield PostingAccrual(
                            account,
                            posting,
                            sku,
                            accrual,
                            day,
                            scheme,
                            service,
                            decimal(money.get("amount")),
                            currency(money.get("currency")),
                        )


def posting_models(sources, accruals=()):
    """Resolve the scheme from a native posting number AND SKU in the same account."""
    schemes = defaultdict(set)
    for source in sources:
        if source.key not in {"ozon-fbo", "ozon-fbs"}:
            continue
        model = source.key.removeprefix("ozon-")
        for event in source.events():
            sku = next((value for kind, value in event.identifiers if kind == f"{model}_sku"), "")
            if event.kind == "posting" and event.original and sku:
                schemes[event.scope.account, event.original, sku].add(model.upper())
    for line in accruals:
        native = line.scheme.upper()
        if native in {"FBO", "FBS"}:
            schemes[line.account, line.posting, line.sku].add(native)
    return schemes


def posting_lines(path, checksum, account, schemes):
    """Normalize a closed report at its source grain, preserving unconfirmed finance fields."""
    with path.open("rb") as stream:
        if file_digest(stream, "sha256").hexdigest() != checksum:
            raise ValueError("Ozon posting report checksum mismatch")
    with path.open(encoding="utf-8-sig", newline="") as stream:
        rows = posting_reader(stream)
        seen = set()
        parsed = []
        sales, returned = defaultdict(list), defaultdict(int)
        for row in rows:
            if None in row or any(row[field] is None for field in POSTING_REQUIRED):
                raise ValueError("Incomplete Ozon posting row")
            native, posting, sku = (
                row[key].strip() for key in ("row_number", "posting_posting_number", "item_sku")
            )
            created = report_date(row["posting_created_date"]).isoformat()
            if native in seen or not native or not posting or not sku:
                raise ValueError("Invalid or repeated Ozon posting identifier")
            seen.add(native)
            match = schemes.get((account, posting, sku), set()) - {""}
            model = next(iter(match)) if len(match) == 1 else ""
            for field, operation in zip(POSTING_TRANSACTIONS, ("sale", "return"), strict=True):
                quantity = decimal(row[field + "_quantity"])
                if quantity == 0:
                    continue
                if quantity is None or not 0 < quantity <= 10**9 or int(quantity) != quantity:
                    raise ValueError("Invalid Ozon posting quantity")
                if operation == "sale":
                    sales[posting, sku].append((native, int(quantity)))
                else:
                    returned[posting, sku] += int(quantity)
                parsed.append(
                    (
                        native,
                        posting,
                        created,
                        sku,
                        row["item_offer_id"],
                        int(quantity),
                        operation,
                        decimal(row["seller_price_per_instance"]),
                        {
                            name: decimal(row.get(field + "_" + name))
                            for name in (*POSTING_AMOUNTS, *ADJUSTMENTS)
                        },
                        model,
                    )
                )
        for native, posting, created, sku, offer, quantity, operation, price, amounts, model in parsed:
            original = ""
            group = sales[posting, sku]
            if operation == "return" and len(group) == 1:
                linked, sold = group[0]
                if returned[posting, sku] <= sold:
                    original = linked
            yield PostingLine(
                native, posting, created, sku, offer, quantity, operation, price, amounts, model, original
            )
