# Assign an existing Google Group to Orders

Use the **team group's primary email** from Google Workspace or Cloud Identity.
A group shown in Google Cloud IAM can be reused. Verify its identity and
membership with the directory administrator. The examples below use the registered
`orders-engineering` owner of [Orders](../apps/files/orders.yaml) in development
and staging. Each environment has its own mapping. Neither requires an address
until human access is requested.

| Scope | Access for the mapped team |
| --- | --- |
| Environment platform project | [Kubernetes Engine Cluster Viewer](https://docs.cloud.google.com/iam/docs/roles-permissions/container) for cluster discovery and connection |
| Orders project in the same environment | [Monitoring Viewer](https://docs.cloud.google.com/monitoring/access-control) for monitoring data and configuration |
| `orders` namespace | `workload-observer` grants get, list and watch on pods, pod logs, events, Services, resource quotas, Deployments, ReplicaSets, Jobs and CronJobs |

The mapping creates no user or group. It grants no workload deployment,
Secret reads, exec, port forwarding or managed data access. Existing direct
or inherited permissions can broaden a person's effective access. Review those
separately. Access to pod logs can reveal application data.

## Directory setup

1. Confirm the team's exact primary address, responsible owner and intended
   members. The pilot expects a lowercase address. Use the bare email, without
   the IAM `group:` prefix. Kubernetes group names are case-sensitive.
2. Follow [Google Groups for GKE RBAC](https://docs.cloud.google.com/kubernetes-engine/docs/how-to/google-groups-rbac).
   The directory administrator creates or verifies `gke-security-groups` at
   the same DNS domain as the team. Allow group members to view membership on
   both groups. Nest the team group under this parent and keep individual users
   out of the parent.
3. Bind the team only. The parent is for GKE membership discovery. Granting
   it a domain role could authorise other nested teams. The planner rejects
   the parent address. It cannot verify aliases, directory membership or nesting.

## Before the first cluster installation

In each chosen environment's private [settings file](../settings.example.json),
supply the mapping below using the real team address. The example is synthetic.

```json
{"groups": {"orders-engineering": "team@example.org"}}
```

Use `"groups": {}` to omit human access. An empty address is invalid. A
reservation-only Orders project cannot receive a grant. Preserve all other
settings, including the environment and project prefix. Keep settings outside
Git. The address becomes visible in IAM, the child Application and namespace
metadata, and the RoleBinding.

Follow the [initial installation](../README.md#initial-installation) for just
that environment. Use `environment-settings` for development and
`environment-settings-staging` for staging and
`environment-settings-prod` for production. The writer configures the cluster
with `gke-security-groups@example.org` in this example. Two IAMPolicyMember
objects target `group:team@example.org`. The child root passes `team@example.org`
to the [workload chart](https://github.com/platform-factory/platform-config/tree/main/fleet/dev)
as `approvedDomains[].groupEmail`.

## Clusters originally installed without groups

**Use a separately reviewed migration.** Changing the settings Secret alone
does not rerun bootstrap. Leave completed bootstrap hooks retired.

The [writer](../apps/files/runner.py) checks existing Config Connector request
fingerprints across all planned batches before creating anything. A conflicting
cluster, changed grant, missing ownership marker or object pending deletion
stops the run before any writes. An unchanged partial installation can resume
in its original order. The writer checks each object again at creation time.
These checks do not lock the cluster or roll back earlier writes if a concurrent
change or API failure interrupts reconciliation. Check for partial grants after
any interrupted run, including attempts made with older writers.

1. Record the cluster ID, projects, existing IAM and RBAC, child root and
   current Config Connector ownership. Confirm the directory setup first.
2. Plan an in-place change to the managed ContainerCluster's
   `spec.authenticatorGroupsConfig.securityGroup` and the matching management
   request record. GKE supports enabling group discovery on existing clusters.
   This repository has no automated migration. Have the authorised resource
   owner reconcile the change and verify the same cluster ID and a ready
   generation. Stop if replacement is proposed. Never bypass the fingerprint
   check or make a competing out-of-band change.
3. Reconcile the two scoped IAM bindings and the matching child root
   `groupEmail` through their authorised owners. Verify the intended namespace
   subject. On removal or transfer explicitly revoke obsolete grants and
   bindings. IAM declarations use abandon semantics and the child disables
   pruning, so deleting configuration alone can leave access in place.

## Verify

From a verified child context, use a real team member's identity, then repeat
with an unrelated user. A member with only these grants should get `yes` for
the first two commands and `no` for the rest.

```sh
kubectl --context "$CHILD_CONTEXT" auth can-i list pods -n orders
kubectl --context "$CHILD_CONTEXT" auth can-i get pods --subresource=log -n orders
kubectl --context "$CHILD_CONTEXT" auth can-i get secrets -n orders
kubectl --context "$CHILD_CONTEXT" auth can-i create pods --subresource=exec -n orders
kubectl --context "$CHILD_CONTEXT" auth can-i create deployments.apps -n orders
kubectl --context "$CHILD_CONTEXT" auth can-i list pods -n kube-system
```

Check actual pod listing and Orders Monitoring access. An unrelated user
should have neither via this mapping. Distinguish connection failures from
RBAC denials. Allow for cached group membership and authentication. Repeat
after membership removal and for each environment separately.

To test configuration offline from the management repository, run the
following. The second command opts into the real sibling Helm chart.

```sh
python3 -B -m unittest discover -s tests -p test_domain_groups.py
PLATFORM_CONFIG_ROOT="$PWD/../platform-config" python3 -B -m unittest discover -s tests -p test_domain_groups.py
```

The tests use synthetic addresses and exercise rendering only.

## Bring a registered domain into the handoff

Keep the previous installer and writer retired. In a protected reader, pin a reviewed
registry commit. Use `registry.ownership.resolve` from platform-domains with current
host observations and the worker's read-only ledger. Registering a repository does
not provision its environment. For each already provisioned child, take an export of
the reviewed management fields and compare each owner before changing bindings.
For a new child, pass the protected snapshot in settings as described in
[installation inputs](../README.md#installation-inputs). The installer calls
`child.root(cfg, cluster_id)` only after validating the request against the snapshot.

Review the values diff against the specific child and chart revision. Strict mode
requires every domain to include bindings, even if empty. It checks the selected
name, profile, ID and source. Derive ownerGroup from the registry. Keep reviewTeam
in the independent review integration and groupEmail in the approved per-environment
settings. Do not transfer old cloud groups to a new owner. Review revocation and
replacement separately. A principal in one mapping can be absent from the others.
Enterprise identity administration owns MFA coverage and account recovery evidence.

First install compatible chart validation, then compare the rendered roots separately.
Change a root only through a new independently reviewed handoff, without setting
bootstrap to true. Retain the prior root export. Revert the handoff and chart pin
together on a discrepancy after checking current revocations. The preview has no
Hello World worker registration, so keep it on its existing handoff and report the
gap until a real migration is reviewed. An empty bindings list allows no releases.

For a local example with sibling clones and Helm on PATH, run
`python3 -B scripts/ownership-trial.py`. It uses disposable Git and SQLite and
prints a migration diff, checked refusals and the synthetic role count.
