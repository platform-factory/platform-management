"""Read-only first-install checks using an administrator's existing gcloud access."""

import argparse
from datetime import datetime, timezone, timedelta
import json
from pathlib import Path
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps/files"))
import plan  # noqa: E402


def read(*args):
    return json.loads(subprocess.check_output(
        ["gcloud", *args, "--quiet", "--format=json"], text=True, timeout=60
    ))


def granted(policy, member, role):
    return any(b["role"] == "roles/" + role and not b.get("condition")
               and member in b["members"] for b in policy.get("bindings", []))


def verify(cfg, management, limit, query=read):
    plan.validate(cfg)
    plan.check(management == cfg["projectPrefix"] + "-mgmt", "unexpected management project")
    account = cfg["billingAccount"]
    folder = cfg["folderId"]
    member = "serviceAccount:pf-management-kcc@" + management + ".iam.gserviceaccount.com"
    plan.check(not cfg.get("reserveOrdersOnly"), "full domain requires billing")
    cutoff = datetime.fromisoformat(cfg["installerExpiresAt"])
    plan.check(cutoff > datetime.now(timezone.utc) + timedelta(minutes=85), "short installer window")
    plan.check(query("billing", "accounts", "describe", account).get("open") is True,
               "closed billing account")
    management_bill = query("billing", "projects", "describe", management)
    plan.check(management_bill.get("billingEnabled") is True and
               management_bill.get("billingAccountName") == "billingAccounts/" + account,
               "unexpected management billing account")
    policy = query("billing", "accounts", "get-iam-policy", account)
    plan.check(granted(policy, member, "billing.user"), "missing direct billing grant")
    live = query("resource-manager", "folders", "describe", folder)
    plan.check(live.get("lifecycleState") == "ACTIVE" and live.get("name") == "folders/" + folder,
               "folder unavailable")
    policy = query("resource-manager", "folders", "get-iam-policy", folder)
    for role in ("compute.xpnAdmin", "resourcemanager.projectCreator"):
        plan.check(granted(policy, member, role), "missing direct folder grant " + role)
    visible = {p["projectId"] for p in query("projects", "list")}
    plan.check(not visible.intersection(plan.project_ids(cfg)), "target already visible")
    linked = query("billing", "projects", "list", "--billing-account=" + account)
    used = sum(p.get("billingEnabled") is True for p in linked)
    if limit is not None:
        plan.check(used + len(plan.project_ids(cfg)) <= limit, "insufficient billing slots for host and domains")
    return used


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("settings", type=Path)
    cli.add_argument("management")
    cli.add_argument("--linked-project-limit", type=int,
                     help="independently verified maximum for this billing account")
    args = cli.parse_args()
    try:
        config = plan.load(args.settings)
        count = verify(config, args.management, args.linked_project_limit)
    except (ValueError, OSError, TypeError, KeyError, subprocess.SubprocessError) as exc:
        sys.exit(f"Preflight stopped: {exc}")
    print(f"Open account, {count} active links, {len(plan.project_ids(config))} additional links needed. Direct grants present.")
    print("Project visibility cannot establish global availability or reserve quota.")
    if args.linked_project_limit is None:
        print("UNKNOWN billing link ceiling. Verify independently before claiming capacity.")
        sys.exit(3)
