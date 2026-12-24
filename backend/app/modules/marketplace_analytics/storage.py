import json
import sqlite3
from contextlib import contextmanager
from decimal import Decimal, localcontext

SCHEMA = """
CREATE TABLE IF NOT EXISTS analytics_upgrades (
    version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL, backup TEXT, details TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS seller_currency (
    account_sha256 TEXT PRIMARY KEY, currency TEXT NOT NULL, origin TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS operational_basis (
    scope TEXT NOT NULL, reference TEXT NOT NULL, item TEXT NOT NULL, sale_day TEXT NOT NULL,
    unit_cost TEXT NOT NULL, PRIMARY KEY(scope,reference,item,sale_day)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS publication (id INTEGER PRIMARY KEY CHECK (id=1), payload TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS coverage (
    source TEXT NOT NULL, day TEXT NOT NULL, job TEXT NOT NULL, sha256 TEXT NOT NULL,
    PRIMARY KEY(source, day)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS stock_observations (
    source TEXT NOT NULL, day TEXT NOT NULL, observed_at TEXT NOT NULL,
    PRIMARY KEY(source, day)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS events (
    source TEXT NOT NULL, scope TEXT NOT NULL, day TEXT NOT NULL, kind TEXT NOT NULL,
    operation TEXT NOT NULL, order_key TEXT NOT NULL, market TEXT NOT NULL, model TEXT NOT NULL,
    units INTEGER, amount TEXT, currency TEXT NOT NULL, product TEXT NOT NULL,
    item TEXT NOT NULL, code TEXT NOT NULL, article TEXT NOT NULL, name TEXT NOT NULL,
    brand TEXT NOT NULL, category TEXT NOT NULL, size TEXT NOT NULL, collection TEXT NOT NULL,
    shop TEXT NOT NULL, state TEXT NOT NULL, reference TEXT NOT NULL, sale_day TEXT NOT NULL,
    base_units TEXT, book_cost TEXT,
    PRIMARY KEY(scope, kind, operation)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS events_day_kind ON events(day, kind, market, model);
CREATE INDEX IF NOT EXISTS events_market_kind_day ON events(market, kind, day);
CREATE INDEX IF NOT EXISTS events_product ON events(product, day);
CREATE INDEX IF NOT EXISTS events_sale_reference ON events(scope,reference,currency,day)
    WHERE kind='report_sale';
CREATE TABLE IF NOT EXISTS daily_orders (
    day TEXT NOT NULL, market TEXT NOT NULL, model TEXT NOT NULL, lines INTEGER NOT NULL,
    sized INTEGER NOT NULL, units INTEGER, base_units TEXT, orders INTEGER NOT NULL,
    ordered_lines INTEGER NOT NULL, rub TEXT, priced INTEGER NOT NULL, mapped INTEGER NOT NULL,
    unknown_amount INTEGER NOT NULL,
    PRIMARY KEY(day,market,model)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS sale_basis (
    scope TEXT NOT NULL, operation TEXT NOT NULL, reference TEXT NOT NULL, item TEXT NOT NULL,
    day TEXT NOT NULL, units INTEGER NOT NULL, unit_cost TEXT NOT NULL, amount TEXT NOT NULL,
    currency TEXT NOT NULL, master_version TEXT NOT NULL, mapping_revision INTEGER NOT NULL,
    PRIMARY KEY(scope, operation)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS sale_basis_reference ON sale_basis(scope, reference);
CREATE TABLE IF NOT EXISTS return_basis (
    scope TEXT NOT NULL, operation TEXT NOT NULL, sale_operation TEXT NOT NULL, units INTEGER NOT NULL,
    PRIMARY KEY(scope, operation)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS return_basis_sale ON return_basis(scope, sale_operation);
CREATE TABLE IF NOT EXISTS ozon_posting_movements (
    scope TEXT NOT NULL, accrual TEXT NOT NULL, position INTEGER NOT NULL, posting TEXT NOT NULL,
    sku TEXT NOT NULL, day TEXT NOT NULL, units INTEGER NOT NULL, seller_amount TEXT NOT NULL,
    fee TEXT NOT NULL, PRIMARY KEY(scope, accrual, position)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS ozon_posting_lookup ON ozon_posting_movements(scope, posting, sku, day);
CREATE INDEX IF NOT EXISTS ozon_posting_day ON ozon_posting_movements(day, scope, sku);
CREATE TABLE IF NOT EXISTS ozon_posting_basis (
    scope TEXT NOT NULL, posting TEXT NOT NULL, sku TEXT NOT NULL, day TEXT NOT NULL,
    item TEXT NOT NULL, units INTEGER NOT NULL, unit_price TEXT NOT NULL, unit_cost TEXT NOT NULL,
    master_version TEXT NOT NULL, mapping_revision INTEGER NOT NULL,
    PRIMARY KEY(scope, posting, sku)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS ozon_return_links (
    scope TEXT NOT NULL, accrual TEXT NOT NULL, position INTEGER NOT NULL, posting TEXT NOT NULL,
    sku TEXT NOT NULL, sale_day TEXT NOT NULL, units INTEGER NOT NULL, cost TEXT NOT NULL,
    PRIMARY KEY(scope, accrual, position)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS lamoda_history (
    scope TEXT NOT NULL, operation TEXT NOT NULL, kind TEXT NOT NULL, day TEXT NOT NULL,
    publication TEXT NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(scope,operation,kind)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS ozon_recognition (
    scope TEXT NOT NULL, operation TEXT NOT NULL, day TEXT NOT NULL,
    bonus TEXT NOT NULL, coinvestment TEXT NOT NULL, seller_amount TEXT NOT NULL,
    PRIMARY KEY(scope,operation)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS ozon_daily_control (
    scope TEXT NOT NULL, day TEXT NOT NULL, seller_amount TEXT NOT NULL, buyer_amount TEXT NOT NULL,
    bonus TEXT NOT NULL, coinvestment TEXT NOT NULL, fee TEXT NOT NULL, report_total TEXT NOT NULL,
    PRIMARY KEY(scope, day)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS yandex_operational_history (
    scope TEXT NOT NULL, operation TEXT NOT NULL, kind TEXT NOT NULL, day TEXT NOT NULL,
    units INTEGER NOT NULL, amount TEXT NOT NULL, currency TEXT NOT NULL,
    PRIMARY KEY(scope, operation, kind)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS yandex_closure_check (
    month TEXT PRIMARY KEY, payload TEXT NOT NULL
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS yandex_operational_days (
    day TEXT PRIMARY KEY
) WITHOUT ROWID;
"""


class SumDecimal:
    def __init__(self):
        self.total = None

    def step(self, value):
        if value is not None:
            with localcontext(prec=48):
                self.total = (self.total or Decimal(0)) + Decimal(value)

    def finalize(self):
        return None if self.total is None else format(self.total, "f")


def compare_decimal(left, right):
    left, right = Decimal(left), Decimal(right)
    return (left > right) - (left < right)


class Storage:
    def __init__(self, root):
        self.path = root.resolve() / "marketplace_analytics" / "analytics.sqlite3"

    @contextmanager
    def snapshot(self, *, write=False):
        if not write and not self.path.is_file():
            yield None
            return
        if self.path.resolve() != self.path:
            raise ValueError("Unsafe analytics database path")
        if write:
            self.path.parent.mkdir(parents=True, exist_ok=True)
        mode = "rwc" if write else "ro"
        db = sqlite3.connect(f"{self.path.as_uri()}?mode={mode}", uri=True, timeout=15)
        try:
            db.row_factory = sqlite3.Row
            db.create_aggregate("decimal_sum", 1, SumDecimal)
            db.create_collation("decimal_order", compare_decimal)
            db.create_function("text_match", 2, lambda value, term: term.casefold() in value.casefold())
            if write:
                db.execute("PRAGMA journal_mode=WAL")
                from .upgrade import upgrade

                upgrade(db, self.path, SCHEMA)
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            with db:
                yield db
        finally:
            db.close()


def published(db):
    if not db or not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='publication'").fetchone():
        return None
    row = db.execute("SELECT payload FROM publication WHERE id=1").fetchone()
    return json.loads(row[0]) if row else None


ORDER_TOTALS = (
    "count(*) lines,count(units) sized,sum(units) units,"
    "decimal_sum(base_units) base_units,count(DISTINCT nullif(order_key,'')) orders,"
    "count(nullif(order_key,'')) ordered_lines,decimal_sum(CASE WHEN currency='RUB' THEN amount END) rub,"
    "count(CASE WHEN currency='RUB' THEN amount END) priced,count(nullif(item,'')) mapped,"
    "count(CASE WHEN amount IS NULL OR currency='' THEN 1 END) unknown_amount"
)


def refresh_daily_orders(db):
    db.execute("DELETE FROM daily_orders")
    db.execute(
        "INSERT INTO daily_orders "
        f"SELECT day,market,model,{ORDER_TOTALS} FROM events WHERE kind='order' GROUP BY day,market,model"
    )
