"""Allowlisted security events, Cloud Logging transport and an isolated local receipt store.

The integration supplies already authenticated identities. The Vault is a local
exercise fixture and is not a replacement for independently administered IAM.
"""

import hashlib
import hmac
import http.client
import json
import re
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

CATEGORY = {
    "review": "audit",
    "policy": "audit",
    "exception": "audit",
    "audit": "audit",
    "deployment": "audit",
    "admission": "audit",
    "access": "authentication",
    "security": "security",
    "incident": "security",
}
FIELDS = {
    "ownerGroup",
    "environment",
    "domain",
    "workload",
    "repositoryId",
    "revision",
    "policyDigest",
    "imageDigest",
    "reviewId",
    "requestId",
    "exceptionId",
    "expiresAt",
    "reason",
    "evidenceDigest",
    "source",
    "overlay",
    "rendered",
}
TOKEN = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.:/-]{0,254}")


def utc(value):
    if not isinstance(value, str) or not re.fullmatch(
        r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", value
    ):
        raise ValueError("expected UTC timestamp with second precision")
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def encode(obj):
    return json.dumps(
        obj, allow_nan=False, sort_keys=True, separators=(",", ":")
    ).encode()


def record(kind, event_id, at, actor, target, outcome, **refs):
    """Accept references only. No descriptions, arbitrary labels, messages or payloads."""
    if kind not in CATEGORY or refs.keys() - FIELDS:
        raise ValueError("unsupported audit record")
    utc(at)
    if "expiresAt" in refs:
        utc(refs["expiresAt"])
    for value in (event_id, actor, target, outcome, *refs.values()):
        if not isinstance(value, str) or not TOKEN.fullmatch(value):
            raise ValueError("expected a bounded identifier")
    return dict(
        kind=kind,
        event_id=event_id,
        at=at,
        actor=actor,
        target=target,
        outcome=outcome,
        **refs,
    )


def decision_event(decision):
    request = decision["request"]
    refs = {
        key: request[key]
        for key in (
            "environment",
            "domain",
            "workload",
            "repositoryId",
            "source",
            "overlay",
            "rendered",
        )
    }
    for key in ("policyDigest", "evidenceDigest", "ownerGroup", "expiresAt"):
        if decision.get(key):
            refs[key] = decision[key]
    if decision.get("exception"):
        refs["exceptionId"] = decision["exception"]
    return record(
        "policy",
        decision["evaluationId"],
        decision["at"],
        decision["actor"],
        decision["target"],
        decision["decision"],
        imageDigest=request["digest"],
        revision=request["change"],
        reason=decision["reasons"][0],
        **refs,
    )


def logging_request(project, event):
    """Build an entry for the approved source project covered by the folder sinks."""
    if not re.fullmatch(r"[a-z][a-z0-9-]{4,28}[a-z0-9]", project):
        raise ValueError("invalid source project")
    entry = record(**event)
    category = CATEGORY[entry["kind"]]
    return {
        "logName": f"projects/{project}/logs/pf-{category}",
        "resource": {"type": "global", "labels": {"project_id": project}},
        "partialSuccess": False,
        "entries": [
            {
                "insertId": entry["event_id"],
                "timestamp": entry["at"],
                "jsonPayload": entry,
            }
        ],
    }


def write(project, event, token, *, connect=http.client.HTTPSConnection):
    """Called only in the separate security ingestion job. Retain input until receipt."""
    request = logging_request(project, event)
    if not token:
        raise ValueError("missing writer identity")
    with closing(connect("logging.googleapis.com", timeout=10)) as conn:
        conn.request(
            "POST",
            "/v2/entries:write",
            body=encode(request),
            headers={
                "Authorization": "Bearer " + token,
                "Content-Type": "application/json",
            },
        )
        response = conn.getresponse()
        if response.status != 200:
            raise OSError(f"audit delivery failed ({response.status})")
    return event["event_id"]


class Vault:
    """Local keyed receipts. Callers must isolate this file and key from the workload."""

    def __init__(self, path, key_bytes_32):
        if not isinstance(key_bytes_32, bytes) or len(key_bytes_32) != 32:
            raise ValueError("a separate 32-byte key is required")
        self.key = key_bytes_32
        self.path = Path(path)
        self.path.touch(mode=0o600, exist_ok=True)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS events "
                "(id TEXT PRIMARY KEY, body BLOB NOT NULL, mac BLOB NOT NULL)"
            )

    def append(self, event):
        body = encode(record(**event))
        key = event["event_id"]
        mac = hmac.digest(self.key, body, hashlib.sha256)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute(
                "INSERT OR IGNORE INTO events VALUES (?, ?, ?)", (key, body, mac)
            )
            actual = db.execute(
                "SELECT body, mac FROM events WHERE id=?", (key,)
            ).fetchone()
            if actual != (body, mac):
                raise ValueError("audit ID collision or receipt mismatch")
        return key

    def read(self, event_id):
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute(
                "SELECT body, mac FROM events WHERE id=?", (event_id,)
            ).fetchone()
        if row is None:
            raise KeyError(event_id)
        body, mac = row
        if not hmac.compare_digest(hmac.digest(self.key, body, hashlib.sha256), mac):
            raise PermissionError("cannot authenticate record")
        event = json.loads(body)
        if event["event_id"] != event_id:
            raise ValueError("audit ID mismatch")
        return record(**event)


def coverage(policies, services):
    """Check effective Data Access config over supplied project and ancestor IAM policies."""
    missing = []
    if not policies or not services:
        raise ValueError(
            "include all ancestor policies and explicitly required services"
        )
    for service in sorted(services):
        for log_type in ("ADMIN_READ", "DATA_READ", "DATA_WRITE"):
            configs = [
                log
                for policy in policies
                for config in policy.get("auditConfigs", [])
                if config["service"] in ("allServices", service)
                for log in config.get("auditLogConfigs", [])
                if log["logType"] == log_type
            ]
            if not configs or any(entry.get("exemptedMembers") for entry in configs):
                missing.append(f"{service}:{log_type}")
    return missing


def drift(expected, observed):
    """Report mismatches without adopting or changing any existing destination."""
    if set(expected) != set(CATEGORY.values()):
        raise ValueError("incomplete retention profile")
    return [
        name
        for name, plan in sorted(expected.items())
        if any(observed.get(name, {}).get(key) != value for key, value in plan.items())
    ]


def missing_signals(expected, last_receipts, at, tolerance):
    """Run at the receiving end using independently measured receipt times."""
    now = utc(at)
    if type(tolerance) is not int or tolerance < 1 or not expected:
        raise ValueError("invalid receipt policy")
    return sorted(
        name
        for name in expected
        if name not in last_receipts
        or not 0 <= (now - utc(last_receipts[name])).total_seconds() < tolerance
    )


def lookup(
    project, location, bucket, event_id, token, *, connect=http.client.HTTPSConnection
):
    """Read an exact verified reference from a designated destination view."""
    if not (
        re.fullmatch(r"[a-z][a-z0-9-]{4,28}[a-z0-9]", project)
        and re.fullmatch(r"[a-z][a-z0-9-]+", location)
        and re.fullmatch(r"[a-z][a-z0-9_-]{1,98}[a-z0-9]", bucket)
        and TOKEN.fullmatch(event_id)
        and token
    ):
        raise ValueError("invalid read scope")
    request = {
        "resourceNames": [
            f"projects/{project}/locations/{location}/buckets/{bucket}/views/_AllLogs"
        ],
        "filter": f'insertId="{event_id}" AND jsonPayload.event_id="{event_id}"',
        "pageSize": 2,
    }
    with closing(connect("logging.googleapis.com", timeout=10)) as conn:
        conn.request(
            "POST",
            "/v2/entries:list",
            body=encode(request),
            headers={
                "Authorization": "Bearer " + token,
                "Content-Type": "application/json",
            },
        )
        response = conn.getresponse()
        if response.status != 200:
            raise OSError(f"audit receipt unavailable ({response.status})")
        payload = json.loads(response.read(65536))
    entries = payload.get("entries", [])
    if (
        payload.get("nextPageToken")
        or len(entries) != 1
        or entries[0]["insertId"] != event_id
        or entries[0]["jsonPayload"]["event_id"] != event_id
    ):
        raise ValueError("missing or ambiguous audit receipt")
    return record(**entries[0]["jsonPayload"])


def lock_preview(categories):
    """No execution path for irreversible lock operations."""
    requested = set(categories)
    if requested - set(CATEGORY.values()):
        raise ValueError("unknown record category")
    return [
        {"category": key, "action": "lock", "simulation": True}
        for key in sorted(requested)
    ]
