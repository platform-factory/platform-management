"""The real environments in apps/files, and installations with other names. No external calls."""

import contextlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

import yaml

from test_handoff import EXAMPLES, INSTALLER, PROJECT, ROOT, chart_with, child, plan, resources, settings, use

CA = "-----BEGIN CERTIFICATE-----\nTUlJ\n-----END CERTIFICATE-----\n"


def declaration(folder, name, number, production=False, **changes):
    return {
        "enabled": True, "bootstrap": False, "environment": name, "production": production,
        "cluster": folder + "-primary", "region": "us-central1", "zone": "us-central1-a",
        "ranges": {
            "nodes": f"10.{number}.0.0/24", "pods": f"10.{number + 1}.0.0/19",
            "services": f"10.{number + 2}.0.0/22", "master": f"172.26.{number}.240/28",
        },
        "domainRevision": "", "registryDigest": "",
    } | changes


# Three installations a fork could choose, as {file name: contents}.
SMALL = {"sandbox": declaration("sandbox", "sandbox", 20)}
LARGE = {
    "dev": declaration("dev", "development", 20),
    "quality": declaration("quality", "quality-checks", 30),
    "live": declaration("live", "live", 40, True, publicDomain="example.org", publicClientCas=[CA]),
    # Shared tools run in environments like any other, for a domain that may run nowhere else.
    "toolstest": declaration("toolstest", "shared-tools-test", 50),
    "tools": declaration("tools", "shared-tools", 60, True, spot=False),
}


@contextlib.contextmanager
def installed(files):
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        for name, contents in files.items():
            (folder / (name + ".json")).write_text(json.dumps(contents))
        try:
            use(folder)
            yield folder
        finally:
            use(EXAMPLES)


def request(environment, domain="orders"):
    """Settings and an approved request for one declared environment."""
    cfg = dict(settings(), environment=environment)
    (row,) = cfg["registry"]["domains"]
    row.update(name=domain, environments=[environment])
    target = plan.load(plan.HERE / (plan.TARGETS[environment] + ".json"))
    target.pop("managementTarget", None)
    target.update(enabled=True, bootstrap=True, domainRevision=cfg["registry"]["revision"],
                  registryDigest=plan.registry_digest(cfg["registry"]))
    return cfg, target


def rendered(folder):
    """The management chart with these environments."""
    values = (f"gitOwner=example-enterprise,managementProject={PROJECT},installerEmail={INSTALLER},"
              f"kccEmail=pf-management-kcc@{PROJECT}.iam.gserviceaccount.com")
    with tempfile.TemporaryDirectory() as tmp:
        done = subprocess.run([os.environ.get("HELM", "helm"), "template", "management-root",
                               str(chart_with(folder, tmp)), "--set", values], capture_output=True, text=True)
    return list(yaml.safe_load_all(done.stdout)) if done.returncode == 0 else done.stderr


class Declared(unittest.TestCase):
    def tearDown(self):
        use(EXAMPLES)

    def test_the_real_environments_can_be_built(self):
        use(ROOT / "apps/files")
        for environment in plan.TARGETS:
            with self.subTest(environment=environment):
                # This also refuses address ranges that overlap another environment's.
                self.assertTrue(resources(*request(environment)))

    def test_other_names_reach_every_object(self):
        for files in (SMALL, LARGE):
            with installed(files) as folder:
                seen, networks = set(), {}
                for short, contents in files.items():
                    name = contents["environment"]
                    domain = "engineering" if short.startswith("tools") else "orders"
                    with self.subTest(environment=name):
                        cfg, target = request(name, domain)
                        rows = resources(cfg, target)
                        keys = {(r["kind"], r["metadata"]["name"]) for r in rows}
                        self.assertFalse(keys & seen)
                        seen |= keys
                        host = f"example-{short}-platform"
                        self.assertEqual(plan.project_ids(cfg), (host, f"example-{short}-{domain}"))
                        self.assertIn(("ContainerCluster", short + "-primary"), keys)
                        waits = plan.standing_network(cfg, target) + plan.standing_grants(cfg)
                        self.assertTrue(all(r["metadata"]["name"].startswith(short + "-") for r in waits))
                        networks[short] = (short + "-edge") in {r["metadata"]["name"] for r in waits}
                        source = child.root(cfg, "cluster")["spec"]["source"]["helm"]
                        self.assertEqual(source.get("valueFiles", []),
                                         [] if name == "development" else [f"values-{name}.yaml"])
                self.assertEqual({k for k, public in networks.items() if public}, {"live"} & set(files))
                docs = rendered(folder)
                self.assertEqual(
                    {d["metadata"]["name"] for d in docs if d["kind"] == "Application"},
                    {f"{kind}-{short}" for kind in ("network", "access") for short in files} | {"access-images", "platform-falco"},
                )

    def test_a_new_environment_gets_its_own_jobs_and_settings(self):
        live = dict(LARGE["live"], bootstrap=True, domainRevision="a" * 40, registryDigest="b" * 64)
        with installed(LARGE | {"live": live}) as folder:
            docs = rendered(folder)
        jobs = {d["metadata"]["name"]: d["spec"]["template"]["spec"] for d in docs if d["kind"] == "Job"}
        self.assertEqual(set(jobs), {"environment-writer-live", "child-installer-live"})
        for spec in jobs.values():
            self.assertIn({"name": "TARGET_ENVIRONMENT", "value": "live"}, spec["containers"][0]["env"])
            self.assertIn("environment-settings-live", [v.get("secret", {}).get("secretName") for v in spec["volumes"]])
        (config,) = [d["data"] for d in docs if d["kind"] == "ConfigMap" and "plan.py" in d.get("data", {})]
        self.assertEqual(set(config), {"plan.py", "runner.py", "child.py", *(f"{name}.json" for name in LARGE)})

    def test_the_mark_decides_and_not_the_name(self):
        public = {"publicDomain": "example.org", "publicClientCas": [CA]}
        named = {"prod": declaration("prod", "production", 20, False, **public)}
        with installed(named), self.assertRaisesRegex(ValueError, "only production"):
            resources(*request("production"))

    def test_mistakes_are_refused(self):
        dev = LARGE["dev"]
        for label, files, in_chart in (
            ("nothing declared", {}, True),
            ("two words", {"dev-eu": declaration("dev-eu", "europe", 20)}, True),
            ("a capital", {"Dev": declaration("Dev", "development", 20)}, True),
            ("a folder that platform-access uses", {"images": declaration("images", "images", 20)}, True),
            ("management itself", {"mgmt": declaration("mgmt", "management", 20)}, True),
            ("two files for one environment", {"dev": dev, "other": declaration("other", "development", 30)}, True),
            ("a folder that YAML reads as false", {"no": declaration("no", "norway", 20)}, True),
            ("a name that YAML reads as true", {"dev": dict(dev, environment="on")}, False),
            ("production on Spot machines", {"dev": dict(dev, production=True, spot=True)}, False),
            ("another cluster's name", {"dev": dict(dev, cluster="live-primary")}, True),
            ("no environment name", {"dev": {k: v for k, v in dev.items() if k != "environment"}}, True),
            ("no mark", {"dev": {k: v for k, v in dev.items() if k != "production"}}, False),
            ("a mark in words", {"dev": dict(dev, production="no")}, False),
        ):
            with self.subTest(label), tempfile.TemporaryDirectory() as tmp:
                for name, contents in files.items():
                    (Path(tmp) / (name + ".json")).write_text(json.dumps(contents))
                with self.assertRaises(ValueError):
                    plan.declared(tmp)
                if in_chart:
                    self.assertIsInstance(rendered(Path(tmp)), str)

    def test_a_new_environment_cannot_take_what_another_uses(self):
        with installed(LARGE | {"live": dict(LARGE["live"], ranges=LARGE["dev"]["ranges"])}):
            with self.assertRaisesRegex(ValueError, "disjoint"):
                resources(*request("live"))
        second = declaration("second", "second", 70, True, publicDomain="example.org", publicClientCas=[CA])
        with installed(LARGE | {"second": second}):
            with self.assertRaisesRegex(ValueError, "live already has this public domain"):
                resources(*request("second"))
        # The clusters refuse a domain named like a folder. Refuse it before anything is created.
        with installed(LARGE):
            for domain in ("live", "live-orders", "tools-x"):
                with self.subTest(domain=domain), self.assertRaisesRegex(ValueError, "reserved domain"):
                    resources(*request("development", domain))
            resources(*request("development", "liveorders"))
        with installed({"abcdefghijklmnop": declaration("abcdefghijklmnop", "long", 20)}):
            with self.assertRaisesRegex(ValueError, "30 characters"):
                resources(*request("long"))


if __name__ == "__main__":
    unittest.main()
