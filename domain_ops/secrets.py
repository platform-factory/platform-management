"""One application credential per assignment. No list operation or caller-selected key path."""

import hashlib

from security.custody import encode

from .access import require
from .delivery import seal, validate_sealed


class Secrets:
    def __init__(self, elevations, assignments, fetch, certificates, pins):
        self.access = elevations.access
        self.elevations, self.fetch = elevations, fetch
        self.certificates, self.pins = certificates, pins
        self.assigned = {}
        for row in assignments:
            target = (row["domain"], row["workload"])
            require(
                target in self.access.rows
                and row["environment"] == self.access.environment
                and target not in self.assigned
                and row["secret"] == row["workload"] + "-app",
                "invalid_secret_binding",
            )
            self.assigned[target] = dict(row)

    def read(self, actor, domain, workload, grant_id=None):
        rule, directory = self.access.authorize(actor, domain, workload, "read")
        try:
            assignment = self.assigned.get((domain, workload))
            require(assignment, "unknown_secret")
            refs = {}
            if not rule["standingReads"]:
                end = self.elevations.require_current(
                    grant_id, rule, directory, actor, domain, workload, "secret-read"
                )
                refs = {"reviewId": grant_id, "expiresAt": end}
            # fetch must perform a resourceNames-restricted GET on the bound cluster.
            response = self.fetch(self.access.environment, domain, assignment["secret"])
            require(
                response["kind"] == "Secret"
                and response["type"] == "Opaque"
                and response["metadata"]["namespace"] == domain
                and response["metadata"]["name"] == assignment["secret"]
                and response["metadata"]["labels"]["platform.thecloudgeek.io/workload"]
                == workload,
                "unexpected_secret",
            )
            # Do not deliver after membership or approval expired during retrieval.
            rule, directory = self.access.authorize(actor, domain, workload, "read")
            if not rule["standingReads"]:
                self.elevations.require_current(
                    grant_id, rule, directory, actor, domain, workload, "secret-read"
                )
            self.access.audit(actor, domain, workload, "read", "released", **refs)
            return response["data"]
        except Exception:  # noqa: BLE001 - suppress sensitive provider exception text
            self.access.audit(actor, domain, workload, "read", "denied")
            raise PermissionError("application_secret_unavailable") from None

    def propose(self, actor, domain, workload, action, old_digest, data=None):
        """Return an encrypted Git file proposal. Only reviewed updates may be reconciled."""
        require(action in ("seal", "rotate", "retire"), "unknown_proposal")
        self.access.authorize(actor, domain, workload, action)
        row = self.assigned.get((domain, workload))
        require(
            row and (action == "seal") == (old_digest is None), "invalid_secret_version"
        )
        env = self.access.environment
        path = f"secrets/{env}/{domain}/{row['secret']}.json"
        if action == "retire":
            require(data is None, "retirement_contains_data")
            content = None
        else:
            content = seal(row, data, self.certificates[env], self.pins)
        proposal = {
            "actor": actor,
            "domain": domain,
            "workload": workload,
            "environment": env,
            "action": action,
            "path": path,
            "previous": old_digest,
            "content": content,
        }
        self.access.audit(
            actor,
            domain,
            workload,
            action,
            "proposed",
            evidenceDigest=hashlib.sha256(encode(proposal)).hexdigest(),
        )
        return proposal

    def reviewed_change(self, proposal, current_digest, verified_review):
        """Check the full candidate against an independent final revision review and Git base."""
        actor, domain, workload, action = [
            proposal[k] for k in ("actor", "domain", "workload", "action")
        ]
        rule, directory = self.access.authorize(actor, domain, workload, action)
        row = self.assigned.get((domain, workload))
        env = self.access.environment
        digest = hashlib.sha256(encode(proposal)).hexdigest()
        require(
            set(proposal)
            == {
                "actor",
                "domain",
                "workload",
                "environment",
                "action",
                "path",
                "previous",
                "content",
            },
            "unexpected_proposal_fields",
        )
        require(
            row
            and action in ("seal", "rotate", "retire")
            and proposal["environment"] == env
            and proposal["path"] == f"secrets/{env}/{domain}/{row['secret']}.json"
            and proposal["previous"] == current_digest
            and (action == "seal") == (current_digest is None)
            and (action == "retire") == (proposal["content"] is None)
            and verified_review["digest"] == digest
            and verified_review["actor"] != actor
            and self.access.member(
                domain, verified_review["actor"], rule["approvalGroup"], directory
            ),
            "unapproved_secret_change",
        )
        if action != "retire":
            validate_sealed(row, proposal["content"])
        self.access.audit(
            actor,
            domain,
            workload,
            action,
            "reviewed",
            evidenceDigest=digest,
            reviewId=verified_review["id"],
        )
        return proposal["path"], proposal["content"]


def reader_objects(broker, domain):
    """Render a credential-free, read-only broker role for one namespace, never apply it."""
    names = sorted(
        row["secret"]
        for (namespace, _), row in broker.assigned.items()
        if namespace == domain
    )
    require(
        names and all(name.endswith("-app") for name in names),
        "empty_or_invalid_reader",
    )
    name = "pf-application-secret-reader"
    group = "rbac.authorization.k8s.io"
    base = {
        "apiVersion": group + "/v1",
        "metadata": {"name": name, "namespace": domain},
    }
    role = dict(
        base,
        kind="Role",
        rules=[
            {
                "apiGroups": [""],
                "resources": ["secrets"],
                "verbs": ["get"],
                "resourceNames": names,
            }
        ],
    )
    binding = dict(
        base,
        kind="RoleBinding",
        subjects=[
            {"kind": "ServiceAccount", "name": name, "namespace": "platform-operations"}
        ],
        roleRef={"apiGroup": group, "kind": "Role", "name": name},
    )
    return role, binding
