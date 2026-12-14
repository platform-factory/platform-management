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
from evaluator.records import instant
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
