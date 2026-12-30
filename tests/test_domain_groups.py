"""Offline tests of group grants and the management-to-workload handoff."""

from contextlib import redirect_stdout
import hashlib
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import yaml

from test_handoff import INSTALLER, PROJECT, child, env, plan, resources, runner, settings, successful


ENVIRONMENTS = (("development", "dev"), ("staging", "staging"))
TEAM = "team@example.org"
GROUPS = {"orders-engineering": TEAM}
RBAC = "rbac.authorization.k8s.io"


def object_key(row):
    return row["kind"] + "/" + row["metadata"]["name"]


def existing(row):
    # Use the original writer's fingerprint format independently of the implementation.
    stamped = json.loads(json.dumps(row))
    stamped["metadata"]["annotations"][runner.FINGERPRINT] = hashlib.sha256(
        json.dumps(row, sort_keys=True).encode()
    ).hexdigest()
    return successful(stamped)


class WriterPreflight(unittest.TestCase):
    def setUp(self):
        self.cfg = dict(settings(), groups=GROUPS)
        self.plan = resources(self.cfg)
        self.live = {}
        self.reads = []
        self.writes = []
        self.standing = successful

    def api(self, row, create=False):
        if row["metadata"].get("namespace") == "platform-access":
            self.assertFalse(create, "platform-access owns this grant")
            return self.standing(row)
        key = object_key(row)
        if create:
            self.writes.append(key)
            self.assertNotIn(key, self.live)
            self.live[key] = successful(row)
        else:
            self.reads.append(key)
        return self.live.get(key)

    def run_writer(self, api=None):
        with (
            patch.dict(os.environ, INSTALLER_EMAIL=INSTALLER, MANAGEMENT_PROJECT=PROJECT),
            patch.object(runner, "settings", return_value=(self.cfg, env())),
            patch.object(runner, "call", api or self.api),
            redirect_stdout(StringIO()),
        ):
            runner.main()

    def test_resume_partial_run_preserves_order_and_fingerprints(self):
        expected = {object_key(row): existing(row) for row in self.plan}
        self.live = {key: expected[key] for key in list(expected)[:3]}
        self.run_writer()
        self.assertEqual(self.reads[: len(expected)], list(expected))
        self.assertEqual(self.writes, list(expected)[3:])
        self.assertEqual(self.live, expected)
        self.writes.clear()
        self.run_writer()
        self.assertEqual(self.writes, [])

    def test_existing_cluster_without_groups_blocks_all_writes(self):
        original = resources(dict(self.cfg, groups={}))
        (cluster,) = [row for row in original if row["kind"] == "ContainerCluster"]
        self.live[object_key(cluster)] = existing(cluster)
        with self.assertRaisesRegex(ValueError, "ContainerCluster/"):
            self.run_writer()
        self.assertEqual(self.writes, [])

    def test_changed_or_unowned_second_grant_blocks_all_writes(self):
        key = "IAMPolicyMember/dev-group-metrics"
        prior = resources(dict(self.cfg, groups={"orders-engineering": "previous@example.org"}))
        (grant,) = [row for row in prior if object_key(row) == key]
        for obj in (existing(grant), grant):
            self.live[key] = obj
            with self.subTest(grant=key), self.assertRaisesRegex(ValueError, key):
                self.run_writer()
            self.assertEqual(self.writes, [])

    def test_deleting_resource_in_last_batch_blocks_all_writes(self):
        last = existing(self.plan[-1])
        last["metadata"]["deletionTimestamp"] = "2026-01-01T00:00:00Z"
        self.live[object_key(last)] = last
        with self.assertRaisesRegex(ValueError, "deleting"):
            self.run_writer()
        self.assertEqual(self.writes, [])

    def test_grant_appearing_after_preflight_is_rechecked(self):
        key = "IAMPolicyMember/dev-group-discovery"
        for row in self.plan:
            if object_key(row) == key:
                break
            self.live[object_key(row)] = existing(row)

        def race(row, create=False):
            if object_key(row) == key and key in self.reads and not create:
                self.live[key] = row | {"metadata": {"name": row["metadata"]["name"]}}
            return self.api(row, create)

        with self.assertRaisesRegex(ValueError, key):
            self.run_writer(race)
        self.assertEqual(self.reads.count(key), 2)
        self.assertEqual(self.writes, [])


    def test_missing_or_different_machine_grant_blocks_all_writes(self):
        def other_role(row):
            return successful(row | {"spec": row["spec"] | {"role": "roles/owner"}})

        def deleting(row):
            seen = successful(row)
            seen["metadata"]["deletionTimestamp"] = "2026-01-01T00:00:00Z"
            return seen

        for self.standing in (lambda row: None, other_role, deleting):
            with self.assertRaisesRegex(ValueError, "Merge and sync it in platform-access first"):
                self.run_writer()
            self.assertEqual(self.writes, [])

    def test_cluster_waits_for_the_machine_grants(self):
        slept = []

        def not_ready_before_the_wait(row):
            return successful(row) if slept else dict(row)

        self.standing = not_ready_before_the_wait
        with patch.object(runner.time, "sleep", lambda _: slept.append(list(self.writes))):
            self.run_writer()
        (written,) = slept
        self.assertIn("IAMServiceAccount/gke-dev-nodes", written)
        self.assertNotIn("ContainerCluster/dev-primary", written)
        self.assertIn("ContainerCluster/dev-primary", self.writes)

    def test_writer_never_requests_a_machine_grant(self):
        for environment, slug in plan.TARGETS.items():
            cfg = dict(settings(), environment=environment, groups=GROUPS)
            request = env(slug)
            if environment == "production":
                snapshot = cfg["registry"]
                snapshot["domains"][0]["environments"].append(environment)
                request.update(registryDigest=plan.registry_digest(snapshot))
            node = f"gke-{slug}-nodes@"
            grants = [r for r in resources(cfg, request) if r["kind"] == "IAMPolicyMember"]
            self.assertFalse([r for r in grants if node in r["spec"]["member"]])

    def test_writer_looks_for_exactly_these_machine_grants(self):
        # Written out in full. platform-access must hold the same names and specs.
        cases = {
            "development": (
                "dev-node-runtime",
                "dev-node-pull",
                "projects/example-dev-platform",
                "serviceAccount:gke-dev-nodes@example-dev-platform.iam.gserviceaccount.com",
            ),
            "staging": (
                "staging-node-runtime",
                "staging-node-pull",
                "projects/example-staging-platform",
                "serviceAccount:gke-staging-nodes@example-staging-platform.iam.gserviceaccount.com",
            ),
            "production": (
                "prod-node-runtime",
                "prod-node-pull",
                "projects/example-prod-platform",
                "serviceAccount:gke-prod-nodes@example-prod-platform.iam.gserviceaccount.com",
            ),
        }
        self.assertEqual(set(cases), set(plan.TARGETS))
        cfg = settings()
        cfg["registry"]["domains"][0]["environments"].append("production")
        for environment, (runtime, pull, project, member) in cases.items():
            expected = [
                {
                    "apiVersion": "iam.cnrm.cloud.google.com/v1beta1",
                    "kind": "IAMPolicyMember",
                    "metadata": {"namespace": "platform-access", "name": name},
                    "spec": {
                        "resourceRef": {
                            "apiVersion": "resourcemanager.cnrm.cloud.google.com/v1beta1",
                            "kind": "Project",
                            "external": project,
                        },
                        "role": role,
                        "member": member,
                    },
                }
                for name, role in (
                    (runtime, "roles/container.defaultNodeServiceAccount"),
                    (pull, "roles/artifactregistry.reader"),
                )
            ]
            with self.subTest(environment=environment):
                found = plan.standing_grants(dict(cfg, environment=environment))
                self.assertEqual(found, expected)

    def test_machine_grants_that_never_turn_ready_stop_the_install(self):
        now = [0]

        def sleep(seconds):
            now[0] += seconds
            self.assertLess(now[0], 3600, "Kubernetes stops the job here, so the writer must stop first")

        self.standing = dict
        with (
            patch.object(runner.time, "monotonic", lambda: now[0]),
            patch.object(runner.time, "sleep", sleep),
            self.assertRaisesRegex(ValueError, "readiness timeout: dev-node-runtime,dev-node-pull"),
        ):
            self.run_writer()
        self.assertIn("IAMServiceAccount/gke-dev-nodes", self.writes)
        self.assertNotIn("ContainerCluster/dev-primary", self.writes)

    def test_each_call_goes_to_the_namespace_of_its_object(self):
        api = "https://kubernetes.default.svc/apis/iam.cnrm.cloud.google.com/v1beta1/namespaces/"
        (account,) = [r for r in self.plan if object_key(r) == "IAMServiceAccount/gke-dev-nodes"]
        grant = plan.standing_grants(self.cfg)[0]
        sent = []

        def urlopen(request, **_):
            sent.append((request.get_method(), request.full_url))
            return StringIO("{}")

        with (
            tempfile.TemporaryDirectory() as path,
            patch.object(runner, "SA", Path(path)),
            patch.object(runner.ssl, "create_default_context"),
            patch.object(runner, "urlopen", urlopen),
        ):
            (Path(path) / "token").write_text("made-up")
            runner.call(account)
            runner.call(account, create=True)
            runner.call(grant)
        self.assertEqual(
            sent,
            [
                ("GET", api + "environments/iamserviceaccounts/gke-dev-nodes"),
                ("POST", api + "environments/iamserviceaccounts"),
                ("GET", api + "platform-access/iampolicymembers/dev-node-runtime"),
            ],
        )


class DomainGroups(unittest.TestCase):
    def test_only_two_scoped_iam_members_and_one_gke_parent(self):
        for environment, slug in ENVIRONMENTS:
            with self.subTest(environment=environment):
                cfg = dict(settings(), environment=environment)
                baseline = resources(cfg, env(slug))
                grouped = resources(dict(cfg, groups=GROUPS), env(slug))
                host = f"example-{slug}-platform"
                orders = f"example-{slug}-orders"
                grants = [
                    obj
                    for obj in grouped
                    if obj["kind"] == "IAMPolicyMember"
                    and obj["spec"]["member"].startswith("group:")
                ]
                self.assertCountEqual(
                    [obj["spec"] for obj in grants],
                    [
                        {
                            "member": "group:team@example.org",
                            "role": role,
                            "resourceRef": {"kind": "Project", "name": project},
                        }
                        for project, role in (
                            (host, "roles/container.clusterViewer"),
                            (orders, "roles/monitoring.viewer"),
                        )
                    ],
                )
                self.assertEqual(
                    {obj["metadata"]["name"] for obj in grants},
                    {f"{slug}-group-discovery", f"{slug}-group-metrics"},
                )
                for obj in grants:
                    self.assertEqual(obj["metadata"]["namespace"], "environments")
                    self.assertEqual(obj["apiVersion"], "iam.cnrm.cloud.google.com/v1beta1")
                (cluster,) = [obj for obj in grouped if obj["kind"] == "ContainerCluster"]
                self.assertEqual(
                    cluster["spec"].pop("authenticatorGroupsConfig"),
                    {"securityGroup": "gke-security-groups@example.org"},
                )
                # A new identity must not alter any other access, including node and installer IAM.
                self.assertEqual([obj for obj in grouped if obj not in grants], baseline)
                self.assertNotIn("group:", json.dumps(baseline))
                self.assertNotIn("authenticatorGroupsConfig", json.dumps(baseline))

    def test_environment_local_child_values_with_or_without_team(self):
        for environment, slug in ENVIRONMENTS:
            for group in (None, TEAM, f"{slug}-only@dept.example.org"):
                with self.subTest(environment=environment, group=group):
                    cfg = dict(
                        settings(),
                        environment=environment,
                        groups={"orders-engineering": group} if group else {},
                    )
                    domain = {
                        "name": "orders",
                        "projectId": f"example-{slug}-orders",
                        "ownerGroup": "orders-engineering",
                        "bindings": [],
                        "ready": True,
                    }
                    if group:
                        domain["groupEmail"] = group
                    expected = {
                        "environment": environment,
                        "gitOwner": "example-enterprise",
                        "platformProjectId": f"example-{slug}-platform",
                        "approvedDomains": [domain],
                    }
                    helm = child.root(cfg, "sample-cluster")["spec"]["source"]["helm"]
                    self.assertEqual(helm["valuesObject"], expected)
                    self.assertEqual(
                        helm.get("valueFiles", []),
                        ["values-staging.yaml"] if slug == "staging" else [],
                    )

    def test_invalid_group_inputs_never_render(self):
        invalid = [
            "",
            None,
            False,
            42,
            [],
            {},
            "team",
            "group:team@example.org",
            "user:team@example.org",
            "allUsers",
            "team@example",
            ".team@example.org",
            "team..one@example.org",
            "team@bad..example.org",
            "team@-example.org",
            "team@example-.org",
            "team@ex ample.org",
            "team@example.org\n",
            "service@project.iam.gserviceaccount.com",
            "a" * 65 + "@example.org",
            "team@" + "a" * 64 + ".org",
            "gke-security-groups@example.org",
            "gke-security-groups@dept.example.org",
            "gke-security-groups+alias@example.org",
            "GKE-SECURITY-GROUPS@example.org",
        ]
        maps = [{"orders-engineering": value} for value in invalid] + [
            None,
            [],
            {"orders": TEAM},
            {**GROUPS, "another-team": TEAM},
        ]
        for environment, slug in ENVIRONMENTS:
            for groups in maps:
                with (
                    self.subTest(environment=environment, groups=groups),
                    self.assertRaises(ValueError),
                ):
                    resources(dict(settings(), environment=environment, groups=groups), env(slug))
        with self.assertRaisesRegex(ValueError, "reserved project"):
            resources(dict(settings(), reserveOrdersOnly=True, groups=GROUPS))

    @unittest.skipUnless(
        os.environ.get("PLATFORM_CONFIG_ROOT"), "Set PLATFORM_CONFIG_ROOT for the child chart"
    )
    def test_real_child_chart_grants_namespace_observation_only(self):
        for environment, _ in ENVIRONMENTS:
            for groups in ({}, GROUPS):
                with self.subTest(environment=environment, groups=groups):
                    cfg = dict(settings(), environment=environment, groups=groups)
                    source = child.root(cfg, "sample-cluster")["spec"]["source"]
                    chart = Path(os.environ["PLATFORM_CONFIG_ROOT"]) / source["path"]
                    args = [os.environ.get("HELM", "helm"), "template", "workload-root", str(chart)]
                    for path in source["helm"].get("valueFiles", []):
                        args += ["-f", str(chart / path)]
                    output = subprocess.check_output(
                        [*args, "-f", "-"],
                        input=json.dumps(source["helm"]["valuesObject"]),
                        text=True,
                    )
                    docs = [obj for obj in yaml.safe_load_all(output) if obj]
                    rbac = [obj for obj in docs if obj["apiVersion"].startswith(RBAC + "/")]
                    (ns,) = [
                        obj
                        for obj in docs
                        if obj["kind"] == "Namespace" and obj["metadata"]["name"] == "orders"
                    ]
                    self.assertEqual(
                        ns["metadata"]["annotations"].get("platform.thecloudgeek.io/owner-group"),
                        groups.get("orders-engineering"),
                    )
                    if not groups:
                        self.assertEqual(rbac, [])
                        continue
                    self.assertCountEqual([obj["kind"] for obj in rbac], ["Role", "RoleBinding"])
                    role, binding = sorted(rbac, key=lambda obj: obj["kind"])
                    for obj in rbac:
                        self.assertEqual(obj["metadata"]["namespace"], "orders")
                        self.assertEqual(obj["metadata"]["name"], "workload-observer")
                    self.assertEqual(
                        binding["subjects"], [{"apiGroup": RBAC, "kind": "Group", "name": TEAM}]
                    )
                    self.assertEqual(
                        binding["roleRef"],
                        {"apiGroup": RBAC, "kind": "Role", "name": "workload-observer"},
                    )
                    self.assertCountEqual(
                        role["rules"],
                        [
                            {
                                "apiGroups": [api],
                                "resources": names,
                                "verbs": ["get", "list", "watch"],
                            }
                            for api, names in (
                                ("", ["pods", "pods/log", "events", "services", "resourcequotas"]),
                                ("apps", ["deployments", "replicasets"]),
                                ("batch", ["jobs", "cronjobs"]),
                            )
                        ],
                    )
