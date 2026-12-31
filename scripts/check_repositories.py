"""Check that the other repositories know every environment declared here. Reads files only, no cloud calls.

  python3 scripts/check_repositories.py FOLDER

FOLDER holds checkouts of platform-config, platform-domains, platform-network and platform-access, side by
side. Run it before you request a cluster: the installer finds the same mistakes, but some of them only
after Google has started to charge. It runs scripts/check.py from two of them, so use checkouts you trust.
"""

import importlib.util
from pathlib import Path
import sys

import yaml

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps/files"))
import plan  # noqa: E402
import runner  # noqa: E402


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


def problems(checkouts):
    config, domains = checkouts / "platform-config/fleet/dev", checkouts / "platform-domains"
    values, catalog = read(config / "values.yaml"), read(domains / "catalog.yaml")
    network, access = rules(checkouts / "platform-network"), rules(checkouts / "platform-access")
    teams = [read(path) for path in sorted((domains / "domains").glob("*/domain.yaml"))]
    pulls = written(access.ROOT, "images")
    wrong = [f"platform-config lists {name}, which has no file in apps/files"
             for name in values["environments"] if name not in plan.TARGETS]
    if sorted(network.MANAGEMENT) != sorted(plan.MANAGEMENT_RANGES):
        wrong.append("platform-network has other ranges for the management cluster")
    if network.PREFIX != access.PREFIX:
        wrong.append("platform-network and platform-access use different project prefixes")

    for name, folder in plan.TARGETS.items():
        def differs(repository, problem):
            wrong.append(f"{name}: {repository} {problem}")

        env = plan.load(plan.HERE / (folder + ".json"))
        if values["environments"].get(name) != (want := {"folder": folder, "production": env["production"]}):
            differs("platform-config", f"should have {want} under environments in fleet/dev/values.yaml")
        own = config / f"values-{name}.yaml"
        if name != "development" and (not own.is_file() or read(own).get("releaseEnvironment") != name):
            differs("platform-config", f"needs fleet/dev/{own.name} with releaseEnvironment: {name}")

        approved = [team for team in teams if name in team["environments"]]
        if name not in catalog["environments"]:
            differs("platform-domains", "does not have it under environments in catalog.yaml")
        if not approved:
            differs("platform-domains", "lets no domain run there")
            continue  # The names of the projects below come from the domains.

        if network.ENVIRONMENTS.get(folder) != env["ranges"]["master"]:
            differs("platform-network", f"should have {folder}: {env['ranges']['master']} in scripts/check.py")
        if folder in network.PUBLIC and not env["production"]:
            differs("platform-network", "allows a public address, but it is not marked as production here")
        if sorted(access.ENVIRONMENTS.get(folder, [])) != sorted(team["name"] for team in approved):
            differs("platform-access", f"should list the domains {[team['name'] for team in approved]} in scripts/check.py")
        if ("IAMPolicyMember", f"{folder}-image-pull") not in pulls:
            differs("platform-access", f"has no {folder}-image-pull in images, so the machines cannot download services")

        # The rest is what the installer itself looks for, asked of the files instead of the cluster.
        cfg = {
            "environment": name,
            "projectPrefix": network.PREFIX,
            "registry": {"gitOwner": catalog["organization"], "revision": "1" * 40, "domains": approved, "bindings": []},
        }
        found = written(network.ROOT, folder) | written(access.ROOT, folder)
        for row in plan.standing_network(cfg, env) + plan.standing_grants(cfg):
            try:
                runner.standing([row], lambda row: found.get((row["kind"], row["metadata"]["name"])))
            except ValueError as error:
                wrong.append(f"{name}: {error}")
    return wrong


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    found = problems(Path(sys.argv[1]).resolve())
    print("\n".join(found) or f"All five repositories agree on {', '.join(plan.TARGETS)}.")
    sys.exit(bool(found))
