"""Durable, narrowly scoped operation intent. No Kubernetes or Git credentials."""

import hashlib
import json
import sqlite3
import uuid
from contextlib import closing
from copy import deepcopy
from threading import RLock

from security.custody import encode, utc

from .access import require


def scope_digest(data):
    return "sha256:" + hashlib.sha256(encode(data)).hexdigest()


class Operations:
    """A protected GitOps renderer consumes only the exact re-authorized desired objects.

    inventory returns the current approved selection and previously approved releases
    indexed by immutable ID. verify is an independent fresh E01 reader. It must return
    a decision over the proposed target including any changed render fingerprint.
    """

    def __init__(self, access, inventory, verify):
        self.access, self.inventory, self.verify = access, inventory, verify
        with closing(sqlite3.connect(access.state)) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS desired (scope TEXT PRIMARY KEY, "
                "head TEXT NOT NULL, action_state BLOB NOT NULL)"
            )

    def _render(self, actor, domain, workload, catalog, state):
        binding = self.access.rows[domain, workload]
        selected = state["selection"]
        require(selected in catalog["approved"], "unknown_release")
        candidate = deepcopy(catalog["approved"][selected])
        docs, request = candidate["manifests"], candidate["request"]
        require(
            request["environment"] == self.access.environment
            and request["domain"] == domain
            and request["workload"] == workload
            and request["repository"] == binding["repository"]
            and request["profile"] == binding["profile"]
            and request["repositoryId"] == binding["repositoryId"]
            and request["rendered"]
            == scope_digest({"child": candidate["child"], "objects": docs}),
            "wrong_target",
        )
        deployments = [doc for doc in docs if doc["kind"] == "Deployment"]
        require(len(deployments) == 1, "deployment_required")
        deployment = deployments[0]
        spec = deployment["spec"]
        require(
            deployment["metadata"]["namespace"] == domain
            and deployment["metadata"]["name"] == workload
            and spec["template"]["spec"]["containers"][0]["image"]
            == request["image"] + "@" + request["digest"],
            "image_mismatch",
        )
        if state.get("replicas") is not None:
            spec["replicas"] = state["replicas"]
        if state.get("restart"):
            annotations = spec["template"]["metadata"].setdefault("annotations", {})
            annotations["platform.thecloudgeek.io/restart-id"] = state["restart"]
        request["rendered"] = scope_digest(
            {"child": candidate["child"], "objects": docs}
        )
        at = self.access.clock()
        result = self.verify(actor, domain, workload, deepcopy(candidate), at)
        require(
            result["decision"] == "allow"
            and result["request"] == request
            and result["at"] == at
            and utc(self.access.clock()) < utc(result["recheckAt"])
            and result["ownerGroup"] == binding["ownerGroup"]
            and result["registrationRevision"] == binding["registryRevision"]
            and result["target"]
            == scope_digest({"request": request, "policy": result["policyDigest"]})
            and (self.access.environment != "production" or result["authorizations"]),
            "release_denied",
        )
        return candidate, result

    def request(self, actor, domain, workload, action, parameters):
        """Accept no caller-supplied manifests, credentials, signatures or approval assertions."""
        rule, _ = self.access.authorize(actor, domain, workload, action)
        allowed = {"restart": set(), "scale": {"replicas"}, "rollback": {"release"}}
        try:
            require(
                action in allowed
                and isinstance(parameters, dict)
                and set(parameters) == allowed[action],
                "invalid_action",
            )
            if action == "scale":
                count = parameters["replicas"]
                require(
                    type(count) is int
                    and rule["minReplicas"] <= count <= rule["maxReplicas"],
                    "outside_scale_bounds",
                )
            if action == "rollback":
                require(isinstance(parameters["release"], str), "invalid_release")
            return self._update(actor, domain, workload, action, parameters)
        except Exception:  # noqa: BLE001 - never echo provider errors
            self.access.audit(actor, domain, workload, action, "denied")
            raise PermissionError("operation_refused") from None

    def reconcile(self, domain, workload):
        """Recheck the fresh gate, including signatures, even on repeated controller renders."""
        return self._update("reconciler", domain, workload, "reconcile", {})

    def _update(self, actor, domain, workload, action, parameters):
        scope = scope_digest([self.access.environment, domain, workload])
        with closing(sqlite3.connect(self.access.state)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            catalog = self.inventory(domain, workload)
            initial = catalog["current"]
            head = scope_digest(catalog["approved"][initial]["request"])
            row = db.execute(
                "SELECT head,action_state FROM desired WHERE scope=?", (scope,)
            ).fetchone()
            if row and row[0] == head:
                state = json.loads(row[1])
                require(
                    state["policyDigest"] == self.access.digest,
                    "operations_policy_changed",
                )
                require(
                    state["identity"]
                    == scope_digest(catalog["approved"][state["selection"]]["request"]),
                    "changed_selection",
                )
            else:
                state = {"selection": initial, "policyDigest": self.access.digest}
            if action == "restart":
                state["restart"] = uuid.uuid4().hex
            elif action == "scale":
                state["replicas"] = parameters["replicas"]
            elif action == "rollback":
                selected = parameters["release"]
                require(
                    selected != state["selection"] and selected in catalog["history"],
                    "not_previously_approved",
                )
                state = {"selection": selected, "policyDigest": self.access.digest}
            state["identity"] = scope_digest(
                catalog["approved"][state["selection"]]["request"]
            )
            candidate, result = self._render(actor, domain, workload, catalog, state)
            if action == "reconcile" and row and row[0] != head:
                # A new approved selection supersedes old operations permanently.
                db.execute("DELETE FROM desired WHERE scope=?", (scope,))
            if action != "reconcile":
                # Check grant freshness again after verifying the exact release.
                self.access.authorize(actor, domain, workload, action)
                db.execute(
                    "INSERT OR REPLACE INTO desired VALUES(?,?,?)",
                    (scope, head, encode(state)),
                )
            request = result["request"]
            receipt = self.access.audit(
                actor,
                domain,
                workload,
                action,
                "authorized" if action != "reconcile" else "rendered",
                requestId=result["evaluationId"],
                revision=request["change"],
                imageDigest=request["digest"],
                overlay=request["overlay"],
                rendered=request["rendered"],
            )
            return {
                "receipt": receipt,
                "selection": state["selection"],
                "candidate": candidate,
            }


class Sessions:
    """Supervise a transport with an independent hard stop and closure on revocation.

    The platform transport receives a target and deadline. It must never return
    unrestricted cluster credentials to the caller.
    """

    def __init__(self, elevations, assigned, launch):
        self.access = elevations.access
        self.elevations, self.assigned, self.launch = elevations, assigned, launch
        self.active = {}
        self.closing = {}
        self.lock = RLock()

    def _deadline(self, actor, domain, workload, grant, read):
        rule, directory = self.access.authorize(actor, domain, workload, "execute")
        end = self.elevations.require_current(
            grant, rule, directory, actor, domain, workload, "exec"
        )
        names = self.assigned(domain, workload)
        require(set(names) <= {workload + "-app"}, "controller_credential_exposure")
        if names:
            self.access.authorize(actor, domain, workload, "read")
        if names and not rule["standingReads"]:
            end = min(
                end,
                self.elevations.require_current(
                    read, rule, directory, actor, domain, workload, "secret-read"
                ),
            )
        return end

    def start(self, actor, domain, workload, grant, read=None):
        with self.lock:
            require(
                grant not in self.active and grant not in self.closing,
                "duplicate_session",
            )
            try:
                end = self._deadline(actor, domain, workload, grant, read)
                self.access.audit(
                    actor,
                    domain,
                    workload,
                    "execute",
                    "starting",
                    reviewId=grant,
                    expiresAt=end,
                )
                session = self.launch(
                    actor, self.access.environment, domain, workload, end
                )
                self.active[grant] = ((actor, domain, workload, grant, read), session)
                self._deadline(actor, domain, workload, grant, read)
                return self.access.audit(
                    actor,
                    domain,
                    workload,
                    "execute",
                    "opened",
                    reviewId=grant,
                    expiresAt=end,
                )
            except Exception:  # noqa: BLE001 - fail closed on provider or audit outage
                self._stop([grant])
                self.access.audit(actor, domain, workload, "execute", "denied")
                raise PermissionError("execution_refused") from None

    def _stop(self, grants):
        """Attempt every closure before reporting a transport or audit outage."""
        for grant in grants:
            if grant in self.active:
                self.closing[grant] = self.active.pop(grant)
        for grant, (args, session) in list(self.closing.items()):
            if session is not None:
                try:
                    session.close()
                except Exception:  # noqa: BLE001, S112 - signal below without provider text
                    continue
                self.closing[grant] = (args, None)
        for grant, (args, session) in list(self.closing.items()):
            if session is None:
                try:
                    self.access.audit(*args[:3], "execute", "closed", reviewId=grant)
                except Exception:  # noqa: BLE001, S112 - retain receipt and signal below
                    continue
                del self.closing[grant]
        if self.closing:
            raise OSError("session_closure_pending")

    def recheck(self):
        """Run on startup of each control cycle and on directory/approval updates."""
        with self.lock:
            stop = []
            for key, (args, _) in list(self.active.items()):
                try:
                    self._deadline(*args)
                except Exception:  # noqa: BLE001 - close on failed refresh
                    stop.append(key)
            self._stop(stop)

    def deliver(self, event):
        with self.lock:
            receipt = self.elevations.close(event)
            self._stop(
                [
                    key
                    for key, (args, _) in self.active.items()
                    if event["target"] in (key, args[4])
                ]
            )
            return receipt
