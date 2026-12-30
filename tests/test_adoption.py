"""Adoption requests are data. No external calls."""

import copy
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import yaml

from test_handoff import INSTALLER, PROJECT, ROOT, child, env, plan, resources, runner, settings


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

    def test_production_matches_staging(self):
        def rendered(target, slug):
            # Same request apart from the environment's name, network ranges, public access
            # and Spot machines.
            cfg, request = example(target)
            for field in ("publicDomain", "publicClientCas", "spot"):
                request.pop(field, None)
            text = json.dumps([resources(cfg, request), child.root(cfg, "cluster")])
            for name, cidr in request["ranges"].items():
                text = text.replace(cidr, name + "-range")
            text = text.replace(cfg["installerExpiresAt"], "cutoff")
            for word in (target, target.capitalize(), slug):
                text = re.sub(rf"\b{word}\b", "ENV", text)
            return re.sub(r"(installer-|bootstrap-)[0-9a-f]{10}", r"\1window", text)

        self.assertEqual(rendered("production", "prod"), rendered("staging", "staging"))

    def test_only_production_keeps_regular_machines(self):
        for target, name, spot in (
            ("development", "dev-primary-spot", True),
            ("staging", "staging-primary-spot", True),
            ("production", "prod-primary-pool", False),
        ):
            cfg, request = example(target)
            docs = resources(cfg, request)
            (pool,) = [d for d in docs if d["kind"] == "ContainerNodePool"]
            (cluster,) = [d for d in docs if d["kind"] == "ContainerCluster"]
            self.assertEqual(pool["metadata"]["name"], name)
            self.assertEqual(pool["spec"]["nodeConfig"].get("spot", False), spot)
            # The writer refuses a changed cluster request, so Spot belongs to the pool only.
            self.assertNotIn("spot", cluster["spec"]["nodeConfig"])
            with self.assertRaisesRegex(ValueError, "spot must be"):
                resources(cfg, dict(request, spot="true"))

    def test_only_production_is_public(self):
        cfg, request = example("production")
        domain = request["publicDomain"]
        private = dict(request, publicDomain="", publicClientCas=[])
        added = [r for r in resources(cfg, request) if r not in resources(cfg, private)]
        self.assertEqual(
            {(r["kind"], r["metadata"]["name"]) for r in added},
            {
                ("Service", "example-prod-platform-" + x)
                for x in ("certificatemanager", "networksecurity")
            },
        )
        # platform-network creates these. The writer waits for them only if there is a domain.
        waits = plan.standing_network(cfg, request)
        extra = [r for r in waits if r not in plan.standing_network(cfg, private)]
        self.assertCountEqual([r["kind"] for r in extra], plan.PUBLIC_NETWORK)
        self.assertEqual({r["metadata"]["name"] for r in extra}, {"prod-edge"})
        cas = request["publicClientCas"]
        self.assertEqual(plan.public_routes(request), {"domain": domain, "clientCas": cas})
        self.assertIsNone(plan.public_routes(private))
        root = child.root(cfg, "cluster", plan.public_routes(request))
        self.assertEqual(
            root["spec"]["source"]["helm"]["valuesObject"]["publicRoutes"],
            {"domain": domain, "clientCas": cas, "revision": cfg["fleetRevision"]},
        )
        for target, slug in (("development", "dev"), ("staging", "staging")):
            self.assertNotIn("publicDomain", plan.load(plan.HERE / (slug + ".json")))
            other, asked = example(target)
            with self.assertRaisesRegex(ValueError, "only production"):
                resources(other, dict(asked, publicDomain=domain))
        for bad in ("localhost", "https://example.org", "*.example.org", "Example.org", None, 1):
            with self.assertRaisesRegex(ValueError, "invalid public domain"):
                resources(cfg, dict(request, publicDomain=bad))
        # A public domain without its lock, or a lock without a domain, must not install.
        key = cas[0].replace("CERTIFICATE", "PRIVATE KEY")
        for bad in ([], None, cas[0], [key], [cas[0] + key], cas * 2, [cas[0] * 2], [1]):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "certificate authority"):
                resources(cfg, dict(request, publicClientCas=bad))
        with self.assertRaisesRegex(ValueError, "certificate authority"):
            resources(cfg, dict(request, publicDomain=""))

    def test_writer_role_matches_the_plan(self):
        with tempfile.TemporaryDirectory() as path:
            chart = Path(path) / "apps"
            shutil.copytree(ROOT / "apps", chart)
            (chart / "files/dev.json").write_text(json.dumps(env()))
            values = (
                f"gitOwner=example-enterprise,managementProject={PROJECT},installerEmail={INSTALLER},"
                f"kccEmail=pf-management-kcc@{PROJECT}.iam.gserviceaccount.com"
            )
            helm = [os.environ.get("HELM", "helm"), "template", "management-root", str(chart)]
            docs = yaml.safe_load_all(subprocess.check_output([*helm, "--set", values]))
            (role,) = [
                d
                for d in docs
                if d["kind"] == "Role"
                and (d["metadata"]["namespace"], d["metadata"]["name"])
                == ("environments", "environment-writer")
            ]
        verbs = {
            (rule["apiGroups"][0].partition(".")[0], name): rule["verbs"]
            for rule in role["rules"]
            for name in rule["resources"]
        }
        creates = {(group, plan.plural(kind)): ["create", "get"] for kind, group in plan.GROUPS.items()}
        waits = {
            (row["apiVersion"].partition(".")[0], plan.plural(row["kind"])): ["get"]
            for row in plan.standing_network(*example("production"))
        }
        self.assertEqual(len(waits), 12)
        self.assertEqual(verbs, creates | waits)
        self.assertEqual(sum(len(rule["resources"]) for rule in role["rules"]), len(verbs))

    def test_production_needs_an_explicit_request(self):
        cfg, target = example("production")
        for update in ({"bootstrap": False}, {"enabled": False}):
            with self.assertRaisesRegex(ValueError, "disabled in Git"):
                resources(cfg, target | update)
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
