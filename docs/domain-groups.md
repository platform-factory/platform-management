# Assign an existing Google Group to Orders

Use the team group's primary email from Google Workspace or Cloud Identity. You can reuse a group that appears in Google Cloud Identity and Access Management (IAM). Verify its identity and membership with the directory administrator.

The following examples use `orders-engineering`, the registered owner of [Orders](../apps/files/orders.yaml) in development and staging. Each environment has its own mapping. Neither requires an address until you request human access.

The following table lists the access that the mapped team gets:

| Scope | Access for the mapped team |
| --- | --- |
| Environment platform project | [Kubernetes Engine Cluster Viewer](https://docs.cloud.google.com/iam/docs/roles-permissions/container) for cluster discovery and connection |
| Orders project in the same environment | [Monitoring Viewer](https://docs.cloud.google.com/monitoring/access-control) for monitoring data and configuration |
| `orders` namespace | `workload-observer`, which grants `get`, `list`, and `watch` on Pods, Pod logs, Events, Services, ResourceQuotas, Deployments, ReplicaSets, Jobs, and CronJobs |

The mapping creates no user or group. It grants no workload deployment, Secret reads, `exec`, port forwarding, or managed data access. Existing direct or inherited permissions can broaden a person's effective access. Review those separately. Access to Pod logs can reveal application data.

## Set up the directory

To prepare the groups, follow these steps:

1. Confirm the team's exact primary address, responsible owner, and intended members. The pilot expects a lowercase address. Use the bare email, without the IAM `group:` prefix. Kubernetes group names are case-sensitive.
2. Follow [Google Groups for role-based access control (RBAC) in Google Kubernetes Engine (GKE)](https://docs.cloud.google.com/kubernetes-engine/docs/how-to/google-groups-rbac). The directory administrator creates or verifies `gke-security-groups` at the same DNS domain as the team.
3. On both groups, let group members view membership.
4. Nest the team group under this parent, and keep individual users out of the parent.
5. Bind the team only. The parent is for GKE membership discovery. Granting it a domain role could authorize other nested teams. The planner rejects the parent address. It can't verify aliases, directory membership, or nesting.

## Map the group before the first cluster installation

In each chosen environment's private settings file, supply the following mapping with the real team address. For the format of the file, see [`settings.example.json`](../settings.example.json). The address in this example is synthetic.

```json
{"groups": {"orders-engineering": "team@example.org"}}
```

To omit human access, use `"groups": {}`. An empty address is invalid. A reservation-only Orders project can't receive a grant. Preserve all other settings, including the environment and project prefix. Keep settings outside Git. The address becomes visible in IAM, the child `Application`, the namespace metadata, and the RoleBinding.

Follow [Initial installation](../README.md#initial-installation) for that environment only. The settings Secret has one of the following names:

- For development: `environment-settings`
- For any other environment: `environment-settings-ENVIRONMENT_FOLDER`, such as `environment-settings-prod` for production, where `ENVIRONMENT_FOLDER` is the environment's short folder name

In this example, the writer configures the cluster with `gke-security-groups@example.org`. Two `IAMPolicyMember` objects target `group:team@example.org`. The child root passes `team@example.org` to the [fleet chart](https://github.com/platform-factory/platform-config/tree/main/fleet/dev) as `approvedDomains[].groupEmail`.

## Add groups to a cluster installed without them

Use a separately reviewed migration. Changing the settings Secret alone doesn't rerun bootstrap. Leave completed bootstrap hooks retired.

Before it creates anything, the [writer](../apps/files/runner.py) checks existing Config Connector request fingerprints across all planned batches. A conflicting cluster, changed grant, missing ownership marker, or object pending deletion stops the run before any writes. An unchanged partial installation can resume in its original order. The writer checks each object again at creation time.

These checks don't lock the cluster. They also don't roll back earlier writes if a concurrent change or API failure interrupts reconciliation. After any interrupted run, including attempts made with older writers, check for partial grants.

To migrate the cluster, follow these steps:

1. Confirm the [directory setup](#set-up-the-directory).
2. Record the cluster ID, projects, existing IAM and RBAC, child root, and current Config Connector ownership.
3. Plan an in-place change to the managed `ContainerCluster` object's `spec.authenticatorGroupsConfig.securityGroup` field and the matching management request record. GKE supports enabling group discovery on existing clusters. This repository has no automated migration.
4. Have the authorized resource owner reconcile the change, and verify the same cluster ID and a ready generation. If replacement is proposed, stop. Never bypass the fingerprint check or make a competing out-of-band change.
5. Reconcile the two scoped IAM bindings and the matching child root `groupEmail` through their authorized owners.
6. Verify the intended namespace subject.

On removal or transfer, explicitly revoke obsolete grants and bindings. IAM declarations use abandon semantics and the child turns off pruning, so deleting configuration alone can leave access in place.

## Verify access

To verify access, follow these steps from a verified child context:

1. Use a real team member's identity to check the team's permissions. `CHILD_CONTEXT` is the name of the child cluster's `kubectl` context.

   ```bash
   kubectl --context "$CHILD_CONTEXT" auth can-i list pods -n orders
   kubectl --context "$CHILD_CONTEXT" auth can-i get pods --subresource=log -n orders
   kubectl --context "$CHILD_CONTEXT" auth can-i get secrets -n orders
   kubectl --context "$CHILD_CONTEXT" auth can-i create pods --subresource=exec -n orders
   kubectl --context "$CHILD_CONTEXT" auth can-i create deployments.apps -n orders
   kubectl --context "$CHILD_CONTEXT" auth can-i list pods -n kube-system
   ```

   A member with only these grants should get `yes` for the first two commands and `no` for the rest.
2. Check actual Pod listing and Orders Monitoring access.
3. Repeat with an unrelated user, who should have neither through this mapping.
4. Repeat after membership removal, and for each environment separately.

Distinguish connection failures from RBAC denials. Allow for cached group membership and authentication.

## Test the configuration offline

From the management repository, run the tests. The second command also uses the real Helm chart from a sibling checkout of platform-config.

```bash
python3 -B -m unittest discover -s tests -p test_domain_groups.py
PLATFORM_CONFIG_ROOT="$PWD/../platform-config" python3 -B -m unittest discover -s tests -p test_domain_groups.py
```

The tests use synthetic addresses and exercise rendering only.

## Bring a registered domain into the handoff

Handing over a domain is what lets its services run. The cluster then reads that domain's folder in [platform-apps](https://github.com/platform-factory/platform-apps) and deploys the services listed there for its environment. Until the handoff, those files do nothing, and nothing reports that.

Keep the previous installer and writer retired. To bring a domain into the handoff, follow these steps:

1. Read the domain's files in platform-apps.
2. Take the domain's record from one reviewed commit of [platform-domains](https://github.com/platform-factory/platform-domains). Adding a record there doesn't provision an environment.
3. Prepare each child:
   - For each child that is already provisioned, export the reviewed management fields, and compare each owner first.
   - For a new child, pass the domain records in settings, as described in [Installation inputs](../README.md#installation-inputs). The installer calls `child.root(cfg, cluster_id)` only after it validates the request against them.
4. Derive `ownerGroup` from the domain's record. Keep `groupEmail` in the approved settings for each environment. Don't transfer old cloud groups to a new owner.
5. Review the values diff against the specific child and chart revision. Strict mode requires every domain to include `bindings`, even if empty. They don't choose which services run. Only secrets and telemetry in platform-config still use them, but a wrong row still stops the render.
6. Review revocation and replacement separately. A principal in one mapping can be absent from the others. Enterprise identity administration owns multi-factor authentication coverage and account recovery evidence.
7. Install compatible chart validation, and then compare the rendered roots separately.
8. Retain the prior root export.
9. Change a root only through a new independently reviewed handoff, without setting `bootstrap` to `true`.

If you find a discrepancy, check current revocations, and then revert the handoff and chart pin together.
