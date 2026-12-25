"""Adoption requests are data. No external calls or live production writes."""

import copy
import os
import unittest
from unittest.mock import patch

from test_handoff import child, env, plan, resources, runner, settings


def example(target="development"):
    cfg = settings()
    cfg["environment"] = target
    registry = cfg["registry"]
    registry["domains"] = []
    for i, name in enumerate(("library", "transit"), 1):
        record = {"name": name, "ownerGroup": name + "-owners", "environments": list(plan.TARGETS)}
        registry["domains"].append(record)
        cfg["groups"][record["ownerGroup"]] = name + "@example.org"
        registry["bindings"].append(
            {
                "domain": name,
                "name": name + "-api",
                "profile": "http",
                "repositoryId": str(i),
                "repository": registry["gitOwner"] + "/" + name + "-api",
                "ownerGroup": record["ownerGroup"],
                "environments": list(plan.TARGETS),
                "reviewTeam": name + "-peer",
                "registryRevision": registry["revision"],
                "registrationRevision": str(i) * 40,
            }
        )
    request = env(plan.TARGETS[target])
    request.update(
        domainRevision=registry["revision"],
        registryDigest=plan.registry_digest(registry),
        bootstrap=target != "production",
    )
    return cfg, request


class Adoption(unittest.TestCase):
    def test_two_domains_share_only_the_environment(self):
        seen = set()
        for target, slug in plan.TARGETS.items():
            cfg, request = example(target)
            items = resources(cfg, request)
            keys = {(row["kind"], row["metadata"]["name"]) for row in items}
            self.assertEqual(len(keys), len(items))
            self.assertFalse(keys & seen)
            seen.update(keys)

            def select(kind, items=items):
                return [o for o in items if o["kind"] == kind]

            expected = {f"example-{slug}-{name}" for name in ("library", "transit")}
            host = f"example-{slug}-platform"
            self.assertEqual({o["metadata"]["name"] for o in select("Project")}, expected | {host})
            self.assertEqual(
                {o["spec"]["projectRef"]["name"] for o in select("ComputeSharedVPCServiceProject")},
                expected,
            )
            self.assertEqual(len(select("ComputeNetwork")), 1)
            self.assertEqual(len(select("ContainerCluster")), 1)
            grants = {
                (
                    o["spec"]["member"],
                    o["spec"]["resourceRef"]["name"],
                    o["spec"]["role"],
                )
                for o in select("IAMPolicyMember")
                if o["spec"]["member"].startswith("group:")
            }
            self.assertEqual(
                grants,
                {
                    (f"group:{d}@example.org", p, r)
                    for d in ("library", "transit")
                    for p, r in [
                        (host, "roles/container.clusterViewer"),
                        (f"example-{slug}-{d}", "roles/monitoring.viewer"),
                    ]
                },
            )
            app = child.root(cfg, "trial")["spec"]
            self.assertNotIn("automated", app.get("syncPolicy", {}))
            self.assertEqual(app["source"]["targetRevision"], cfg["fleetRevision"])
            self.assertEqual(
                app["source"]["helm"].get("valueFiles", []),
                [] if target == "development" else [f"values-{target}.yaml"],
            )
            self.assertEqual(
                {r["projectId"] for r in app["source"]["helm"]["valuesObject"]["approvedDomains"]},
                expected,
            )

    def test_altered_or_unapproved_registration_fails_before_writes(self):
        cfg, request = example()
        for change in [{"registryDigest": "0" * 64}, {"domainRevision": "f" * 40}]:
            with self.assertRaisesRegex(ValueError, "differs"):
                resources(cfg, request | change)
        changed = copy.deepcopy(cfg)
        changed["registry"]["gitOwner"] = "foreign"
        for b in changed["registry"]["bindings"]:
            b["repository"] = "foreign/" + b["name"]
        with self.assertRaisesRegex(ValueError, "differs"):
            resources(changed, request)
        for changes in [
            {"repository": "foreign/library-api"},
            {"repositoryId": "2"},
            {"ownerGroup": "transit-owners"},
            {"registryRevision": "e" * 40},
            {"registrationRevision": "main"},
            {"environments": ["staging"]},
        ]:
            altered = copy.deepcopy(cfg)
            altered["registry"]["bindings"][0].update(changes)
            with self.assertRaises(ValueError):
                plan.validate(altered)

    def test_invalid_targets_and_sources(self):
        cfg, request = example()
        for name in (
            "kube-system",
            "platform",
            "argocd",
            "default",
            "transit",
            "x" * 28,
        ):
            altered = copy.deepcopy(cfg)
            altered["registry"]["bindings"] = []
            altered["registry"]["domains"][0]["name"] = name
            with self.assertRaises(ValueError):
                plan.validate(altered)
        # The project can run its own platform, not only an adopter's.
        own = copy.deepcopy(cfg)
        own["registry"].update(gitOwner="platform-factory", bindings=[])
        self.assertIn("/platform-factory/", child.root(own, "cluster")["spec"]["source"]["repoURL"])
        for owner in ("", "wrong/org", "A", None):
            altered = copy.deepcopy(cfg)
            altered["registry"].update(gitOwner=owner, bindings=[])
            with self.assertRaises(ValueError):
                child.root(altered, "cluster")
        for revision in ("main", "0" * 40, None):
            with self.assertRaises(ValueError):
                child.root(cfg | {"fleetRevision": revision}, "cluster")
        with (
            patch.dict(os.environ, TARGET_ENVIRONMENT="development", GIT_OWNER="other"),
            patch.object(runner, "load", side_effect=[cfg, request]),
            self.assertRaisesRegex(ValueError, "owners differ"),
        ):
            runner.settings()

    def test_production_is_plan_only(self):
        cfg, target = example("production")
        self.assertNotIn("roles/container.admin", str(resources(cfg, target)))
        for update in ({"planOnly": False}, {"bootstrap": True}, {"enabled": False}):
            with self.assertRaisesRegex(ValueError, "planning only"):
                resources(cfg, target | update)
        with (
            patch.dict(os.environ, TARGET_ENVIRONMENT="production"),
            self.assertRaisesRegex(ValueError, "unsupported live"),
        ):
            runner.settings()
        with self.assertRaisesRegex(ValueError, "planning only"):
            child.install(cfg, "cluster")
        cfg["registry"]["domains"][0]["environments"] = ["development"]
        with self.assertRaisesRegex(ValueError, "not approved"):
            resources(cfg, target)

    def test_shared_vpc_attachment_replay_preserves_existing_domains(self):
        cfg, target = example()
        first = resources(cfg, target)
        prior = copy.deepcopy(cfg)
        prior["registry"]["domains"].pop()
        prior["registry"]["bindings"].pop()
        prior["groups"].pop("transit-owners")
        previous = resources(
            prior, target | {"registryDigest": plan.registry_digest(prior["registry"])}
        )
        for item in previous:
            self.assertIn(item, first)
