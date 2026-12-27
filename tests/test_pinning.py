import json
import sys
import unittest

from test_handoff import ROOT, child, plan, settings

sys.path.insert(0, str(ROOT / "scripts"))
from pin_child import migration


def child_without_routes(root):
    root = json.loads(json.dumps(root))
    del root["spec"]["source"]["helm"]["valuesObject"]["publicRoutes"]
    return root


class Pinning(unittest.TestCase):
    def test_migrate_while_jobs_are_retired(self):
        for env, slug in plan.TARGETS.items():
            cfg = dict(settings(), environment=env)
            cfg["registry"]["domains"][0]["environments"] = list(plan.TARGETS)
            root = child.root(cfg, "cluster")
            root["metadata"].update(uid="example", resourceVersion="100")
            root["status"] = {
                "health": {"status": "Healthy"},
                "sync": {"status": "Synced", "revision": "a" * 40},
            }
            self.assertFalse(plan.load(plan.HERE / (slug + ".json"))["bootstrap"])
            patch = migration(root, env, "cluster", "a" * 40, "b" * 40, "example-enterprise")
            self.assertEqual(
                [x["op"] for x in patch], ["test", "test", "test", "replace"]
            )
            self.assertEqual(patch[-1]["path"], "/spec/source/targetRevision")
            fresh = child.root(dict(cfg, fleetRevision="b" * 40), "cluster")
            self.assertEqual(
                fresh["spec"]["source"]["targetRevision"], patch[-1]["value"]
            )
            for old, new, cluster in [
                ("c" * 40, "b" * 40, "cluster"),
                ("a" * 40, "main", "cluster"),
                ("a" * 40, "b" * 40, "other"),
            ]:
                with self.assertRaises(ValueError):
                    migration(root, env, cluster, old, new, "example-enterprise")
            root["status"]["sync"]["status"] = "OutOfSync"
            with self.assertRaises(ValueError):
                migration(root, env, "cluster", "a" * 40, "b" * 40, "example-enterprise")
        with self.assertRaises(ValueError):
            child.root(dict(cfg, fleetRevision="main"), "cluster")

    def test_public_routes_move_with_the_root(self):
        cfg = dict(settings(), environment="production")
        cfg["registry"]["domains"][0]["environments"] = list(plan.TARGETS)
        live = {"domain": "example.org", "clientCas": ["old"]}
        root = child.root(cfg, "cluster", live)
        root["metadata"].update(uid="example", resourceVersion="100")
        root["status"] = {
            "health": {"status": "Healthy"},
            "sync": {"status": "Synced", "revision": "a" * 40},
        }
        args = ("production", "cluster", "a" * 40, "b" * 40, "example-enterprise")
        reviewed = {"domain": "example.com", "clientCas": ["new"]}
        patch = migration(root, *args, reviewed)
        path = "/spec/source/helm/valuesObject/publicRoutes"
        fresh = child.root(dict(cfg, fleetRevision="b" * 40), "cluster", reviewed)
        self.assertEqual(
            patch[-1],
            {
                "op": "replace",
                "path": path,
                "value": fresh["spec"]["source"]["helm"]["valuesObject"]["publicRoutes"],
            },
        )
        with self.assertRaisesRegex(ValueError, "public or private"):
            migration(root, *args)
        with self.assertRaisesRegex(ValueError, "public or private"):
            migration(child_without_routes(root), *args, reviewed)
        root["spec"]["source"]["helm"]["valuesObject"]["publicRoutes"]["revision"] = "c" * 40
        with self.assertRaisesRegex(ValueError, "different revision"):
            migration(root, *args, reviewed)

    def test_child_installs_the_patched_argo_image(self):
        # The chart's own default is v3.4.6, which the December 2026 advisories cover.
        self.assertEqual(child.INSTALL_VALUES["global"], {"image": {"tag": "v3.4.19"}})

    def test_bootstrap_cannot_unpin_existing_child(self):
        from unittest.mock import patch

        cfg = settings()
        existing = child.root(dict(cfg, fleetRevision="b" * 40), "cluster")
        controls = [
            json.dumps({"metadata": {"annotations": {child.BOUND: "cluster"}}}),
            json.dumps(existing),
        ]
        with (
            patch.object(child, "wait_for_nodes"),
            patch.object(child, "kubectl", side_effect=controls),
            patch.object(
                child.subprocess,
                "check_output",
                return_value=json.dumps(
                    [
                        {
                            "name": "argo-cd",
                            "chart": "argo-cd-10.2.2",
                            "status": "deployed",
                        }
                    ]
                ),
            ),
            self.assertRaisesRegex(ValueError, "refusing to migrate"),
        ):
            child.install(cfg, "cluster")

    def test_pending_or_failed_operation_cannot_advance_a_healthy_root(self):
        old, new = "a" * 40, "b" * 40
        root = child.root(dict(settings(), environment="development"), "cluster")
        root["metadata"].update(uid="example", resourceVersion="100")
        root["status"] = {
            "health": {"status": "Healthy"},
            "sync": {"status": "Synced", "revision": old},
        }

        def patch():
            return migration(root, "development", "cluster", old, new, "example-enterprise")

        for phase in ("Running", "Terminating", "Failed", "Error", None):
            root["status"]["operationState"] = {"phase": phase}
            with self.subTest(phase=phase), self.assertRaises(ValueError):
                patch()
        root["status"]["operationState"] = {"phase": "Succeeded"}
        self.assertEqual(patch()[-1]["value"], new)
        root["operation"] = {"sync": {}}
        with self.assertRaises(ValueError):
            patch()
        del root["operation"]
        root["metadata"]["uid"] = ""
        with self.assertRaises(ValueError):
            patch()
