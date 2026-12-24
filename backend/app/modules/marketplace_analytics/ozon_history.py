"""Offline import of verified original sales for returns already present in a target ledger."""

import json
import sqlite3
from contextlib import closing
from decimal import localcontext

from .domain import decimal


def _eligible(history, basis, link, refund):
    sales = [row for row in history if decimal(row["seller_amount"]) > 0]
    refunds = [row for row in history if decimal(row["seller_amount"]) < 0]
    if not sales or not refunds or not basis["item"] or not basis["master_version"]:
        return False
    price, cost = decimal(basis["unit_price"]), decimal(basis["unit_cost"])
    if not price or not cost or min(price, cost) <= 0:
        return False
    if any(row["units"] <= 0 or abs(decimal(row["seller_amount"])) != price * row["units"] for row in history):
        return False
    return (
        {r["day"] for r in sales} == {basis["day"]}
        and all(r["day"] >= basis["day"] for r in refunds)
        and sum(r["units"] for r in refunds) <= basis["units"] == sum(r["units"] for r in sales)
        and link["sale_day"] == basis["day"]
        and link["units"] == refund["units"]
        and decimal(refund["seller_amount"]) < 0
        and decimal(link["cost"]) == cost * link["units"]
    )


def restore_history(db, donor_path, *, approved_keys=None):
    """Caller owns the target transaction. The donor is always opened read-only."""
    if not db.in_transaction:
        raise ValueError("Restore requires an explicit transaction")
    with closing(sqlite3.connect(donor_path.resolve().as_uri() + "?mode=ro", uri=True)) as donor, localcontext(prec=48):
        donor.row_factory = sqlite3.Row
        donor.execute("BEGIN")
        if donor.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise ValueError("Invalid donor database")
        origin = json.loads(donor.execute("SELECT payload FROM publication WHERE id=1").fetchone()[0])["id"]
        return merge_verified(db, donor, origin, approved_keys)


def merge_verified(db, donor, origin, approved_keys):
    db.execute("""CREATE TABLE IF NOT EXISTS ozon_link_imports (
        scope TEXT, accrual TEXT, position INTEGER, publication TEXT NOT NULL,
        PRIMARY KEY(scope,accrual,position)) WITHOUT ROWID""")
    results = []
    movement_sql = "SELECT * FROM ozon_posting_movements WHERE scope=? AND accrual=? AND position=?"
    group = " WHERE scope=? AND posting=? AND sku=?"
    for link in donor.execute("SELECT * FROM ozon_return_links"):
        key = tuple(link[:3])
        if approved_keys is not None and key not in approved_keys:
            continue
        refund = db.execute(movement_sql, key).fetchone()
        if not refund or db.execute(
            "SELECT 1 FROM ozon_return_links WHERE scope=? AND accrual=? AND position=?", key
        ).fetchone():
            continue
        target = (link["scope"], link["posting"], link["sku"])
        result = {**dict(link), "refund_day": refund["day"], "origin": origin, "status": "conflict"}
        results.append(result)
        if tuple(refund[3:5]) != target[1:] or refund != donor.execute(movement_sql, key).fetchone():
            continue
        basis_sql = "SELECT * FROM ozon_posting_basis" + group
        basis = donor.execute(basis_sql, target).fetchone()
        existing = db.execute(basis_sql, target).fetchone()
        if not basis or (existing and tuple(existing[:8]) != tuple(basis[:8])):
            continue
        history_sql = "SELECT * FROM ozon_posting_movements" + group
        history = {tuple(row[:3]): row for row in db.execute(history_sql, target)}
        missing = []
        for row in donor.execute(history_sql, target):
            identity = tuple(row[:3])
            if identity in history and history[identity] != row:
                break
            if identity not in history:
                # Restore only missing original sales. A foreign refund is never imported as a side effect.
                if decimal(row["seller_amount"]) <= 0 or db.execute(movement_sql, identity).fetchone():
                    break
                history[identity] = row
                missing.append(tuple(row))
        else:
            if not _eligible(history.values(), basis, link, refund):
                continue
            db.executemany("INSERT INTO ozon_posting_movements VALUES(?,?,?,?,?,?,?,?,?)", missing)
            if not existing:
                db.execute("INSERT INTO ozon_posting_basis VALUES(?,?,?,?,?,?,?,?,?,?)", tuple(basis))
            db.execute("INSERT INTO ozon_return_links VALUES(?,?,?,?,?,?,?,?)", tuple(link))
            db.execute("INSERT INTO ozon_link_imports VALUES(?,?,?,?)", (*key, origin))
            result.update(status="restored", added_movements=len(missing), item=basis["item"],
                          master=basis["master_version"], revision=basis["mapping_revision"])
    return results
