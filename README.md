# Platform Factory management cluster

A platform operator approves the development environment in Git. Management Argo CD installs Config Connector and runs two jobs. The first creates the cloud resources. The second seeds a local Argo CD in the child cluster. That cluster then tracks its own [workload configuration](https://github.com/platform-factory/platform-config/tree/main/fleet/dev).

This is a development pilot. It supports one small regional GKE cluster with a single node zone, an Orders domain, one Shared VPC and no automatic workload promotion. Its inputs are [dev.json](apps/files/dev.json) and the [pinned domain registration](https://github.com/platform-factory/platform-domains/blob/a4bdf81f3d65efe01295847f1de5834f6845dc92/domains/orders/domain.yaml). The rendering tests do not establish a working cloud deployment.

## Initial installation

Restrict writes and approvals in this repository to trusted platform administrators. Changing this code can exercise cloud privileges. [Management Terraform](https://github.com/platform-factory/platform-bootstrap/tree/main/management) installs Argo CD and its `management-root` application with the management project and service account names as chart values. It owns the `environments` namespace.

Start with `enabled` set to `false` in dev.json. The chart installs only the pinned operator, its namespaced configuration and the two job identities with separate RBAC. It needs a cluster without the Config Connector add-on or an existing controller. The [operator manifest](apps/files/operator.yaml) is the unmodified `operator-system/configconnector-operator.yaml` in the [1.156.0 bundle](https://storage.googleapis.com/configconnector-operator/1.156.0/release-bundle.tar.gz). Its SHA-256 is `674ea70d8d191fb0998df277f0c14fb9c7a3347b900bf6191aa7b02fc6a6a443`. The template checks this digest.

### Authority and private settings

- Bind only the namespaced controller in `cnrm-system` to the management Config Connector identity. It needs project creation and [Shared VPC administration](https://docs.cloud.google.com/vpc/docs/provisioning-shared-vpc) on an isolated folder, billing linkage on the chosen account, and the necessary service usage, IAM, network, node identity and GKE permissions in the new projects. Check effective grants after creation. [Project creator ownership](https://docs.cloud.google.com/resource-manager/docs/access-control-proj) can confer wider access than needed. Review those grants independently.
- Use a unique, unused prefix. Verify the projects do not already exist. Config Connector can acquire existing resources by name. Reserve the environment ranges in [dev.json](apps/files/dev.json) outside the management network.
- Copy [settings.example.json](settings.example.json) to a private absolute path outside Git. Set a real billing ID, numeric folder ID as a string, project prefix, `enabled: true` and a UTC `installerExpiresAt` within six hours, formatted like `2026-12-13T17:00:00Z`. Reserve enough time for cluster creation. The installer binding is conditional and expires at that time, even if the job fails. It is a short-lived administrative grant on the child platform project.
- Keep `groups` empty for a pilot without human access. To enable it at the outset, map `orders-engineering` to the approved group email after setting up Google Groups for GKE. The role bindings permit cluster discovery, project metrics and namespace observation. An email address alone cannot verify membership.
- With a confirmed management kubeconfig context, use `scripts/install-settings.sh MANAGEMENT_CONTEXT /private/path/settings.json`. This validates and installs the `environment-settings` Secret in `environments`. Only service identifiers and the time window belong there. Never add keys, tokens or passwords. Treat local rendered manifests as private because they contain account identifiers.

### Activation

Enable development by reviewing and merging the change to `enabled` in [dev.json](apps/files/dev.json). Both enable flags must be true. There are no child Terraform resources. The Python jobs use pinned image digests and download checksum-verified Helm, kubectl and Argo CD chart archives. Permit HTTPS access to Google APIs, Docker Hub, dl.k8s.io, get.helm.sh and GitHub including release assets. This pilot uses upstream images through NAT on the workload side. Management Terraform retains its own image caches.

1. `environment-writer-dev` creates Config Connector objects in dependency order and waits for each generation to report Ready. It has no Kubernetes delete or update permission. Replays check the original request fingerprints. Changed inputs on an existing object require an explicit migration.
2. `child-installer-dev` reads the observed cluster endpoint and compares it with the GKE API. It uses a short-lived metadata token and a temporary kubeconfig. It refuses a foreign installation and keeps the separate workload release list under the child root’s control. The job waits for the child root to sync. Confirm actual policy admission and workload health separately.
3. Monitor `kubectl -n environments logs job/environment-writer-dev` and `kubectl -n environments logs job/child-installer-dev` in the management context. Inspect only redacted status details when diagnosing failures. There is no automatic rollback of cloud objects.

### Retry and retirement

A failed sync can be retried after fixing its prerequisite. If the window has expired, an administrator must install a newly reviewed expiry and request another sync. The role from the previous window remains ineffective after expiry. No automatic renewal occurs. Secret updates alone do not trigger a sync. A retry with unchanged inputs verifies owner markers and resumes incomplete creation.

The writer sets `deletion-policy: abandon`. Disabling jobs or removing a file leaves provisioned infrastructure in place, including its costs. Retire work through a separately approved inventory and cleanup. Before restoring lost management state, disable automated sync, fence previous writers and verify resource IDs. The in-cluster markers alone cannot detect a complete loss of both clusters.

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
