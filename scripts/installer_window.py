"""Inspect a local workload installer cutoff. Never contacts a cluster or changes access."""

import argparse
from datetime import datetime, timedelta, timezone
from pathlib import Path
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps/files"))
import plan  # noqa: E402


def read_settings(path):
    cfg = plan.load(path)
    plan.validate(cfg, active=False)
    cfg.setdefault("reserveOrdersOnly", False)
    cfg.setdefault("environment", "development")
    return cfg


def main(argv=None, now=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("management_context")
    parser.add_argument("settings", type=Path)
    parser.add_argument(
        "--previous", type=Path, help="previously approved private settings"
    )
    args = parser.parse_args(argv)
    now = now or datetime.now(timezone.utc)
    try:
        # Only read kubeconfig names. Do not invoke a credential plugin or a server.
        context = args.management_context
        result = subprocess.run(
            ["kubectl", "config", "get-contexts", "-o", "name", "--", context],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if not context or result.returncode or result.stdout.splitlines() != [context]:
            print("Management context missing from local kubeconfig.", file=sys.stderr)
            return 2
        cfg = read_settings(args.settings)
        previous = read_settings(args.previous) if args.previous else None
        cutoff = datetime.fromisoformat(cfg["installerExpiresAt"])
        active = now < cutoff
        if active:
            plan.validate(cfg, now=now)
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
        print(
            "Check kubeconfig, settings format and the six-hour maximum.",
            file=sys.stderr,
        )
        return 2

    state = "ACTIVE" if active else "EXPIRED"
    print(
        f"{state} {cfg['environment']} cutoff {cfg['installerExpiresAt']}. Live IAM and target unverified."
    )
    if previous:
        changed = {key for key in cfg if cfg[key] != previous[key]}
        if changed - {"installerExpiresAt"}:
            print(
                "STOP: changes beyond expiry require separate review.", file=sys.stderr
            )
            return 2
        if changed:
            print(
                "Changed cutoff creates a distinct grant on reconciliation. Review first."
            )
    if active and cutoff - now < timedelta(minutes=85):
        print(
            "Under 85 minutes remain. Check progress against both job deadlines before retrying."
        )
    return 0 if active else 1


if __name__ == "__main__":
    sys.exit(main())
