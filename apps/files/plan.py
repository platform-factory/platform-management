"""Render the approved development environment as ordered Config Connector batches."""

import argparse
import datetime as dt
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re

HERE = Path(__file__).resolve().parent
PIN = "a4bdf81f3d65efe01295847f1de5834f6845dc92"
ORDER_HASH = "571dbc6d2107ae5e34f273ab4cb5f38b2c21b5a2160f4bd331010a895cc1e604"
NS = "environments"
ANNOTATION = "cnrm.cloud.google.com/"
GROUPS = {
    "Project": "resourcemanager",
    "Service": "serviceusage",
    "IAMServiceAccount": "iam",
    "IAMPolicyMember": "iam",
    "ContainerCluster": "container",
    "ContainerNodePool": "container",
    **{
        f"Compute{x}": "compute"
        for x in (
            "Network",
            "Subnetwork",
            "Router",
            "RouterNAT",
            "Firewall",
            "SharedVPCHostProject",
            "SharedVPCServiceProject",
        )
    },
}


def check(condition, error):
    if not condition:
        raise ValueError(error)


def distinct(pairs):
    check(len(pairs) == len(dict(pairs)), "duplicate JSON key")
    return dict(pairs)


def load(path):
    return json.loads(Path(path).read_text(), object_pairs_hook=distinct)


def validate(cfg, now=None, active=True):
    check(
        set(cfg) - {"reserveOrdersOnly"}
        == {
            "enabled",
            "billingAccount",
            "folderId",
            "projectPrefix",
            "groups",
            "installerExpiresAt",
        },
        "unexpected or missing setting",
    )
    check(cfg["enabled"] is True, "installation disabled")
    check(
        re.fullmatch(r"[A-Z0-9]{6}(-[A-Z0-9]{6}){2}", cfg["billingAccount"]),
        "invalid billing account",
    )
    check(re.fullmatch(r"[1-9][0-9]{4,18}", cfg["folderId"]), "invalid folder")
    check(
        re.fullmatch(r"[a-z][a-z0-9-]{1,13}[a-z0-9]", cfg["projectPrefix"]),
        "invalid project prefix",
    )
    check(
        isinstance(cfg["groups"], dict) and set(cfg["groups"]) <= {"orders-engineering"},
        "expected optional orders-engineering mapping",
    )
    reserve = cfg.get("reserveOrdersOnly", False)
    check(isinstance(reserve, bool), "reserveOrdersOnly must be a boolean")
    check(not reserve or not cfg["groups"], "reserved project cannot grant team access")
    if cfg["groups"]:
        check(
            re.fullmatch(
                r"[a-z0-9_.+-]+@[a-z0-9.-]+[.][a-z]{2,}", cfg["groups"]["orders-engineering"]
            ),
            "invalid group email",
        )
    until = dt.datetime.strptime(cfg["installerExpiresAt"], "%Y-%m-%dT%H:%M:%SZ").replace(
        tzinfo=dt.timezone.utc
    )
    now = now or dt.datetime.now(dt.timezone.utc)
    if active:
        check(
            now < until <= now + dt.timedelta(hours=6),
            "installer grant must expire within six hours",
        )


def approved(env, raw_domain):
    check(
        env["domainRevision"] == PIN and hashlib.sha256(raw_domain).hexdigest() == ORDER_HASH,
        "domain declaration differs from approved registration",
    )
    check(env["enabled"] is True, "environment disabled in Git")
    check(
        env["environment"] == "development" and env["cluster"] == "dev-primary", "unapproved target"
    )
    check(env["region"] == "us-central1" and env["zone"] == "us-central1-a", "unapproved location")
    check(set(env["ranges"]) == {"master", "pods", "services", "nodes"}, "incomplete network")
    ranges = [ipaddress.IPv4Network(x) for x in env["ranges"].values()]
    for i, net in enumerate(ranges):
        check(
            net.is_private and all(not net.overlaps(other) for other in ranges[:i]),
            "network ranges must be private and disjoint",
        )


def resource(kind, name, spec=None, project=None, annotations=None):
    check(kind in GROUPS, "unsupported resource kind")
    a = {ANNOTATION + "deletion-policy": "abandon", ANNOTATION + "state-into-spec": "absent"}
    if project:
        a[ANNOTATION + "project-id"] = project
    a.update(annotations or {})
    result = {
        "apiVersion": GROUPS[kind] + ".cnrm.cloud.google.com/v1beta1",
        "kind": kind,
        "metadata": {
            "namespace": NS,
            "name": name,
            "annotations": a,
            "labels": {"app.kubernetes.io/managed-by": "platform-management"},
        },
    }
    if spec is not None:
        result["spec"] = spec
    return result


def project_ids(cfg):
    prefix = cfg["projectPrefix"] + "-dev-"
    return prefix + "platform", prefix + "orders"


def child_values(cfg):
    host, domain = project_ids(cfg)
    registration = {"name": "orders", "projectId": domain, "ready": True}
    if cfg["groups"]:
        registration["groupEmail"] = cfg["groups"]["orders-engineering"]
    return {
        "environment": "development",
        "platformProjectId": host,
        "approvedDomains": [registration],
    }


def batches(cfg, env, installer_email, management_project):
    validate(cfg)
    approved(env, (HERE / "orders.yaml").read_bytes())
    host, orders = project_ids(cfg)
    check(
        management_project not in (host, orders)
        and installer_email == f"pf-child-installer@{management_project}.iam.gserviceaccount.com",
        "invalid management or installer identity",
    )
    region, zone, ranges = env["region"], env["zone"], env["ranges"]
    reserve = cfg.get("reserveOrdersOnly", False)
    ids = [host, orders]
    billed = [host] if reserve else ids

    def host_object(kind, name, spec):
        return resource(kind, name, spec, host)

    def grant(project, name, member, role, condition=None):
        body = {
            "member": member,
            "role": "roles/" + role,
            "resourceRef": {"kind": "Project", "name": project},
        }
        if condition:
            body["condition"] = condition
        return resource("IAMPolicyMember", name, body)

    def services(project, names):
        return [
            resource(
                "Service",
                f"{project}-{name}",
                {"resourceID": name + ".googleapis.com", "projectRef": {"name": project}},
            )
            for name in names
        ]

    yield (
        "projects",
        [
            resource(
                "Project",
                p,
                {
                    "name": p,
                    "resourceID": p,
                    "folderRef": {"external": cfg["folderId"]},
                    **({"billingAccountRef": {"external": cfg["billingAccount"]}} if p in billed else {}),
                },
                annotations={ANNOTATION + "auto-create-network": "false"},
            )
            for p in ids
        ],
    )
    yield "service-usage", [services(project, ["serviceusage"])[0] for project in billed]
    shared = [
        "compute",
        "iam",
        "iamcredentials",
        "cloudresourcemanager",
        "logging",
        "monitoring",
        "artifactregistry",
    ]
    yield (
        "apis",
        services(host, shared + ["container", "servicenetworking"]) + ([] if reserve else services(orders, shared)),
    )
    yield "shared-vpc-host", [host_object("ComputeSharedVPCHostProject", "dev-host", None)]
    network = {"name": "dev-vpc"}
    node = "gke-dev-nodes"
    yield (
        "infrastructure",
        [
            host_object(
                "ComputeNetwork",
                network["name"],
                {"autoCreateSubnetworks": False, "routingMode": "REGIONAL"},
            ),
            host_object(
                "IAMServiceAccount",
                node,
                {"resourceID": node, "displayName": "Development GKE nodes"},
            ),
        ]
        + ([] if reserve else [
            host_object(
                "ComputeSharedVPCServiceProject",
                "dev-orders",
                {"projectRef": {"name": orders}, "deletionPolicy": "ABANDON"},
            ),
        ]),
    )
    node_email = f"{node}@{host}.iam.gserviceaccount.com"
    access = [
        grant(
            host,
            "dev-node-runtime",
            "serviceAccount:" + node_email,
            "container.defaultNodeServiceAccount",
        ),
        grant(host, "dev-node-pull", "serviceAccount:" + node_email, "artifactregistry.reader"),
    ]
    if cfg["groups"]:
        group = "group:" + cfg["groups"]["orders-engineering"]
        access += [
            grant(host, "dev-group-discovery", group, "container.clusterViewer"),
            grant(orders, "dev-group-metrics", group, "monitoring.viewer"),
        ]
    yield (
        "network",
        access
        + [
            host_object(
                "ComputeSubnetwork",
                "dev-subnet",
                {
                    "networkRef": network,
                    "region": region,
                    "privateIpGoogleAccess": True,
                    "ipCidrRange": ranges["nodes"],
                    "secondaryIpRange": [
                        {"rangeName": name, "ipCidrRange": ranges[name]}
                        for name in ("pods", "services")
                    ],
                },
            ),
            host_object("ComputeRouter", "dev-router", {"networkRef": network, "region": region}),
            host_object(
                "ComputeFirewall",
                "dev-health",
                {
                    "networkRef": network,
                    "direction": "INGRESS",
                    "sourceRanges": ["35.191.0.0/16", "130.211.0.0/22"],
                    "targetServiceAccounts": [{"name": node}],
                    "allow": [{"protocol": "tcp", "ports": ["8080"]}],
                },
            ),
        ],
    )
    yield (
        "egress",
        [
            host_object(
                "ComputeRouterNAT",
                "dev-nat",
                {
                    "region": region,
                    "routerRef": {"name": "dev-router"},
                    "natIpAllocateOption": "AUTO_ONLY",
                    "sourceSubnetworkIpRangesToNat": "ALL_SUBNETWORKS_ALL_IP_RANGES",
                    "logConfig": {"enable": True, "filter": "ERRORS_ONLY"},
                },
            )
        ],
    )
    node_config = {
        "machineType": "e2-standard-2",
        "serviceAccountRef": {"name": node},
        "oauthScopes": ["https://www.googleapis.com/auth/cloud-platform"],
        "shieldedInstanceConfig": {"enableIntegrityMonitoring": True, "enableSecureBoot": True},
    }
    cluster = {
        "location": region,
        "nodeLocations": [zone],
        "initialNodeCount": 1,
        "nodeConfig": node_config,
        "networkRef": network,
        "subnetworkRef": {"name": "dev-subnet"},
        "networkingMode": "VPC_NATIVE",
        "ipAllocationPolicy": {
            "clusterSecondaryRangeName": "pods",
            "servicesSecondaryRangeName": "services",
        },
        "privateClusterConfig": {
            "enablePrivateNodes": True,
            "masterIpv4CidrBlock": ranges["master"],
        },
        "controlPlaneEndpointsConfig": {
            "dnsEndpointConfig": {"allowExternalTraffic": True},
            "ipEndpointsConfig": {"enabled": False},
        },
        "releaseChannel": {"channel": "REGULAR"},
        "gatewayApiConfig": {"channel": "CHANNEL_STANDARD"},
        "datapathProvider": "ADVANCED_DATAPATH",
        "enableFqdnNetworkPolicy": True,
        "workloadIdentityConfig": {"workloadPool": host + ".svc.id.goog"},
    }
    if cfg["groups"]:
        dns = group.split("@")[1]
        cluster["authenticatorGroupsConfig"] = {"securityGroup": "gke-security-groups@" + dns}
    yield (
        "cluster",
        [
            resource(
                "ContainerCluster",
                env["cluster"],
                cluster,
                host,
                {ANNOTATION + "remove-default-node-pool": "true"},
            )
        ],
    )
    yield (
        "pool",
        [
            host_object(
                "ContainerNodePool",
                "dev-primary-pool",
                {
                    "clusterRef": {"name": env["cluster"]},
                    "location": region,
                    "nodeLocations": [zone],
                    "initialNodeCount": 1,
                    "autoscaling": {"minNodeCount": 1, "maxNodeCount": 2},
                    "management": {"autoRepair": True, "autoUpgrade": True},
                    "nodeConfig": {
                        **node_config,
                        "workloadMetadataConfig": {"mode": "GKE_METADATA"},
                    },
                },
            )
        ],
    )
    cutoff = cfg["installerExpiresAt"]
    suffix = hashlib.sha256(cutoff.encode()).hexdigest()[:10]
    yield (
        "bootstrap-window",
        [
            grant(
                host,
                "dev-installer-" + suffix,
                "serviceAccount:" + installer_email,
                "container.admin",
                {
                    "title": "bootstrap-" + suffix,
                    "expression": f'request.time < timestamp("{cutoff}")',
                },
            )
        ],
    )


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("action", choices=["check", "render"])
    cli.add_argument("settings", type=Path)
    cli.add_argument("--environment", type=Path, default=HERE / "dev.json")
    args = cli.parse_args()
    settings = load(args.settings)
    validate(settings)
    if args.action == "render":
        mgmt = os.environ["MANAGEMENT_PROJECT"]
        print(
            json.dumps(
                [
                    obj
                    for _, group in batches(
                        settings, load(args.environment), os.environ["INSTALLER_EMAIL"], mgmt
                    )
                    for obj in group
                ],
                indent=2,
            )
        )
    else:
        print("Private development settings valid.")
