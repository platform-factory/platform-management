# Domain operations

Run from a pinned platform-management checkout with platform-policies as a sibling.
Use Python 3.11+, the policy evaluator requirements, OpenSSL and kubeseal 0.41.2.
The suite uses synthetic identities, temporary keys, SQLite and a local audit receiver.

```sh
python3 -B -m unittest discover -s domain_ops/tests -v
```

No live adapter or user-facing command is enabled. Keep new grants disabled on
shared targets until the release gates, audit path and revocation run have been
approved and tested. The local database, directory, clock, policy pin, grant
source, service identity and vault writer must be controlled by the broker.
Never load them from a workload branch.

## Identity and removal

1. Verify the digest of the independently approved operations policy using
   `access.load`. The example in platform-policies/operations is synthetic.
   Use current `registry.ownership.resolve` records and the actual target
   environment. Production-shaped demonstrations use a separate registration.
2. Pass an authenticated directory reader returning `observedAt` and `groups`
   keyed by runtime group. Give the broker a trusted UTC clock, persistent
   state path and the security vault writer. Issue one broker per environment.
   The enterprise identity team owns authentication, MFA, recovery, directory
   freshness and their evidence. GitHub review membership is independent.
3. Evaluate membership per request. The action allowlist is a ceiling. Secret
   reads and execution also require the dedicated grant checks below. Send
   mandatory audit events to independent security custody. Reject requests if
   the directory, clock, policy pin or audit receiver is unavailable.
4. Offboarding starts with an authenticated identity administrator recording
   `Access.revoke(domain, actor, operator)`. The durable block takes precedence
   over stale cached membership. End existing sessions, remove directory
   membership, verify inherited effective rights and keep monitoring until the
   evidence covers every target. A group removal is a separate change.
5. For group retirement, use `removal_plan` on reviewed exports from exactly
   the target projects and namespace. Inspect each project ID, policy diff,
   retained bindings and Kubernetes object preconditions. A separately
   authorized operator submits the IAM changes with the original etags and
   the RoleBinding removal with UID and resourceVersion. Stop on mismatch.
   Review and remove the old controller declarations to prevent regrant.
   `revocation_receipt` accepts fresh, negative directory, cloud, Kubernetes
   and session evidence for the same person, domain and environment only.

## Per-workload secrets

Use a protected registration handoff, passing its verified bindings through
`delivery.declarations` after controller pins have been assigned. For example
the following declaration enables one application secret for a synthetic job.

```json
{"environment":"staging","domain":"orders","workload":"invoice","secret":"invoice-app"}
```

The platform runs a separate sealing controller in each environment, pinned
through the fleet bootstrap. Give clients authenticated public certificates
and independently checked certificate hashes. Require distinct certificates.
Keep private keys with controllers. Verify the deployment, service and
certificate identity and run both valid and rejected dry runs before the
first payload. The controller gets only the reviewed namespaces. The human
read broker gets a resourceNames-restricted get on the allowed application
secrets. Grant no namespace-wide list or watch. No user or workload needs the
broker's credential.

A domain engineer calls `Secrets.propose` to seal bytes through stdin or propose
retirement. Stage only the returned encrypted content at the assigned path in
the protected change repository. For rotation or retirement the previous
digest must match Git. Verify the exact final proposal digest from a separate
authenticated review source, then check `reviewed_change`. Pass the reviewed
change through GitOps and the live controller's strict validation before use.
Do not grant applications permission to submit SealedSecrets. For rotation,
restart affected consumers where necessary and verify use of the new version
before revoking the old credential. Retirement removes the approved reference
and verifies every replacement Pod first. Disable broker access, remove the
reviewed sealed object and verify the generated Secret is gone. Retain audit
receipts independently.

`Secrets.read` can only fetch a registered application Secret. The fetch adapter
must bind to the target cluster and perform one exact GET. Limit the return value
to the authenticated caller. Never persist plaintext, include it in audit
messages, tracing or console reports, or enable request body capture. Reads
check the grant before fetch and before release. The default requires a
time-limited approval. A standing-read override is specific to a reviewed
domain and environment. It cannot authorize telemetry credentials, controller
keys, another domain or a platform account.

Provide `Elevations` an authenticated lookup of current approvals by immutable
ID. Each binds actor, target, action, approver, justification reference, policy
digest, owner and UTC window. Call the reassessment timer on startup, directory
changes, revocation and a fixed interval. Feed all grants to `Reconciler.tick`
and deliver close-session events to the broker. Closing the same grant twice
is safe. Continue checking expiry on access even when the timer is delayed.

Review indirect disclosure through logs and telemetry, debug or exec rights,
deployment edits and inherited IAM. Keep log payloads free of secrets, bind exec
for a secret-bearing workload to equivalent disclosure approval, and require
review for image, command, network and service account changes. Standing
observation does not grant unrestricted shell or deployment access.

## Restart, scale, rollback and execution

The [operation tests](tests/test_operations.py) use signed current and rollback
pairs in the local evidence packet, a production-shaped registration and a
separate synthetic review adapter. These integration tests require sibling
platform-workflows and platform-config checkouts and the B04 release evidence.
No real production environment is enrolled. The local API accepts the following
requests from an authenticated adapter.

```python
from domain_ops.operations import Operations

broker = Operations(access, inventory, verify)
broker.request("alice", "orders", "hello-world", "restart", {})
broker.request("alice", "orders", "hello-world", "scale", {"replicas": 2})
broker.request("alice", "orders", "hello-world", "rollback", {"release": "rollback"})
desired = broker.reconcile("orders", "hello-world")
```

The inventory adapter supplies the current approved release ID, a set of
previously approved IDs under history, and approved entries indexed by ID.
Each entry carries request, child and manifests. Reject unreviewed or mutable
entries at that boundary. Keep state in operator-owned storage separate from
the workload. The broker changes only the replica count or a restart annotation.
A rollback selects the complete approved entry. A new approved release
supersedes earlier intent.

The independent verify adapter receives the actor, domain, workload, candidate
and UTC time. It must obtain fresh authenticated evidence over the exact render,
including any changes to the template, and call the same E01 authorization gate.
A signature on the build alone is insufficient. The operations process holds no
signing keys. Feed the protected renderer's desired manifests into GitOps only
after revalidation and retain the independent admission gate. Do not race Argo
CD with a direct deployment patch. The local test confirms rendered intent
survives reopening the broker and passes the local AdmissionReview verifier.
A live GitOps integration must also check actual convergence and preserve the
previous release on verification failure.

Use `Sessions.start` with a verified execution grant and a transport that enforces
the supplied hard deadline independently. Invoke `Sessions.recheck` on membership
and policy changes and direct E02 close-session events to `Sessions.deliver`.
If any closure or audit write fails, the broker still attempts every closure.
Retry `Sessions.recheck` on `session_closure_pending`. The local retry queue is
in memory. The transport must end sessions independently if the broker exits.
An application credential mount requires equivalent current read rights.
Execution is refused for telemetry credential mounts. The test transport is a
disposable process. A real interactive shell adapter is outside the local
exercise. Never grant users direct Pod exec or general deployment write access.

For credential delivery, `secrets.reader_objects` returns a narrow Role and
RoleBinding for one preprovisioned broker ServiceAccount in platform-operations.
Verify that the subject has no broader inherited rights and that no tenant can
impersonate it. Review and provision the adapter independently. Revoke both
the broker declaration and the object-level grant on retirement.
