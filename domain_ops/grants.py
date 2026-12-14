"""Consume verified elevation records by ID only, with an independent clock check per use."""

import sqlite3
from contextlib import closing

from security.custody import TOKEN, utc

from .access import require


class Elevations:
    """load_approved is an authenticated current reader, never an application-provided record."""

    def __init__(self, access, load_approved):
        self.access = access
        self.load_approved = load_approved
        with closing(sqlite3.connect(access.state)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS closed (id TEXT PRIMARY KEY)")

    def require_current(
        self, grant_id, rule, directory, actor, domain, workload, action
    ):
        require(action in ("exec", "secret-read") and grant_id, "elevation_required")
        grant = self.load_approved(grant_id)
        require(
            grant
            and grant["id"] == grant_id
            and grant["revoked"] is False
            and grant["action"] == action
            and grant["actor"] == actor
            and grant["domain"] == domain
            and grant["workload"] == workload
            and grant["ownerGroup"] == rule["ownerGroup"]
            and grant["environment"] == self.access.environment
            and grant["policyDigest"] == self.access.digest
            and grant["approver"] != actor
            and isinstance(grant["justificationRef"], str)
            and TOKEN.fullmatch(grant["justificationRef"])
            and self.access.member(
                domain, grant["approver"], rule["approvalGroup"], directory
            ),
            "invalid_elevation",
        )
        start, end = utc(grant["startsAt"]), utc(grant["expiresAt"])
        require(
            start <= utc(self.access.clock()) < end
            and (end - start).total_seconds() <= rule["maxElevationSeconds"],
            "outside_elevation_window",
        )
        with closing(sqlite3.connect(self.access.state)) as db:
            require(
                not db.execute(
                    "SELECT 1 FROM closed WHERE id=?", (grant_id,)
                ).fetchone(),
                "elevation_closed",
            )
        return grant["expiresAt"]

    def close(self, event):
        """Idempotent receiver for the E02 reconciler. Persist closure across restarts."""
        require(
            event["action"] == "close-session"
            and event["scope"] in ("secret-read", "exec"),
            "unknown_event",
        )
        with closing(sqlite3.connect(self.access.state)) as db, db:
            db.execute("INSERT OR IGNORE INTO closed VALUES(?)", (event["target"],))
        return event["id"]
