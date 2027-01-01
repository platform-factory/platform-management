"""Falco on the management cluster: one exact commit, the strict rule around it, and never in the way."""

import unittest

from test_declared import rendered
from test_handoff import EXAMPLES

ABOUT = "platform-falco"


class Falco(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.docs = [doc for doc in rendered(EXAMPLES) if doc]
        cls.ours = {doc["kind"]: doc for doc in cls.docs if ABOUT in (doc["metadata"]["name"], doc["metadata"].get("namespace")) or ".falco." in doc["metadata"]["name"]}

    def test_all_of_it_is_there(self):
        self.assertEqual(set(self.ours), {"Namespace", "ServiceAccount", "NetworkPolicy", "ValidatingAdmissionPolicy", "ValidatingAdmissionPolicyBinding", "AppProject", "Application"})

    def test_one_exact_commit_of_one_chart(self):
        source = self.ours["Application"]["spec"]["source"]
        self.assertRegex(source["targetRevision"], "^[0-9a-f]{40}$")
        self.assertEqual((source["repoURL"], source["path"]), ("https://github.com/example-enterprise/platform-config.git", "fleet/falco"))
        project = self.ours["AppProject"]["spec"]
        self.assertEqual((project["sourceRepos"], [place["namespace"] for place in project["destinations"]]), ([source["repoURL"]], [ABOUT]))
        self.assertEqual({kind["kind"] for kind in project["namespaceResourceWhitelist"]}, {"ConfigMap", "DaemonSet"})
        self.assertNotIn("clusterResourceWhitelist", project)

    def test_nothing_comes_after_it(self):
        waves = {(doc["kind"], doc["metadata"]["name"]): int(doc["metadata"].get("annotations", {}).get("argocd.argoproj.io/sync-wave", 0)) for doc in self.docs}
        mine = waves.pop(("Application", ABOUT))
        self.assertEqual(mine, max(waves.values()))

    def test_no_login_and_no_way_in(self):
        self.assertIs(self.ours["ServiceAccount"]["automountServiceAccountToken"], False)
        rule = self.ours["NetworkPolicy"]["spec"]
        self.assertEqual((rule["podSelector"], set(rule["policyTypes"]), rule.get("ingress")), ({}, {"Ingress", "Egress"}, None))
        self.assertEqual({port["port"] for way in rule["egress"] for port in way["ports"]}, {53})
        binding = self.ours["ValidatingAdmissionPolicyBinding"]["spec"]
        self.assertEqual((binding["validationActions"], binding["matchResources"]["namespaceSelector"]["matchLabels"]), (["Deny"], {"kubernetes.io/metadata.name": ABOUT}))


if __name__ == "__main__":
    unittest.main()
