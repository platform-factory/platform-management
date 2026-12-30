"""Cross-environment checks use only local chart copies and synthetic settings."""

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import yaml

from test_handoff import INSTALLER, PROJECT, ROOT, child, env, plan, resources, runner, settings


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def stage():
    return dict(settings(), environment="staging")


class Environments(unittest.TestCase):
    def test_existing_development_requests(self):
        # Pre-staging ordered requests, including each input to the writer's request hash.
        # Without the two machine grants, which moved to platform-access in December 2026, and
        # without the network, which moved to platform-network later that month.
        cases = [
            ({}, "edd0cea543b3313ca0f5516fd6dc75e61608f56ef3d58eb08f2914590966f72a"),
            (
                {"reserveOrdersOnly": True},
                "5d0b6d1b7d9e6608340fc0dc4a4c38b53ed740e353a7eeca7a9144d487fedda2",
            ),
            (
                {"groups": {"orders-engineering": "orders@example.org"}},
                "ba51e6f719fb71dc1816d0bc4816982c74971eef53858a885f3dc792ebc098df",
            ),
        ]
        cfg = dict(settings(), installerExpiresAt="2030-01-01T04:00:00Z")
        # These requests date from before development used Spot machines.
        target = env()
        target.pop("spot")
        # The new root has explicit adopter ownership, an immutable revision and manual sync.
        # The create-only infrastructure requests below must retain their original hashes.
        self.assertEqual(
            digest(child.root(cfg, "abc")),
            "925a1e509aaa1b543b78a7b2748cb5085b74dbd19571520d84ea48e7de1b1f6a",
        )
        now = datetime(2030, 1, 1, tzinfo=timezone.utc)
        validate = plan.validate
        with patch.object(plan, "validate", lambda cfg: validate(cfg, now=now)):
            for changes, expected in cases:
                rows = list(plan.batches(dict(cfg, **changes), target, INSTALLER, PROJECT))
                self.assertEqual(digest(rows), expected)

    def test_staging_is_separate(self):
        cfg = stage()
        dev = resources(dict(cfg, environment="development"))
        docs = resources(cfg, env("staging"))
        self.assertEqual(len(docs), 25)

        def ids(rows):
            return {(obj["kind"], obj["metadata"]["name"]) for obj in rows}

        self.assertFalse(ids(dev) & ids(docs))
        self.assertNotIn("-dev-", json.dumps(docs))
        host, orders = plan.project_ids(cfg)
        self.assertEqual((host, orders), ("example-staging-platform", "example-staging-orders"))
        for kind in (
            "ContainerCluster",
            "ComputeSharedVPCServiceProject",
            "ContainerNodePool",
        ):
            (obj,) = [doc for doc in docs if doc["kind"] == kind]
            self.assertEqual(
                obj["metadata"]["annotations"]["cnrm.cloud.google.com/project-id"], host
            )
            if kind == "ComputeSharedVPCServiceProject":
                self.assertEqual(obj["spec"]["projectRef"]["name"], orders)
            if kind == "ContainerCluster":
                self.assertEqual(obj["metadata"]["name"], "staging-primary")
                self.assertEqual(obj["spec"]["networkRef"]["name"], "staging-vpc")
                self.assertNotIn("authenticatorGroupsConfig", obj["spec"])
        self.assertEqual(docs[-1]["spec"]["resourceRef"]["name"], host)
        self.assertEqual(docs[-1]["spec"]["member"], "serviceAccount:" + INSTALLER)
        self.assertIn(cfg["installerExpiresAt"], docs[-1]["spec"]["condition"]["expression"])
        source = child.root(cfg, "stage-cluster")["spec"]["source"]
        self.assertEqual(source["path"], "fleet/dev")
        self.assertEqual(
            source["helm"],
            {
                "valueFiles": ["values-staging.yaml"],
                "valuesObject": {
                    "environment": "staging",
                    "gitOwner": "example-enterprise",
                    "platformProjectId": host,
                    "approvedDomains": [{"name": "orders", "projectId": orders, "ready": True, "ownerGroup": "orders-engineering", "bindings": []}],
                },
            },
        )
        cfg["groups"] = {"orders-engineering": "orders@example.org"}
        with_group = resources(cfg, env("staging"))
        self.assertEqual(len(with_group), 27)
        self.assertEqual(
            plan.child_values(cfg)["approvedDomains"][0]["groupEmail"], "orders@example.org"
        )
        (cluster,) = [d for d in with_group if d["kind"] == "ContainerCluster"]
        self.assertEqual(
            cluster["spec"]["authenticatorGroupsConfig"]["securityGroup"],
            "gke-security-groups@example.org",
        )

    def test_reject_wrong_target_or_network(self):
        target = env("staging")
        for cfg in (
            settings(),
            dict(stage(), environment="production"),
            dict(stage(), reserveOrdersOnly=True),
            dict(stage(), projectPrefix="a" * 14),
        ):
            with self.assertRaises(ValueError):
                resources(cfg, target)
        plan.validate(dict(stage(), projectPrefix="a" * 13))
        for change in (
            {"environment": "production"},
            {"bootstrap": False},
            {"enabled": False},
            {"cluster": "dev-primary"},
            {"cluster": "pf-management"},
        ):
            with self.assertRaises(ValueError):
                resources(stage(), dict(target, **change))
        for overlap in (
            env()["ranges"]["pods"],
            "10.240.0.0/24",
            "172.30.255.240/28",
            "127.0.0.0/24",
        ):
            with self.assertRaisesRegex(ValueError, "disjoint"):
                resources(stage(), dict(target, ranges=dict(target["ranges"], nodes=overlap)))
        snapshot = settings()["registry"]
        snapshot["domains"][0]["environments"] = ["development"]
        with self.assertRaisesRegex(ValueError, "domain not approved"):
            plan.approved(dict(target, registryDigest=plan.registry_digest(snapshot)), snapshot)

    def test_secret_and_job_binding(self):
        with patch.dict(os.environ, TARGET_ENVIRONMENT="staging", GIT_OWNER="example-enterprise"):
            with patch.object(runner, "load", side_effect=[stage(), env("staging")]):
                cfg, target = runner.settings()
                self.assertEqual(cfg["environment"], target["environment"])
            for mismatch in ([settings(), env("staging")], [stage(), env()]):
                with (
                    patch.object(runner, "load", side_effect=mismatch),
                    self.assertRaises(ValueError),
                ):
                    runner.settings()
        with patch.dict(os.environ, TARGET_ENVIRONMENT="sandbox"), self.assertRaises(ValueError):
            runner.settings()

    def test_bootstrap_switches(self):
        with tempfile.TemporaryDirectory() as path:
            chart = Path(path) / "apps"
            shutil.copytree(ROOT / "apps", chart)
            cmd = [
                os.environ.get("HELM", "helm"),
                "template",
                "management-root",
                str(chart),
                "--set",
                f"gitOwner=example-enterprise,managementProject={PROJECT},kccEmail=pf-management-kcc@{PROJECT}.iam.gserviceaccount.com,installerEmail={INSTALLER}",
            ]

            pins = {key: env()[key] for key in ("domainRevision", "registryDigest")}

            def write(slug, enabled, bootstrap, **changes):
                target = dict(env(slug), enabled=enabled, bootstrap=bootstrap, **{**pins, **changes})
                (chart / "files" / (slug + ".json")).write_text(json.dumps(target) + "\n")

            names = {slug: name for name, slug in plan.TARGETS.items()}
            for targets in ([], ["staging"], ["dev", "staging"], ["prod"]):
                write("dev", True, "dev" in targets)
                write("staging", "staging" in targets, "staging" in targets)
                write("prod", "prod" in targets, "prod" in targets)
                docs = list(yaml.safe_load_all(subprocess.check_output(cmd)))
                jobs = [d for d in docs if d["kind"] == "Job"]
                self.assertEqual(
                    {j["metadata"]["name"] for j in jobs},
                    {
                        f"{job}-{slug}"
                        for slug in targets
                        for job in ("environment-writer", "child-installer")
                    },
                )
                for job in jobs:
                    spec = job["spec"]["template"]["spec"]
                    (secret,) = [
                        v["secret"]["secretName"] for v in spec["volumes"] if "secret" in v
                    ]
                    (name,) = [
                        v["value"]
                        for v in spec["containers"][0]["env"]
                        if v["name"] == "TARGET_ENVIRONMENT"
                    ]
                    slug = job["metadata"]["name"].rpartition("-")[2]
                    self.assertEqual(
                        secret,
                        "environment-settings" + ("" if slug == "dev" else "-" + slug),
                    )
                    self.assertEqual(name, names[slug])
                (role,) = [
                    d
                    for d in docs
                    if d["kind"] == "Role" and d["metadata"]["name"] == "child-installer"
                ]
                if targets:
                    self.assertEqual(
                        role["rules"][0]["resourceNames"], [slug + "-primary" for slug in targets]
                    )
                else:
                    self.assertEqual(role["rules"], [])
            for slug in ("staging", "prod"):
                for enabled, bootstrap in ((False, True), (True, "false")):
                    write(slug, enabled, bootstrap)
                    self.assertNotEqual(subprocess.run(cmd, capture_output=True).returncode, 0)
                for missing in pins:
                    write(slug, True, True, **{missing: ""})
                    self.assertIn(b"approved registry", subprocess.run(cmd, capture_output=True).stderr)
                write(slug, False, False)
