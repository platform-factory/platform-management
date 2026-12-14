import secrets
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock

import custody

NOW = "2026-12-13T12:00:00Z"
NEXT = "2026-12-13T12:05:00Z"


class IndependentCustody(unittest.TestCase):
    def test_request_and_retirement(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "audit.sqlite"
            key = secrets.token_bytes(32)
            store = custody.Vault(path, key)
            domain = {"orders": "orders-engineering"}
            for kind in (
                "review",
                "policy",
                "exception",
                "security",
                "access",
                "admission",
            ):
                event = custody.record(
                    kind,
                    f"e-{kind}",
                    NOW,
                    "user-1",
                    "orders/api",
                    "allow",
                    requestId="r-1",
                    ownerGroup=domain["orders"],
                )
                self.assertEqual(store.append(event), store.append(event))
                with self.assertRaises(ValueError):
                    store.append(dict(event, outcome="deny"))
            del domain["orders"]
            reader = custody.Vault(path, key)
            for kind in (
                "review",
                "policy",
                "exception",
                "security",
                "access",
                "admission",
            ):
                self.assertEqual(reader.read(f"e-{kind}")["requestId"], "r-1")
            print("retrieved r-1 after retirement across six event kinds")
            with self.assertRaises(PermissionError):
                custody.Vault(path, secrets.token_bytes(32)).read("e-review")
            with sqlite3.connect(path) as db:
                db.execute("UPDATE events SET body = ? WHERE id='e-review'", (b"{}",))
            db.close()
            with self.assertRaises(PermissionError):
                reader.read("e-review")

    def test_transport_and_metadata(self):
        event = custody.record(
            "review",
            "e-1",
            NOW,
            "peer",
            "release",
            "approved",
            reviewId="17",
            requestId="r-1",
        )
        writer = MagicMock()
        writer.return_value.getresponse.return_value.status = 200
        self.assertEqual(
            custody.write("test-source", event, "example", connect=writer), "e-1"
        )
        raw = writer.return_value.request.call_args.kwargs["body"]
        self.assertIn(b"projects/test-source/logs/pf-audit", raw)
        self.assertNotIn(b"example", raw)
        writer.return_value.getresponse.return_value.status = 503
        with self.assertRaises(OSError):
            custody.write("test-source", event, "example", connect=writer)
        for extra in (
            {"body": "sensitive"},
            {"reason": "secret value"},
            {"secret": "bad"},
        ):
            with self.assertRaises(ValueError):
                custody.logging_request("test-source", event | extra)

    def test_effective_audit(self):
        ancestor = {
            "auditConfigs": [
                {
                    "service": "allServices",
                    "auditLogConfigs": [
                        {"logType": "ADMIN_READ"},
                        {"logType": "DATA_READ"},
                    ],
                }
            ]
        }
        child = {
            "auditConfigs": [
                {
                    "service": "storage.googleapis.com",
                    "auditLogConfigs": [{"logType": "DATA_WRITE"}],
                }
            ]
        }
        services = ["storage.googleapis.com"]
        self.assertEqual(custody.coverage([child, ancestor], services), [])
        child["auditConfigs"][0]["auditLogConfigs"][0]["exemptedMembers"] = [
            "user:fixture"
        ]
        self.assertEqual(
            custody.coverage([ancestor, child], services), [services[0] + ":DATA_WRITE"]
        )
        self.assertEqual(len(custody.coverage([child], services)), 3)

    def test_loss_and_retention(self):
        routes = {"security", "authentication", "audit"}
        expected = {
            kind: {"searchDays": 90, "totalDays": 365, "locked": False}
            for kind in routes
        }
        observed = expected | {
            "audit": {"searchDays": 30, "totalDays": 365, "locked": False}
        }
        self.assertEqual(custody.drift(expected, observed), ["audit"])
        self.assertEqual(
            custody.drift(
                expected | {"security": dict(expected["security"], locked=True)},
                observed,
            ),
            ["audit", "security"],
        )
        self.assertFalse(observed["security"]["locked"])
        lost = custody.missing_signals(
            routes, {"audit": NOW, "authentication": NEXT}, NEXT, 300
        )
        self.assertEqual(lost, ["audit", "security"])
        print("synthetic delivery-loss at", NEXT, lost, "no lock applied")

    def test_isolated_query_and_simulated_locks(self):
        event = custody.record("review", "e-1", NOW, "peer", "release", "approved")
        reader = MagicMock()
        response = reader.return_value.getresponse.return_value
        response.status = 200
        response.read.return_value = custody.encode(
            {"entries": [{"insertId": "e-1", "jsonPayload": event}]}
        )
        args = ("test-security", "us-central1", "pf-audit", "e-1", "example")
        self.assertEqual(custody.lookup(*args, connect=reader), event)
        self.assertIn(
            b"pf-audit/views/_AllLogs",
            reader.return_value.request.call_args.kwargs["body"],
        )
        response.status = 403
        with self.assertRaises(OSError):
            custody.lookup(*args, connect=reader)
        self.assertEqual(custody.lock_preview([]), [])
        self.assertEqual(
            custody.lock_preview(["audit"]),
            [{"category": "audit", "action": "lock", "simulation": True}],
        )
