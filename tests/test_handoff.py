"""No API access. Simulated DNS responses, identity checks and local Helm rendering."""

from datetime import datetime, timezone, timedelta
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps/files"))
import plan  # noqa: E402
import runner  # noqa: E402
import child  # noqa: E402

# The tests bring their own environments, so they also pass in a copy with other names.
# test_declared.py checks the real ones in apps/files.
EXAMPLES = ROOT / "tests/environments"
PROJECT = "example-management"
INSTALLER = "pf-child-installer@" + PROJECT + ".iam.gserviceaccount.com"


def use(folder):
    """Plan with the environments declared in this folder."""
    plan.HERE = runner.HERE = folder
    plan.TARGETS.clear()
    plan.TARGETS.update(plan.declared(folder))


use(EXAMPLES)


def chart_with(folder, tmp):
    """Copy the chart into tmp, with the environments declared in this folder instead of the real ones."""
    chart = Path(tmp) / "apps"
    shutil.copytree(ROOT / "apps", chart, ignore=shutil.ignore_patterns("*.json"))
    for path in folder.glob("*.json"):
        shutil.copy(path, chart / "files")
    return chart


def settings():
    cfg = plan.load(ROOT / "settings.example.json")
    cfg.update(
        enabled=True,
        installerExpiresAt=(datetime.now(timezone.utc) + timedelta(hours=4)).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        ),
    )
    return cfg


def env(slug="dev"):
    # Use the synthetic management identity here. test_target covers the scoped path.
    target = dict(plan.load(plan.HERE / (slug + ".json")), enabled=True, bootstrap=True)
    target.pop("managementTarget", None)
    # Approve the example registry, so real pins can change without breaking the tests.
    registry = plan.load(ROOT / "settings.example.json")["registry"]
    target.update(domainRevision=registry["revision"], registryDigest=plan.registry_digest(registry))
    return target


def resources(cfg, target=None):
    steps = plan.batches(cfg, target if target is not None else env(), INSTALLER, PROJECT)
    return [item for _, items in steps for item in items]


def successful(resource):
    return {
        **resource,
        "metadata": {**resource["metadata"], "generation": 1},
        "status": {"observedGeneration": 1, "conditions": [{"type": "Ready", "status": "True"}]},
    }


class Handoff(unittest.TestCase):
    def test_chart(self):
        with tempfile.TemporaryDirectory() as path:
            charts = chart_with(EXAMPLES, path)
            (charts / "files/staging.json").write_text(
                json.dumps(dict(env("staging"), enabled=False, bootstrap=False)) + "\n"
            )
            helm = [os.environ.get("HELM", "helm"), "template", "management-root", str(charts)]
            with self.assertRaises(subprocess.CalledProcessError):
                subprocess.check_output(helm, stderr=subprocess.PIPE)
            helm += [
                "--set",
                f"gitOwner=example-enterprise,managementProject={PROJECT},kccEmail=pf-management-kcc@{PROJECT}.iam.gserviceaccount.com,installerEmail={INSTALLER}",
            ]
            for enable in (False, True):
                (charts / "files/dev.json").write_text(
                    json.dumps(dict(env(), enabled=enable, bootstrap=enable)) + "\n"
                )
                docs = list(yaml.safe_load_all(subprocess.check_output(helm)))
                self.assertFalse(any(d["kind"] == "Secret" for d in docs))
                # Google's workaround for the garbage collector is here with or without a request.
                # The only other rule is Falco's, which test_falco.py checks.
                (rule,) = [d for d in docs if d["kind"] == "ValidatingAdmissionPolicy" and ".falco." not in d["metadata"]["name"]]
                (switch,) = [d for d in docs if d["kind"] == "ValidatingAdmissionPolicyBinding" and ".falco." not in d["metadata"]["name"]]
                self.assertEqual(rule["metadata"]["name"], "deny-garbage-collector-proxy")
                self.assertEqual(rule["spec"]["matchConstraints"]["resourceRules"][0]["operations"], ["CONNECT"])
                self.assertEqual(len(rule["spec"]["matchConditions"]), 1)
                self.assertEqual(switch["spec"], {"policyName": rule["metadata"]["name"], "validationActions": ["Deny"]})
                contexts = [d["spec"] for d in docs if d["kind"] == "ConfigConnector"]
                self.assertEqual(contexts, [{"mode": "namespaced", "stateIntoSpec": "Absent"}])
                # Grants made in this namespace use another identity. They may come only from the
                # platform-access repository, where every one is checked against a short list.
                inside = [d for d in docs if d["metadata"].get("namespace") == "platform-access"]
                self.assertCountEqual(
                    [d["kind"] for d in inside],
                    ["ConfigConnectorContext", "Role", "RoleBinding"],
                )
                (role,) = [d for d in inside if d["kind"] == "Role"]
                self.assertEqual(role["metadata"]["name"], "environment-writer")
                reads = {"apiGroups": ["iam.cnrm.cloud.google.com"], "resources": ["iampolicymembers"]}
                self.assertEqual(role["rules"], [dict(reads, verbs=["get"])] if enable else [])
                (binding,) = [d for d in inside if d["kind"] == "RoleBinding"]
                self.assertEqual(
                    binding["roleRef"],
                    {"apiGroup": "rbac.authorization.k8s.io", "kind": "Role", "name": "environment-writer"},
                )
                self.assertEqual(
                    binding["subjects"],
                    [{"kind": "ServiceAccount", "name": "environment-writer", "namespace": "environments"}],
                )
                jobs = [j for j in docs if j["kind"] == "Job"]
                if enable:
                    self.assertEqual(
                        {j["spec"]["template"]["spec"]["serviceAccountName"] for j in jobs},
                        {"child-installer", "environment-writer"},
                    )
                    (cfg,) = [
                        d["data"]
                        for d in docs
                        if d["kind"] == "ConfigMap" and d["metadata"]["name"] == "environment-plan"
                    ]
                    for f, content in cfg.items():
                        self.assertEqual(content, (charts / "files" / f).read_text())
                    for role in (
                        d
                        for d in docs
                        if d["kind"] == "Role" and d["metadata"]["namespace"] == "environments"
                    ):
                        for rule in role["rules"]:
                            self.assertFalse(set(rule["verbs"]) - {"get", "create"})
                            self.assertFalse(set(rule["resources"]) & {"*", "secrets", "jobs"})
                else:
                    self.assertEqual(jobs, [])

    def test_other_repositories_are_fenced(self):
        with tempfile.TemporaryDirectory() as path:
            helm = [os.environ.get("HELM", "helm"), "template", "management-root", str(chart_with(EXAMPLES, path)), "--set",
                    f"gitOwner=example-enterprise,managementProject={PROJECT},kccEmail=pf-management-kcc@{PROJECT}.iam.gserviceaccount.com,installerEmail={INSTALLER}"]
            docs = list(yaml.safe_load_all(subprocess.check_output(helm)))
        contexts = {
            d["metadata"]["namespace"]: d["spec"]
            for d in docs
            if d["kind"] == "ConfigConnectorContext"
        }
        self.assertEqual(
            contexts,
            {
                space: {
                    "googleServiceAccount": f"{account}@{PROJECT}.iam.gserviceaccount.com",
                    "stateIntoSpec": "Absent",
                }
                for space, account in (
                    ("environments", "pf-management-kcc"),
                    ("platform-access", "pf-platform-access"),
                )
            },
        )
        compute = [
            "ComputeSharedVPCHostProject",
            "ComputeNetwork",
            "ComputeSubnetwork",
            "ComputeRouter",
            "ComputeRouterNAT",
            "ComputeFirewall",
            "ComputeAddress",
            "ComputeSecurityPolicy",
            # The private way to shared-prod.
            "ComputeForwardingRule",
            "ComputeServiceAttachment",
        ]
        certificates = [
            "CertificateManagerDNSAuthorization",
            "CertificateManagerCertificate",
            "CertificateManagerCertificateMap",
            "CertificateManagerCertificateMapEntry",
        ]
        fences = {
            "platform-access": (
                "platform-access",
                {"iam": ["IAMPolicyMember", "IAMWorkloadIdentityPoolProvider"]},
                ["access-dev", "access-prod", "access-staging", "access-images"],
            ),
            "platform-network": (
                "environments",
                {"compute": compute, "certificatemanager": certificates},
                ["network-dev", "network-prod", "network-staging"],
            ),
        }
        projects = {d["metadata"]["name"]: d["spec"] for d in docs if d["kind"] == "AppProject"}
        # Falco is the one program here from platform-config. test_falco.py checks it.
        self.assertEqual(set(projects), set(fences) | {"platform-falco"})
        apps = [d for d in docs if d["kind"] == "Application" and d["metadata"]["name"] != "platform-falco"]
        self.assertEqual(len(apps), 7)
        for name, (space, groups, names) in fences.items():
            repository = f"https://github.com/example-enterprise/{name}.git"
            place = {"server": "https://kubernetes.default.svc", "namespace": space}
            with self.subTest(repository=name):
                self.assertEqual(
                    projects[name],
                    {
                        "sourceRepos": [repository],
                        "destinations": [place],
                        "clusterResourceWhitelist": [],
                        "namespaceResourceWhitelist": [
                            {"group": group + ".cnrm.cloud.google.com", "kind": kind}
                            for group, kinds in groups.items()
                            for kind in kinds
                        ],
                    },
                )
                # No automatic sync, no pruning and no finalizer that would delete the objects.
                self.assertEqual(
                    [a for a in apps if a["spec"]["project"] == name],
                    [
                        {
                            "apiVersion": "argoproj.io/v1alpha1",
                            "kind": "Application",
                            "metadata": {
                                "name": app,
                                "namespace": "argocd",
                                "annotations": {"argocd.argoproj.io/sync-wave": "6"},
                            },
                            "spec": {
                                "project": name,
                                "source": {
                                    "repoURL": repository,
                                    "path": app.partition("-")[2],
                                    "targetRevision": "main",
                                },
                                "destination": place,
                            },
                        }
                        for app in names
                    ],
                )
        # Argo CD must never remove these by itself, or nothing looks after the grants.
        (space,) = [d for d in docs if d["kind"] == "Namespace" and d["metadata"]["name"] == "platform-access"]
        (context,) = [
            d
            for d in docs
            if d["kind"] == "ConfigConnectorContext" and d["metadata"]["namespace"] == "platform-access"
        ]
        for kept in (space, context):
            options = kept["metadata"]["annotations"]["argocd.argoproj.io/sync-options"].split(",")
            self.assertLessEqual({"Prune=false", "Delete=false"}, set(options), kept["kind"])
        # Argo CD waits for every wave but the last. These start empty, so they must be last.
        waves = {int(d["metadata"].get("annotations", {}).get("argocd.argoproj.io/sync-wave", 0)) for d in docs
                 if d not in apps and (d["kind"], d["metadata"]["name"]) != ("Application", "platform-falco")}  # Falco shares the last wave.
        for app in apps:
            self.assertGreater(int(app["metadata"]["annotations"]["argocd.argoproj.io/sync-wave"]), max(waves | {5}))

    def test_placement(self):
        cfg = settings()
        docs = resources(cfg)
        self.assertEqual(len(docs), 25)
        self.assertEqual(docs, resources(cfg))
        self.assertEqual(set(plan.GROUPS), {d["kind"] for d in docs})
        self.assertEqual(len({(d["kind"], d["metadata"]["name"]) for d in docs}), len(docs))
        host, orders = plan.project_ids(cfg)
        for obj in docs:
            a = obj["metadata"]["annotations"]
            self.assertEqual(a[plan.ANNOTATION + "deletion-policy"], "abandon")
            self.assertEqual(obj["metadata"]["namespace"], "environments")
            if obj["kind"].startswith(("Compute", "Container")):
                self.assertEqual(a[plan.ANNOTATION + "project-id"], host)
        self.assertEqual(
            {o["spec"]["resourceID"] for o in docs if o["kind"] == "Project"}, {host, orders}
        )
        # The 1.156 project controller adds billingAccounts/ itself.
        for obj in docs:
            if obj["kind"] == "Project":
                self.assertEqual(obj["spec"]["billingAccountRef"]["external"], cfg["billingAccount"])
                self.assertEqual(obj["spec"]["folderRef"]["external"], cfg["folderId"])
        (attach,) = [o for o in docs if o["kind"] == "ComputeSharedVPCServiceProject"]
        self.assertEqual(attach["spec"]["projectRef"]["name"], orders)
        (cluster,) = [o["spec"] for o in docs if o["kind"] == "ContainerCluster"]
        self.assertFalse(cluster["controlPlaneEndpointsConfig"]["ipEndpointsConfig"]["enabled"])
        self.assertTrue(cluster["privateClusterConfig"]["enablePrivateNodes"])
        self.assertEqual(cluster["workloadIdentityConfig"]["workloadPool"], host + ".svc.id.goog")
        self.assertNotIn("authenticatorGroupsConfig", cluster)
        self.assertIn(cfg["installerExpiresAt"], docs[-1]["spec"]["condition"]["expression"])
        self.assertEqual(docs[-1]["spec"]["resourceRef"]["name"], host)

    def test_reservation(self):
        cfg = dict(settings(), reserveOrdersOnly=True)
        host, orders = plan.project_ids(cfg)
        docs = resources(cfg)
        self.assertEqual(len(docs), 16)
        host_doc, order_doc = docs[:2]
        self.assertEqual(host_doc["spec"]["billingAccountRef"]["external"], cfg["billingAccount"])
        self.assertEqual(order_doc["spec"]["resourceID"], orders)
        self.assertNotIn("billingAccountRef", order_doc["spec"])
        self.assertFalse(any(d["kind"] == "ComputeSharedVPCServiceProject" for d in docs))
        for d in docs[2:]:
            self.assertNotIn(orders, json.dumps(d))
        with self.assertRaises(ValueError):
            resources(dict(cfg, groups={"orders-engineering": "team@example.org"}))
        with self.assertRaises(ValueError):
            resources(dict(cfg, reserveOrdersOnly="true"))

    def test_optional_group(self):
        cfg = settings()
        cfg["groups"]["orders-engineering"] = "orders@example.org"
        self.assertEqual(len(resources(cfg)), 27)
        self.assertEqual(
            plan.child_values(cfg)["approvedDomains"][0]["groupEmail"], "orders@example.org"
        )

    def test_rejections(self):
        for changes in (
            {"projectPrefix": "bad/../../"},
            {"enabled": False},
            {"billingAccount": "123"},
            {"installerExpiresAt": "1999-01-01T00:00:00Z"},
            {"groups": {"other": "x@example.org"}},
            {"folderId": "not-a-folder"},
            {"untrusted": "extra"},
        ):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                resources(dict(settings(), **changes))
        for changes in (
            {"enabled": False},
            {"domainRevision": "main"},
            {"cluster": "production"},
            {"ranges": dict(env()["ranges"], pods=env()["ranges"]["nodes"])},
        ):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                resources(settings(), dict(env(), **changes))
        with self.assertRaises(ValueError):
            plan.approved(env(), b"forged")
        with self.assertRaises(ValueError):
            plan.distinct([("x", 1), ("x", 2)])

    def test_replay_and_conflict(self):
        cloud = {}

        def api(row, create=False):
            key = row["metadata"]["name"]
            if create:
                self.assertNotIn(key, cloud)
                cloud[key] = successful(row)
            return cloud.get(key)

        items = resources(settings())[:2]
        for _ in range(2):
            runner.reconcile(items, time.monotonic() + 10, api)
        self.assertEqual(len(cloud), 2)
        first = next(iter(cloud.values()))
        first["metadata"]["generation"] = 2
        self.assertFalse(runner.ready(first))
        del first["metadata"]["annotations"][runner.FINGERPRINT]
        with self.assertRaises(ValueError):
            runner.reconcile(items, time.monotonic() + 10, api)

    def test_endpoint(self):
        cfg = settings()
        name = "gke-dev.e.gke.goog"
        control = {"dnsEndpointConfig": {"endpoint": name}, "ipEndpointsConfig": {"enabled": False}}
        live = {
            "status": "RUNNING",
            "location": "us-central1",
            "name": "dev-primary",
            "id": "abc",
            "controlPlaneEndpointsConfig": control,
        }
        obj = successful(next(d for d in resources(cfg) if d["kind"] == "ContainerCluster"))
        obj["status"]["observedState"] = {"controlPlaneEndpointsConfig": control}
        self.assertEqual(child.verify(cfg, env(), obj, live), name)
        for changed in [
            dict(live, id=""),
            dict(live, location="elsewhere"),
            dict(
                live,
                controlPlaneEndpointsConfig={"dnsEndpointConfig": {"endpoint": "other.e.gke.goog"}},
            ),
        ]:
            with self.assertRaises(ValueError):
                child.verify(cfg, env(), obj, changed)

    def test_child_preserves_release_control(self):
        cfg = settings()
        doc = child.root(cfg, "abc")
        source = doc["spec"]["source"]
        self.assertEqual(source["path"], "fleet/dev")
        self.assertEqual(source["targetRevision"], cfg["fleetRevision"])
        self.assertEqual(source["repoURL"], "https://github.com/example-enterprise/platform-config.git")
        self.assertNotIn("releases", source["helm"]["valuesObject"])
        self.assertNotIn("automated", doc["spec"].get("syncPolicy", {}))
        self.assertNotIn("billingAccount", json.dumps(doc))
        self.assertNotIn("groupEmail", json.dumps(doc))

    def test_endpoint_grant_can_lag_cluster_get(self):
        unavailable = subprocess.CalledProcessError(1, ["kubectl"])
        ready = {"conditions": [{"type": "Ready", "status": "True"}]}
        replies = [unavailable, '{"items":[]}', json.dumps({"items": [{"status": ready}]})]
        with (
            patch.object(child, "kubectl", side_effect=replies) as read,
            patch.object(child.time, "sleep") as sleep,
        ):
            child.wait_for_nodes()
        self.assertEqual(read.call_count, 3)
        self.assertEqual(sleep.call_count, 2)
        for call in read.call_args_list:
            self.assertEqual(call.args, ("get", "nodes", "-o", "json"))
        with (
            patch.object(child, "kubectl", side_effect=unavailable),
            patch.object(child.time, "monotonic", side_effect=[100, 251]),
            self.assertRaisesRegex(RuntimeError, "child API unavailable"),
        ):
            child.wait_for_nodes()

    def test_installer_rejects_another_owner(self):
        nodes = json.dumps(
            {"items": [{"status": {"conditions": [{"type": "Ready", "status": "True"}]}}]}
        )
        with (
            patch.object(child, "kubectl", side_effect=[nodes, '{"metadata":{}}']),
            self.assertRaises(ValueError),
        ):
            child.install(settings(), "abc")
