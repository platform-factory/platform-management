"""Print a minimal review-only JSON patch. Never run a registration or installer job."""

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps/files"))
import plan  # noqa: E402


def migration(root, environment, cluster, old, new, owner, public=None):
    meta, spec = root["metadata"], root["spec"]
    source, status = spec["source"], root["status"]
    values = source["helm"]["valuesObject"]
    if not (
        environment in ("development", "staging", "production")
        and root["kind"] == "Application"
        and meta["name"] == "workload-root"
        and meta["namespace"] == "argocd"
        and cluster
        and meta["annotations"]["platform.thecloudgeek.io/cluster-id"] == cluster
        and spec["project"] == "default"
        and spec["destination"]
        == {"server": "https://kubernetes.default.svc", "namespace": "argocd"}
        and "sources" not in spec
        and "plugin" not in source
        and set(source["helm"]) <= {"valuesObject", "valueFiles"}
        and source["helm"].get("valueFiles", [])
        == ([] if environment == "development" else [f"values-{environment}.yaml"])
        and source["path"] == "fleet/dev"
        and isinstance(owner, str) and len(owner) <= 39
        and re.fullmatch("[a-z][a-z0-9]*(-[a-z0-9]+)*", owner)
        and values["gitOwner"] == owner
        and source["repoURL"] == f"https://github.com/{owner}/platform-config.git"
        and source["targetRevision"] == old
        and values["environment"] == environment
        and "releases" not in values
        and "automated" not in spec.get("syncPolicy", {})
        and status["health"]["status"] == "Healthy"
        and status["sync"]["status"] == "Synced"
        and status["sync"]["revision"] == old
        and root.get("operation") is None
        and (
            status.get("operationState") is None
            or status["operationState"].get("phase") == "Succeeded"
        )
        and meta.get("uid")
        and meta["resourceVersion"]
        and all(re.fullmatch("[a-f0-9]{40}", pin) and pin != "0" * 40 for pin in (old, new))
    ):
        raise ValueError("unexpected root, cluster, revision or health")
    routes = values.get("publicRoutes")
    if routes and routes["revision"] != old:
        raise ValueError("public routes follow a different revision")
    if bool(routes) != bool(public):
        raise ValueError("this helper cannot make a cluster public or private")
    return [
        {
            "op": "test",
            "path": "/metadata/resourceVersion",
            "value": meta["resourceVersion"],
        },
        {"op": "test", "path": "/metadata/uid", "value": meta["uid"]},
        {"op": "test", "path": "/status/sync/revision", "value": old},
        {"op": "replace", "path": "/spec/source/targetRevision", "value": new},
    ] + (
        [
            {
                "op": "replace",
                # The domain and trusted authorities come from Git, with the chart that reads them.
                "path": "/spec/source/helm/valuesObject/publicRoutes",
                "value": dict(public, revision=new),
            }
        ]
        if routes
        else []
    )


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("snapshot", type=argparse.FileType("r"))
    for name in ("environment", "cluster", "old", "new", "owner"):
        cli.add_argument(name)
    args = cli.parse_args()
    print(
        json.dumps(
            migration(
                json.load(args.snapshot),
                args.environment,
                args.cluster,
                args.old,
                args.new,
                args.owner,
                plan.public_routes(plan.load(plan.HERE / (plan.TARGETS[args.environment] + ".json"))),
            ),
            indent=2,
        )
    )
