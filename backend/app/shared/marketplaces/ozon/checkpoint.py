"""Durable, validated day units for scheduled Ozon analytics pulls."""

import json
import sqlite3
from contextlib import closing
from datetime import date, timedelta
from decimal import Decimal
from hashlib import sha256

from .client import OzonError, Response


def checkpoint_scope(account, revision, options):
    fields = [account, revision, options["start"], options["end"], "sku-day-v1"]
    if options.get("control_cycle"):
        fields.append(options["control_cycle"])
    return sha256(json.dumps(fields).encode()).hexdigest()


class AnalyticsCheckpoint:
    def __init__(self, root, credentials, options):
        root.mkdir(parents=True, exist_ok=True)
        if root.resolve() != root.absolute():
            raise OSError("Unsafe analytics checkpoint path")
        self.path = root / "analytics.sqlite3"
        if self.path.resolve() != self.path.absolute():
            raise OSError("Unsafe analytics checkpoint database")
        self.account = sha256(
            json.dumps(
                [credentials.account_ref, credentials.revision, options.get("control_cycle")]
                if options.get("control_cycle")
                else [credentials.account_ref, credentials.revision]
            ).encode()
        ).hexdigest()
        self.end = date.fromisoformat(options["end"])
        self.scope = checkpoint_scope(credentials.account_ref, credentials.revision, options)
        self.reused = set()
        self.uncheckpointable = set()
        with closing(self.connect()) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS pages(scope TEXT, day TEXT, offset INTEGER, params TEXT, raw BLOB,
                    digest TEXT, received TEXT, PRIMARY KEY(scope,day,offset));
                CREATE TABLE IF NOT EXISTS completed(scope TEXT, day TEXT, PRIMARY KEY(scope,day));
                CREATE TABLE IF NOT EXISTS runs(scope TEXT PRIMARY KEY, account TEXT, end TEXT, complete INTEGER);
            """)
            db.execute(
                "INSERT OR IGNORE INTO runs VALUES(?,?,?,0)", (self.scope, self.account, self.end.isoformat())
            )
            # Older ephemeral checkpoints cannot be resumed by the current or next cycle.
            cutoff = (self.end - timedelta(days=1)).isoformat()
            for table in ("pages", "completed"):
                db.execute(
                    f"DELETE FROM {table} WHERE scope IN (SELECT scope FROM runs WHERE account=? AND end<?)",
                    (self.account, cutoff),
                )
            db.execute("DELETE FROM runs WHERE account=? AND end<?", (self.account, cutoff))

    def reuse_previous(self, day):
        # A new slot may finish a prior incomplete cycle using independently completed old days.
        # Recent days are always refreshed; the age of the original page prevents indefinite reuse.
        if date.fromisoformat(day) > self.end - timedelta(days=3):
            return
        previous = (self.end - timedelta(days=1)).isoformat()
        with closing(self.connect()) as db, db:
            if db.execute("SELECT 1 FROM completed WHERE scope=? AND day=?", (self.scope, day)).fetchone():
                return
            row = db.execute(
                "SELECT r.scope FROM runs r JOIN completed c USING(scope) "
                "WHERE account=? AND end=? AND complete=0 AND day=? "
                "AND NOT EXISTS(SELECT 1 FROM pages p WHERE p.scope=r.scope AND p.day=c.day "
                "AND substr(p.received,1,10) < ?) LIMIT 1",
                (self.account, previous, day, previous),
            ).fetchone()
            if row:
                db.execute("DELETE FROM pages WHERE scope=? AND day=?", (self.scope, day))
                db.execute(
                    "INSERT OR IGNORE INTO pages SELECT ?,day,offset,params,raw,digest,received "
                    "FROM pages WHERE scope=? AND day=?",
                    (self.scope, row[0], day),
                )
                db.execute("INSERT OR IGNORE INTO completed VALUES(?,?)", (self.scope, day))

    def connect(self):
        return sqlite3.connect(self.path, timeout=10)

    def load(self, params):
        day = params["date_from"]
        if params["offset"] == 0:
            self.reuse_previous(day)
        with closing(self.connect()) as db:
            row = db.execute(
                "SELECT params,raw,digest,received FROM pages JOIN completed USING(scope,day) "
                "WHERE scope=? AND day=? AND offset=?",
                (self.scope, day, params["offset"]),
            ).fetchone()
            completed = db.execute(
                "SELECT 1 FROM completed WHERE scope=? AND day=?", (self.scope, day)
            ).fetchone()
        if row is None:
            if completed:
                self.invalidate(day)
                raise OzonError("pagination", "Неполный контрольный снимок аналитики Ozon.")
            return None
        encoded, raw, expected, received = row
        if json.loads(encoded) != params or sha256(raw).hexdigest() != expected:
            # Never combine potentially changed offset pages in an already validated day.
            self.invalidate(day)
            raise OzonError("pagination", "Контрольный снимок аналитики Ozon не прошел проверку.")
        self.reused.add(day)
        return Response(raw, json.loads(raw, parse_float=Decimal), 200, received)

    def save(self, page, received):
        day = page.params["date_from"]
        if page.params["limit"] != 1000:
            self.uncheckpointable.add(day)
        if day in self.uncheckpointable:
            return
        with closing(self.connect()) as db, db:
            if day in self.reused:
                return
            if page.params["offset"] == 0:
                db.execute("DELETE FROM pages WHERE scope=? AND day=?", (self.scope, day))
                db.execute("DELETE FROM completed WHERE scope=? AND day=?", (self.scope, day))
            raw = page.response.raw
            db.execute(
                "INSERT OR REPLACE INTO pages VALUES(?,?,?,?,?,?,?)",
                (
                    self.scope,
                    day,
                    page.params["offset"],
                    json.dumps(page.params, sort_keys=True),
                    raw,
                    sha256(raw).hexdigest(),
                    received,
                ),
            )
            if page.terminal:
                db.execute("INSERT OR REPLACE INTO completed VALUES(?,?)", (self.scope, day))

    def invalidate(self, day):
        with closing(self.connect()) as db, db:
            db.execute("DELETE FROM pages WHERE scope=? AND day=?", (self.scope, day))
            db.execute("DELETE FROM completed WHERE scope=? AND day=?", (self.scope, day))

    def clear(self):
        # Full source is durably published before the caller invokes this method.
        with closing(self.connect()) as db, db:
            db.execute("UPDATE runs SET complete=1 WHERE scope=?", (self.scope,))
            db.execute(
                "DELETE FROM pages WHERE scope IN (SELECT scope FROM runs WHERE account=? AND end<=?)",
                (self.account, self.end.isoformat()),
            )
            db.execute(
                "DELETE FROM completed WHERE scope IN (SELECT scope FROM runs WHERE account=? AND end<=?)",
                (self.account, self.end.isoformat()),
            )
