"""Real release signatures and disposable review trust, using a production-shaped binding."""

import subprocess
import sys
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from domain_ops.grants import Elevations
from domain_ops.operations import Operations, Sessions
from test_access import T1, Sandbox
from test_secrets import Reconciler, grant

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [
    str(ROOT / "platform-config/fleet/enforcement"),
    str(ROOT / "platform-config/fleet/containers"),
    str(ROOT / "platform-workflows"),
    str(ROOT / "platform-policies"),
]
from gate import admit, authorize
from trials import admission, recorded, trial


class OperationTests(Sandbox):
    def setUp(self):
        super().setUp()
        pairs, bindings = recorded()
        self.binding = dict(bindings[0], environments=["production"])
        self.rows = [self.binding]
        self.name = self.binding["name"]
        self.pairs = pairs[self.name]
        self.at = self.directory["observedAt"] = max(
            p["scan"]["at"] for p in self.pairs.values()
        )
        self.access = self.reopen()
        self.catalog = {"current": "current", "history": ["rollback"], "approved": {}}
        self.tamper = None
        self.checked = []
        for version, pair in self.pairs.items():
            packet, trust, at = trial(pair=pair, binding=self.binding, at=self.at)
            self.assertEqual(authorize(packet, trust, at)["decision"], "allow")
            body = packet["observation"]["body"]
            self.catalog["approved"][version] = {
                key: body[key] for key in ("request", "manifests", "child")
            }
        self.ops = Operations(self.access, self.inventory, self.verify)

    def inventory(self, domain, workload):
        self.assertEqual((domain, workload), ("orders", self.name))
        return deepcopy(self.catalog)

    def verify(self, actor, domain, workload, release, at):
        # Fresh synthetic final reviews cover the exact operation rendering.
        (pair,) = [
            p
            for p in self.pairs.values()
            if p["expected"]["digest"] == release["request"]["digest"]
        ]
        packet, trust, at = trial(
            pair=pair, binding=self.binding, objects=release["manifests"], at=at
        )
        if self.tamper == "unsigned":
            packet.pop("build")
        elif self.tamper == "stale":
            trust["observationPin"] = "old"
        elif self.tamper == "unreviewed":
            packet["reviews"] = []
        outcome = authorize(packet, trust, at)
        if self.tamper == "swapped":
            outcome["request"]["overlay"] = "e" * 40
        if outcome["decision"] == "allow":
            events = []
            for doc in release["manifests"]:
                result = admit(admission(doc), packet, trust, at, events.append)
                self.assertTrue(result["response"]["allowed"])
            self.checked.append(outcome["evaluationId"])
        return outcome

    def apply(self, action, **params):
        return self.ops.request("alice", "orders", self.name, action, params)

    def test_durable_restart_scale_and_signed_rollback(self):
        restarted = self.apply("restart")
        original = self.catalog["approved"]["current"]["manifests"][0]
        updated = deepcopy(restarted["candidate"]["manifests"][0])
        annotations = updated["spec"]["template"]["metadata"].pop("annotations")
        self.assertEqual(list(annotations), ["platform.thecloudgeek.io/restart-id"])
        self.assertEqual(updated, original)
        scaled = self.apply("scale", replicas=3)
        self.assertEqual(scaled["candidate"]["manifests"][0]["spec"]["replicas"], 3)
        broker = Operations(self.reopen(), self.inventory, self.verify)
        desired = broker.reconcile("orders", self.name)
        self.assertEqual(scaled["candidate"], desired["candidate"])
        restored = self.apply("rollback", release="rollback")
        self.assertEqual(
            broker.reconcile("orders", self.name)["candidate"],
            self.catalog["approved"]["rollback"],
        )
        event = self.vault.read(restored["receipt"])
        self.assertEqual(
            event["imageDigest"], self.pairs["rollback"]["expected"]["digest"]
        )
        self.assertEqual(event["overlay"], self.pairs["rollback"]["overlay"])
        self.assertEqual(len(self.checked), 5)

    def test_denied_actions_do_not_enter_reconciliation(self):
        for action, params in (
            ("restart", {"image": "other"}),
            ("restart", {"serviceAccountName": "root"}),
            ("restart", {"volumes": []}),
            ("patch", {}),
            ("scale", {"replicas": 0}),
            ("scale", {"replicas": 4}),
            ("scale", {"replicas": True}),
            ("rollback", {"release": "not-reviewed"}),
        ):
            with self.subTest(action=action), self.assertRaises(PermissionError):
                self.apply(action, **params)
        with self.assertRaises(PermissionError):
            self.ops.request("bob", "orders", self.name, "restart", {})
        for self.tamper in ("unsigned", "stale", "swapped", "unreviewed"):
            with self.subTest(fault=self.tamper), self.assertRaises(PermissionError):
                self.apply("rollback", release="rollback")
        self.tamper = None
        self.assertEqual(
            self.ops.reconcile("orders", self.name)["selection"], "current"
        )

    def test_policy_override_and_new_release_do_not_replay_old_action(self):
        self.apply("scale", replicas=2)
        self.policy["targets"][0]["actions"].remove("scale")
        broker = Operations(self.reopen(), self.inventory, self.verify)
        with self.assertRaises(PermissionError):
            broker.request("alice", "orders", self.name, "scale", {"replicas": 2})
        with self.assertRaises(PermissionError):
            broker.reconcile("orders", self.name)
        self.catalog["current"] = "rollback"
        self.assertEqual(
            broker.reconcile("orders", self.name)["candidate"],
            self.catalog["approved"]["rollback"],
        )
        self.catalog["current"] = "current"
        self.assertEqual(
            broker.reconcile("orders", self.name)["candidate"],
            self.catalog["approved"]["current"],
        )


class LocalSession:
    """Disposable process as a session stand-in. No terminal, network or credentials."""

    def __init__(self):
        self.child = subprocess.Popen(
            [sys.executable, "-I", "-c", "import time; time.sleep(30)"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env={},
        )

    def close(self):
        if self.child.poll() is None:
            self.child.terminate()
            self.child.wait(timeout=3)


class SessionTests(Sandbox):
    def setUp(self):
        super().setUp()
        self.grants = {
            "exec-web": grant(self.access, action="exec"),
            "secret-read-web": grant(self.access),
        }
        self.names = []
        self.broker = Sessions(
            Elevations(self.access, self.grants.get),
            lambda d, n: self.names,
            self.launch,
        )

    def launch(self, actor, env, domain, workload, end):
        self.assertEqual(
            (actor, env, domain, workload, end),
            ("alice", "production", "orders", "web", T1),
        )
        self.session = LocalSession()
        self.addCleanup(self.session.close)
        return self.session

    def test_expiry_closes_transport_without_commit(self):
        self.broker.start("alice", "orders", "web", "exec-web")
        self.assertIsNone(self.session.child.poll())
        self.at = T1
        timer = Reconciler(self.base / "timer.db", self.vault)
        timer.tick([], list(self.grants.values()), at=self.at)
        self.assertEqual(timer.drain(self.broker.deliver), 2)
        self.assertIsNotNone(self.session.child.poll())
        with self.assertRaises(PermissionError):
            self.broker.start("alice", "orders", "web", "exec-web")

    def test_revocation_and_equivalent_disclosure_access(self):
        self.names = ["web-otlp"]
        with self.assertRaises(PermissionError):
            self.broker.start("alice", "orders", "web", "exec-web", "secret-read-web")
        self.names = ["web-app"]
        with self.assertRaises(PermissionError):
            self.broker.start("alice", "orders", "web", "exec-web")
        self.broker.start("alice", "orders", "web", "exec-web", "secret-read-web")
        self.access.revoke("orders", "alice", "administrator")
        self.broker.recheck()
        self.assertIsNotNone(self.session.child.poll())

    def test_audit_outage_does_not_leave_later_sessions_running(self):
        sessions = []
        for key in ("exec-1", "exec-2"):
            self.grants[key] = dict(self.grants["exec-web"], id=key)
            self.broker.start("alice", "orders", "web", key)
            sessions.append(self.session)
        self.access.revoke("orders", "alice", "administrator")
        with (
            patch.object(self.vault, "append", side_effect=OSError("unavailable")),
            self.assertRaisesRegex(OSError, "session_closure_pending"),
        ):
            self.broker.recheck()
        self.assertTrue(all(s.child.poll() is not None for s in sessions))
        self.assertFalse(self.broker.active)
        self.assertEqual(set(self.broker.closing), {"exec-1", "exec-2"})
        with patch.object(self.access, "audit", wraps=self.access.audit) as audit:
            self.broker.recheck()
            self.broker.recheck()
        self.assertEqual(audit.call_count, 2)
        self.assertFalse(self.broker.closing)

    def test_failed_close_does_not_prevent_other_revocations(self):
        self.broker.start("alice", "orders", "web", "exec-web")
        first = self.session
        key = "exec-2"
        self.grants[key] = dict(self.grants["exec-web"], id=key)
        self.broker.start("alice", "orders", "web", key)
        self.at = T1
        with (
            patch.object(first, "close", side_effect=OSError("unavailable")),
            self.assertRaisesRegex(OSError, "session_closure_pending"),
        ):
            self.broker.recheck()
        self.assertIsNotNone(self.session.child.poll())
        self.assertEqual(set(self.broker.closing), {"exec-web"})
        self.broker.recheck()
        self.assertIsNotNone(first.child.poll())
        self.assertFalse(self.broker.closing)
