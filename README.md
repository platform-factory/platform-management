# Platform Factory management cluster

Terraform bootstraps the management cluster and its Argo CD root. Management runs Config Connector and two temporary jobs for each requested environment. The first job, the writer, declares the projects, the cluster, and its machines. The second job, the installer, installs a local Argo CD in the workload cluster. Each workload cluster then runs the services listed in [platform-apps](https://github.com/platform-factory/platform-apps), under the rules in the [platform-config fleet folder](https://github.com/platform-factory/platform-config/tree/main/fleet).

Management also applies [platform-access](https://github.com/platform-factory/platform-access), which holds what the machines can do and who can upload images. It uses a separate Google identity, `pf-platform-access`, in its own namespace. That limits mistakes. It doesn't contain a takeover, because whoever controls this cluster controls both identities. The [management Terraform in platform-bootstrap](https://github.com/platform-factory/platform-bootstrap/tree/main/management) creates that identity, so run its `admin` step before the first sync here. Two kinds of grant stay in this repository because they come from private settings: the expiring installer grant and team grants.

Management has [a rule for Kubernetes' garbage collector](apps/templates/garbage-collector.yaml), the program that deletes what belongs to a deleted object. The rule is Google's workaround for [GCP-2026-095](https://docs.cloud.google.com/kubernetes-engine/security-bulletins#gcp-2026-095). The workload clusters get the same rule from platform-config. Remove it when management's control plane has a version that the bulletin lists as fixed.

Management applies [platform-network](https://github.com/platform-factory/platform-network) too. It lists each environment's network, its public address if it has one, and the private way for logs and metrics to reach `shared-prod`. It uses the same namespace and the same Google identity as the writer, because each cluster names its network there. The writer waits for these objects and never creates them. It still attaches each domain's project to the shared network, because it also creates those projects.

Each request plans a Shared Virtual Private Cloud (VPC) host project, a Google Kubernetes Engine (GKE) cluster, and one attached project for each approved domain. The [offline installation trial](https://github.com/platform-factory/platform-factory/blob/main/docs/releases/adoption-candidate/README.md) tests this with other organizations, teams, and workloads. A plan gives nobody permission to deploy.

[Falco](https://github.com/platform-factory/platform-config/tree/main/fleet/falco) watches the programs on this cluster's machines, and reports what looks like an attack. It blocks nothing. To update it, change `falcoRevision` in [`apps/values.yaml`](apps/values.yaml) to a commit that every environment already runs.

## Environments

Every `apps/files/ENVIRONMENT_FOLDER.json` file declares one environment. `ENVIRONMENT_FOLDER` is the environment's short folder name, such as `staging`. There is no other list of environments here. This installation declares five, and all of them have `bootstrap` set to `false`. The two shared ones were created on December 31, 2026. For their purpose, see the architecture decision record (ADR) [ADR-0038: Two environments for shared services](https://github.com/platform-factory/platform-factory/blob/main/docs/adr/0038-two-shared-services-environments.md).

The following table lists the five declarations. `DOMAIN_NAME` is the name of a domain, such as `orders`.

| Declaration | Environment | Cluster | Project suffixes |
|---|---|---|---|
| [`dev.json`](apps/files/dev.json) | `development` | `dev-primary` | `-dev-platform`, `-dev-DOMAIN_NAME` |
| [`staging.json`](apps/files/staging.json) | `staging` | `staging-primary` | `-staging-platform`, `-staging-DOMAIN_NAME` |
| [`prod.json`](apps/files/prod.json) | `production` | `prod-primary` | `-prod-platform`, `-prod-DOMAIN_NAME` |
| [`sharednp.json`](apps/files/sharednp.json) | `shared-nonprod` | `sharednp-primary` | `-sharednp-platform`, `-sharednp-DOMAIN_NAME` |
| [`sharedprd.json`](apps/files/sharedprd.json) | `shared-prod` | `sharedprd-primary` | `-sharedprd-platform`, `-sharedprd-DOMAIN_NAME` |

You choose the names and how many there are. `production: true` is what allows a public address, whatever the environment is called. The two shared environments run tools in the `observe` domain. Each collects its own logs and metrics. The application environments also send theirs to `shared-prod`. Management doesn't send to that receiver.

> **Caution:** Keep the file for as long as the environment exists. It also reserves the environment's address ranges.

### Add an environment

Pick a name, such as `live`, and a folder. The folder can be the same word as the name. The following rules apply:

- The folder is part of every name in Google Cloud, so it is one short word of lowercase letters and digits, without a hyphen.
- Neither can be a word that YAML reads as true, false, or nothing, such as `no` or `on`.
- A project ID can have at most 30 characters: your prefix, the folder, and the longest domain name (or `platform`), with a hyphen between them.

Steps 1 to 5 create nothing and cost nothing. In steps 3 and 4, change `scripts/check.py` in a pull request of its own first, because those repositories refuse both changes in one.

> **Caution:** Step 4 stops the [platform-access comparison](https://github.com/platform-factory/platform-access#what-the-comparison-reads) for every environment, including the ones that already run. From the first merge in that step until step 8 has created all the new projects, the comparison ends with `not found` and checks nothing. Run it just before that merge. To check the running environments between that merge and step 8, run it from the commit before the merge.

To add the environment, change each repository in this order:

1. **[platform-config](https://github.com/platform-factory/platform-config/tree/main/fleet#environments-and-paths).** Add the environment under `environments` in `fleet/dev/values.yaml`. Copy `values-staging.yaml` to `values-ENVIRONMENT_NAME.yaml`, and change the name inside. `ENVIRONMENT_NAME` is the name that you picked.
2. **[platform-domains](https://github.com/platform-factory/platform-domains).** Add the name to `environments` in `catalog.yaml`, and to the `domain.yaml` file of every domain that can run there.
3. **[platform-network](https://github.com/platform-factory/platform-network#add-an-environment).** Add the environment to `ENVIRONMENTS` in `scripts/check.py`. Then copy a folder, and choose address ranges that nothing else uses.
4. **[platform-access](https://github.com/platform-factory/platform-access#add-an-environment).** Add the environment to `ENVIRONMENTS` in `scripts/check.py`, with its domains. Then copy a folder, and add its grant in `images/pull.yaml`. Merge the grant, but don't sync it until you have verified project ownership, as described in the [Activation](#activation) section.
5. **This repository.** Copy `staging.json` to `ENVIRONMENT_FOLDER.json`, and leave `bootstrap` at `false`. In the copy, make the following changes:
   - Change `environment`, `production`, and `cluster`.
   - Use the `ranges` from step 3, with the same number after each slash as staging has.
   - If the environment is production, remove `spot`. Staging runs on [Spot machines](#spot-machines), which Google can take back at any time.
   - For a public address, add [the two public fields](#public-web-addresses).
   - Replace `domainRevision` and `registryDigest`, which still have staging's values. To make yours, see the [Installation inputs](#installation-inputs) section. The writer refuses to start until both are right.
6. **All five repositories.** Put checkouts of the other four side by side in one folder, and then compare all five:

   ```bash
   python3 scripts/check_repositories.py FOLDER
   ```

   Replace `FOLDER` with the path of the folder that holds the four checkouts.

   The script reads files only. Run it again whenever one of the five changes an environment, because nothing runs it for you.
7. Move `management-root` to the merged commit, and then sync it while `bootstrap` is still `false`.
8. Create the environment as described in the [Authority and private settings](#authority-and-private-settings) and [Activation](#activation) sections. That is where the costs start.

Services don't move there by themselves. Publish a new path in platform-config that includes the environment, and move every cluster to that commit before a service names the path.

Region, zone, and machine size are the same for every environment. The optional secret delivery and application telemetry charts in platform-config support only `development`, `staging`, and `production`. The [machine-level log collector](https://github.com/platform-factory/platform-config/tree/main/fleet/tools) runs separately. Before the first sync, review which environments send logs and metrics.

## Installation inputs

The following sections describe what to supply for each environment and what to check.

### Registry

Supply the `registry` object in the private settings for the environment. It contains the following fields:

- `gitOwner`: the adopter's GitHub owner name, in lowercase.
- `revision`: one reviewed commit of platform-domains.
- `domains`: the selected domain records at that commit. Each included domain must authorize the requested environment.
- `bindings`: a list that you leave empty on a new installation. It doesn't choose which services run: the cluster runs every service that platform-apps lists for its domains. The optional secret delivery and application telemetry rules in platform-config still use it. Any row that you do list must still be valid, or nothing renders.

In the environment declaration, set the following fields:

- `domainRevision`: the same commit as `revision`.
- `registryDigest`: the SHA-256 of the entire registry object, serialized with `json.dumps(snapshot, sort_keys=True, separators=(",", ":"))`.

The reviewed environment declaration and the private settings must agree. A checksum can detect changes. Independent approval and an authenticated registry read are separate requirements. Never derive privileges from a proposed workload.

### Organization and fleet revision

The Terraform root passes its organization to management. The writer and installer require that same organization in private settings.

In those settings, set `fleetRevision` to the full reviewed commit of the adopter's platform-config. The child root points to that repository at that revision and uses manual synchronization. Each environment selects its corresponding values file. After its root is synced, a new cluster deploys the services that platform-apps already lists for its domains and environment. Before any approved live sync, authenticate private reads separately.

### Preview of a request

To see what a request would create, use a local copy of the declaration with `enabled: true`, `bootstrap: true`, and the two reviewed registry pins. Run `plan.py render` with `--environment PATH` and the intended management identity variables. `PATH` is the path of that local copy. The command makes no cloud calls. Keep outputs private.

### Production

You create production the same way as staging. Nothing here checks who approves a production release: each service repository does that. Before requesting production, confirm that the service repository's [approval rule for production releases](https://github.com/platform-factory/hello-world#approve-production-releases) is turned on. A merge in platform-apps can start a service in production too, so protect its `main` branch as well.

### Historical installations

Use the adopter configuration on new installations. Its handoff changes the root source contract. Leave historical installations retired, and plan a separate migration that reads back effective access. The reference region, zone, cluster shape, and installer chart version still apply.

## Initial installation

Restrict writes and approvals in this repository to trusted platform administrators. Changing this code can exercise cloud privileges. [Management Terraform](https://github.com/platform-factory/platform-bootstrap/tree/main/management) installs Argo CD and its `management-root` `Application`, with the management project and service account names as chart values. It owns the `environments` namespace.

Start with `bootstrap` set to `false` in every declaration. The chart installs the operator, its namespaced configuration, the plan ConfigMap, and two job identities. While no bootstrap is requested, the job Roles remain empty.

Use a cluster without the Config Connector add-on or an existing controller. The [operator manifest](apps/files/operator.yaml) is the unmodified `operator-system/configconnector-operator.yaml` file in the [Config Connector operator 1.156.0 bundle (tar.gz)](https://storage.googleapis.com/configconnector-operator/1.156.0/release-bundle.tar.gz). Its SHA-256 is `674ea70d8d191fb0998df277f0c14fb9c7a3347b900bf6191aa7b02fc6a6a443`. The template checks this digest.

### Authority and private settings

Before you write private settings, prepare the following:

- **Controller authority.** Bind only the namespaced controller in `cnrm-system` to the management Config Connector identity. The identity needs the following permissions:
  - Project creation and [Shared VPC administration](https://docs.cloud.google.com/vpc/docs/provisioning-shared-vpc) on an isolated folder
  - Billing linkage on the chosen account
  - The necessary service usage, Identity and Access Management (IAM), network, node identity, and GKE permissions in the new projects

  After creation, check effective grants. [Project creator ownership](https://docs.cloud.google.com/resource-manager/docs/access-control-proj) can confer wider access than needed. Review those grants independently.
- **Project IDs.** Before a new installation, verify that every derived project ID is unused. Config Connector can acquire existing resources by name.
- **Network ranges.** Reserve the network ranges in the declaration, and use the same ones in platform-network. The planner checks them against the other environments and management defaults. The writer stops if the two places differ. Check routes to other connected networks independently.
- **Team access.** For team access, see [Assign an existing Google Group to Orders](docs/domain-groups.md). For a pilot without human access, keep `groups` empty. To enable team access at the outset, set up Google Groups for GKE, and then map each selected owner group to its approved primary email. The role bindings permit cluster discovery, project metrics, and namespace observation. An email address alone can't verify membership.

To install the private settings, follow these steps for each environment:

1. Make a separate copy of [`settings.example.json`](settings.example.json) at a private absolute path outside Git.
2. In the copy, supply the following values:
   - The billing ID.
   - The numeric folder ID, as a string.
   - The project prefix. It has 3 to 15 characters, and fewer when that is what keeps every project ID within 30.
   - `enabled: true`.
   - A UTC `installerExpiresAt` within six hours, formatted like `2026-12-13T17:00:00Z`. For a new, fully billed installation, the [preflight check](scripts/preflight.py) requires more than 85 minutes left in that six-hour window.
   - The environment's name in the additional field `"environment"`, such as `"staging"`. An omitted environment means development. The reserved-project shortcut applies only to development.

   Never add keys, tokens, or passwords. Treat rendered plans as private.
3. Independently match the project, cluster, and API endpoint in `MANAGEMENT_CONTEXT` to the approved management installation. `MANAGEMENT_CONTEXT` is the management cluster's `kubectl` context.
4. Run only the command for the intended environment:

   ```bash
   # Development
   scripts/install-settings.sh "$MANAGEMENT_CONTEXT" /private/path/development.json
   # Staging
   scripts/install-settings.sh "$MANAGEMENT_CONTEXT" /private/path/staging.json staging
   # Production
   scripts/install-settings.sh "$MANAGEMENT_CONTEXT" /private/path/production.json production
   ```

   For another environment, the last word is its name, not its folder.

   The [settings script](scripts/install-settings.sh) checks the settings, environment name, namespace, and presence of `management-root`. Those checks alone can't distinguish two management clusters.

### Activation

The following sections describe how to prepare a request, turn it on, and complete the handoff.

#### Prepare the request

Before you merge a new request, follow these steps:

1. Follow the checks in the [Rehearse an isolated handoff](#rehearse-an-isolated-handoff) section.
2. Confirm billing capacity.
3. If installations share this branch, include the intended project hash in `managementTarget`. Omitting it targets every installation on that branch.
4. While `bootstrap` is still `false`, sync `management-root` at a commit that contains the environment's file. The environment's Argo CD applications for platform-network and platform-access appear after it.
5. Merge and sync the environment's folder in [platform-network](https://github.com/platform-factory/platform-network). The writer looks for fixed names, such as `dev-vpc` and `dev-subnet`.
6. Merge the new cluster's grants in [platform-access](https://github.com/platform-factory/platform-access), and sync the environment's own folder. The names of each environment's two machine grants there, such as `dev-node-runtime` and `dev-node-pull`, are fixed, because the writer looks for them.

   > **Warning:** Wait to sync `access-images`. A project ID can belong to another organization. Applying the registry grant too early could let its machines read your images.

The network and the grants show errors until the project, its APIs, and its machine account exist. Then they turn Ready by themselves, because Config Connector keeps trying. It tries again within about two minutes after an error from Google. An object that waits for another object can take up to 15 minutes to notice it, and several can wait in a row. If the writer runs out of time, sync again. It continues where it stopped.

#### Turn on the request

To turn on the request, follow these steps:

1. Confirm that `fleetRevision` in the private settings is a commit where the child chart lists the environment and has its values file, such as [`values-staging.yaml`](https://github.com/platform-factory/platform-config/blob/main/fleet/dev/values-staging.yaml). Every environment uses the shared chart path `fleet/dev`. Development needs no values file, because the chart's defaults are for it.
2. Confirm that platform-apps lists only services that should run there.
3. Review a change that sets both `enabled` and `bootstrap` to `true` in the intended environment's declaration. Leave the other declarations unchanged.
4. Merge the change, move `management-root` to the merged commit, and then run a full sync. The sync starts the writer job, and then the installer job.

The Python jobs use pinned image digests, and download checksum-verified archives of Helm, `kubectl`, and the Argo CD chart. Permit HTTPS access to Google APIs, Docker Hub, dl.k8s.io, get.helm.sh, and GitHub, including release assets. Workload nodes can reach upstream images through Network Address Translation (NAT).

#### Complete the handoff

To complete the handoff, follow these steps:

1. Watch the writer job. It does the following, in order:
   1. It looks for the environment's network and for the two grants that the cluster's machines need. It stops if one is missing, or if a grant, or the network's project, region, public domain, or ranges, doesn't match the settings.
   2. It creates Config Connector objects in dependency order, and waits for each generation to report Ready. Before it attaches a domain's project or creates the cluster, it waits until the network and the two grants are Ready.

   The writer has no Kubernetes delete or update permission. Replays check the original request fingerprints. Changed inputs on an existing object require an explicit migration.
2. After project creation, and before you sync `access-images`, verify the following in Google Cloud:
   - The platform project is in your folder.
   - The node service account belongs to that project.

   Check every such grant in the reviewed revision, because the sync applies the entire `images` folder.
3. Only after those checks pass, sync `access-images`, and verify image access. The writer checks the two machine grants, but it doesn't check registry access.
4. Watch the installer job. It compares the observed cluster endpoint with the GKE API. It uses a short-lived metadata token and a temporary kubeconfig file. It refuses a foreign installation, and verifies the installed source and paused sync setting.

   All environments use the same management service accounts. The conditional installer grant applies to the selected platform project. To avoid overlapping access, schedule separate windows.
5. Complete an independently authorized manual sync, and check the actual deployed revision and health.
6. In the management `environments` namespace, check `environment-writer-ENVIRONMENT_FOLDER` and `child-installer-ENVIRONMENT_FOLDER`, such as `environment-writer-staging`.
7. Independently confirm the VPC attachment, the cluster identity, the child `argocd/workload-root`, and each domain project and namespace. In this step and the preceding one, inspect only redacted status details.
8. Run the [platform-access comparison](https://github.com/platform-factory/platform-access#what-the-comparison-reads). The writer trusts the Ready mark on the network and the two machine grants. The mark on a grant can stay for a while after the grant is gone from Google Cloud. There is no automatic rollback of cloud objects.
9. After a successful handoff, keep `enabled: true`, set `bootstrap: false`, and merge the change. Move `management-root` to the merged commit, and then sync it. Until you do, every full sync starts that environment's jobs again. The child cluster's root sync remains manual.
10. After all environments have `bootstrap: false`, verify that the following Roles have empty rules:
    - `child-installer` and `environment-writer` in the `environments` namespace
    - `environment-writer` in the `platform-access` namespace

The conditional installer grant expires at its original cutoff. To revoke it early, follow these steps:

1. Verify the completed job, project, service account, and exact condition.
2. Retire only the matching Config Connector `IAMPolicyMember` object, with its existing abandon policy.
3. Remove that exact conditional IAM binding.
4. Check that the installer has no remaining Container Admin binding in the child project.

### Buckets

A service asks for a bucket in its own repository, in `resources/ENVIRONMENT_FOLDER/storage.yaml`. Management makes the bucket, so a workload cluster needs neither Config Connector nor rights in Google Cloud. For more information about the request, see [Disks and buckets](https://github.com/platform-factory/platform-config/tree/main/fleet#disks-and-buckets) in platform-config.

An environment gives a bucket only to the services that its declaration names, as in the following example:

```json
"buckets": {
  "platformProject": "example-live-platform",
  "platformNumber": "123456789012",
  "revision": "PLATFORM_CONFIG_COMMIT",
  "services": ["observe/loki", "observe/mimir"]
}
```

The object has the following fields:

- `platformProject`: the environment's platform project.
- `platformNumber`: the number of that project. Google picks it when the project is created, so add `buckets` after that. To read the number, run `gcloud projects describe "$PLATFORM_PROJECT" --format='value(projectNumber)'`, where `PLATFORM_PROJECT` is the platform project's ID.
- `revision`: the commit whose `fleet/storage` chart turns a request into objects. Replace `PLATFORM_CONFIG_COMMIT` with a commit of platform-config. The chart decides what is possible: one private bucket in the domain's own project, and access for that service's own workloads.
- `services`: the services that get a bucket. Each must also have `bucket: true` under `allowances` in platform-config, which opens the network. The `scripts/check_repositories.py` script compares the two.

After a `management-root` sync, each service has an `Application` named `bucket-ENVIRONMENT_FOLDER-DOMAIN_NAME-SERVICE_NAME`, such as `bucket-live-observe-loki`. Read what it would change, and then sync it. The bucket needs Google's storage service, which is on in every new project.

A later change to the request waits for the next sync. If the request asks for less, sync with **Prune**, or the old access stays. Nothing here deletes a bucket: if you take the service out of the list, the bucket stays, with its data and its cost.

### Public web addresses

Only an environment marked `production: true` can be public. In its declaration, here [`prod.json`](apps/files/prod.json), set both of the following fields, or remove both to keep it private:

- `publicDomain`: a domain that you control. This project uses `juniperbaylabs.com`, which belongs to a made-up company.
- `publicClientCas`: the root certificates that the gateway trusts. The gateway refuses every caller without a client certificate that one of them signed. These certificates are public. Keep every private key out of Git.

Put a proxy that holds the client certificate in front of the gateway. To learn why this project uses Cloudflare, and why visitors sign in there first, see [ADR-0029: Cloudflare in front of production](https://github.com/platform-factory/platform-factory/blob/main/docs/adr/0029-cloudflare-in-front-of-production.md).

The address itself comes from `prod/edge.yaml` in platform-network. Use the same domain there, and sync it before you request production. The writer waits for the following objects, all named `prod-edge`, or `ENVIRONMENT_FOLDER-edge` for another environment:

- A global IP address.
- A certificate for every name directly under the domain.
- A Cloud Armor web firewall that blocks SQL injection.

The installer passes both fields to the production cluster, which adds the gateway. The [edge-config](https://github.com/platform-factory/edge-config) repository decides which services get an address.

#### Web firewall limits

The firewall skips Cloudflare's sign-in cookie, whose random token looks like an attack, and checks everything else. Cloudflare checks that cookie only on addresses that require sign-in. Before you open an address to everyone, confirm that its service reads no cookies. If it does, give it a firewall policy without this exception.

The firewall also logs, but doesn't yet refuse, requests that come from outside Cloudflare's addresses. This is a backup in case the client certificate's key leaks. It can't replace the certificate, because every Cloudflare customer shares those addresses. If you use another proxy, replace Cloudflare's addresses in `prod/edge.yaml` with its own.

To see what the firewall would refuse, search the platform project's logs for `jsonPayload.previewSecurityPolicy.outcome="DENY"`. Before you enforce the rule, do the following:

1. Sign in from several places.
2. Confirm that the search finds none of those visits.
3. Compare the ranges with [Cloudflare's list of IPv4 ranges](https://www.cloudflare.com/ips-v4).

After you enforce the rule, a missing range means that some visitors get an HTTP `403` status code.

#### Connect the domain

Management doesn't change DNS or Cloudflare. After the writer finishes, read the address and the DNS record that Google needs. `PLATFORM_PROJECT` is the platform project's ID.

```bash
gcloud compute addresses describe prod-edge --global --project "$PLATFORM_PROJECT" --format='value(address)'
gcloud certificate-manager dns-authorizations describe prod-edge --project "$PLATFORM_PROJECT" --format='value(dnsResourceRecord.name,dnsResourceRecord.data)'
```

Then follow these steps where the domain's DNS is managed. `PUBLIC_DOMAIN` is the value of `publicDomain`.

1. Add the name that the second command prints as a `CNAME` record with the value that it prints. In Cloudflare, set the record to **DNS only**. Keep it for good, because Google needs it to renew the certificate.
2. Wait for Google to issue the certificate. HTTPS doesn't work before then. Config Connector asks for the certificate before your record exists, so Google's first check can fail. Google tries again by itself, which took about 40 minutes in December 2026. Don't delete anything while you wait.
3. Call the address directly, with and without the client certificate. If a call without it gets any HTTP answer, stop here.
4. In Cloudflare, make the following changes:
   - Set encryption to **Full (strict)**.
   - Add the client certificate and its key as a zone certificate under **Authenticated Origin Pulls**.
   - Add a sign-in rule for `*.PUBLIC_DOMAIN`.
5. Add `*.PUBLIC_DOMAIN` as an `A` record with the address, set to **Proxied**. Do this only after the preceding steps. Until then, the domain doesn't lead to the gateway.
6. When the first service is published, test again while signed in. The web firewall gets traffic only after a service has an address.

The load balancer and firewall cost money while they exist, even with no traffic.

### Spot machines

To run an environment on Spot machines, set `spot` to `true` in its declaration. Spot machines cost less, but Google can take them back at any time. Development, staging, and `shared-nonprod` use them. Production and `shared-prod` use regular machines. For the reasons, see [ADR-0030: Spot machines outside production](https://github.com/platform-factory/platform-factory/blob/main/docs/adr/0030-spot-machines-outside-production.md).

A Spot pool is named `CLUSTER_NAME-spot` instead of `CLUSTER_NAME-pool`, because Google can't switch an existing pool. `CLUSTER_NAME` is the name of the environment's cluster. Changing `spot` later therefore adds a pool and leaves the old one running. To finish the move, follow these steps:

1. Wait for the new pool to be Ready.
2. Drain the old machine, and run the environment's live test.
3. In the management cluster, delete the old `ContainerNodePool` object. Its abandon policy leaves the pool itself in place.
4. In Google Cloud, delete the old pool. If you do this before step 3, Config Connector creates the pool again.

### Retry and retirement

For an incomplete handoff, see [Workload installer access](scripts/installer-window.md). Secret updates alone don't trigger a sync. A retry with unchanged inputs verifies owner markers and resumes incomplete creation. There is no automatic access renewal.

The writer sets `deletion-policy: abandon`. Turning off jobs or removing a file leaves provisioned infrastructure in place, including its costs. Retire work through a separately approved inventory and cleanup.

Before you restore lost management state, turn off automated sync, fence previous writers, and verify resource IDs. The in-cluster markers alone can't detect a complete loss of both clusters.

To track usage across the installation and reconcile delayed charges after retirement, use the [project cost report](docs/project-costs.md).

## Offline checks

The checks need Python 3.11 or later, PyYAML, jsonschema, and Helm 3. If the Helm binary is outside your path, set `HELM` to its location. Then run the tests and the schema check:

```bash
python3 -m unittest discover -s tests -v
python3 tests/check_schemas.py
```

The second command fetches and verifies seven [upstream custom resource definitions (CRDs)](https://github.com/GoogleCloudPlatform/k8s-config-connector/tree/e054b6f9780990ef3e60aa0cd17be8fa964cfdc0/config/crds/resources) against the generated resources. For offline structural checks, supply `--cache DIRECTORY`, where `DIRECTORY` contains the files listed in [`schema-sha256.json`](tests/schema-sha256.json). Neither test needs credentials or writes to a cluster. Generated fixtures contain synthetic project and billing IDs.

### Private test with a reserved Orders project

For the platform-owned, data-free development fixture, the private settings can explicitly include `"reserveOrdersOnly": true` and an empty `groups` mapping. The platform project still needs billing.

The writer creates and checks the Orders project under the selected folder. For that project, it omits billing linkage, API enablement, Shared VPC service attachment, and team grants. The namespace can run the smoke test. Project readiness in this mode means only that its identity is reserved. This mode can't validate a fully connected domain.

For ordinary provisioning, keep the flag absent. It never turns on automatically after a failure. Don't use it to detach billing. The writer rejects changes to previously created project requests. Before an operator changes the existing declaration, a transition requires separate verification of the project ID, folder, current billing state, and ownership.

### Rehearse an isolated handoff

For a new installation, use a private settings file with the same prefix as the management project. The following checks use the operator's existing `gcloud` access:

```bash
python3 scripts/preflight.py "$PRIVATE_SETTINGS" "$MANAGEMENT_PROJECT" --linked-project-limit "$LINK_LIMIT"
printf %s "$MANAGEMENT_PROJECT" | shasum -a 256
```

The commands use the following variables:

- `PRIVATE_SETTINGS`: the path of the private settings file
- `MANAGEMENT_PROJECT`: the ID of the management project
- `LINK_LIMIT`: the account limit on linked projects, which must come from billing administration

A successful listing shows current links only. If you omit the limit and the other checks pass, the check returns status `3`. The check can't reserve quota, rule out invisible IDs, or guarantee regional capacity.

When multiple installations follow this branch, include the 64-character hash in the declaration as `managementTarget` alongside `bootstrap: true`. The hash selects a project and carries no authorization. Both jobs check it again. Other installations render no jobs or bootstrap rules for that request. Legacy requests without this key target every installation. Merge the targeting support before a scoped request. Before the next installation, retire the request by restoring `bootstrap: false`.
