"""Durable routing after trusted alert classification. The transport owns authentication."""

import hashlib
import json
import re
import sqlite3
from contextlib import closing, contextmanager
from copy import deepcopy

from custody import encode, utc


def _name(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-z][a-z0-9-]{0,62}", value):
        raise ValueError("invalid channel or group")
    return value


class Router:
    """The trusted caller supplies real time, verified recipients and delivery adapters.

    Delivery is at least once. Each transition has a stable key for endpoint
    deduplication. Receiver failure leaves an unacknowledged page pending.
    """

    def __init__(self, db_path, config, send):
        if (
            set(config)
            != {"owners", "infrastructure", "security", "fallback", "ackSeconds"}
            or type(config["ackSeconds"]) is not int
            or not 1 <= config["ackSeconds"] <= 86400
        ):
            raise ValueError("incomplete or invalid route policy")
        channels = {
            _name(config[k]) for k in ("infrastructure", "security", "fallback")
        }
        if len(channels) != 3:
            raise ValueError("independent fallback is required")
        for group, channel in config["owners"].items():
            _name(group)
            if _name(channel) in channels:
                raise ValueError("conflicting response channel")
        self.config = deepcopy(config)
        self.path = db_path
        self.send = send
        with self._transaction() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS alerts (
                       id TEXT PRIMARY KEY, kind TEXT, owner TEXT, primary_channel TEXT,
                       fallback TEXT, opened INTEGER, deadline INTEGER, escalated INTEGER,
                       acknowledged INTEGER, actor TEXT, resolved INTEGER)""")
            db.execute("""CREATE TABLE IF NOT EXISTS deliveries (
                       key TEXT PRIMARY KEY, id TEXT, channel TEXT, payload BLOB, sent INTEGER)""")

    @contextmanager
    def _transaction(self):
        with closing(sqlite3.connect(self.path, timeout=10)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN IMMEDIATE")
            yield db

    @staticmethod
    def _queue(db, row, channel, status, at):
        key = hashlib.sha256(encode([row["id"], channel, status])).hexdigest()
        body = encode(
            {
                "eventId": row["id"],
                "kind": row["kind"],
                "ownerGroup": row["owner"],
                "status": status,
                "at": at,
                "deliveryId": key,
            }
        )
        db.execute(
            "INSERT OR IGNORE INTO deliveries VALUES (?, ?, ?, ?, 0)",
            (key, row["id"], channel, body),
        )

    def _flush(self, event_ids=None):
        with self._transaction() as db:
            pending = db.execute(
                "SELECT * FROM deliveries WHERE sent=0 ORDER BY rowid"
            ).fetchall()
        outstanding = 0
        for task in pending:
            if event_ids is not None and task["id"] not in event_ids:
                continue
            try:
                if self.send(task["channel"], json.loads(task["payload"])) is False:
                    outstanding += 1
                    continue
            except (OSError, TimeoutError):
                outstanding += 1
                continue
            with self._transaction() as db:
                db.execute("UPDATE deliveries SET sent=1 WHERE key=?", (task["key"],))
        return outstanding

    def dispatch(self, prepared, at):
        """Persist a validated batch before contacting any receiver. Retry each page once."""
        with self._transaction() as db:
            for key, (state, rule) in prepared.items():
                if state == "firing":
                    self._fire(db, rule["category"], key, rule.get("owner"), at)
                elif state == "resolved":
                    self._resolve(db, key, at)
                else:
                    raise ValueError("invalid alert state")
        return self._flush(prepared)

    def fire(self, kind, event_id, owner_group, at):
        with self._transaction() as db:
            self._fire(db, kind, event_id, owner_group, at)
        return self._flush({event_id})

    def _fire(self, db, kind, event_id, owner_group, at):
        now = int(utc(at).timestamp())
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.:/-]{0,254}", event_id):
            raise ValueError("invalid event ID")
        if owner_group is not None:
            _name(owner_group)
        fallback = self.config["fallback"]
        if kind == "app":
            primary = self.config["owners"].get(owner_group, fallback)
        elif kind in ("security", "audit-loss", "infrastructure"):
            primary = self.config[
                "infrastructure" if kind == "infrastructure" else "security"
            ]
        else:
            raise ValueError("invalid alert classification")
        backup = fallback if primary != fallback else self.config["infrastructure"]
        cursor = db.execute(
            "INSERT OR IGNORE INTO alerts VALUES (?,?,?,?,?,?,?,NULL,NULL,NULL,NULL)",
            (
                event_id,
                kind,
                owner_group,
                primary,
                backup,
                now,
                now + self.config["ackSeconds"],
            ),
        )
        row = db.execute("SELECT * FROM alerts WHERE id=?", (event_id,)).fetchone()
        if (row["kind"], row["owner"]) != (kind, owner_group):
            raise ValueError("alert identity conflict")
        if cursor.rowcount:
            self._queue(db, row, primary, "firing", at)

    def tick(self, at):
        now = int(utc(at).timestamp())
        with self._transaction() as db:
            for row in db.execute(
                """SELECT * FROM alerts WHERE deadline<=?
                                     AND acknowledged IS NULL AND escalated IS NULL
                                     AND resolved IS NULL""",
                (now,),
            ).fetchall():
                db.execute("UPDATE alerts SET escalated=? WHERE id=?", (now, row["id"]))
                self._queue(db, row, row["fallback"], "escalated", at)
        return self._flush()

    def ack(self, event_id, channel_id, at):
        """Call from an authenticated receiver, never from the sender's HTTP success."""
        now = int(utc(at).timestamp())
        self.tick(at)
        with self._transaction() as db:
            row = db.execute("SELECT * FROM alerts WHERE id=?", (event_id,)).fetchone()
            delivered = db.execute(
                "SELECT 1 FROM deliveries WHERE id=? AND channel=? AND sent=1",
                (event_id, channel_id),
            ).fetchone()
            if (
                not row
                or not delivered
                or row["resolved"] is not None
                or now < (row["escalated"] or row["opened"])
            ):
                raise PermissionError("unauthorized or stale acknowledgement")
            if row["acknowledged"] is None:
                db.execute(
                    "UPDATE alerts SET acknowledged=?, actor=? WHERE id=?",
                    (now, channel_id, event_id),
                )
                # Stop retries to failed destinations when a real recipient has taken ownership.
                db.execute("DELETE FROM deliveries WHERE id=? AND sent=0", (event_id,))

    def resolve(self, event_id, at):
        with self._transaction() as db:
            self._resolve(db, event_id, at)
        return self._flush({event_id})

    def _resolve(self, db, event_id, at):
        now = int(utc(at).timestamp())
        row = db.execute("SELECT * FROM alerts WHERE id=?", (event_id,)).fetchone()
        if not row or now < (row["acknowledged"] or row["escalated"] or row["opened"]):
            raise ValueError("missing alert or stale resolution")
        if row["resolved"] is None:
            db.execute("UPDATE alerts SET resolved=? WHERE id=?", (now, event_id))
            db.execute("DELETE FROM deliveries WHERE id=? AND sent=0", (event_id,))
            for destination in db.execute(
                "SELECT DISTINCT channel FROM deliveries WHERE id=? AND sent=1",
                (event_id,),
            ).fetchall():
                self._queue(db, row, destination["channel"], "resolved", at)
