"""Retain previously observed item events when orders leave the download window."""

import json
from datetime import date

from .domain import decimal
from .operational import LAMODA_KINDS


def remember_events(db, source, publication):
    if not publication:
        return 0
    inserted = 0
    for row in source.execute("SELECT * FROM events WHERE market='lamoda' AND kind IN (?,?)", LAMODA_KINDS):
        scope = json.loads(row["scope"])
        if (scope.get("market") != "lamoda" or not scope.get("account")
                or scope.get("model") != row["model"] or row["model"] not in {"FBO", "FBS"}
                or row["source"] != f"lamoda-{row['model'].lower()}-order_statuses"
                or row["reference"] != row["operation"] or not row["order_key"]
                or len(json.loads(row["operation"])) != 2 or row["units"] != 1
                or not row["currency"] or decimal(row["amount"]) is None or decimal(row["amount"]) < 0
                or not row["sale_day"] or date.fromisoformat(row["sale_day"]) > date.fromisoformat(row["day"])
                or (row["kind"] == "lamoda_buyout" and row["sale_day"] != row["day"])):
            continue
        inserted += db.execute(
            "INSERT OR IGNORE INTO lamoda_history VALUES(?,?,?,?,?,?)",
            (row["scope"], row["operation"], row["kind"], row["day"], publication["id"], json.dumps(dict(row))),
        ).rowcount
    return inserted


def include_history(db, days):
    # A newly downloaded order supersedes its old status trail, including corrections and reversals.
    orders = {(r[0], r[1]) for r in db.execute("SELECT scope,order_key FROM events WHERE market='lamoda' AND kind='order'")}
    scopes = {scope for scope, _ in orders}
    accepted = set(days)
    columns = [field[1] for field in db.execute("PRAGMA table_info(events)")]
    for record in db.execute("SELECT * FROM lamoda_history WHERE day BETWEEN ? AND ?", (min(days), max(days))):
        row = json.loads(record["payload"])
        if row["scope"] not in scopes or row["day"] not in accepted:
            continue
        if (row["scope"], row["order_key"]) in orders:
            db.execute("DELETE FROM lamoda_history WHERE scope=? AND operation=? AND kind=?",
                       (row["scope"], row["operation"], row["kind"]))
            continue
        if db.execute("SELECT 1 FROM events WHERE scope=? AND operation=? AND kind=?",
                      (row["scope"], row["operation"], row["kind"])).fetchone():
            continue
        # Revalue historical events against the pinned master at the original sale date.
        row["book_cost"] = None
        row["state"] = "retained"
        db.execute("INSERT INTO events VALUES(" + ",".join("?" for _ in columns) + ")",
                   tuple(row[field] for field in columns))
