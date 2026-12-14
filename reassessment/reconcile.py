"""Time and event reconciliation. Emit durable intents, never execute disruptive actions."""

import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from custody import decision_event, record
from evaluator.decision import evaluate
from evaluator.records import canonical, digest, instant, loads, utc


class Reconciler:
    def __init__(self, database, vault):
        self.database = Path(database)
        self.database.touch(mode=0o600, exist_ok=True)
        self.vault = vault
        with closing(sqlite3.connect(self.database)) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS outbox(
                    id TEXT PRIMARY KEY, body BLOB NOT NULL, delivered INTEGER DEFAULT 0);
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
        results = []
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

            def observe(target, outcome, owner):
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
                    enqueue("notify", target, owner, [outcome, at], reason=outcome)

            for release in releases:
                result = evaluate(**(release | {"at": at}))
                results.append(result)
                request = release["request"]
                subject = digest(request)
                owner = result.get("ownerGroup") or "security-fallback"
                if result["decision"] == "error":
                    audit = record(
                        "policy",
                        digest([subject, at, result]),
                        at,
                        "reconciler",
                        subject,
                        "error",
                        reason=result["reasons"][0],
                    )
                else:
                    audit = decision_event(result)
                self.vault.append(audit)
                observe(
                    subject,
                    "allow" if result["decision"] == "allow" else result["reasons"][0],
                    owner,
                )
                for event in result.get("existingActions", ()):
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
                            imageDigest=request["digest"],
                        )
                    if instant(finding["due"]) <= now:
                        enqueue(
                            "escalate",
                            subject,
                            owner,
                            [finding["finding"], finding["due"]],
                            finding=finding["finding"],
                        )

            for grant in grants:
                start, end = instant(grant["startsAt"]), instant(grant["expiresAt"])
                if (
                    start >= end
                    or type(grant["revoked"]) is not bool
                    or grant["action"] not in {"exec", "secret-read"}
                ):
                    raise ValueError("Malformed temporary grant")
                if now < end and not grant["revoked"]:
                    continue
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
                self.vault.append(event)
                enqueue(
                    "close-session",
                    grant["id"],
                    grant["ownerGroup"],
                    identity,
                    scope=grant["action"],
                )
        return results

    def drain(self, deliver):
        """One sender. Receiver must deduplicate by id across acknowledgement loss."""
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            rows = db.execute(
                "SELECT id,body FROM outbox WHERE delivered=0 ORDER BY rowid"
            ).fetchall()
            for key, body in rows:
                if deliver(loads(body)) != key:
                    raise OSError("Missing receipt")
                db.execute("UPDATE outbox SET delivered=1 WHERE id=?", (key,))
        return len(rows)


def watch(
    controller,
    snapshot,
    deliver,
    wake,
    stop,
    *,
    interval=30,
    clock=lambda: datetime.now(UTC).replace(microsecond=0),
):
    """A caller sets wake for policy, scan, membership, access and revocation events."""
    if not 0 < interval <= 300:
        raise ValueError("Invalid scheduler period")
    while not stop.is_set():
        wake.clear()
        releases, grants = snapshot()
        controller.tick(releases, grants, at=utc(clock()))
        controller.drain(deliver)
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
