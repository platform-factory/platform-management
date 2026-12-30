"""Apply only new, platform-owned KCC objects. KCC reconciles the cloud resources."""

import hashlib
import json
import os
import ssl
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from plan import (
    ACCESS_NS,
    HERE,
    TARGETS,
    batches,
    check,
    environment,
    load,
    plural,
    standing_grants,
    standing_network,
)

SA = Path("/var/run/secrets/kubernetes.io/serviceaccount")
FINGERPRINT = "platform.thecloudgeek.io/request-sha256"


def settings():
    name = os.environ["TARGET_ENVIRONMENT"]
    check(name in TARGETS, "unsupported live workload environment")
    cfg = load("/settings/settings.json")
    env = load(HERE / (TARGETS[name] + ".json"))
    check(environment(cfg) == name == env["environment"], "job target mismatch")
    check(
        cfg.get("registry", {}).get("gitOwner") == os.environ.get("GIT_OWNER")
        and os.environ.get("GIT_OWNER"),
        "management and fleet owners differ",
    )
    return cfg, env


def call(obj, create=False):
    kind = plural(obj["kind"])
    space = obj["metadata"]["namespace"]
    url = f"https://kubernetes.default.svc/apis/{obj['apiVersion']}/namespaces/{space}/{kind}"
    payload = json.dumps(obj).encode() if create else None
    if not create:
        url += "/" + obj["metadata"]["name"]
    req = Request(
        url,
        data=payload,
        headers={
            "Content-Type": "application/json",
            "Authorization": "Bearer " + (SA / "token").read_text().strip(),
        },
    )
    try:
        with urlopen(
            req, context=ssl.create_default_context(cafile=str(SA / "ca.crt")), timeout=25
        ) as resp:
            return json.load(resp)
    except HTTPError as exc:
        if exc.code == 404 and not create:
            return None
        raise RuntimeError(
            f"Kubernetes API returned {exc.code} for {kind}/{obj['metadata']['name']}"
        ) from None


def ready(obj):
    status = obj.get("status", {})
    return (
        not obj["metadata"].get("deletionTimestamp")
        and status.get("observedGeneration") == obj["metadata"].get("generation", 1)
        and any(
            c.get("type") == "Ready" and c.get("status") == "True"
            for c in status.get("conditions", [])
        )
    )


def reason(obj):
    """Say why an object is not Ready."""
    conditions = obj.get("status", {}).get("conditions", [])
    return next((c.get("reason", "Waiting") for c in conditions if c.get("type") == "Ready"), "Waiting")


def inspect_request(row, api):
    # Hash the original request, before adding its marker, on both passes.
    row = json.loads(json.dumps(row))
    fp = hashlib.sha256(json.dumps(row, sort_keys=True).encode()).hexdigest()
    row["metadata"]["annotations"][FINGERPRINT] = fp
    key = row["kind"] + "/" + row["metadata"]["name"]
    seen = api(row)
    if seen is not None:
        check(not seen["metadata"].get("deletionTimestamp"), key + " is deleting")
        check(
            seen["metadata"].get("annotations", {}).get(FINGERPRINT) == fp,
            f"{key} differs or has another owner. Inspect it before continuing.",
        )
    return key, row, seen is None


def preflight(steps, api):
    # A conflicting cluster in a later batch must block even the first IAM grant.
    keys = set()
    for _, rows in steps:
        for row in rows:
            key, _, _ = inspect_request(row, api)
            check(key not in keys, f"Duplicate request for {key}")
            keys.add(key)


def reconcile(rows, deadline, api=call):
    waiting = {}
    for row in rows:
        key, row, missing = inspect_request(row, api)
        if missing:
            api(row, create=True)
        waiting[key] = row
    while waiting:
        check(time.monotonic() < deadline, "readiness timeout: " + ",".join(waiting))
        reasons = {}
        for key, row in list(waiting.items()):
            seen = api(row)
            check(
                seen is not None and not seen["metadata"].get("deletionTimestamp"),
                key + " missing or deleting",
            )
            check(
                seen["metadata"].get("annotations", {}).get(FINGERPRINT)
                == row["metadata"]["annotations"][FINGERPRINT],
                f"{key} changed during reconciliation",
            )
            if ready(seen):
                del waiting[key]
            else:
                reasons[key] = reason(seen)
        if waiting:
            print("Waiting", reasons)
            time.sleep(15)


def standing(rows, api):
    """Return the objects from other repositories that are not Ready, and why. Stop if one is missing or wrong."""
    waiting = {}
    for row in rows:
        key = row["kind"] + "/" + row["metadata"]["name"]
        grant = row["metadata"]["namespace"] == ACCESS_NS
        repository = "platform-access" if grant else "platform-network"
        seen = api(row)
        check(
            seen is not None and not seen["metadata"].get("deletionTimestamp"),
            f"{key} is missing or deleting. Merge and sync it in {repository} first. If Argo CD has no "
            "application for it yet, set bootstrap to false and sync management-root once.",
        )
        spec, notes = seen.get("spec", {}), seen["metadata"].get("annotations", {})
        if not grant:
            # Config Connector adds fields to the network, so look only at those that must match.
            # A grant must match in full, because an extra field could limit it.
            spec = {field: spec.get(field) for field in row["spec"]}
        check(
            spec == row["spec"] and row["metadata"].get("annotations", {}).items() <= notes.items(),
            f"{key} in {repository} does not match this environment's settings.",
        )
        if not ready(seen):
            waiting[key] = reason(seen)
    return waiting


def main():
    cfg, env = settings()
    steps = list(batches(cfg, env, os.environ["INSTALLER_EMAIL"], os.environ["MANAGEMENT_PROJECT"]))
    others = standing_network(cfg, env) + standing_grants(cfg)
    deadline = time.monotonic() + 3300
    # They cannot be Ready before their project exists, so at first only look for them.
    standing(others, call)
    preflight(steps, call)
    for name, rows in steps:
        # By now the project, its APIs and the machines' account exist, so these can turn Ready.
        while name == "domains" and (waiting := standing(others, call)):
            check(time.monotonic() < deadline, "readiness timeout: " + ",".join(waiting))
            print("Waiting for platform-network and platform-access", waiting)
            time.sleep(15)
        print(f"{name}: {len(rows)} resources")
        reconcile(rows, deadline, api=call)
    print("Environment and installer grant ready.")


if __name__ == "__main__":
    main()
