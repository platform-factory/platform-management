"""Reconcile one approved repository grant from the management node identity."""

import argparse
import json
from pathlib import Path
import re
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps/files"))
import plan
import runner


def run(*args):
    return subprocess.check_output(args, text=True, timeout=60)


def allowed(policy, member):
    return any(b["role"] == "roles/artifactregistry.reader" and not b.get("condition")
               and member in b["members"] for b in policy.get("bindings", []))


def reconcile(cfg, context, registry, apply=False, wait=0, command=run):
    plan.validate(cfg)
    plan.check(re.fullmatch(r"[a-z][a-z0-9-]{4,28}[a-z0-9]", registry), "invalid registry project")
    slug = plan.TARGETS[plan.environment(cfg)]
    plan.check(slug != "prod", "production supports planning only")
    host = plan.project_ids(cfg)[0]
    mgmt = cfg["projectPrefix"] + "-mgmt"
    plan.check(context == f"gke_{mgmt}_us-central1-a_pf-management", "wrong context")
    endpoint = command("gcloud", "container", "clusters", "describe", "pf-management",
                       "--zone=us-central1-a", "--project=" + mgmt,
                       "--format=value(controlPlaneEndpointsConfig.dnsEndpointConfig.endpoint)").strip()
    plan.check(re.fullmatch(r"[a-z0-9.-]+[.]gke[.]goog", endpoint), "unexpected endpoint")
    k = ["kubectl", "--context=" + context]
    actual = command(*k, "config", "view", "--minify", "-o", "jsonpath={.clusters[0].cluster.server}")
    plan.check(actual == "https://" + endpoint, "management endpoint mismatch")
    account = f"gke-{slug}-nodes"
    email = f"{account}@{host}.iam.gserviceaccount.com"
    member = "serviceAccount:" + email
    deadline = time.monotonic() + wait
    while True:
        plan.validate(cfg)
        raw = command(*k, "-n", "environments", "get", "iamserviceaccounts.iam.cnrm.cloud.google.com",
                      account, "--ignore-not-found", "-o", "json")
        if raw:
            obj = json.loads(raw)
            meta = obj["metadata"]
            plan.check(obj["kind"] == "IAMServiceAccount" and meta["name"] == account
                       and meta["namespace"] == "environments" and not meta.get("deletionTimestamp")
                       and meta["annotations"][plan.ANNOTATION+"project-id"] == host
                       and meta["labels"]["app.kubernetes.io/managed-by"] == "platform-management"
                       and obj["spec"]["resourceID"] == account, "wrong node owner")
            if runner.ready(obj):
                plan.check(obj["status"]["email"] == email, "node identity mismatch")
                break
        plan.check(time.monotonic() < deadline, "node account unavailable")
        time.sleep(15)
    cloud = json.loads(command("gcloud", "iam", "service-accounts", "describe", email,
                               "--project=" + host, "--format=json"))
    plan.check(cloud["email"] == email and cloud["projectId"] == host and not cloud.get("disabled"),
               "node unavailable in IAM")
    repo = ["gcloud", "artifacts", "repositories"]
    target = ["workloads", "--location=us-central1", "--project=" + registry]

    def present():
        return allowed(json.loads(command(*repo, "get-iam-policy", *target, "--format=json")), member)

    if present():
        return "unchanged"
    if not apply:
        return "missing"
    plan.validate(cfg)
    command(*repo, "add-iam-policy-binding", *target, "--member=" + member,
            "--role=roles/artifactregistry.reader", "--condition=None", "--quiet", "--format=none")
    plan.check(present(), "missing reader after update")
    return "added"


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("settings", type=Path)
    cli.add_argument("context")
    cli.add_argument("registry_project")
    cli.add_argument("--wait-seconds", type=int, default=0)
    cli.add_argument("--apply", action="store_true")
    args = cli.parse_args()
    plan.check(0 <= args.wait_seconds <= 3600, "invalid wait")
    print(reconcile(plan.load(args.settings), args.context, args.registry_project,
                    args.apply, args.wait_seconds))
