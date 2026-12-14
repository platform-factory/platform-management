"""Time and event reconciliation. Emit durable intents, never execute disruptive actions."""

import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from custody import decision_event, record
from evaluator.decision import evaluate
from evaluator.records import canonical, digest, instant, loads, utc


class Reconciler:
    def __init__(self, database, vault, *, authorize=None):
        self.database = Path(database)
        self.database.touch(mode=0o600, exist_ok=True)
        self.vault = vault
        self.authorize = authorize
        with closing(sqlite3.connect(self.database)) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS outbox(
                    id TEXT PRIMARY KEY, body BLOB NOT NULL, delivered INTEGER DEFAULT 0);
                CREATE TABLE IF NOT EXISTS pending_audit(
                    body BLOB PRIMARY KEY);
                CREATE TABLE IF NOT EXISTS sessions(
                    identity TEXT PRIMARY KEY, deadline TEXT NOT NULL, body BLOB NOT NULL);
                CREATE TABLE IF NOT EXISTS expiries(
                    target TEXT PRIMARY KEY, grant_id TEXT NOT NULL, deadline TEXT NOT NULL,
                    owner TEXT NOT NULL, action TEXT NOT NULL, event_id TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS clock(
                    singleton INTEGER PRIMARY KEY CHECK(singleton=1), last TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS observations(
                    target TEXT PRIMARY KEY, outcome TEXT NOT NULL, observed TEXT NOT NULL);
            """)

    def tick(self, releases, grants, *, at):
        """Call on timer, startup and any notification. Read the full current inventory."""
        now = instant(at)
        if utc(now) != at or now.microsecond:
            raise ValueError("Use a trusted UTC clock to the second")
        results, audits, invalid = [], [], 0
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            previous = db.execute("SELECT last FROM clock").fetchone()
            if previous and at < previous[0]:
                raise ValueError("Clock regression")
            db.execute("INSERT OR REPLACE INTO clock VALUES(1,?)", (at,))

            def enqueue(action, subject, owner, identity, **refs):
                key = digest([action, subject, identity])
                event = {
                    "id": key,
                    "action": action,
                    "target": subject,
                    "ownerGroup": owner,
                    "createdAt": at,
                    "simulation": True,
                    **refs,
                }
                db.execute(
                    "INSERT OR IGNORE INTO outbox(id,body) VALUES(?,?)",
                    (key, canonical(event)),
                )

            def observe(target, outcome, owner, expiry=None):
                old = db.execute(
                    "SELECT outcome,observed FROM observations WHERE target=?",
                    (target,),
                ).fetchone()
                if old and old[0] == outcome:
                    return
                db.execute(
                    "INSERT OR REPLACE INTO observations VALUES(?,?,?)",
                    (target, outcome, at),
                )
                if outcome != "allow":
                    enqueue(
                        "notify",
                        target,
                        owner,
                        ["expiry", expiry] if expiry else [outcome, at],
                        reason=outcome,
                    )

            for release in releases:
                try:
                    if self.authorize is None:
                        result = evaluate(**(release | {"at": at}))
                        subject = result.get("target") or digest(release["request"])
                    else:
                        packet, trust = release
                        subject = trust["target"]
                        result = self.authorize(packet, trust, at)
                        if result.get("target", subject) != subject:
                            raise ValueError("Unexpected release")
                except (KeyError, TypeError, ValueError, OSError):
                    invalid += 1
                    continue
                results.append(result)
                owner = result.get("ownerGroup") or "security-fallback"
                if "evaluationId" not in result:
                    audit = record(
                        "policy",
                        digest([subject, at, result]),
                        at,
                        "reconciler",
                        subject,
                        result["decision"],
                        reason=result["reasons"][0],
                    )
                else:
                    audit = decision_event(result)
                audits.append(audit)
                # Only a verified release can create or clear a scheduled obligation.
                # An expired or unavailable snapshot cannot erase the last known one.
                if result["decision"] == "allow":
                    if result["exception"]:
                        policy = (
                            release["policy"]
                            if self.authorize is None
                            else packet["package"]["bundle"]["policy"]
                        )
                        identity = [result["exception"], subject, result["expiresAt"]]
                        db.execute(
                            "INSERT OR REPLACE INTO expiries VALUES(?,?,?,?,?,?)",
                            (
                                subject,
                                result["exception"],
                                result["expiresAt"],
                                owner,
                                policy["exceptions"]["onExpiry"],
                                digest(identity),
                            ),
                        )
                    else:
                        db.execute("DELETE FROM expiries WHERE target=?", (subject,))
                observe(
                    subject,
                    "allow" if result["decision"] == "allow" else result["reasons"][0],
                    owner,
                    next(
                        (
                            action["eventId"]
                            for action in result.get("existingActions", ())
                            if result["reasons"][0] == "exception_expired"
                        ),
                        None,
                    ),
                )
                for event in result.get("existingActions", ()):
                    db.execute(
                        "DELETE FROM expiries WHERE target=? AND event_id=?",
                        (subject, event["eventId"]),
                    )
                    enqueue(
                        event["action"],
                        subject,
                        owner,
                        event["eventId"],
                        exceptionId=result["exception"],
                    )
                for finding in result.get("remediation", ()):
                    if finding["action"] == "initiate":
                        enqueue(
                            "remediate",
                            subject,
                            owner,
                            finding["finding"],
                            finding=finding["finding"],
                            imageDigest=result["request"]["digest"],
                        )
                    if instant(finding["due"]) <= now:
                        enqueue(
                            "escalate",
                            subject,
                            owner,
                            [finding["finding"], finding["due"]],
                            finding=finding["finding"],
                        )

            for subject, grant_id, deadline, owner, action, event_id in db.execute(
                "SELECT * FROM expiries WHERE deadline<=?", (at,)
            ).fetchall():
                audits.append(
                    record(
                        "exception",
                        digest(["scheduled-expiry", event_id]),
                        at,
                        "reconciler",
                        subject,
                        "expired",
                        reason="snapshot_unavailable",
                        ownerGroup=owner,
                        exceptionId=grant_id,
                        expiresAt=deadline,
                    )
                )
                enqueue(action, subject, owner, event_id, exceptionId=grant_id)
                observe(subject, "exception_expired", owner, event_id)
                db.execute("DELETE FROM expiries WHERE target=?", (subject,))

            due_sessions = db.execute(
                "SELECT body FROM sessions WHERE deadline<=?", (at,)
            ).fetchall()
            processed = set()
            for grant in [*grants, *(loads(row[0]) for row in due_sessions)]:
                try:
                    if not grant["id"] or not grant["actor"] or not grant["ownerGroup"]:
                        raise ValueError("Incomplete grant")
                    start, end = instant(grant["startsAt"]), instant(grant["expiresAt"])
                    if (
                        start >= end
                        or type(grant["revoked"]) is not bool
                        or grant["action"] not in {"exec", "secret-read"}
                    ):
                        raise ValueError("Malformed temporary grant")
                    reason = "revoked" if grant["revoked"] else "expired"
                    identity = [grant["id"], grant["expiresAt"]]
                    event = record(
                        "access",
                        digest(["stop", identity, at]),
                        at,
                        grant["actor"],
                        grant["id"],
                        "revoke",
                        reason=reason,
                        ownerGroup=grant["ownerGroup"],
                        expiresAt=grant["expiresAt"],
                    )
                    key = digest(identity)
                    if key in processed:
                        continue
                    if now < end and not grant["revoked"]:
                        fields = (
                            "actor",
                            "action",
                            "id",
                            "ownerGroup",
                            "startsAt",
                            "expiresAt",
                            "revoked",
                        )
                        db.execute(
                            "INSERT OR IGNORE INTO sessions VALUES(?,?,?)",
                            (
                                key,
                                grant["expiresAt"],
                                canonical({k: grant[k] for k in fields}),
                            ),
                        )
                        continue
                    processed.add(key)
                    db.execute("DELETE FROM sessions WHERE identity=?", (key,))
                    audits.append(event)
                    enqueue(
                        "close-session",
                        grant["id"],
                        grant["ownerGroup"],
                        identity,
                        scope=grant["action"],
                    )
                except (KeyError, ValueError, TypeError, AttributeError, OverflowError):
                    invalid += 1

            db.executemany(
                "INSERT OR IGNORE INTO pending_audit VALUES(?)",
                [(canonical(event),) for event in audits],
            )
        # The receiver deduplicates by event_id after lost acknowledgements.
        with closing(sqlite3.connect(self.database)) as db:
            for (body,) in db.execute(
                "SELECT body FROM pending_audit ORDER BY rowid"
            ).fetchall():
                event = loads(body)
                if self.vault.append(event) != event["event_id"]:
                    raise OSError("Missing audit receipt")
                with db:
                    db.execute("DELETE FROM pending_audit WHERE body=?", (body,))
        if invalid:
            raise ValueError(f"{invalid} malformed inventory records")
        return results

    def drain(self, deliver):
        """One sender. Receiver must deduplicate by id across acknowledgement loss."""
        with closing(sqlite3.connect(self.database)) as db:
            rows = db.execute(
                "SELECT id,body FROM outbox WHERE delivered=0 ORDER BY rowid"
            ).fetchall()
            events = [(key, loads(body)) for key, body in rows]
            events.sort(key=lambda row: row[1]["action"] != "close-session")
            failed = 0
            for key, event in events:
                try:
                    if deliver(event) != key:
                        raise OSError("Missing receipt")
                except (OSError, RuntimeError, ValueError):
                    failed += 1
                    continue
                with db:
                    db.execute("UPDATE outbox SET delivered=1 WHERE id=?", (key,))
        if failed:
            raise OSError(f"{failed} unacknowledged deliveries")
        return len(rows)


def watch(
    controller,
    snapshot,
    deliver,
    wake,
    stop,
    *,
    interval=30,
    on_error=None,
    clock=lambda: datetime.now(UTC).replace(microsecond=0),
):
    """A caller sets wake for policy, scan, membership, access and revocation events."""
    if not 0 < interval <= 300:
        raise ValueError("Invalid scheduler period")
    while not stop.is_set():
        wake.clear()
        failures = []
        try:
            releases, grants = snapshot()
            releases, grants = list(releases), list(grants)
        except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
            failures.append(exc)
            releases, grants = [], []
        try:
            controller.tick(releases, grants, at=utc(clock()))
        except (OSError, ValueError, sqlite3.Error) as exc:
            failures.append(exc)
        try:
            controller.drain(deliver)
        except (OSError, sqlite3.Error) as exc:
            failures.append(exc)
        for error in failures:
            if on_error is None:
                raise error
            on_error(error)
        if not stop.is_set():
            wake.wait(interval)


def route(event, router, handle):
    """Process non-disruptive events. The trusted handler acknowledges durable work IDs."""
    if event["action"] in ("notify", "escalate"):
        pending = router.fire(
            "app", event["id"], event["ownerGroup"], event["createdAt"]
        )
        if pending:
            raise OSError("Unconfirmed alert delivery")
        return event["id"]
    return handle(event)
