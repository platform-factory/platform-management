"""Render one approved workload environment as ordered Config Connector batches."""

import argparse
import datetime as dt
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re

HERE = Path(__file__).resolve().parent
PIN = "0e32864c31679ce1bf2705de9f16ec15c5934591"
ORDER_HASH = "0ab14565a6a5b0523c893afb9cf52f1d434d6fb2d3dbaa1f678c69ada8943944"
NS = "environments"
TARGETS = {"development": "dev", "staging": "staging"}
MANAGEMENT_RANGES = ("10.240.0.0/24", "10.241.0.0/19", "10.242.0.0/22", "172.30.255.240/28")
PRIVATE_RANGES = tuple(
    map(ipaddress.IPv4Network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
)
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


def environment(cfg):
    # Existing development settings predate the environment field.
    name = cfg.get("environment", "development")
    check(name in TARGETS, "unsupported environment")
    return name


def validate(cfg, now=None, active=True):
    check(
        set(cfg) - {"reserveOrdersOnly", "environment"}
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
    check(not reserve or environment(cfg) == "development", "reservation is development only")
    check(all(len(p) <= 30 for p in project_ids(cfg)), "project ID exceeds 30 characters")
    check(not reserve or not cfg["groups"], "reserved project cannot grant team access")
    if cfg["groups"]:
        address = cfg["groups"]["orders-engineering"]
        check(
            isinstance(address, str)
            and len(address) <= 254
            and re.fullmatch(
                r"[a-z0-9][a-z0-9_+-]*(?:[.][a-z0-9_+-]+)*@"
                r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?[.])+[a-z]{2,63}",
                address,
            )
            and len(address.partition("@")[0]) <= 64
            and not address.endswith(".gserviceaccount.com"),
            "invalid group email",
        )
        check(
            address.partition("@")[0].partition("+")[0] != "gke-security-groups",
            "bind the domain group, never the GKE security parent",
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
    check(env["enabled"] is True and env["bootstrap"] is True, "bootstrap disabled in Git")
    name = env["environment"]
    check(name in TARGETS and env["cluster"] == TARGETS[name] + "-primary", "unapproved target")
    # Accept only the reviewed, pinned registration format. No YAML library in the Jobs.
    match = re.fullmatch(
        rb"name: orders\nownerGroup: orders-engineering\nenvironments: \[([a-z, ]+)\]\n?",
        raw_domain,
    )
    check(match and name in match[1].decode().split(", "), "Orders not approved for environment")
    check(env["region"] == "us-central1" and env["zone"] == "us-central1-a", "unapproved location")
    check(set(env["ranges"]) == {"master", "pods", "services", "nodes"}, "incomplete network")
    reserved = [ipaddress.IPv4Network(x) for x in MANAGEMENT_RANGES]
    for other, slug in TARGETS.items():
        if other != name:
            peer = load(HERE / (slug + ".json"))
            reserved.extend(ipaddress.IPv4Network(x) for x in peer["ranges"].values())
    for key, cidr in env["ranges"].items():
        net = ipaddress.IPv4Network(cidr)
        check(
            any(net.subnet_of(block) for block in PRIVATE_RANGES)
            and all(not net.overlaps(other) for other in reserved),
            "network ranges must be private and disjoint",
        )
        check(key != "master" or net.prefixlen == 28, "expected a /28 control plane range")
        reserved.append(net)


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
    prefix = cfg["projectPrefix"] + "-" + TARGETS[environment(cfg)] + "-"
    return prefix + "platform", prefix + "orders"


def bind_owners(values, bindings):
    """Attach independently resolved assignments to already provisioned projects.

    This cannot create a project, modify the group email, or infer a cloud
    entitlement. Passing [] explicitly opts into an empty workload allowlist.
    """
    groups = {}
    for approved_domain in values["approvedDomains"]:
        domain = approved_domain["name"]
        check(domain not in groups and approved_domain["ready"] is True,
              "domain not ready or duplicated")
        check("groupEmail" not in approved_domain or approved_domain.get("ownerGroup"),
              "verify retained group ownership before migration")
        groups[domain] = dict(approved_domain, bindings=[])
    names, ids, pins = set(), set(), set()
    for binding in bindings:
        domain = binding["domain"]
        name, number = binding["name"], binding["repositoryId"]
        check(domain in groups and values["environment"] in binding["environments"],
              "unapproved registration target")
        row = groups[domain]
        check(name not in names and number not in ids
              and re.fullmatch(r"[1-9][0-9]{0,19}", number)
              and binding["repository"].split("/")[1:] == [name],
              "conflicting repository binding")
        check(re.fullmatch(r"[a-z][a-z0-9-]{0,62}", binding["ownerGroup"])
              and row.get("ownerGroup", binding["ownerGroup"]) == binding["ownerGroup"],
              "owner migration required")
        pins.add(binding["registryRevision"])
        check(len(pins) == 1 and re.fullmatch("[a-f0-9]{40}", binding["registryRevision"]),
              "expected a single registry snapshot")
        names.add(name)
        ids.add(number)
        row["ownerGroup"] = binding["ownerGroup"]
        row["bindings"].append({key: binding[key] for key in
                                ("name", "repository", "repositoryId", "profile",
                                 "registryRevision", "registrationRevision")})
    check(all(row.get("ownerGroup") for row in groups.values()), "missing owner")
    return dict(values, approvedDomains=list(groups.values()))


def child_values(cfg, bindings=None):
    host, domain = project_ids(cfg)
    raw = (HERE / "orders.yaml").read_bytes()
    check(hashlib.sha256(raw).hexdigest() == ORDER_HASH, "unverified Orders identity")
    owner = re.search(rb"^ownerGroup: ([a-z0-9-]+)$", raw, re.MULTILINE)[1].decode()
    registration = {"name": "orders", "projectId": domain, "ready": True}
    if bindings is not None:
        registration["ownerGroup"] = owner
    if cfg["groups"]:
        registration["groupEmail"] = cfg["groups"][owner]
    values = {
        "environment": environment(cfg),
        "platformProjectId": host,
        "approvedDomains": [registration],
    }
    return values if bindings is None else bind_owners(values, bindings)


def validate_bootstrap(cfg, env, installer_email, management_project):
    validate(cfg)
    check(environment(cfg) == env["environment"], "settings target mismatch")
    if "managementTarget" in env:
        check(
            env["managementTarget"] == hashlib.sha256(management_project.encode()).hexdigest()
            and management_project == cfg["projectPrefix"] + "-mgmt",
            "wrong management target or project prefix",
        )
    approved(env, (HERE / "orders.yaml").read_bytes())
    host, orders = project_ids(cfg)
    check(
        management_project not in (host, orders)
        and installer_email == f"pf-child-installer@{management_project}.iam.gserviceaccount.com",
        "invalid management or installer identity",
    )


def batches(cfg, env, installer_email, management_project):
    validate_bootstrap(cfg, env, installer_email, management_project)
    host, orders = project_ids(cfg)
    slug = TARGETS[environment(cfg)]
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
                    **(
                        {"billingAccountRef": {"external": cfg["billingAccount"]}}
                        if p in billed
                        else {}
                    ),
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
        services(host, shared + ["container", "servicenetworking"])
        + ([] if reserve else services(orders, shared)),
    )
    yield "shared-vpc-host", [host_object("ComputeSharedVPCHostProject", f"{slug}-host", None)]
    network = {"name": f"{slug}-vpc"}
    node = f"gke-{slug}-nodes"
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
                {"resourceID": node, "displayName": environment(cfg).capitalize() + " GKE nodes"},
            ),
        ]
        + (
            []
            if reserve
            else [
                host_object(
                    "ComputeSharedVPCServiceProject",
                    f"{slug}-orders",
                    {"projectRef": {"name": orders}, "deletionPolicy": "ABANDON"},
                ),
            ]
        ),
    )
    node_email = f"{node}@{host}.iam.gserviceaccount.com"
    access = [
        grant(
            host,
            f"{slug}-node-runtime",
            "serviceAccount:" + node_email,
            "container.defaultNodeServiceAccount",
        ),
        grant(host, f"{slug}-node-pull", "serviceAccount:" + node_email, "artifactregistry.reader"),
    ]
    if cfg["groups"]:
        group = "group:" + cfg["groups"]["orders-engineering"]
        access += [
            grant(host, f"{slug}-group-discovery", group, "container.clusterViewer"),
            grant(orders, f"{slug}-group-metrics", group, "monitoring.viewer"),
        ]
    yield (
        "network",
        access
        + [
            host_object(
                "ComputeSubnetwork",
                f"{slug}-subnet",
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
            host_object(
                "ComputeRouter", f"{slug}-router", {"networkRef": network, "region": region}
            ),
            host_object(
                "ComputeFirewall",
                f"{slug}-health",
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
                f"{slug}-nat",
                {
                    "region": region,
                    "routerRef": {"name": f"{slug}-router"},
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
        "subnetworkRef": {"name": f"{slug}-subnet"},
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
                env["cluster"] + "-pool",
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
                f"{slug}-installer-" + suffix,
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
    target = load(args.environment)
    check(environment(settings) == target["environment"], "settings target mismatch")
    if args.action == "render":
        mgmt = os.environ["MANAGEMENT_PROJECT"]
        print(
            json.dumps(
                [
                    obj
                    for _, group in batches(settings, target, os.environ["INSTALLER_EMAIL"], mgmt)
                    for obj in group
                ],
                indent=2,
            )
        )
    else:
        print(f"Private {environment(settings)} settings valid.")
