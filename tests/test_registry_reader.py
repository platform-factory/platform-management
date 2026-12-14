import json
import sys
import unittest
from test_handoff import ROOT, settings, plan, successful

sys.path.insert(0, str(ROOT / "scripts"))
import registry_reader as reader  # noqa: E402


class Registry(unittest.TestCase):
    context = "gke_example-mgmt_us-central1-a_pf-management"

    def setUp(self):
        self.cloud = {"email":"gke-dev-nodes@example-dev-platform.iam.gserviceaccount.com",
                      "projectId":"example-dev-platform"}
        self.obj = successful(plan.resource("IAMServiceAccount", "gke-dev-nodes",
                                             {"resourceID":"gke-dev-nodes"}, "example-dev-platform"))
        self.obj["status"].update(email=self.cloud["email"])
        self.bindings = []
        self.writes = []

    def run_command(self, *args):
        if "clusters" in args:
            return "test.gke.goog"
        if "config" in args:
            return "https://test.gke.goog"
        if "get" in args:
            return json.dumps(self.obj)
        if "iam" in args:
            return json.dumps(self.cloud)
        self.assertIn("--project=example-images", args)
        self.assertIn("workloads", args)
        if "get-iam-policy" in args:
            return json.dumps({"bindings": self.bindings})
        self.assertIn("add-iam-policy-binding", args)
        self.assertIn("--role=roles/artifactregistry.reader", args)
        self.assertIn("--member=serviceAccount:" + self.cloud["email"], args)
        self.writes.append(args)
        self.bindings.append({"role":"roles/artifactregistry.reader",
                              "members":["serviceAccount:" + self.cloud["email"]]})
        return ""

    def reconcile(self, apply=True):
        return reader.reconcile(settings(), self.context, "example-images", apply, 0, self.run_command)

    def test_replay(self):
        self.assertEqual(self.reconcile(False), "missing")
        self.assertFalse(self.writes)
        self.assertEqual(self.reconcile(), "added")
        self.assertEqual(self.reconcile(), "unchanged")
        self.assertEqual(len(self.writes), 1)

    def test_refusal(self):
        for key, val in [("email", "other"), ("observedGeneration", 0)]:
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.setUp()
                self.obj["status"][key] = val
                self.reconcile()
            self.assertFalse(self.writes)
        self.setUp()
        self.cloud["disabled"] = True
        with self.assertRaises(ValueError):
            self.reconcile()
        self.assertFalse(self.writes)
