import base64
import hashlib
import json
import secrets
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

from domain_ops.grants import Elevations
from domain_ops.secrets import Secrets, reader_objects
from security.custody import encode
from test_access import T0, T1, Sandbox

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "security"), str(ROOT.parent / "platform-policies")]
from reassessment.reconcile import Reconciler


def grant(access, actor="alice", workload="web", action="secret-read"):
    return {
        "id": action + "-" + workload,
        "action": action,
        "actor": actor,
        "domain": "orders",
        "workload": workload,
        "ownerGroup": "orders-engineering",
        "startsAt": T0,
        "expiresAt": T1,
        "revoked": False,
        "approver": "pat",
        "justificationRef": "ticket-123",
        "environment": "production",
        "policyDigest": access.digest,
    }


class HumanSecrets(Sandbox):
    def setUp(self):
        super().setUp()
        self.token = secrets.token_hex(32)
        self.grants = {}
        self.assignments = []
        for name in ("web", "batch"):
            record = grant(self.access, workload=name)
            self.grants[record["id"]] = record
            self.assignments.append(
                {
                    "domain": "orders",
                    "workload": name,
                    "secret": name + "-app",
                    "environment": "production",
                }
            )
        self.elevations = Elevations(self.access, self.grants.get)
        self.broker = Secrets(self.elevations, self.assignments, self.fetch, {}, {})

    def fetch(self, env, domain, name):
        self.assertEqual((env, domain), ("production", "orders"))
        self.assertIn(name, ("web-app", "batch-app"))
        return {
            "kind": "Secret",
            "type": "Opaque",
            "data": {"token": self.token},
            "metadata": {
                "namespace": domain,
                "name": name,
                "labels": {"platform.thecloudgeek.io/workload": name[:-4]},
            },
        }

    def read(self, workload="web", grant_id="secret-read-web"):
        self.assertTrue(
            self.broker.read("alice", "orders", workload, grant_id)["token"]
            == self.token
        )

    def test_approved_window_and_scheduler_closure(self):
        self.directory["observedAt"] = self.at = "2026-12-13T19:59:59Z"
        with self.assertRaises(PermissionError):
            self.read()
        self.at = T0
        self.read()
        self.read("batch", "secret-read-batch")
        with self.assertRaises(PermissionError):
            self.read("batch")
        self.at = T1
        with self.assertRaises(PermissionError):
            self.read()
        worker = Reconciler(self.base / "scheduler", self.vault)
        worker.tick([], list(self.grants.values()), at=self.at)
        self.assertEqual(worker.drain(self.elevations.close), 2)
        self.assertEqual(worker.drain(self.elevations.close), 0)
        self.grants["secret-read-web"]["expiresAt"] = "2026-12-13T20:01:00Z"
        with self.assertRaises(PermissionError):
            self.read()
        with closing(sqlite3.connect(self.vault.path)) as db:
            events = [
                json.loads(body) for (body,) in db.execute("SELECT body FROM events")
            ]
        self.assertTrue(any(e["outcome"] == "released" for e in events))
        self.assertNotIn(self.token, json.dumps(events))
        self.assertNotIn(
            base64.b64encode(self.token.encode()).decode(), json.dumps(events)
        )

    def test_approval_ending_during_fetch_prevents_release(self):
        def delayed(*args):
            response = self.fetch(*args)
            self.at = T1
            return response

        self.broker.fetch = delayed
        with self.assertRaises(PermissionError):
            self.read()
        self.assertNotIn(b'"outcome":"released"', self.vault.path.read_bytes())

    def test_revocation_and_scoped_override(self):
        self.grants["secret-read-web"]["revoked"] = True
        with self.assertRaises(PermissionError):
            self.read()
        self.policy["targets"][0]["standingReads"] = True
        self.access = self.reopen()
        self.broker = Secrets(
            Elevations(self.access, self.grants.get),
            self.assignments,
            self.fetch,
            {},
            {},
        )
        self.read(grant_id=None)
        with self.assertRaises(PermissionError):
            self.broker.read("bob", "orders", "web")
        self.access.revoke("orders", "alice", "administrator")
        with self.assertRaises(PermissionError):
            self.read(grant_id=None)

    def test_namespaced_reader_limits(self):
        self.assignments[0]["secret"] = "platform-app"
        role, binding = reader_objects(self.broker, "orders")
        self.assertEqual(
            role["rules"],
            [
                {
                    "apiGroups": [""],
                    "verbs": ["get"],
                    "resources": ["secrets"],
                    "resourceNames": ["batch-app", "web-app"],
                }
            ],
        )
        self.assertEqual(binding["subjects"][0]["kind"], "ServiceAccount")
        with self.assertRaises(PermissionError):
            reader_objects(self.broker, "returns")

    def test_controller_exclusion_and_crossed_grants(self):
        with self.assertRaises(PermissionError):
            Secrets(
                self.elevations,
                [dict(self.assignments[0], secret="controller-key")],
                self.fetch,
                {},
                {},
            )
        for key, value in (
            ("actor", "bob"),
            ("domain", "returns"),
            ("environment", "staging"),
            ("approver", "alice"),
            ("policyDigest", "other"),
            ("justificationRef", "   "),
            ("justificationRef", True),
            ("action", "exec"),
            ("expiresAt", "2026-12-13T22:00:00Z"),
        ):
            self.grants["secret-read-web"] = grant(self.access) | {key: value}
            with self.subTest(field=key), self.assertRaises(PermissionError):
                self.read()

    def test_sealed_git_proposal_and_retirement(self):
        cert = self.base / "sample.pem"
        subprocess.run(
            [
                "openssl",
                "req",
                "-newkey",
                "rsa:2048",
                "-nodes",
                "-x509",
                "-days",
                "1",
                "-subj",
                "/CN=disposable",
                "-keyout",
                str(self.base / "key"),
                "-out",
                str(cert),
            ],
            check=True,
            capture_output=True,
        )
        self.broker.certificates = {"production": cert.read_bytes()}
        self.broker.pins = {"production": hashlib.sha256(cert.read_bytes()).hexdigest()}
        current = None
        for action in ("seal", "rotate", "retire"):
            proposal = self.broker.propose(
                "alice",
                "orders",
                "web",
                action,
                current,
                None if action == "retire" else {"token": self.token.encode()},
            )
            self.assertNotIn(self.token, json.dumps(proposal))
            approval = {
                "actor": "pat",
                "id": "r1",
                "digest": hashlib.sha256(encode(proposal)).hexdigest(),
            }
            for change in ({"actor": "alice"}, {"digest": "other"}):
                with self.assertRaises(PermissionError):
                    self.broker.reviewed_change(proposal, current, approval | change)
            name, content = self.broker.reviewed_change(proposal, current, approval)
            if content:
                content["metadata"]["annotations"] = {
                    "sealedsecrets.bitnami.com/cluster-wide": "true"
                }
                with self.assertRaises(PermissionError):
                    self.broker.reviewed_change(
                        proposal,
                        current,
                        dict(
                            approval,
                            digest=hashlib.sha256(encode(proposal)).hexdigest(),
                        ),
                    )
                del content["metadata"]["annotations"]
            path = self.base / name
            path.parent.mkdir(parents=True, exist_ok=True)
            if content is not None:
                path.write_bytes(encode(content))
                current = hashlib.sha256(path.read_bytes()).hexdigest()
            else:
                path.unlink()
        self.assertFalse(path.exists())
