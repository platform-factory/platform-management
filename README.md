# Platform Factory management cluster

Terraform bootstraps the management cluster and its Argo CD root. Management runs Config Connector and two temporary jobs for each requested environment. The first job declares cloud infrastructure. The second installs a local Argo CD in the workload cluster. Each workload cluster then deploys from its own [release configuration](https://github.com/platform-factory/platform-config/tree/main/fleet/dev).

Each environment has a Shared VPC host project, one regional GKE cluster with a single node zone and a separate project attached to the VPC for the Orders domain. The [pinned Orders registration](https://github.com/platform-factory/platform-domains/blob/0e32864c31679ce1bf2705de9f16ec15c5934591/domains/orders/domain.yaml) allows development and staging. Management has no production target. Workload promotion requires a separate change.

| Declaration | Cluster | Platform and domain project suffixes | Private settings Secret |
| --- | --- | --- | --- |
| [Development](apps/files/dev.json) | `dev-primary` | `-dev-platform`, `-dev-orders` | `environment-settings` |
| [Staging](apps/files/staging.json) | `staging-primary` | `-staging-platform`, `-staging-orders` | `environment-settings-staging` |

The development and staging installers are disabled after handoff. Config Connector continues to reconcile the cloud resources. The two workload clusters deploy independently from their respective release files. For a fresh installation, set up one environment at a time using the steps below.

## From environment to release

The [installer](apps/files/child.py) writes an Argo CD Application called `workload-root` into each cluster. Both roots read `platform-config/fleet/dev` on main. Staging supplies `values-staging.yaml` so it has its own release list. A change to the shared chart can affect both clusters. Release one workload through [platform-config](https://github.com/platform-factory/platform-config/tree/main/fleet), without rerunning the installer.

The pilot pins one Orders domain. The [first installation record](https://github.com/platform-factory/platform-factory/blob/main/docs/build-log/development-pilot.md) describes the billing correction, the temporary reservation and the later Shared VPC attachment. Check the live project and network before treating a domain as ready for data.

## Initial installation

Restrict writes and approvals in this repository to trusted platform administrators. Changing this code can exercise cloud privileges. [Management Terraform](https://github.com/platform-factory/platform-bootstrap/tree/main/management) installs Argo CD and its `management-root` application with the management project and service account names as chart values. It owns the `environments` namespace.

Start with `bootstrap` set to `false` in both declarations. The chart installs the operator, its namespaced configuration, the plan ConfigMap and two job identities. Both job Roles remain empty with no bootstrap requested. Use a cluster without the Config Connector add-on or an existing controller. The [operator manifest](apps/files/operator.yaml) is the unmodified `operator-system/configconnector-operator.yaml` in the [1.156.0 bundle](https://storage.googleapis.com/configconnector-operator/1.156.0/release-bundle.tar.gz). Its SHA-256 is `674ea70d8d191fb0998df277f0c14fb9c7a3347b900bf6191aa7b02fc6a6a443`. The template checks this digest.

### Authority and private settings

- Bind only the namespaced controller in `cnrm-system` to the management Config Connector identity. It needs project creation and [Shared VPC administration](https://docs.cloud.google.com/vpc/docs/provisioning-shared-vpc) on an isolated folder, billing linkage on the chosen account, and the necessary service usage, IAM, network, node identity and GKE permissions in the new projects. Check effective grants after creation. [Project creator ownership](https://docs.cloud.google.com/resource-manager/docs/access-control-proj) can confer wider access than needed. Review those grants independently.
- Verify both derived project IDs are unused before a new installation. Config Connector can acquire existing resources by name. Reserve the network ranges in the declaration. The planner checks them against the peer environment and management defaults. Check routes to other connected networks independently.
- Make a separate copy of [settings.example.json](settings.example.json) per environment at a private absolute path outside Git. Supply the billing ID, numeric folder ID as a string, project prefix, `enabled: true` and a UTC `installerExpiresAt` within six hours, formatted like `2026-12-13T17:00:00Z`. Development accepts a 3–15 character prefix. Staging requires 3–13 characters and the additional field `"environment": "staging"`. An omitted environment means development. The reserved-project shortcut applies only to development. For a new, fully billed installation, the [preflight check](scripts/preflight.py) requires more than 85 minutes left in that six-hour window.
- Use the [existing Google Group guide](docs/domain-groups.md) for team access. Keep `groups` empty for a pilot without human access. To enable it at the outset, map `orders-engineering` to the approved group email after setting up Google Groups for GKE. The role bindings permit cluster discovery, project metrics and namespace observation. An email address alone cannot verify membership.
- Before writing private settings, independently match the project, cluster and API endpoint in `MANAGEMENT_CONTEXT` to the approved management installation. The [script](scripts/install-settings.sh) checks the settings, environment name, namespace and presence of `management-root`. Those checks alone cannot distinguish two management clusters. Run only the command for the intended environment. Never add keys, tokens or passwords. Treat rendered plans as private.

```sh
# Development
scripts/install-settings.sh "$MANAGEMENT_CONTEXT" /private/path/development.json
# Staging
scripts/install-settings.sh "$MANAGEMENT_CONTEXT" /private/path/staging.json staging
```

### Activation

Before merging a new request, follow the [handoff checks](#rehearse-an-isolated-handoff). Confirm billing capacity. If installations share this branch, include the intended project hash in `managementTarget`. Omitting it targets every installation on that branch. For a preselected image that needs a reader grant, start the registry watcher before merging. The supplied watcher expects the DNS endpoint of `pf-management` in `us-central1-a`.

Review a change setting **both** `enabled` and `bootstrap` to `true` in the intended environment's declaration. For staging, leave [dev.json](apps/files/dev.json) unchanged. Confirm the child chart has [values-staging.yaml](https://github.com/platform-factory/platform-config/blob/main/fleet/dev/values-staging.yaml) with the intended release list. Staging uses this file even though the shared chart path is `fleet/dev`. Development uses the chart defaults.

The Python jobs use pinned image digests and download checksum-verified Helm, kubectl and Argo CD chart archives. Permit HTTPS access to Google APIs, Docker Hub, dl.k8s.io, get.helm.sh and GitHub including release assets. Workload nodes can reach upstream images through NAT.

1. The writer creates Config Connector objects in dependency order and waits for each generation to report Ready. It has no Kubernetes delete or update permission. Replays check the original request fingerprints. Changed inputs on an existing object require an explicit migration.
2. The installer compares the observed cluster endpoint with the GKE API. It uses a short-lived metadata token and a temporary kubeconfig. It refuses a foreign installation and waits for the child root to sync. Both environments use the same management service accounts. The conditional installer grant applies to the selected platform project. Schedule separate windows to avoid overlapping access.
3. Check `environment-writer-staging` and `child-installer-staging` in the management `environments` namespace. For development, use the `-dev` suffix. Confirm the VPC attachment, cluster identity, child `argocd/workload-root`, Orders project and namespace independently. Inspect only redacted status details. There is no automatic rollback of cloud objects.
4. After a successful handoff, keep `enabled: true` and merge `bootstrap: false`. This retires that environment's hooks on future management syncs. The child continues deploying locally. With both installers retired, verify that the `child-installer` and `environment-writer` Roles have empty rules.
5. The conditional installer grant expires at its original cutoff. To revoke it early, verify the completed job, project, service account and exact condition. Retire only the matching Config Connector IAMPolicyMember with its existing abandon policy, then remove that exact conditional IAM binding. Check that the installer has no remaining Container Admin binding in the child project.

### Retry and retirement

For an incomplete handoff, follow the [installer window guide](scripts/installer-window.md). Secret updates alone do not trigger a sync. A retry with unchanged inputs verifies owner markers and resumes incomplete creation. There is no automatic access renewal.

The writer sets `deletion-policy: abandon`. Disabling jobs or removing a file leaves provisioned infrastructure in place, including its costs. Retire work through a separately approved inventory and cleanup. Before restoring lost management state, disable automated sync, fence previous writers and verify resource IDs. The in-cluster markers alone cannot detect a complete loss of both clusters.

Use the [project cost report](docs/project-costs.md) to track usage across the installation and reconcile delayed charges after retirement.

## Offline checks

Use Python 3.11 or newer, PyYAML, jsonschema and Helm 3. Set `HELM` if the binary is outside your path.

```sh
python3 -m unittest discover -s tests -v
python3 tests/check_schemas.py
```

The second command fetches and verifies 13 [upstream CRDs](https://github.com/GoogleCloudPlatform/k8s-config-connector/tree/e054b6f9780990ef3e60aa0cd17be8fa964cfdc0/config/crds/resources) and compares the pinned Orders file. For offline structural checks supply `--cache DIRECTORY` with the files in [schema-sha256.json](tests/schema-sha256.json). Neither test needs credentials or writes to a cluster. Generated fixtures contain synthetic project and billing IDs.

### Private test with a reserved Orders project

For the platform-owned, data-free development fixture, the private settings can explicitly include `"reserveOrdersOnly": true` and an empty `groups` mapping. The platform project still needs billing. The writer creates and checks the Orders project under the selected folder but omits billing linkage, API enablement, Shared VPC service attachment and team grants for that project. The namespace can run the smoke test. Project readiness in this mode means only that its identity is reserved. This mode cannot validate a fully connected domain.

Keep the flag absent for ordinary provisioning. It never switches on automatically after a failure. Do not use it to detach billing. The writer rejects changes to previously created project requests. A transition requires separate verification of the project ID, folder, current billing state and ownership before an operator changes the existing declaration.

### Rehearse an isolated handoff

For a new installation, use a private settings file with the same prefix as the management project. The following checks use the operator's existing gcloud access. The account limit must come from billing administration. A successful listing shows current links only. Omitting the limit returns status 3 if the other checks pass. The check cannot reserve quota, rule out invisible IDs or guarantee regional capacity.

```sh
python3 scripts/preflight.py "$PRIVATE_SETTINGS" "$MANAGEMENT_PROJECT" --linked-project-limit "$LINK_LIMIT"
printf %s "$MANAGEMENT_PROJECT" | shasum -a 256
```

When multiple installations follow this branch, include the 64-character hash in the declaration as `managementTarget` alongside `bootstrap: true`. The hash selects a project, carries no authorization, and is checked again by both Jobs. Other installations render no jobs or bootstrap rules for that request. Legacy requests without this key target every installation. Merge the targeting support before a scoped request. Retire the request by restoring `bootstrap: false` before the next installation.

Start this bounded watcher on a trusted operator runner before merging a preapproved request. Supply the independently approved project that stores the selected image. The runner needs read access to management, the child node identity and the registry policy. Only the apply mode needs permission to bind the reader on the regional workloads repository. Never pass these credentials to the child or a registration PR.

```sh
python3 scripts/registry_reader.py "$PRIVATE_SETTINGS" "$MANAGEMENT_CONTEXT" "$REGISTRY_PROJECT" --wait-seconds 3300 --apply
```

The watcher verifies the DNS endpoint, controller label, generation, target project, exact node service account and live IAM record. It only adds the derived reader to `us-central1/workloads` when missing. A check without `--apply` prints `missing` or `unchanged`. Record the result. Remove a new binding on retirement after checking that no other consumer needs it. A watcher failure leaves the handoff incomplete. A successful grant does not verify a release, an image signature or an actual pull.
