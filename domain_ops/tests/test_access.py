import hashlib
import secrets
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import Mock

from domain_ops.access import Access, load, removal_plan, revocation_receipt
from security.custody import Vault

TARGET = (
    Path(__file__).resolve().parents[3] / "platform-policies/operations/example.json"
)
T0, T1 = "2026-12-13T20:00:00Z", "2026-12-13T20:00:15Z"


class Sandbox(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.vault = Vault(self.base / "events.db", secrets.token_bytes(32))
        self.at = T0
        self.groups = {
            "orders-operators": ["alice"],
            "returns-operators": ["bob"],
            "operations-reviewers": ["pat"],
            "orders-reviewers": ["eve"],
        }
        self.directory = {"observedAt": T0, "groups": self.groups}
        self.policy = load(TARGET, hashlib.sha256(TARGET.read_bytes()).hexdigest())
        self.rows = [
            {
                "domain": d,
                "name": n,
                "ownerGroup": d + "-engineering",
                "environments": ["production"],
                "repositoryId": str(i + 1),
            }
            for i, (d, n) in enumerate(
                [("orders", "web"), ("orders", "batch"), ("returns", "other")]
            )
        ]
        self.access = self.reopen()

    def reopen(self):
        return Access(
            self.policy,
            self.rows,
            "production",
            lambda: self.directory,
            self.vault,
            self.base / "state.db",
            lambda: self.at,
        )


class Membership(Sandbox):
    def test_failed_directory_read_is_denied_and_redacted(self):
        marker = "private-" + secrets.token_hex(20)
        for error in (PermissionError(marker), OSError(marker)):
            self.access.directory = Mock(side_effect=error)
            with self.assertRaisesRegex(PermissionError, "^directory_unavailable$"):
                self.access.authorize("alice", "orders", "web", "observe")
        self.assertNotIn(marker.encode(), self.vault.path.read_bytes())
        self.assertIn(b"directory_unavailable", self.vault.path.read_bytes())

    def test_runtime_broker_cannot_target_platform_namespaces(self):
        for domain in (
            "cert-manager",
            "kyverno",
            "edge",
            "istio-system",
            "kgateway-test",
        ):
            self.rows[0]["domain"] = domain
            with self.subTest(domain=domain), self.assertRaises(PermissionError):
                self.reopen()

    def test_membership_and_durable_revocation(self):
        self.access.authorize("alice", "orders", "web", "observe")
        for user in ("bob", "eve", "admin"):
            with self.assertRaises(PermissionError):
                self.access.authorize(user, "orders", "web", "observe")
        self.at = T1
        receipt = self.access.revoke("orders", "alice", "identity-admin")
        self.assertEqual(self.vault.read(receipt)["outcome"], "blocked")
        with self.assertRaises(PermissionError):
            self.reopen().authorize("alice", "orders", "web", "observe")
        self.at = "2026-12-13T20:02:00Z"
        with self.assertRaisesRegex(PermissionError, "directory_stale"):
            self.access.authorize("bob", "returns", "other", "observe")

    def test_wrong_policy_or_environment(self):
        with self.assertRaises(PermissionError):
            load(TARGET, "0" * 64)
        self.rows[0]["environments"] = ["development"]
        with self.assertRaises(PermissionError):
            self.reopen().authorize("alice", "orders", "web", "observe")

    def test_explicit_role_removal_and_propagation(self):
        group = "sample@example.invalid"
        role = {
            "kind": "RoleBinding",
            "metadata": {
                "name": "workload-observer",
                "namespace": "orders",
                "uid": "sample",
                "resourceVersion": "53",
            },
            "roleRef": {
                "apiGroup": "rbac.authorization.k8s.io",
                "kind": "Role",
                "name": "workload-observer",
            },
            "subjects": [
                {
                    "kind": "Group",
                    "name": group,
                    "apiGroup": "rbac.authorization.k8s.io",
                }
            ],
        }
        cloud = {
            key: {
                "projectId": key,
                "policy": {
                    "etag": "42",
                    "bindings": [
                        {
                            "role": scope,
                            "members": [
                                "group:" + group,
                                "group:other@example.invalid",
                            ],
                        }
                    ],
                },
            }
            for key, scope in (
                ("host", "roles/container.clusterViewer"),
                ("domain", "roles/monitoring.viewer"),
            )
        }
        before = deepcopy(cloud)
        plan = removal_plan(group, "orders", cloud, role)
        self.assertEqual(cloud, before)
        for item in plan["iam"]:
            self.assertEqual(
                item["policy"]["bindings"][0]["members"],
                ["group:other@example.invalid"],
            )
        self.assertEqual(plan["delete"]["preconditions"]["resourceVersion"], "53")
        with self.assertRaises(PermissionError):
            removal_plan(group, "returns", cloud, role)
        checks = {
            name: {
                "actor": "alice",
                "domain": "orders",
                "environment": "production",
                "at": T1,
                "effective": False,
            }
            for name in ("cloud", "directory", "kubernetes", "sessions")
        }
        self.assertEqual(
            revocation_receipt("alice", "production", "orders", T0, T1, checks)[
                "observedSeconds"
            ],
            15,
        )
        checks["cloud"]["effective"] = True
        with self.assertRaises(PermissionError):
            revocation_receipt("alice", "production", "orders", T0, T1, checks)
