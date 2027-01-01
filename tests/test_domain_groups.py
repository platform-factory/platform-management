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
# Written out in full. platform-network lists objects of these kinds, and only it creates them.
NETWORK = {
    "ComputeSharedVPCHostProject",
    "ComputeNetwork",
    "ComputeSubnetwork",
    "ComputeRouter",
    "ComputeRouterNAT",
    "ComputeFirewall",
    "ComputeAddress",
    "ComputeSecurityPolicy",
    "CertificateManagerDNSAuthorization",
    "CertificateManagerCertificate",
    "CertificateManagerCertificateMap",
    "CertificateManagerCertificateMapEntry",
}
TEAM = "team@example.org"
GROUPS = {"orders-engineering": TEAM}
RBAC = "rbac.authorization.k8s.io"


def production():
    """The example settings, with production approved too."""
    cfg = dict(settings(), environment="production")
    for domain in cfg["registry"]["domains"]:
        domain["environments"] = ["development", "staging", "production"]
    return cfg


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
        if row["metadata"].get("namespace") == "platform-access" or row["kind"] in NETWORK:
            self.assertFalse(create, "another repository owns this object")
            return self.standing(row)
        key = object_key(row)
        if create:
            self.writes.append(key)
            self.assertNotIn(key, self.live)
            self.live[key] = successful(row)
        else:
            self.reads.append(key)
        return self.live.get(key)

    def run_writer(self, api=None, output=None):
        with (
            patch.dict(os.environ, INSTALLER_EMAIL=INSTALLER, MANAGEMENT_PROJECT=PROJECT),
            patch.object(runner, "settings", return_value=(self.cfg, env())),
            patch.object(runner, "call", api or self.api),
            redirect_stdout(output or StringIO()),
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


    def test_missing_or_different_object_blocks_all_writes(self):
        def deleting(row):
            seen = successful(row)
            seen["metadata"]["deletionTimestamp"] = "2026-01-01T00:00:00Z"
            return seen

        def but(kind, answer):
            return lambda row: answer(row) if row["kind"] == kind else successful(row)

        def changed(**fields):
            return lambda row: successful(row | {"spec": row["spec"] | fields})

        pods, services = plan.standing_network(self.cfg, env())[2]["spec"]["secondaryIpRange"]
        for kind, repository in [(kind, "platform-network") for kind in plan.NETWORK] + [
            ("IAMPolicyMember", "platform-access")
        ]:
            for answer in (lambda row: None, deleting):
                self.standing = but(kind, answer)
                with (
                    self.subTest(kind=kind),
                    patch.object(runner.time, "sleep", side_effect=AssertionError("waited instead")),
                    self.assertRaisesRegex(ValueError, f"{kind}/.* Merge and sync it in {repository} first.* set bootstrap to false"),
                ):
                    self.run_writer()
                self.assertEqual(self.writes, [])
        for kind, fields in (
            ("IAMPolicyMember", {"role": "roles/owner"}),
            # An end date would take the grant away later.
            ("IAMPolicyMember", {"condition": {"title": "until", "expression": "false"}}),
            ("ComputeSubnetwork", {"ipCidrRange": "10.9.0.0/24"}),
            # The cluster's region is fixed, so a network elsewhere would fail late.
            *((kind, {"region": "europe-west1"}) for kind in ("ComputeSubnetwork", "ComputeRouter", "ComputeRouterNAT")),
            ("ComputeSubnetwork", {"secondaryIpRange": [pods]}),
            ("ComputeSubnetwork", {"secondaryIpRange": [pods, services | {"ipCidrRange": "10.9.0.0/22"}]}),
        ):
            self.standing = but(kind, changed(**fields))
            with (
                self.subTest(fields=fields),
                self.assertRaisesRegex(ValueError, f"{kind}/.* does not match this environment's settings"),
            ):
                self.run_writer()
            self.assertEqual(self.writes, [])

    def test_a_network_for_another_project_or_domain_stops_the_writer(self):
        mark = "cnrm.cloud.google.com/project-id"
        rows = plan.standing_network(production(), env("prod"))
        self.assertEqual(runner.standing(rows, successful), {})
        for wrong in rows:
            other = json.loads(json.dumps(wrong))
            if wrong["kind"].startswith("Compute"):
                self.assertEqual(wrong["metadata"]["annotations"], {mark: "example-prod-platform"})
                other["metadata"]["annotations"][mark] = "someone-else"
            else:
                # The certificate kinds have no project mark, so asking for one would refuse them all.
                self.assertEqual(wrong["metadata"]["annotations"], {})
                self.assertEqual(wrong["spec"]["projectRef"], {"name": "example-prod-platform"})
                other["spec"]["projectRef"] = {"name": "someone-else"}
            others = [other]
            if "domain" in wrong["spec"]:
                others.append(wrong | {"spec": wrong["spec"] | {"domain": "other.example"}})
            if "managed" in wrong["spec"]:
                # The way the live certificate looks, with the lines that Config Connector adds.
                full = wrong["spec"] | {"location": "global", "resourceID": "prod-edge"}
                authorization = [{"name": "prod-edge"}]
                good = {"domains": ["*.example.org"], "dnsAuthorizationsRefs": authorization}
                self.assertEqual(
                    runner.standing([wrong], lambda row, full=full, good=good: successful(row | {"spec": full | {"managed": good}})), {}
                )
                for managed in (
                    {"domains": ["*.other.example"], "dnsAuthorizationsRefs": authorization},
                    {"domains": ["*.example.org", "*.other.example"], "dnsAuthorizationsRefs": authorization},
                    {"dnsAuthorizationsRefs": authorization},
                    {"domains": ["*.example.org"], "dnsAuthorizationsRefs": [{"name": "staging-edge"}]},
                    None,
                ):
                    others.append(wrong | {"spec": full | {"managed": managed}})
                others.append(wrong | {"spec": {k: v for k, v in full.items() if k != "managed"}})
            if "hostname" in wrong["spec"]:
                self.assertTrue(wrong["spec"]["hostname"].startswith("*."))
                others.append(wrong | {"spec": wrong["spec"] | {"hostname": "*.other.example"}})
            for answer in others:
                with (
                    self.subTest(kind=wrong["kind"]),
                    self.assertRaisesRegex(ValueError, wrong["kind"] + "/.* does not match this environment"),
                ):
                    runner.standing(
                        rows,
                        lambda row, wrong=wrong, answer=answer: successful(answer if row is wrong else row),
                    )

    def test_the_wait_says_why(self):
        def refused(row):
            conditions = [{"type": "Ready", "status": "False", "reason": "UpdateFailed"}]
            return successful(row) | {"status": {"observedGeneration": 1, "conditions": conditions}}

        rows = plan.standing_network(self.cfg, env())[:1]
        self.assertEqual(runner.standing(rows, refused), {"ComputeSharedVPCHostProject/dev-host": "UpdateFailed"})
        self.assertEqual(runner.standing(rows, dict), {"ComputeSharedVPCHostProject/dev-host": "Waiting"})
        # Only the Ready line counts, whatever else is listed, and it may have no reason yet.
        for conditions, expected in (
            ([{"type": "Other", "reason": "Wrong"}, {"type": "Ready", "reason": "Right"}], "Right"),
            ([{"type": "Other", "reason": "Wrong"}], "Waiting"),
            ([{"type": "Ready"}], "Waiting"),
        ):
            self.assertEqual(runner.reason({"status": {"conditions": conditions}}), expected)

        self.standing = lambda row: refused(row) if row["kind"] == "ComputeRouterNAT" and not slept else successful(row)
        slept, said = [], StringIO()
        with patch.object(runner.time, "sleep", slept.append):
            self.run_writer(output=said)
        self.assertIn("{'ComputeRouterNAT/dev-nat': 'UpdateFailed'}", said.getvalue())

    def test_fields_the_controller_adds_to_the_network_are_accepted(self):
        def filled_in(row):
            if row["kind"] not in NETWORK:
                return successful(row)
            added = {"resourceID": row["metadata"]["name"], "region": "us-central1"}
            seen = json.loads(json.dumps(successful(row | {"spec": row["spec"] | added})))
            seen["metadata"]["annotations"]["cnrm.cloud.google.com/observed-by"] = "the controller"
            return seen

        def no_spec(row):
            # The Shared VPC host object has no spec at all.
            return successful({k: v for k, v in row.items() if k != "spec" or v})

        for self.standing in (filled_in, no_spec):
            self.live.clear()
            self.run_writer()
            self.assertIn("ContainerCluster/dev-primary", self.live)

    def assert_stopped_at_the_wait(self, written):
        # The firewall rule needs the machines' account. The attachments need the shared network.
        self.assertIn("IAMServiceAccount/gke-dev-nodes", written)
        self.assertIn("Service/example-dev-platform-compute", written)
        for kind in ("ComputeSharedVPCServiceProject", "ContainerCluster", "ContainerNodePool"):
            self.assertFalse([key for key in written if key.startswith(kind + "/")])

    def test_writer_waits_for_the_network_and_the_machine_grants(self):
        for late in ("ComputeSharedVPCHostProject", "ComputeRouterNAT", "IAMPolicyMember"):
            slept = []

            def not_ready_before_the_wait(row, late=late, slept=slept):
                return dict(row) if row["kind"] == late and not slept else successful(row)

            self.live.clear()
            self.writes.clear()
            self.standing = not_ready_before_the_wait
            with (
                self.subTest(late=late),
                patch.object(runner.time, "sleep", lambda _, slept=slept: slept.append(list(self.writes))),
            ):
                self.run_writer()
                (written,) = slept
                self.assert_stopped_at_the_wait(written)
                self.assertIn("ComputeSharedVPCServiceProject/dev-orders", self.writes)
                self.assertIn("ContainerCluster/dev-primary", self.writes)

    def test_writer_waits_even_without_attachments_or_team_grants(self):
        self.cfg = dict(settings(), reserveOrdersOnly=True)
        slept = []
        self.standing = lambda row: successful(row) if slept else dict(row)
        with patch.object(runner.time, "sleep", lambda _: slept.append(list(self.writes))):
            self.run_writer()
        (written,) = slept
        self.assert_stopped_at_the_wait(written)

    def test_writer_looks_for_exactly_this_network(self):
        # Written out in full, for the tests' own environments.
        cases = {
            "development": ("dev", "10.120.0.0/24", "10.121.0.0/19", "10.122.0.0/22"),
            "staging": ("staging", "10.130.0.0/24", "10.131.0.0/19", "10.132.0.0/22"),
            "production": ("prod", "10.140.0.0/24", "10.141.0.0/19", "10.142.0.0/22"),
        }
        compute = "compute.cnrm.cloud.google.com/v1beta1"
        certificates = "certificatemanager.cnrm.cloud.google.com/v1beta1"
        for environment, (slug, nodes, pods, services) in cases.items():
            expected = {
                (compute, "ComputeSharedVPCHostProject", slug + "-host"),
                (compute, "ComputeNetwork", slug + "-vpc"),
                (compute, "ComputeSubnetwork", slug + "-subnet"),
                (compute, "ComputeRouter", slug + "-router"),
                (compute, "ComputeRouterNAT", slug + "-nat"),
                (compute, "ComputeFirewall", slug + "-health"),
            }
            if slug == "prod":
                expected |= {
                    (compute, "ComputeAddress", "prod-edge"),
                    (compute, "ComputeSecurityPolicy", "prod-edge"),
                    (certificates, "CertificateManagerDNSAuthorization", "prod-edge"),
                    (certificates, "CertificateManagerCertificate", "prod-edge"),
                    (certificates, "CertificateManagerCertificateMap", "prod-edge"),
                    (certificates, "CertificateManagerCertificateMapEntry", "prod-edge"),
                }
            with self.subTest(environment=environment):
                rows = plan.standing_network(dict(production(), environment=environment), env(slug))
                found = [(r["apiVersion"], r["kind"], r["metadata"]["name"]) for r in rows]
                self.assertCountEqual(found, expected)
                self.assertEqual({r["metadata"]["namespace"] for r in rows}, {"environments"})
                certificates_only = {
                    r["kind"]: {"projectRef": {"name": "example-prod-platform"}} for r in rows if "Certificate" in r["kind"]
                }
                if slug == "prod":
                    domain = env(slug)["publicDomain"]
                    certificates_only["CertificateManagerDNSAuthorization"]["domain"] = domain
                    certificates_only["CertificateManagerCertificate"]["managed"] = {
                        "domains": ["*." + domain],
                        "dnsAuthorizationsRefs": [{"name": "prod-edge"}],
                    }
                    certificates_only["CertificateManagerCertificateMapEntry"]["hostname"] = "*." + domain
                self.assertEqual(
                    {r["kind"]: r["spec"] for r in rows if r["spec"]},
                    certificates_only
                    | {
                        "ComputeSubnetwork": {
                            "ipCidrRange": nodes,
                            "secondaryIpRange": [
                                {"rangeName": "pods", "ipCidrRange": pods},
                                {"rangeName": "services", "ipCidrRange": services},
                            ],
                            "region": "us-central1",
                        },
                        "ComputeRouter": {"region": "us-central1"},
                        "ComputeRouterNAT": {"region": "us-central1"},
                    },
                )

    def test_writer_never_requests_a_machine_grant_or_a_network(self):
        for environment, slug in plan.TARGETS.items():
            cfg = dict(settings(), environment=environment, groups=GROUPS)
            request = env(slug)
            if environment == "production":
                snapshot = cfg["registry"]
                snapshot["domains"][0]["environments"].append(environment)
                request.update(registryDigest=plan.registry_digest(snapshot))
            node = f"gke-{slug}-nodes@"
            rows = resources(cfg, request)
            self.assertFalse({r["kind"] for r in rows} & NETWORK)
            grants = [r for r in rows if r["kind"] == "IAMPolicyMember"]
            self.assertFalse([r for r in grants if node in r["spec"]["member"]])

    def test_writer_looks_for_exactly_these_machine_grants(self):
        # Written out in full. platform-access must hold the same names and specs for its environments.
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

    def test_objects_that_never_turn_ready_stop_the_install(self):
        now = [0]

        def sleep(seconds):
            now[0] += seconds
            self.assertLess(now[0], 3600, "Kubernetes stops the job here, so the writer must stop first")

        self.standing = dict
        with (
            patch.object(runner.time, "monotonic", lambda: now[0]),
            patch.object(runner.time, "sleep", sleep),
            self.assertRaisesRegex(ValueError, "readiness timeout: .*ComputeNetwork/dev-vpc,.*IAMPolicyMember/dev-node-pull"),
        ):
            self.run_writer()
        self.assert_stopped_at_the_wait(self.writes)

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
            for row in plan.standing_network(production(), env("prod")):
                if row["kind"] in ("ComputeSubnetwork", "ComputeSecurityPolicy", "CertificateManagerCertificateMapEntry"):
                    runner.call(row)
        network = "https://kubernetes.default.svc/apis/{}.cnrm.cloud.google.com/v1beta1/namespaces/environments/"
        self.assertEqual(
            sent,
            [
                ("GET", api + "environments/iamserviceaccounts/gke-dev-nodes"),
                ("POST", api + "environments/iamserviceaccounts"),
                ("GET", api + "platform-access/iampolicymembers/dev-node-runtime"),
                ("GET", network.format("compute") + "computesubnetworks/prod-subnet"),
                ("GET", network.format("compute") + "computesecuritypolicies/prod-edge"),
                (
                    "GET",
                    network.format("certificatemanager") + "certificatemanagercertificatemapentries/prod-edge",
                ),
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
                    # The chart may list other environments than the tests do.
                    known = {name: {"folder": slug, "production": False} for name, slug in ENVIRONMENTS}
                    output = subprocess.check_output(
                        [*args, "-f", "-"],
                        input=json.dumps(source["helm"]["valuesObject"] | {"environments": known}),
                        text=True,
                    )
                    docs = [obj for obj in yaml.safe_load_all(output) if obj]
                    rbac = [obj for obj in docs if obj["apiVersion"].startswith(RBAC + "/")]
                    # The platform's own tools, such as the log collector, have roles for their own accounts.
                    # Look at everything else: whatever is in the domain's namespace, or names anyone else.
                    rbac = [
                        obj
                        for obj in rbac
                        if obj["metadata"].get("namespace") == "orders"
                        or any(
                            who["kind"] != "ServiceAccount" or who["namespace"] == "orders"
                            for who in obj.get("subjects") or []
                        )
                    ]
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
