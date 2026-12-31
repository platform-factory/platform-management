"""Check that the other repositories know every environment declared here. Reads files only, no cloud calls.

  python3 scripts/check_repositories.py FOLDER

FOLDER holds checkouts of platform-config, platform-domains, platform-network and platform-access, side by
side. Run it before you request a cluster: the installer finds most of the same mistakes, but some of them
only after Google has started to charge. It runs scripts/check.py from two of them, so use checkouts you trust.
"""

import importlib.util
from pathlib import Path
import sys

import yaml

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps/files"))
try:
    import plan  # noqa: E402
    import runner  # noqa: E402
except ValueError as error:  # plan.py reads the declarations as soon as it is loaded.
    sys.exit(f"apps/files: {error}")


def read(path):
    return yaml.safe_load(path.read_text())


def rules(repository):
    """Load a repository's own scripts/check.py."""
    spec = importlib.util.spec_from_file_location(repository.name.replace("-", "_"), repository / "scripts/check.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def written(repository, folder):
    """Return every object in one folder as {(kind, name): object}."""
    docs = [doc for path in (repository / folder).glob("*.yaml") for doc in yaml.safe_load_all(path.read_text())]
    return {(doc["kind"], doc["metadata"]["name"]): doc for doc in docs}


def refused(check, *args):
    """Run one of the installer's own checks. Return what it says is wrong, or nothing."""
    try:
        check(*args)
    except ValueError as error:
        return [str(error)]
    except KeyError as error:
        return [f"a declaration has no {error}"]
    return []


def connection(link, environments, network):
    """The private way for logs and metrics to reach one environment. platform-config and platform-network both describe it."""
    folder = {name: row["folder"] for name, row in environments.items()}
    wrong = []
    if folder.get(link["receiver"]) != network.RECEIVER:
        wrong.append(f"platform-config sends to {link['receiver']}, but platform-network lets others into {network.RECEIVER}")
    if sorted(folder.get(name, name) for name in link["senders"]) != sorted(network.SENDERS):
        wrong.append(f"platform-config lets {sorted(link['senders'])} send, but platform-network lets in {sorted(network.SENDERS)}")
    # A sender's file comes last, so it may not be there yet.
    rows = [(folder.get(name), "ComputeAddress", "shared", "address", sender["address"], "location") for name, sender in link["senders"].items()]
    rows.append((folder.get(link["receiver"]), "ComputeSubnetwork", "connection", "ipCidrRange", link["range"], "region"))
    for place, kind, name, line, want, region in rows:
        spec = written(network.ROOT, place).get((kind, f"{place}-{name}"), {}).get("spec")
        if spec and (spec[line], spec[region]) != (want, link["region"]):
            wrong.append(f"platform-config connects {place} through {want} in {link['region']}, "
                         f"but platform-network has {spec[line]} in {spec[region]}")
    return wrong


def problems(checkouts):
    config, domains = checkouts / "platform-config/fleet/dev", checkouts / "platform-domains"
    values, catalog = read(config / "values.yaml"), read(domains / "catalog.yaml")
    network, access = rules(checkouts / "platform-network"), rules(checkouts / "platform-access")
    wrong = [f"platform-network: {line}" for line in network.problems(network.ROOT)]
    wrong += [f"platform-access: {line}" for line in access.problems(access.ROOT)]
    if wrong:
        return wrong  # The rest reads these files, so they must be right first.

    teams = [read(path) for path in sorted((domains / "domains").glob("*/domain.yaml"))]
    pulls = written(access.ROOT, "images")
    lists = {"platform-config": values["environments"], "platform-domains": catalog["environments"]}
    lists |= {f"platform-domains, domain {team['name']}": team["environments"] for team in teams}
    wrong += [f"{place} lists {name}, which has no file in apps/files"
              for place, names in lists.items() for name in names if name not in plan.TARGETS]
    if sorted(network.MANAGEMENT) != sorted(plan.MANAGEMENT_RANGES):
        wrong.append("platform-network has other ranges for the management cluster")
    if "connection" in values and hasattr(network, "RECEIVER"):  # Either may not have the connection yet.
        wrong += connection(values["connection"], values["environments"], network)
    if network.PREFIX != access.PREFIX:
        wrong.append("platform-network and platform-access use different project prefixes")
    _, project, _, location, _, images = access.REGISTRY.split("/")
    if values["workloadRegistry"] != (registry := f"{location}-docker.pkg.dev/{project}/{images}"):
        wrong.append(f"platform-config downloads images from {values['workloadRegistry']}, "
                     f"but platform-access lets the machines into {registry}")

    for name, folder in plan.TARGETS.items():
        def differs(repository, problem):
            wrong.append(f"{name}: {repository} {problem}")

        env = plan.load(plan.HERE / (folder + ".json"))
        if values["environments"].get(name) != (want := {"folder": folder, "production": env["production"]}):
            differs("platform-config", f"should have {want} under environments in fleet/dev/values.yaml")
        own = config / f"values-{name}.yaml"
        if name != "development" and (not own.is_file() or read(own).get("releaseEnvironment") != name):
            differs("platform-config", f"needs fleet/dev/{own.name} with releaseEnvironment: {name}")

        given = (read(own).get("allowances") or {}) if own.is_file() else {}
        for service in (env.get("buckets") or {}).get("services", []):
            domain, _, short = service.partition("/")
            if not (given.get(domain) or {}).get(short, {}).get("bucket"):
                differs("platform-config", f"does not let {service} reach a bucket: see allowances in fleet/dev/{own.name}")

        approved = [team for team in teams if name in team["environments"]]
        if name not in catalog["environments"]:
            differs("platform-domains", "does not have it under environments in catalog.yaml")
        if not approved:
            differs("platform-domains", "lets no domain run there")
            continue  # The names of the projects below come from the domains.

        # The same questions the installer asks, as if this environment were requested now.
        snapshot = {"gitOwner": catalog["organization"], "revision": "1" * 40, "domains": approved, "bindings": []}
        cfg = {"environment": name, "projectPrefix": network.PREFIX, "registry": snapshot}
        request = env | {"enabled": True, "bootstrap": True, "domainRevision": snapshot["revision"],
                         "registryDigest": plan.registry_digest(snapshot)}
        if stops := refused(plan.approved, request, snapshot):
            wrong += [f"{name}: {line}" for line in stops]
            continue
        wrong += [f"{name}: {project} is longer than the 30 characters Google allows"
                  for project in plan.project_ids(cfg) if len(project) > 30]

        if network.ENVIRONMENTS.get(folder) != env["ranges"]["master"]:
            differs("platform-network", f"should have {folder}: {env['ranges']['master']} in scripts/check.py")
        if folder in network.PUBLIC and not env["production"]:
            differs("platform-network", "allows a public address, but it is not marked as production here")
        if sorted(access.ENVIRONMENTS.get(folder, [])) != sorted(team["name"] for team in approved):
            differs("platform-access", f"should list the domains {[team['name'] for team in approved]} in scripts/check.py")
        if ("IAMPolicyMember", f"{folder}-image-pull") not in pulls:
            differs("platform-access", f"has no {folder}-image-pull in images, so the machines cannot download services")

        found = written(network.ROOT, folder) | written(access.ROOT, folder)
        for row in plan.standing_network(cfg, env) + plan.standing_grants(cfg):
            wrong += [f"{name}: {line}" for line in refused(
                runner.standing, [row], lambda row: found.get((row["kind"], row["metadata"]["name"])))]
        domain = plan.public_domain(env)
        if not domain and ("ComputeAddress", folder + "-edge") in found:
            differs("platform-network", "has a public address, which costs money, but there is no publicDomain here")
        certificate = found.get(("CertificateManagerCertificate", folder + "-edge"))
        if domain and certificate and certificate["spec"]["managed"]["domains"] != ["*." + domain]:
            differs("platform-network", f"has a certificate for another domain than {domain}")
    return wrong


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    found = problems(Path(sys.argv[1]).resolve())
    print("\n".join(found) or f"All five repositories agree on {', '.join(plan.TARGETS)}.")
    sys.exit(bool(found))
