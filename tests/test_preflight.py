import sys
import unittest
from unittest.mock import Mock
from test_handoff import ROOT, settings

sys.path.insert(0, str(ROOT / "scripts"))
import preflight  # noqa: E402


class Readiness(unittest.TestCase):
    def setUp(self):
        self.cfg = settings()
        member = "serviceAccount:pf-management-kcc@example-mgmt.iam.gserviceaccount.com"
        self.rows = [
            {"open": True},
            {"billingEnabled": True, "billingAccountName": "billingAccounts/" + self.cfg["billingAccount"]},
            {"bindings": [{"role": "roles/billing.user", "members": [member]}]},
            {"lifecycleState": "ACTIVE", "name": "folders/" + self.cfg["folderId"]},
            {"bindings": [{"role": "roles/" + role, "members": [member]}
                          for role in ("compute.xpnAdmin", "resourcemanager.projectCreator")]},
            [{"projectId": "example-mgmt"}],
            [{"billingEnabled": True}, {"billingEnabled": False}],
        ]

    def run_check(self, limit=3):
        return preflight.verify(self.cfg, "example-mgmt", limit, Mock(side_effect=self.rows))

    def test_capacity(self):
        self.assertEqual(self.run_check(), 1)
        self.assertEqual(self.run_check(None), 1)
        with self.assertRaisesRegex(ValueError, "slots"):
            self.run_check(2)

    def test_refusals(self):
        for index, bad in enumerate([{"open": False}, {}, {"bindings": []}, {},
                                     {"bindings": []}, [{"projectId": "example-dev-orders"}]]):
            with self.subTest(index=index), self.assertRaises(ValueError):
                old = self.rows.copy()
                old[index] = bad
                preflight.verify(self.cfg, "example-mgmt", 3, Mock(side_effect=old))
