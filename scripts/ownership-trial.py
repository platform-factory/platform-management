"""Run from trusted companion clones. No cloud calls, kubeconfig or worker tokens."""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [
    str(ROOT / "apps/files"),
    str(ROOT.parent / "platform-domains"),
    str(ROOT.parent / "platform-config/fleet/tests"),
]
from check import registration, render, select
from plan import bind_owners, check
from registry.trial import sample

bindings = sample()
child = {
    "gitOwner": "example-enterprise",
    "environment": "development",
    "platformProjectId": "example-dev-platform",
    "approvedDomains": [
        {"name": b["domain"], "projectId": "example-dev-" + b["domain"], "ready": True}
        for b in bindings
    ],
}
proposed = bind_owners(child, bindings)
releases = [
    registration(b["name"], b["profile"], b["repositoryId"], b["domain"])
    for b in bindings
]
values = dict(proposed, releases=releases, controllerRevision="")
documents = render(values)
check(not select(documents, "RoleBinding"), "Unexpected grant")
check(
    {d["spec"]["source"]["repoURL"] for d in select(documents, "Application")}
    == {"https://github.com/" + b["repository"] for b in bindings},
    "Wrong source",
)
for key, value in (
    ("repositoryId", "123"),
    ("profile", "worker"),
    ("domain", "orders"),
):
    render(dict(values, releases=[dict(releases[1], **{key: value})]), invalid=True)
for bad in (
    {"ownerGroup": "new-group"},
    {"registryRevision": "b" * 40},
    {"environments": ["production"]},
):
    try:
        bind_owners(proposed, [bindings[0] | bad, bindings[1]])
    except ValueError:
        continue
    raise AssertionError(bad)
print(
    json.dumps(
        {
            "mode": "synthetic",
            "before": child,
            "after": proposed,
            "grants": 0,
            "denied": [
                "wrong repository",
                "wrong profile",
                "wrong domain",
                "new owner",
                "mixed revisions",
                "unauthorized environment",
            ],
        },
        indent=2,
    )
)
