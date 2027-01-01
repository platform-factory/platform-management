"""Render one approved workload environment as ordered Config Connector batches."""

import argparse
import datetime as dt
import hashlib
import ipaddress
import json
import os
import re
from pathlib import Path

HERE = Path(__file__).resolve().parent
NS = "environments"
ACCESS_NS = "platform-access"
RESERVED = {
    "platform",
    "argocd",
    "default",
    "environments",
    "kyverno",
    "gateways",
    "edge",
    "monitoring",
    "observability",
    "configconnector-operator-system",
    "cert-manager",
}
# platform-access and platform-network have a folder with these names, and mgmt is management's own.
RESERVED_FOLDERS = {"images", "scripts", "mgmt"}
# YAML reads these as true, false or nothing, so a name would arrive in a cluster as something else.
YAML_WORDS = {"y", "n", "yes", "no", "on", "off", "true", "false", "null"}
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
    "ComputeSharedVPCServiceProject": "compute",
}
# The platform-network repository lists these. The runner reads them and never creates them.
NETWORK = {
    "ComputeSharedVPCHostProject": "host",
    "ComputeNetwork": "vpc",
    "ComputeSubnetwork": "subnet",
    "ComputeRouter": "router",
    "ComputeRouterNAT": "nat",
    "ComputeFirewall": "health",
}
# It also lists these for an environment with a public domain, all under one name.
PUBLIC_NETWORK = (
    "ComputeAddress",
    "ComputeSecurityPolicy",
    "CertificateManagerDNSAuthorization",
    "CertificateManagerCertificate",
    "CertificateManagerCertificateMap",
    "CertificateManagerCertificateMapEntry",
)


def check(condition, error):
    if not condition:
        raise ValueError(error)


def plural(kind):
    """Return the name the Kubernetes API uses in its URLs, such as computeaddresses."""
    name = kind.lower()
    if name.endswith("y"):
        return name[:-1] + "ies"
    return name + ("es" if name.endswith("s") else "s")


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


def pin(value):
    return isinstance(value, str) and re.fullmatch("[0-9a-f]{40}", value) and value != "0" * 40


def slug(value, limit=40):
    return (
        isinstance(value, str)
        and len(value) <= limit
        and value not in YAML_WORDS
        and re.fullmatch("[a-z][a-z0-9]*(?:-[a-z0-9]+)*", value)
    )


def declared(folder):
    """Every <folder>.json beside this file is one environment. Return {its name: <folder>}.

    <folder> is part of the name of the cluster, the projects, the network and the grants. It is
    one word without a hyphen, so "dev-orders" can only mean orders in dev, whatever a fork adds.
    """
    found = {}
    for path in sorted(Path(folder).glob("*.json")):
        env, short = load(path), path.stem
        check(re.fullmatch("[a-z][a-z0-9]{0,16}", short), f"{path.name}: name it with one short word")
        check(short not in RESERVED_FOLDERS | YAML_WORDS, f"{path.name}: this name is taken")
        name = env.get("environment")
        check(slug(name), f"{path.name}: invalid environment name")
        check(name not in found, f"{path.name}: {name} already has a file")
        check(env.get("cluster") == short + "-primary", f"{path.name}: the cluster is {short}-primary")
        # The name decides nothing. This mark does.
        check(isinstance(env.get("production"), bool), f"{path.name}: production is true or false")
        # Google can take a Spot machine back at any time. It is easy to copy this line by mistake.
        check(not (env["production"] and env.get("spot")), f"{path.name}: production cannot use spot")
        found[name] = short
    check(found, "no environment is declared")
    return found


TARGETS = declared(HERE)


def registry_digest(snapshot):
    data = json.dumps(snapshot, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(data.encode()).hexdigest()


def registrations(snapshot, target):
    """Validate a protected reader's snapshot. Jobs need no GitHub credentials or YAML parser."""
    check(
        isinstance(snapshot, dict)
        and set(snapshot) == {"gitOwner", "revision", "domains", "bindings"},
        "expected a registry snapshot",
    )
    owner = snapshot["gitOwner"]
    check(slug(owner, 39), "required Git owner")
    check(pin(snapshot["revision"]), "immutable registry revision required")
    check(isinstance(snapshot["domains"], list) and snapshot["domains"], "empty domain list")
    by_name = {}
    for row in snapshot["domains"]:
        check(
            isinstance(row, dict) and set(row) == {"name", "ownerGroup", "environments"},
            "invalid domain declaration",
        )
        name, envs = row["name"], row["environments"]
        check(
            slug(name)
            and not name.startswith(("kube-", "gke-", "cnrm-", "istio-", "kgateway-", "platform-"))
            and name not in RESERVED
            # The clusters refuse these too, but only after everything is paid for.
            and name.partition("-")[0] not in TARGETS.values()
            and name not in by_name,
            "invalid, duplicate or reserved domain",
        )
        check(slug(row["ownerGroup"], 63), "invalid owner group")
        check(
            isinstance(envs, list)
            and envs
            and all(isinstance(e, str) and e in TARGETS for e in envs)
            and len(set(envs)) == len(envs)
            and target in envs,
            "domain not approved for environment",
        )
        by_name[name] = row
    check(isinstance(snapshot["bindings"], list), "expected workload bindings")
    names, numbers = set(), set()
    for binding in snapshot["bindings"]:
        check(
            isinstance(binding, dict)
            and set(binding)
            == {
                "domain",
                "name",
                "profile",
                "repository",
                "repositoryId",
                "ownerGroup",
                "reviewTeam",
                "environments",
                "registryRevision",
                "registrationRevision",
            },
            "invalid workload binding",
        )
        domain, name, number = binding["domain"], binding["name"], binding["repositoryId"]
        check(
            isinstance(domain, str)
            and domain in by_name
            and all(binding[k] == by_name[domain][k] for k in ("ownerGroup", "environments"))
            and slug(binding["reviewTeam"], 63),
            "unapproved workload owner or environment",
        )
        check(
            slug(name)
            and name not in (domain, "default")
            and len(domain + "-" + name) <= 63
            and binding["profile"] in ("http", "worker", "job", "cronjob")
            and binding["repository"] == f"{owner}/{name}"
            and isinstance(number, str)
            and re.fullmatch("[1-9][0-9]{0,18}", number)
            and name not in names
            and number not in numbers,
            "invalid or conflicting workload identity",
        )
        check(
            binding["registryRevision"] == snapshot["revision"]
            and pin(binding["registrationRevision"]),
            "unexpected workload revision",
        )
        names.add(name)
        numbers.add(number)
    return sorted(by_name.values(), key=lambda d: d["name"])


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
            "registry",
            "fleetRevision",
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
    check(pin(cfg["fleetRevision"]), "immutable fleet revision required")
    domains = registrations(cfg["registry"], environment(cfg))
    check(
        isinstance(cfg["groups"], dict)
        and set(cfg["groups"]) <= {d["ownerGroup"] for d in domains},
        "unknown domain group mapping",
    )
    reserve = cfg.get("reserveOrdersOnly", False)
    check(isinstance(reserve, bool), "reserveOrdersOnly must be a boolean")
    check(
        not reserve
        or (
            environment(cfg) == "development"
            and [d["name"] for d in domains] == ["orders"]
            and not cfg["registry"]["bindings"]
        ),
        "reservation is only supported for the original development fixture",
    )
    check(all(len(p) <= 30 for p in project_ids(cfg)), "project ID exceeds 30 characters")
    check(not reserve or not cfg["groups"], "reserved project cannot grant team access")
    for address in cfg["groups"].values():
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
    check(
        len({a.split("@")[1] for a in cfg["groups"].values()}) <= 1,
        "group mappings need one security parent domain",
    )
    until = dt.datetime.strptime(cfg["installerExpiresAt"], "%Y-%m-%dT%H:%M:%SZ").replace(
        tzinfo=dt.UTC
    )
    now = now or dt.datetime.now(dt.UTC)
    if active:
        check(
            now < until <= now + dt.timedelta(hours=6),
            "installer grant must expire within six hours",
        )


def approved(env, snapshot):
    registrations(snapshot, env["environment"])
    check(
        env.get("domainRevision") == snapshot["revision"]
        and env.get("registryDigest") == registry_digest(snapshot),
        "domain declaration differs from approved registration",
    )
    name = env["environment"]
    check(env["enabled"] is True and env["bootstrap"] is True, "bootstrap disabled in Git")
    check(name in TARGETS and env["cluster"] == TARGETS[name] + "-primary", "unapproved target")
    check(env["region"] == "us-central1" and env["zone"] == "us-central1-a", "unapproved location")
    check(isinstance(env.get("spot", False), bool), "spot must be true or false")
    check(isinstance(env.get("production"), bool), "production must be true or false")
    public_routes(env)
    check(set(env["ranges"]) == {"master", "pods", "services", "nodes"}, "incomplete network")
    reserved = [ipaddress.IPv4Network(x) for x in MANAGEMENT_RANGES]
    for other, slug in TARGETS.items():
        if other != name:
            peer = load(HERE / (slug + ".json"))
            reserved.extend(ipaddress.IPv4Network(x) for x in peer["ranges"].values())
            # DNS can lead a name to one of them only.
            shared = public_domain(env) and public_domain(env) == peer.get("publicDomain")
            check(not shared, f"{other} already has this public domain")
    for key, cidr in env["ranges"].items():
        net = ipaddress.IPv4Network(cidr)
        check(
            any(net.subnet_of(block) for block in PRIVATE_RANGES)
            and all(not net.overlaps(other) for other in reserved),
            "network ranges must be private and disjoint",
        )
        check(key != "master" or net.prefixlen == 28, "expected a /28 control plane range")
        reserved.append(net)


def public_domain(env):
    """Return the domain this environment serves to the internet, or an empty string."""
    domain = env.get("publicDomain", "")
    check(
        domain == ""
        or (
            isinstance(domain, str)
            and len(domain) <= 200
            and re.fullmatch(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?[.])+[a-z]{2,63}", domain)
        ),
        "invalid public domain",
    )
    check(domain == "" or env["production"], "only production can be public")
    return domain


def public_routes(env):
    """Return what the child chart needs to serve the public domain, or None when private."""
    domain = public_domain(env)
    cas = env.get("publicClientCas", [])
    # The gateway admits only callers whose certificate one of these authorities signed.
    check(
        isinstance(cas, list)
        and len(cas) <= 8
        and all(
            isinstance(ca, str)
            and len(ca) <= 8192
            and re.fullmatch(
                r"-----BEGIN CERTIFICATE-----\n(?:[A-Za-z0-9+/=]+\n)+-----END CERTIFICATE-----\n?",
                ca,
            )
            for ca in cas
        )
        and len(set(cas)) == len(cas),
        "invalid client certificate authority",
    )
    check(bool(cas) == bool(domain), "a public domain needs a client certificate authority")
    return {"domain": domain, "clientCas": cas} if domain else None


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
    domains = registrations(cfg["registry"], environment(cfg))
    return (prefix + "platform", *(prefix + d["name"] for d in domains))


def bind_owners(values, bindings):
    """Attach independently resolved assignments to already provisioned projects.

    This cannot create a project, modify the group email, or infer a cloud
    entitlement. Passing [] explicitly opts into an empty workload allowlist.
    """
    groups = {}
    for approved_domain in values["approvedDomains"]:
        domain = approved_domain["name"]
        check(
            domain not in groups and approved_domain["ready"] is True,
            "domain not ready or duplicated",
        )
        check(
            "groupEmail" not in approved_domain or approved_domain.get("ownerGroup"),
            "verify retained group ownership before migration",
        )
        groups[domain] = dict(approved_domain, bindings=[])
    names, ids, pins = set(), set(), set()
    for binding in bindings:
        domain = binding["domain"]
        name, number = binding["name"], binding["repositoryId"]
        check(
            domain in groups and values["environment"] in binding["environments"],
            "unapproved registration target",
        )
        row = groups[domain]
        check(
            name not in names
            and number not in ids
            and re.fullmatch(r"[1-9][0-9]{0,19}", number)
            and binding["repository"].split("/")[1:] == [name],
            "conflicting repository binding",
        )
        check(
            re.fullmatch(r"[a-z][a-z0-9-]{0,62}", binding["ownerGroup"])
            and row.get("ownerGroup", binding["ownerGroup"]) == binding["ownerGroup"],
            "owner migration required",
        )
        pins.add(binding["registryRevision"])
        check(
            len(pins) == 1 and re.fullmatch("[a-f0-9]{40}", binding["registryRevision"]),
            "expected a single registry snapshot",
        )
        names.add(name)
        ids.add(number)
        row["ownerGroup"] = binding["ownerGroup"]
        row["bindings"].append(
            {
                key: binding[key]
                for key in (
                    "name",
                    "repository",
                    "repositoryId",
                    "profile",
                    "registryRevision",
                    "registrationRevision",
                )
            }
        )
    check(all(row.get("ownerGroup") for row in groups.values()), "missing owner")
    return dict(values, approvedDomains=list(groups.values()))


def child_values(cfg):
    host, *projects = project_ids(cfg)
    snapshot = cfg["registry"]
    domains = []
    for row, project in zip(registrations(snapshot, environment(cfg)), projects, strict=True):
        owner = row["ownerGroup"]
        entry = {"name": row["name"], "projectId": project, "ready": True, "ownerGroup": owner}
        if owner in cfg["groups"]:
            entry["groupEmail"] = cfg["groups"][owner]
        domains.append(entry)
    values = {
        "environment": environment(cfg),
        "platformProjectId": host,
        "gitOwner": snapshot["gitOwner"],
        "approvedDomains": domains,
    }
    return bind_owners(values, snapshot["bindings"])


def validate_bootstrap(cfg, env, installer_email, management_project):
    validate(cfg)
    check(environment(cfg) == env["environment"], "settings target mismatch")
    if "managementTarget" in env:
        check(
            env["managementTarget"] == hashlib.sha256(management_project.encode()).hexdigest()
            and management_project == cfg["projectPrefix"] + "-mgmt",
            "wrong management target or project prefix",
        )
    approved(env, cfg["registry"])
    check(
        management_project not in project_ids(cfg)
        and installer_email == f"pf-child-installer@{management_project}.iam.gserviceaccount.com",
        "invalid management or installer identity",
    )


def standing_grants(cfg):
    """What the machines need from platform-access. The runner waits for it, never creates it."""
    slug, host = TARGETS[environment(cfg)], project_ids(cfg)[0]
    return [
        {
            "apiVersion": "iam.cnrm.cloud.google.com/v1beta1",
            "kind": "IAMPolicyMember",
            "metadata": {"namespace": ACCESS_NS, "name": f"{slug}-{name}"},
            "spec": {
                "resourceRef": {
                    "apiVersion": "resourcemanager.cnrm.cloud.google.com/v1beta1",
                    "kind": "Project",
                    "external": "projects/" + host,
                },
                "role": "roles/" + role,
                "member": f"serviceAccount:gke-{slug}-nodes@{host}.iam.gserviceaccount.com",
            },
        }
        for name, role in (
            ("node-runtime", "container.defaultNodeServiceAccount"),
            ("node-pull", "artifactregistry.reader"),
        )
    ]


def standing_network(cfg, env):
    """What the cluster needs from platform-network. The runner waits for it, never creates it.

    Only what must match the settings here is filled in: the project, the region, the public
    domain, its certificate and the subnet's ranges. platform-network decides everything else.
    """
    slug, ranges, host = TARGETS[environment(cfg)], env["ranges"], project_ids(cfg)[0]
    names = list(NETWORK.items())
    if public_domain(env):
        names += [(kind, "edge") for kind in PUBLIC_NETWORK]
    subnet = {
        "ipCidrRange": ranges["nodes"],
        "secondaryIpRange": [
            {"rangeName": name, "ipCidrRange": ranges[name]} for name in ("pods", "services")
        ],
    }
    rows = []
    for kind, name in names:
        # The two groups name their project in different places.
        compute = kind.startswith("Compute")
        notes = {ANNOTATION + "project-id": host} if compute else {}
        spec = {} if compute else {"projectRef": {"name": host}}
        if kind == "ComputeSubnetwork":
            spec = dict(subnet)
        if kind in ("ComputeSubnetwork", "ComputeRouter", "ComputeRouterNAT"):
            spec["region"] = env["region"]
        if kind == "CertificateManagerDNSAuthorization":
            spec["domain"] = public_domain(env)
        if kind == "CertificateManagerCertificate":
            # The runner compares this block as a whole, so it needs the line that never changes too.
            spec["managed"] = {
                "domains": ["*." + public_domain(env)],
                "dnsAuthorizationsRefs": [{"name": f"{slug}-{name}"}],
            }
        if kind == "CertificateManagerCertificateMapEntry":
            spec["hostname"] = "*." + public_domain(env)
        rows.append(
            {
                "apiVersion": ("compute" if compute else "certificatemanager")
                + ".cnrm.cloud.google.com/v1beta1",
                "kind": kind,
                "metadata": {"namespace": NS, "name": f"{slug}-{name}", "annotations": notes},
                "spec": spec,
            }
        )
    return rows


def batches(cfg, env, installer_email, management_project):
    validate_bootstrap(cfg, env, installer_email, management_project)
    host, *projects = project_ids(cfg)
    slug = TARGETS[environment(cfg)]
    region, zone, ranges = env["region"], env["zone"], env["ranges"]
    reserve = cfg.get("reserveOrdersOnly", False)
    ids = [host, *projects]
    domains = child_values(cfg)["approvedDomains"]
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
        services(
            host,
            shared
            + ["container", "servicenetworking"]
            # GKE enforces the client certificate check through networksecurity.
            + (["certificatemanager", "networksecurity"] if public_domain(env) else []),
        )
        + [api for project in billed[1:] for api in services(project, shared)],
    )
    node = f"gke-{slug}-nodes"
    yield (
        "machine-account",
        [
            host_object(
                "IAMServiceAccount",
                node,
                {"resourceID": node, "displayName": environment(cfg).capitalize() + " GKE nodes"},
            )
        ],
    )
    # The runner waits here for platform-network. Its firewall rule needs the account above,
    # and the attachments below need its shared network.
    attachments = [
        host_object(
            "ComputeSharedVPCServiceProject",
            f"{slug}-{domain['name']}",
            {"projectRef": {"name": domain["projectId"]}, "deletionPolicy": "ABANDON"},
        )
        for domain in ([] if reserve else domains)
    ]
    # Team grants stay here, because a group's address comes from private settings.
    access = []
    for domain in domains:
        if "groupEmail" not in domain:
            continue
        group = "group:" + domain["groupEmail"]
        # Existing pilot object names are part of the create-only writer's replay contract.
        key = slug if domain["name"] == "orders" else f"{slug}-{domain['name']}"
        access += [
            grant(host, f"{key}-group-discovery", group, "container.clusterViewer"),
            grant(domain["projectId"], f"{key}-group-metrics", group, "monitoring.viewer"),
        ]
    yield "domains", attachments + access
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
        "networkRef": {"name": f"{slug}-vpc"},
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
        dns = next(iter(cfg["groups"].values())).split("@")[1]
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
                # Google cannot switch a pool to Spot, so a Spot pool gets its own name.
                # It can then start before the old pool is removed.
                env["cluster"] + ("-spot" if env.get("spot") else "-pool"),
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
                        **({"spot": True} if env.get("spot") else {}),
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
    cli.add_argument("--environment", type=Path, help="default: the file of the settings' environment")
    args = cli.parse_args()
    settings = load(args.settings)
    validate(settings)
    target = load(args.environment or HERE / (TARGETS[environment(settings)] + ".json"))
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
