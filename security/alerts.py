"""Compile mandatory and optional Prometheus rules from verified registrations."""

import argparse
import json
import re
from pathlib import Path

from custody import missing_signals
from routing import _name

AUDIT_STREAMS = ("security", "authentication", "audit")


def rules(bindings, environment, extensions=None):
    """Bindings are G01 resolver outputs. Only extensions are workload-authored."""
    env = _name(environment)
    extras = dict(extensions or {})
    seen = set()
    owners = {}
    revisions = set()
    baseline, additions = [], []

    def missing(receipt):
        return (
            f"(time() - {receipt} >= 300) or ({receipt} > time()) or absent({receipt})"
        )

    def alert(name, expr, kind, **labels):
        return {
            "alert": name,
            "expr": expr,
            "for": "2m",
            "labels": dict(environment=env, category=kind, **labels),
        }

    for row in sorted(bindings, key=lambda x: (x["domain"], x["name"])):
        domain, workload = _name(row["domain"]), _name(row["name"])
        owner = _name(row["ownerGroup"])
        revisions.add(row["registryRevision"])
        if (
            environment not in row["environments"]
            or workload in seen
            or len(revisions) != 1
            or owners.setdefault(domain, owner) != owner
        ):
            raise ValueError("inconsistent registration")
        seen.add(workload)
        selector = f'environment="{env}",domain="{domain}",workload="{workload}"'
        labels = {"domain": domain, "workload": workload, "owner": owner}
        baseline += [
            alert(
                "PFWorkloadUnavailable",
                f"(pf_workload_healthy{{{selector}}} == 0) or absent(pf_workload_healthy{{{selector}}})",
                "app",
                **labels,
            ),
            alert(
                "PFReleaseMismatch",
                f"pf_release_mismatch{{{selector}}} > 0",
                "security",
                **labels,
            ),
        ]
        if row["profile"] == "http":
            baseline.append(
                alert(
                    "PFHttpErrors",
                    "sum(increase(http_server_request_duration_seconds_count{"
                    f'deployment_environment_name="{env}",k8s_namespace_name="{domain}",'
                    f'service_name="{workload}",http_response_status_code=~"5.."}}[5m])) >= 5',
                    "app",
                    **labels,
                )
            )
        for signal, counter in (
            ("metrics", "metric_points"),
            ("logs", "log_records"),
            ("traces", "spans"),
        ):
            receipt = f'pf_signal_receipt_seconds{{{selector},signal="{signal}"}}'
            baseline.append(
                alert(
                    "PFSignalMissing",
                    missing(receipt),
                    "infrastructure",
                    signal=signal,
                    **labels,
                )
            )
            baseline.append(
                alert(
                    "PFExporterFailure",
                    f"sum(increase(otelcol_exporter_send_failed_{counter}_total{{{selector}}}[5m])) > 0",
                    "infrastructure",
                    signal=signal,
                    **labels,
                )
            )
        # The workload extension cannot set labels, change a baseline or select a foreign series.
        extension = extras.pop(domain + "/" + workload, [])
        if not isinstance(extension, list):
            raise TypeError("invalid extension")
        names = set()
        for rule in extension:
            if (
                set(rule) != {"name", "metric", "above"}
                or not re.fullmatch(r"[A-Z][A-Za-z0-9]{0,50}", rule["name"])
                or rule["name"] in names
                or not re.fullmatch(r"app_[a-z0-9_]{1,60}", rule["metric"])
                or type(rule["above"]) is not int
                or not 0 <= rule["above"] <= 10**9
            ):
                raise ValueError("invalid application threshold")
            names.add(rule["name"])
            additions.append(
                alert(
                    "Domain" + rule["name"],
                    f"{rule['metric']}{{{selector}}} > {rule['above']}",
                    "app",
                    **labels,
                )
            )
    if extras:
        raise ValueError("extension for unregistered workload")
    selector = f'environment="{env}"'
    for stream in AUDIT_STREAMS:
        heartbeat = f'pf_audit_receipt_seconds{{{selector},stream="{stream}"}}'
        baseline.append(
            alert(
                "PFAuditDeliveryLoss", missing(heartbeat), "audit-loss", stream=stream
            )
        )
    baseline += [
        alert(
            "PFAuditDeliveryFailure",
            f"sum(increase(pf_audit_delivery_errors_total{{{selector}}}[5m])) > 0",
            "audit-loss",
        ),
        alert(
            "PFPrivilegeExpansion",
            f"increase(pf_unexpected_grants_total{{{selector}}}[5m]) > 0",
            "security",
        ),
        alert(
            "PFControllerUnavailable",
            f"(pf_controllers_ready{{{selector}}} == 0) or absent(pf_controllers_ready{{{selector}}})",
            "infrastructure",
        ),
    ]
    groups = [{"name": f"platform-{env}", "rules": baseline}]
    if additions:
        groups.append({"name": f"extensions-{env}", "rules": additions})
    return {"groups": groups}


def check_receipts(router, bindings, receipts, at, interval, check_id):
    """Independent receiver observations. Reuse the check ID throughout an incident."""
    expected = set(AUDIT_STREAMS)
    for row in bindings:
        prefix = f"{_name(row['domain'])}/{_name(row['name'])}"
        expected.update(prefix + "/" + key for key in ("logs", "traces", "metrics"))
    missing = missing_signals(expected, receipts, at, interval)
    for key in missing:
        router.fire(
            "audit-loss" if key in AUDIT_STREAMS else "infrastructure",
            f"{check_id}/{key}",
            None,
            at,
        )
    return missing


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bindings", type=Path)
    parser.add_argument("environment")
    parser.add_argument("--extensions", type=Path)
    args = parser.parse_args()
    print(
        json.dumps(
            rules(
                json.loads(args.bindings.read_text()),
                args.environment,
                json.loads(args.extensions.read_text()) if args.extensions else {},
            ),
            indent=2,
        )
    )
