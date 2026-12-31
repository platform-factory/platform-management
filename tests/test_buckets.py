"""The buckets that management makes for services. No external calls."""

from pathlib import Path
import unittest

from test_declared import declaration, installed, rendered

GIVEN = {"platformProject": "example-live-platform", "platformNumber": "123456789012", "revision": "c" * 40, "services": ["records/ledger", "records/viewer"]}


def chart(buckets):
    files = {"dev": declaration("dev", "development", 20), "live": declaration("live", "live", 40, True)}
    if buckets is not None:
        files["live"]["buckets"] = buckets
    with installed(files) as folder:
        return rendered(Path(folder))


class Buckets(unittest.TestCase):
    def test_only_what_the_declaration_names(self):
        self.assertFalse([d for d in chart(None) if d["metadata"]["name"].startswith("bucket-")])
        docs = {(d["kind"], d["metadata"]["name"]): d["spec"] for d in chart(GIVEN) if d["metadata"]["name"].startswith("bucket-")}
        self.assertEqual({name for _, name in docs}, {"bucket-live-records-ledger", "bucket-live-records-viewer"})
        app, project = (docs[kind, "bucket-live-records-ledger"] for kind in ("Application", "AppProject"))
        self.assertEqual(app["project"], "bucket-live-records-ledger")
        # A person syncs it.
        self.assertNotIn("syncPolicy", app)
        self.assertEqual({row["kind"] for row in project["namespaceResourceWhitelist"]}, {"StorageBucket", "IAMPolicyMember"})
        self.assertEqual([place["namespace"] for place in project["destinations"]], ["environments"])
        self.assertEqual(sorted(project["sourceRepos"]), sorted(source["repoURL"] for source in app["sources"]))
        made, request = app["sources"]
        self.assertEqual((made["path"], made["targetRevision"]), ("fleet/storage", "c" * 40))
        self.assertEqual(request, {"repoURL": "https://github.com/example-enterprise/ledger", "targetRevision": "main", "ref": "service"})
        self.assertEqual(made["helm"]["valueFiles"], ["$service/resources/live/storage.yaml"])
        self.assertEqual(made["helm"]["valuesObject"]["platform"], {
            "part": "bucket", "domain": "records", "service": "ledger", "allowed": True, "folder": "live", "location": "us-central1",
            "domainProject": "example-live-records", "platformProject": "example-live-platform", "platformNumber": "123456789012"})

    def test_mistakes_are_refused(self):
        for label, change in {
            "no number yet": {"platformNumber": ""},
            "another environment's project": {"platformProject": "example-dev-platform"},
            "a name instead of the number": {"platformNumber": "example-live-platform"},
            "a branch": {"revision": "main"},
            "no services": {"services": []},
            "a service without its domain": {"services": ["ledger"]},
            "a path": {"services": ["records/../ledger"]},
        }.items():
            with self.subTest(label):
                self.assertIsInstance(chart(GIVEN | change), str)


if __name__ == "__main__":
    unittest.main()
