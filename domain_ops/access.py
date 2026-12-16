"""Domain authorizations and durable revocation. Keep repository roles out of runtime."""

import hashlib
import json
import re
import sqlite3
import uuid
from contextlib import closing
from copy import deepcopy
from pathlib import Path

from security.custody import encode, record, utc

ACTIONS = {
    "observe",
    "restart",
    "scale",
    "rollback",
    "execute",
    "read",
    "seal",
    "rotate",
    "retire",
}
SLUG = re.compile("[a-z][a-z0-9]*(-[a-z0-9]+)*")


def workload_scope(domain, workload):
    """Keep the broker and sealer within the same namespaces as fleet admission."""
    return (
        all(
            isinstance(v, str) and len(v) <= 40 and SLUG.fullmatch(v)
            for v in (domain, workload)
        )
        and not domain.startswith(
            ("platform-", "kube-", "gke-", "cnrm-", "istio-", "kgateway-")
        )
        and domain
        not in {
            "argocd",
            "environments",
            "observability",
            "default",
            "monitoring",
            "cert-manager",
            "edge",
            "gateways",
            "configconnector-operator-system",
            "kyverno",
        }
    )


def require(condition, reason):
    if not condition:
        raise PermissionError(reason)


def distinct(pairs):
    if len(dict(pairs)) != len(pairs):
        raise ValueError("duplicate policy field")
    return dict(pairs)


def load(path, digest):
    raw = Path(path).read_bytes()
    require(hashlib.sha256(raw).hexdigest() == digest, "wrong_policy_pin")
    policy = json.loads(raw, object_pairs_hook=distinct)
    require(
        set(policy)
        == {"version", "identityEvidenceOwner", "targets", "directoryMaxAgeSeconds"}
        and policy["version"] == "platform-factory/operations/v1"
        and SLUG.fullmatch(policy["identityEvidenceOwner"])
        and type(policy["directoryMaxAgeSeconds"]) is int
        and policy["directoryMaxAgeSeconds"] > 0
        and isinstance(policy["targets"], list),
        "invalid_operations_policy",
    )
    seen = set()
    for row in policy["targets"]:
        require(
            set(row)
            == {
                "environment",
                "domain",
                "ownerGroup",
                "runtimeGroup",
                "approvalGroup",
                "actions",
                "maxElevationSeconds",
                "minReplicas",
                "maxReplicas",
                "standingReads",
            }
            and all(
                SLUG.fullmatch(row[k])
                for k in (
                    "environment",
                    "domain",
                    "ownerGroup",
                    "runtimeGroup",
                    "approvalGroup",
                )
            )
            and isinstance(row["actions"], list)
            and set(row["actions"]) <= ACTIONS
            and len(row["actions"]) == len(set(row["actions"]))
            and row["approvalGroup"] != row["runtimeGroup"]
            and type(row["standingReads"]) is bool
            and all(
                type(row[k]) is int and row[k] > 0
                for k in ("maxElevationSeconds", "minReplicas", "maxReplicas")
            )
            and row["minReplicas"] <= row["maxReplicas"],
            "invalid_target",
        )
        target = (row["environment"], row["domain"])
        require(target not in seen, "ambiguous_target")
        seen.add(target)
    return policy


class Access:
    """The broker injects clock, policy, verified bindings, audit sink and an IdP reader."""

    def __init__(
        self, policy, registrations, environment, directory, vault, state, clock
    ):
        self.environment = environment
        self.rows = {}
        for binding in registrations:
            if environment not in binding["environments"]:
                continue
            key = (binding["domain"], binding["name"])
            require(workload_scope(*key), "invalid_workload_scope")
            require(key not in self.rows, "ambiguous_workload")
            self.rows[key] = deepcopy(binding)
        self.policy = deepcopy(policy)
        self.digest = "sha256:" + hashlib.sha256(encode(policy)).hexdigest()
        self.directory, self.vault, self.clock = directory, vault, clock
        self.state = Path(state)
        self.state.touch(mode=0o600, exist_ok=True)
        with closing(sqlite3.connect(self.state)) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS revoked (environment TEXT, domain TEXT, "
                "actor TEXT, at TEXT, PRIMARY KEY(environment,domain,actor))"
            )

    def audit(self, actor, domain, workload, action, outcome, **refs):
        """Fail closed on audit failure. Never include free text or operation payloads."""
        return self.vault.append(
            record(
                "access",
                uuid.uuid4().hex,
                self.clock(),
                actor,
                f"{domain}/{workload}/{action}",
                outcome,
                domain=domain,
                environment=self.environment,
                workload=workload,
                policyDigest=self.digest,
                **refs,
            )
        )

    def revoke(self, domain, actor, operator):
        """Identity administrator adapter only. Revoke before attempting external cleanup."""
        with closing(sqlite3.connect(self.state)) as db, db:
            db.execute(
                "INSERT OR IGNORE INTO revoked VALUES(?,?,?,?)",
                (self.environment, domain, actor, self.clock()),
            )
        return self.audit(
            operator, domain, "domain", "revoke", "blocked", requestId=actor
        )

    def member(self, domain, actor, group, snapshot):
        with closing(sqlite3.connect(self.state)) as db:
            if db.execute(
                "SELECT 1 FROM revoked WHERE environment=? AND domain=? AND actor=?",
                (self.environment, domain, actor),
            ).fetchone():
                return False
        members = snapshot["groups"].get(group, [])
        return isinstance(members, list) and actor in members

    def authorize(self, actor, domain, workload, action):
        """Use a fresh directory snapshot on each operation, even on an existing session."""
        try:
            require(action in ACTIONS, "gitops_required")
            binding = self.rows.get((domain, workload))
            require(binding is not None, "workload_unregistered")
            rules = [
                row
                for row in self.policy["targets"]
                if row["domain"] == domain
                and row["environment"] == self.environment
                and row["ownerGroup"] == binding["ownerGroup"]
            ]
            require(len(rules) == 1 and action in rules[0]["actions"], "disabled")
            rule = rules[0]
            try:
                snapshot = self.directory()
                age = (utc(self.clock()) - utc(snapshot["observedAt"])).total_seconds()
                member = self.member(domain, actor, rule["runtimeGroup"], snapshot)
            except Exception:  # noqa: BLE001 - exclude private provider details from audit
                raise PermissionError("directory_unavailable") from None
            require(0 <= age < self.policy["directoryMaxAgeSeconds"], "directory_stale")
            require(member, "membership_denied")
        except PermissionError as error:
            self.audit(
                actor,
                domain,
                workload,
                "access" if action not in ACTIONS else action,
                "denied",
                reason=str(error),
            )
            raise
        self.audit(
            actor,
            domain,
            workload,
            action,
            "membership_verified",
            ownerGroup=rule["ownerGroup"],
            repositoryId=binding["repositoryId"],
        )
        return rule, snapshot


def removal_plan(group, domain, cloud, role_binding):
    """Review-only revoke plan. Requires fresh project IAM and namespaced binding exports.

    Do not remove a shared group when only one person leaves. This is for
    retirement of that group's domain assignment after entitlement review.
    """
    require(
        role_binding["kind"] == "RoleBinding"
        and role_binding["metadata"]["name"] == "workload-observer"
        and role_binding["metadata"]["namespace"] == domain
        and role_binding["roleRef"]
        == {
            "kind": "Role",
            "name": "workload-observer",
            "apiGroup": "rbac.authorization.k8s.io",
        }
        and role_binding["subjects"]
        == [{"kind": "Group", "name": group, "apiGroup": "rbac.authorization.k8s.io"}],
        "unexpected_namespace_grant",
    )
    uid, version = (role_binding["metadata"][k] for k in ("uid", "resourceVersion"))
    require(uid and version and set(cloud) == {"host", "domain"}, "incomplete_snapshot")
    result = {
        "namespace": domain,
        "delete": {
            "kind": "RoleBinding",
            "name": "workload-observer",
            "preconditions": {"uid": uid, "resourceVersion": version},
        },
        "iam": [],
    }
    principal = "group:" + group
    for project, role in (
        ("host", "roles/container.clusterViewer"),
        ("domain", "roles/monitoring.viewer"),
    ):
        item = cloud[project]
        policy = item["policy"]
        require(item["projectId"] and policy["etag"], "missing_iam_precondition")
        matches = [
            b
            for b in policy["bindings"]
            if b["role"] == role and principal in b["members"]
        ]
        require(
            len(matches) == 1 and "condition" not in matches[0], "ambiguous_iam_grant"
        )
        updated = []
        for binding in policy["bindings"]:
            if binding is matches[0]:
                members = [v for v in binding["members"] if v != principal]
                if members:
                    updated.append(dict(binding, members=members))
            else:
                updated.append(binding)
        result["iam"].append(
            {"projectId": item["projectId"], "policy": dict(policy, bindings=updated)}
        )
    return result


def revocation_receipt(actor, environment, domain, requested_at, observed_at, checks):
    """Record only complete effective-access readbacks, including inherited grants."""
    elapsed = (utc(observed_at) - utc(requested_at)).total_seconds()
    require(
        elapsed >= 0
        and set(checks) == {"directory", "cloud", "kubernetes", "sessions"},
        "incomplete_revocation_readback",
    )
    for source, observation in checks.items():
        require(
            (observation["actor"], observation["environment"], observation["domain"])
            == (actor, environment, domain)
            and observation["effective"] is False
            and utc(requested_at) <= utc(observation["at"]) <= utc(observed_at),
            f"unverified_{source}",
        )
    return {
        "actor": actor,
        "environment": environment,
        "domain": domain,
        "requestedAt": requested_at,
        "verifiedAt": observed_at,
        "observedSeconds": int(elapsed),
        "checks": sorted(checks),
    }
