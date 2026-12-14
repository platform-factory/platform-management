"""Disposable private keys exist only inside a temporary test directory."""

import base64
import hashlib
import json
import os
import secrets
import subprocess
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path

from domain_ops.delivery import declarations, seal


class Delivery(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.certificates = {}
        for env in ("development", "staging"):
            key = self.root / (env + ".key")
            cert = self.root / (env + ".pem")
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
                    str(key),
                    "-out",
                    str(cert),
                ],
                check=True,
                capture_output=True,
            )
            self.certificates[env] = cert.read_bytes()
        self.pins = {
            k: hashlib.sha256(v).hexdigest() for k, v in self.certificates.items()
        }
        self.assignment = {
            "environment": "development",
            "domain": "orders",
            "workload": "web",
            "secret": "web-app",
        }
        self.data = {"token": secrets.token_bytes(24)}

    def recover(self, doc, env):
        return subprocess.run(
            [
                "kubeseal",
                "--recovery-unseal",
                "--recovery-private-key",
                str(self.root / (env + ".key")),
                "-o",
                "json",
            ],
            input=json.dumps(doc).encode(),
            capture_output=True,
            check=False,
            timeout=20,
            env={"PATH": os.environ["PATH"], "KUBECONFIG": os.devnull},
        )

    def test_strict_rotation_and_exclusions(self):
        certificate = self.certificates["development"]
        for data in (self.data, {"token": secrets.token_bytes(24)}):
            doc = seal(self.assignment, data, certificate, self.pins)
            restored = self.recover(doc, "development")
            self.assertEqual(restored.returncode, 0)
            self.assertTrue(
                base64.b64decode(json.loads(restored.stdout)["data"]["token"])
                == data["token"]
            )
            self.assertNotEqual(self.recover(doc, "staging").returncode, 0)
            for field, value in (("namespace", "returns"), ("name", "batch-app")):
                moved = deepcopy(doc)
                moved["metadata"][field] = moved["spec"]["template"]["metadata"][
                    field
                ] = value
                self.assertNotEqual(self.recover(moved, "development").returncode, 0)
        for change in (
            {"domain": "platform-sealed-secrets"},
            {"domain": "kyverno"},
            {"domain": "cert-manager"},
            {"domain": "edge"},
            {"domain": "istio-system"},
            {"domain": "kgateway-test"},
            {"secret": "controller-key"},
            {"secret": "batch-app"},
            {"environment": "staging"},
            {"secret": "web-otlp"},
        ):
            with self.assertRaises(PermissionError):
                seal(self.assignment | change, self.data, certificate, self.pins)

    def test_explicit_retirement(self):
        values = {
            "environment": "development",
            "controllers": {"environment": "development", "secretsRevision": "d" * 40},
            "approvedDomains": [
                {"name": "orders", "bindings": [{"name": "web"}, {"name": "batch"}]}
            ],
        }
        batch = dict(self.assignment, workload="batch", secret="batch-app")
        previous = declarations(values, [self.assignment, batch])
        after = declarations(previous, [batch])
        rows = after["approvedDomains"][0]["bindings"]
        self.assertEqual(rows[0]["secretNames"], [])
        self.assertEqual(rows[1]["secretNames"], ["batch-app"])
        with self.assertRaises(PermissionError):
            declarations(values, [dict(self.assignment, domain="returns")])
        reserved = deepcopy(values)
        reserved["approvedDomains"][0]["name"] = "cert-manager"
        with self.assertRaises(PermissionError):
            declarations(reserved, [dict(self.assignment, domain="cert-manager")])
