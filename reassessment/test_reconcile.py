import os
import sys
import tempfile
import unittest
from pathlib import Path
from threading import Event

HERE = Path(__file__).resolve().parent
sys.path[:0] = [
    str(HERE),
    str(HERE.parent / "security"),
    str(HERE.parents[1] / "platform-policies"),
]
from custody import Vault
from evaluator.records import instant, digest
from reconcile import Reconciler, watch
from tests.test_cases import NOW, scenario

END = "2026-12-13T14:00:00Z"
LATE = "2026-12-13T17:00:00Z"


class SchedulerTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.vault = Vault(root / "audit", os.urandom(32))
        self.db = root / "queue"
        self.worker = Reconciler(self.db, self.vault)
        self.seen = {}
        self.grant = {
            "id": "grant-1",
            "actor": "engineer",
            "action": "exec",
            "startsAt": "2026-12-13T12:00:00Z",
            "expiresAt": END,
            "revoked": False,
            "ownerGroup": "orders-engineering",
        }

    def receive(self, event):
        self.seen[event["id"]] = event
        return event["id"]

    def test_missed_expiry_and_ack_loss(self):
        old = scenario(19)
        self.assertEqual(
            self.worker.tick([old], [self.grant], at=NOW)[0]["decision"], "allow"
        )
        self.assertEqual(self.worker.drain(self.receive), 1)
        restarted = Reconciler(self.db, self.vault)
        result = restarted.tick([old], [self.grant], at=LATE)[0]
        self.assertEqual(result["reasons"], ["exception_expired"])
        self.assertEqual(self.vault.read(result["evaluationId"])["outcome"], "deny")
        with self.assertRaises(OSError):
            restarted.drain(lambda event: None)
        self.assertEqual(restarted.drain(self.receive), 3)
        self.assertEqual(
            {e["action"] for e in self.seen.values()},
            {"notify", "remediate", "block-and-notify", "close-session"},
        )
        restarted.tick([old], [self.grant], at=LATE)
        self.assertEqual(restarted.drain(self.receive), 0)
        with self.assertRaises(ValueError):
            restarted.tick([old], [], at=NOW)

    def test_revocation_and_correction(self):
        denied, fixed = self.worker.tick(
            [scenario(24), scenario(26)], [dict(self.grant, revoked=True)], at=NOW
        )
        self.assertEqual((denied["decision"], fixed["decision"]), ("deny", "allow"))
        self.worker.drain(self.receive)
        self.assertIn("close-session", [e["action"] for e in self.seen.values()])

    def test_simulated_actions_and_unwaivable_proof(self):
        for mode in ("block-and-notify", "rollback", "auto-remediate", "suspend"):
            old = scenario(19, mode)
            old["evidence"]["provenance"]["signed"] = False
            result = self.worker.tick([old], [], at=END)[0]
            self.assertIn("signature_required", result["reasons"])
            self.worker.drain(self.receive)
            self.assertTrue(
                any(e["action"] == mode and e["simulation"] for e in self.seen.values())
            )

    def test_wakeup(self):
        wake, stop = Event(), Event()
        times = iter([NOW, END])

        def snapshot():
            if wake.is_set():
                raise AssertionError
            if self.seen:
                stop.set()
            wake.set()
            return [scenario(19)], []

        watch(
            self.worker,
            snapshot,
            self.receive,
            wake,
            stop,
            clock=lambda: instant(next(times)),
        )
        self.assertIn("notify", [e["action"] for e in self.seen.values()])

    def test_routing_retry_unknown_owner_and_resolution(self):
        import json

        from reconcile import route
        from routing import Router

        deliveries = []
        config = json.loads((HERE.parent / "security/examples/routes.json").read_text())

        def send(channel, payload):
            deliveries.append((channel, payload["eventId"], payload["status"]))
            return len(deliveries) > 1

        router = Router(self.db.with_name("alerts"), config, send)
        result = self.worker.tick([scenario(7)], [], at=NOW)[0]
        self.assertEqual(result["decision"], "hold")

        def deliver(event):
            return route(event, router, self.receive)

        with self.assertRaises(OSError):
            self.worker.drain(deliver)
        self.assertEqual(self.worker.drain(deliver), 1)
        self.assertEqual(deliveries[0], deliveries[1])
        channel, key, _ = deliveries[1]
        self.assertEqual(channel, "duty")
        router.ack(key, channel, END)
        self.assertEqual(router.resolve(key, LATE), 0)
        self.assertEqual(deliveries[-1], ("duty", key, "resolved"))

    def test_failed_delivery_does_not_roll_back_receipts_or_starve_closure(self):
        self.worker.tick([scenario(20)], [self.grant], at=END)
        attempted = []

        def reject_notification(event):
            attempted.append(event["action"])
            if event["action"] == "notify":
                raise OSError
            return self.receive(event)

        with self.assertRaises(OSError):
            self.worker.drain(reject_notification)
        self.assertEqual(attempted[0], "close-session")
        self.assertIn("block-and-notify", attempted)
        self.assertEqual(Reconciler(self.db, self.vault).drain(self.receive), 1)
        self.assertEqual(len(self.seen), len(attempted))

    def test_missed_snapshot_and_scheduled_obligation(self):
        initial = self.worker.tick([scenario(19)], [], at=NOW)[0]
        stop, wake = Event(), Event()
        errors = []

        def unavailable():
            stop.set()
            raise OSError("offline")

        watch(
            Reconciler(self.db, self.vault),
            unavailable,
            self.receive,
            wake,
            stop,
            clock=lambda: instant(END),
            on_error=errors.append,
        )
        self.assertEqual(len(errors), 1)
        self.assertEqual(
            {r["action"] for r in self.seen.values()},
            {"notify", "block-and-notify", "remediate"},
        )
        event_id = digest(
            [initial["exception"], initial["target"], initial["expiresAt"]]
        )
        audited = self.vault.read(digest(["scheduled-expiry", event_id]))
        self.assertEqual(
            (audited["target"], audited["outcome"], audited["at"]),
            (initial["target"], "expired", END),
        )
        self.worker.tick([scenario(20)], [], at=END)
        delivered = []
        self.worker.drain(lambda e: delivered.append(e) or self.receive(e))
        self.assertEqual(delivered, [])
        self.assertEqual(
            sum(r["action"] == "block-and-notify" for r in self.seen.values()), 1
        )

    def test_malformed_grant_does_not_suppress_another_closure(self):
        with self.assertRaises(ValueError):
            self.worker.tick(
                [], [{}, self.grant, dict(self.grant, expiresAt=None)], at=END
            )
        self.assertEqual(self.worker.drain(self.receive), 1)
        self.assertEqual(next(iter(self.seen.values()))["action"], "close-session")

    def test_session_expiry_survives_inventory_and_audit_outage(self):
        self.worker.tick([], [self.grant], at=NOW)
        from unittest.mock import patch

        with patch.object(self.vault, "append", side_effect=OSError) as broken:
            with self.assertRaises(OSError):
                self.worker.tick([], [], at=END)
            key = broken.call_args.args[0]["event_id"]
        restarted = Reconciler(self.db, self.vault)
        self.assertEqual(restarted.drain(self.receive), 1)
        restarted.tick([], [], at=LATE)
        self.assertEqual(self.vault.read(key)["outcome"], "revoke")
        self.assertEqual(restarted.drain(self.receive), 0)

    def test_invalid_snapshot_does_not_block_known_session_deadline(self):
        self.worker.tick([], [self.grant], at=NOW)
        stop, wake = Event(), Event()
        errors = []

        def malformed():
            stop.set()
            return None, []

        watch(
            self.worker,
            malformed,
            self.receive,
            wake,
            stop,
            clock=lambda: instant(END),
            on_error=errors.append,
        )
        self.assertEqual(len(errors), 1)
        self.assertEqual([e["action"] for e in self.seen.values()], ["close-session"])
