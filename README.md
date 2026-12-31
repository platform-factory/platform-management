# Platform Factory management cluster

Terraform bootstraps the management cluster and its Argo CD root. Management runs Config Connector and two temporary jobs for each requested environment. The first job, the writer, declares the projects, the cluster and its machines. The second installs a local Argo CD in the workload cluster. Each workload cluster then runs the services listed in [platform-apps](https://github.com/platform-factory/platform-apps), under the rules in [platform-config](https://github.com/platform-factory/platform-config/tree/main/fleet).

Management also applies [platform-access](https://github.com/platform-factory/platform-access), which holds what the machines may do and who may upload images. It uses a separate Google identity, `pf-platform-access`, in its own namespace. That limits mistakes. It does not contain a takeover, because whoever controls this cluster controls both identities. [platform-bootstrap](https://github.com/platform-factory/platform-bootstrap/tree/main/management) creates that identity, so run its `admin` step before the first sync here. Two kinds of grant stay in this repository because they come from private settings: the expiring installer grant and team grants.

Management applies [platform-network](https://github.com/platform-factory/platform-network) too. It lists each environment's network, its public address if it has one, and the private way for logs and metrics to reach `shared-prod`. It uses the same namespace and the same Google identity as the writer, because each cluster names its network there. The writer waits for these objects and never creates them. It still attaches each domain's project to the shared network, because it also creates those projects.

Each request plans a Shared VPC host project, a GKE cluster and one attached project for each approved domain. The [multi-domain trial](https://github.com/platform-factory/platform-factory/blob/main/docs/releases/adoption-candidate/README.md) tests this offline with other organizations, teams and workloads. A plan gives nobody permission to deploy.

## Environments

Every `apps/files/<folder>.json` is one environment. There is no other list of them here. This installation declares five, and all of them have `bootstrap` switched off. The two shared ones were created on 31 December 2026. [ADR-0038](https://github.com/platform-factory/platform-factory/blob/main/docs/adr/0038-two-shared-services-environments.md) says what they are for.

| Declaration | Environment | Cluster | Project suffixes |
|---|---|---|---|
| [dev.json](apps/files/dev.json) | `development` | `dev-primary` | `-dev-platform`, `-dev-<domain>` |
| [staging.json](apps/files/staging.json) | `staging` | `staging-primary` | `-staging-platform`, `-staging-<domain>` |
| [prod.json](apps/files/prod.json) | `production` | `prod-primary` | `-prod-platform`, `-prod-<domain>` |
| [sharednp.json](apps/files/sharednp.json) | `shared-nonprod` | `sharednp-primary` | `-sharednp-platform`, `-sharednp-<domain>` |
| [sharedprd.json](apps/files/sharedprd.json) | `shared-prod` | `sharedprd-primary` | `-sharedprd-platform`, `-sharedprd-<domain>` |

You choose the names and how many there are. `production: true` is what allows a public address, whatever the environment is called. The two shared environments run tools in the `observe` domain. Each collects its own logs and metrics. The application environments also send theirs to `shared-prod`. Management does not send to that receiver.

**Keep the file for as long as the environment exists.** It also reserves the environment's address ranges.

### Add an environment

Pick a name, such as `live`, and a folder. The folder is part of every name in Google Cloud, so it is one short word of lowercase letters and digits, without a hyphen. It can be the same word. Neither can be a word that YAML reads as true, false or nothing, such as `no` or `on`. A project ID may have at most 30 characters: your prefix, the folder and the longest domain name (or `platform`), with a hyphen between them.

Steps 1 to 5 create nothing and cost nothing. In steps 3 and 4, change `scripts/check.py` in a pull request of its own first, because those repositories refuse both in one.

1. **[platform-config](https://github.com/platform-factory/platform-config/tree/main/fleet#environments-and-paths).** Add it under `environments` in `fleet/dev/values.yaml`. Copy `values-staging.yaml` to `values-<name>.yaml` and change the name inside.
2. **[platform-domains](https://github.com/platform-factory/platform-domains).** Add the name to `environments` in `catalog.yaml`, and to the `domain.yaml` of every domain that may run there.
3. **[platform-network](https://github.com/platform-factory/platform-network#add-an-environment).** Add it to `ENVIRONMENTS` in `scripts/check.py`. Then copy a folder, and choose address ranges that nothing else uses.
4. **[platform-access](https://github.com/platform-factory/platform-access#add-an-environment).** Add it to `ENVIRONMENTS` in `scripts/check.py`, with its domains. Then copy a folder and add its grant in `images/pull.yaml`. Merge the grant now and [wait to sync it](#activation) until you have verified project ownership.
5. **Here.** Copy `staging.json` to `<folder>.json`, and leave `bootstrap` at `false`.
   - Change `environment`, `production` and `cluster`.
   - Use the `ranges` from step 3, with the same number after each slash as staging has.
   - Remove `spot` if it is production. Staging runs on [Spot machines](#spot-machines), which Google can take back at any time.
   - For a public address, add [the two public fields](#public-web-addresses).
   - `domainRevision` and `registryDigest` still have staging's values. The [installation inputs](#installation-inputs) say how to make yours. The writer refuses to start until they are right.
6. **Compare all five.** Put checkouts of the other four side by side in one folder, then run this. It reads files only. Run it again whenever one of the five changes an environment, because nothing runs it for you.

   ```sh
   python3 scripts/check_repositories.py FOLDER
   ```

Then move `management-root` to the merged commit, and create the environment with the [private settings](#authority-and-private-settings) and [activation](#activation) below. That is where the costs start.

Services do not move there by themselves. Publish a new path in platform-config that includes it, and move every cluster to that commit before a service names the path.

Region, zone and machine size are the same for every environment. The optional secret delivery and application telemetry charts in platform-config support only `development`, `staging` and `production`. The [machine-level log collector](https://github.com/platform-factory/platform-config/tree/main/fleet/tools) runs separately. Review which environments send logs and metrics before the first sync.

## Installation inputs

- Supply the `registry` object in the private settings for this environment. It contains the lowercase adopter `gitOwner`, one reviewed commit of platform-domains as `revision`, the selected domain records at that commit in `domains`, and a `bindings` list. Each included domain must authorize the requested environment. Leave `bindings` empty on a new installation. It no longer chooses which services run: the cluster runs every service that platform-apps lists for its domains. The optional secret delivery and application telemetry rules in platform-config still use it. Any row you do list must still be valid, or nothing renders.
- Set `domainRevision` to that revision and `registryDigest` to the SHA-256 of the entire registry object serialized with `json.dumps(snapshot, sort_keys=True, separators=(",", ":"))`. The reviewed environment declaration and the private settings must agree. A checksum can detect changes. Independent approval and an authenticated registry read are separate requirements. Never derive privileges from a proposed workload.
- The Terraform root passes its organization to management. The writer and installer require that same organization in private settings. Set `fleetRevision` in those settings to the full reviewed commit of the adopter’s platform-config. The child root points to that repository at that revision and uses manual synchronization. Each environment selects its corresponding values file. Once its root is synced, a new cluster deploys the services that platform-apps already lists for its domains and environment. Authenticate private reads separately before any approved live sync.
- To see what a request would create, use a local copy of the declaration with `enabled: true`, `bootstrap: true` and the two reviewed registry pins. Run `plan.py render` with `--environment PATH` and the intended management identity variables. It makes no cloud calls. Keep outputs private.
- Production is created the same way as staging. Nothing here checks who approves a production release: each service repository does that. Before requesting production, confirm that its [approval rule](https://github.com/platform-factory/hello-world#approve-production-releases) is switched on. A merge in platform-apps can start a service in production too, so protect its `main` as well.
- Use the adopter configuration on new installations. The new handoff changes the root source contract. Leave historical installations retired and plan a separate migration with effective access readback. The reference region, zone, cluster shape and installer chart version still apply.

## Initial installation

Restrict writes and approvals in this repository to trusted platform administrators. Changing this code can exercise cloud privileges. [Management Terraform](https://github.com/platform-factory/platform-bootstrap/tree/main/management) installs Argo CD and its `management-root` application with the management project and service account names as chart values. It owns the `environments` namespace.

Start with `bootstrap` set to `false` in every declaration. The chart installs the operator, its namespaced configuration, the plan ConfigMap and two job identities. The job Roles remain empty with no bootstrap requested. Use a cluster without the Config Connector add-on or an existing controller. The [operator manifest](apps/files/operator.yaml) is the unmodified `operator-system/configconnector-operator.yaml` in the [1.156.0 bundle](https://storage.googleapis.com/configconnector-operator/1.156.0/release-bundle.tar.gz). Its SHA-256 is `674ea70d8d191fb0998df277f0c14fb9c7a3347b900bf6191aa7b02fc6a6a443`. The template checks this digest.

### Authority and private settings

- Bind only the namespaced controller in `cnrm-system` to the management Config Connector identity. It needs project creation and [Shared VPC administration](https://docs.cloud.google.com/vpc/docs/provisioning-shared-vpc) on an isolated folder, billing linkage on the chosen account, and the necessary service usage, IAM, network, node identity and GKE permissions in the new projects. Check effective grants after creation. [Project creator ownership](https://docs.cloud.google.com/resource-manager/docs/access-control-proj) can confer wider access than needed. Review those grants independently.
- Verify every derived project ID is unused before a new installation. Config Connector can acquire existing resources by name. Reserve the network ranges in the declaration, and use the same ones in platform-network. The planner checks them against the other environments and management defaults. The writer stops if the two places differ. Check routes to other connected networks independently.
- Make a separate copy of [settings.example.json](settings.example.json) per environment at a private absolute path outside Git. Supply the billing ID, numeric folder ID as a string, project prefix, `enabled: true` and a UTC `installerExpiresAt` within six hours, formatted like `2026-12-13T17:00:00Z`. Name the environment in the additional field `"environment"`, such as `"staging"`. An omitted environment means development. The prefix has 3 to 15 characters, and fewer when that is what keeps every project ID within 30. The reserved-project shortcut applies only to development. For a new, fully billed installation, the [preflight check](scripts/preflight.py) requires more than 85 minutes left in that six-hour window.
- Use the [existing Google Group guide](docs/domain-groups.md) for team access. Keep `groups` empty for a pilot without human access. To enable it at the outset, map each selected owner group to its approved primary email after setting up Google Groups for GKE. The role bindings permit cluster discovery, project metrics and namespace observation. An email address alone cannot verify membership.
- Before writing private settings, independently match the project, cluster and API endpoint in `MANAGEMENT_CONTEXT` to the approved management installation. The [script](scripts/install-settings.sh) checks the settings, environment name, namespace and presence of `management-root`. Those checks alone cannot distinguish two management clusters. Run only the command for the intended environment. Never add keys, tokens or passwords. Treat rendered plans as private.

```sh
# Development
scripts/install-settings.sh "$MANAGEMENT_CONTEXT" /private/path/development.json
# Staging
scripts/install-settings.sh "$MANAGEMENT_CONTEXT" /private/path/staging.json staging
# Production
scripts/install-settings.sh "$MANAGEMENT_CONTEXT" /private/path/production.json production
```

For another environment, the last word is its name, not its folder.

### Activation

Before merging a new request, follow the [handoff checks](#rehearse-an-isolated-handoff). Confirm billing capacity. If installations share this branch, include the intended project hash in `managementTarget`. Omitting it targets every installation on that branch. Then prepare the two other repositories. Their Argo CD applications appear after the first `management-root` sync, so do that sync while `bootstrap` is still `false`.

- **Network.** Merge and sync the environment's folder in [platform-network](https://github.com/platform-factory/platform-network). The writer looks for fixed names, such as `dev-vpc` and `dev-subnet`.
- **Grants.** Merge the new cluster's grants in [platform-access](https://github.com/platform-factory/platform-access), and sync its own folder. **Wait to sync `access-images`.** A project ID can belong to another organization. Applying the registry grant too early could let its machines read your images. The names of each environment's two machine grants there, such as `dev-node-runtime` and `dev-node-pull`, are fixed, because the writer looks for them.

Both show errors until the project, its APIs and its machine account exist. Then they turn Ready by themselves, because Config Connector keeps trying. It tries again within about 2 minutes after an error from Google. An object that waits for another object can take up to 15 minutes to notice it, and several can wait in a row. If the writer runs out of time, sync again. It continues where it stopped.

Review a change setting **both** `enabled` and `bootstrap` to `true` in the intended environment's declaration. Leave the other declarations unchanged. Confirm that `fleetRevision` in the private settings is a commit where the child chart lists the environment and has its values file, such as [values-staging.yaml](https://github.com/platform-factory/platform-config/blob/main/fleet/dev/values-staging.yaml), and that platform-apps lists only services that should run there. Every environment uses the shared chart path `fleet/dev`. Development needs no values file, because the chart's defaults are for it.

The Python jobs use pinned image digests and download checksum-verified Helm, kubectl and Argo CD chart archives. Permit HTTPS access to Google APIs, Docker Hub, dl.k8s.io, get.helm.sh and GitHub including release assets. Workload nodes can reach upstream images through NAT.

1. The writer first looks for the environment's network and for the two grants the cluster's machines need. It stops if one is missing, or if a grant, or the network's project, region, public domain or ranges, does not match the settings. It then creates Config Connector objects in dependency order and waits for each generation to report Ready. Before it attaches a domain's project or creates the cluster, it waits until the network and the two grants are Ready. It has no Kubernetes delete or update permission. Replays check the original request fingerprints. Changed inputs on an existing object require an explicit migration.
2. **Check project ownership before syncing `access-images`.** After project creation, verify in Google Cloud that the platform project is in your folder and that the node service account belongs to it. Check every such grant in the reviewed revision because the sync applies the entire `images` folder. Only then sync it and verify image access. The writer checks the two machine grants, but it does not check registry access.
3. The installer compares the observed cluster endpoint with the GKE API. It uses a short-lived metadata token and a temporary kubeconfig. It refuses a foreign installation and verifies the installed source and paused sync setting. Complete an independently authorized manual sync and check the actual deployed revision and health. All environments use the same management service accounts. The conditional installer grant applies to the selected platform project. Schedule separate windows to avoid overlapping access.
4. Check `environment-writer-<folder>` and `child-installer-<folder>` in the management `environments` namespace, such as `environment-writer-staging`. Confirm the VPC attachment, cluster identity, child `argocd/workload-root`, each domain project and namespace independently. Inspect only redacted status details. Then run the [comparison](https://github.com/platform-factory/platform-access#what-the-comparison-reads) in platform-access. The writer trusts the Ready mark on the network and the two machine grants. The mark on a grant can stay for a while after the grant is gone from Google Cloud. There is no automatic rollback of cloud objects.
5. After a successful handoff, keep `enabled: true` and merge `bootstrap: false`. This retires that environment's hooks on future management syncs. The child cluster’s root sync remains manual. Once all environments have `bootstrap: false`, verify that the `child-installer` and `environment-writer` Roles in the `environments` namespace have empty rules, and the `environment-writer` Role in `platform-access` too.
6. The conditional installer grant expires at its original cutoff. To revoke it early, verify the completed job, project, service account and exact condition. Retire only the matching Config Connector IAMPolicyMember with its existing abandon policy, then remove that exact conditional IAM binding. Check that the installer has no remaining Container Admin binding in the child project.

### Buckets

A service asks for a bucket in its own repository, in `resources/<folder>/storage.yaml`. Management makes it, so a workload cluster needs neither Config Connector nor rights in Google Cloud. [platform-config](https://github.com/platform-factory/platform-config/tree/main/fleet#disks-and-buckets) explains the request. An environment gives a bucket only to the services its declaration names:

```json
"buckets": {
  "platformProject": "example-live-platform",
  "platformNumber": "123456789012",
  "revision": "<a commit of platform-config>",
  "services": ["observe/loki", "observe/mimir"]
}
```

- `platformProject` is the environment's platform project, and `platformNumber` its number. Google picks it when the project is created, so add `buckets` after that: `gcloud projects describe "$PLATFORM_PROJECT" --format='value(projectNumber)'`.
- `revision` is the commit whose `fleet/storage` chart turns a request into objects. The chart decides what is possible: one private bucket in the domain's own project, and access for that service's own workloads.
- `services` must also have `bucket: true` under `allowances` in platform-config, which opens the network. `scripts/check_repositories.py` compares the two.

After a `management-root` sync, each service has an Application named `bucket-<folder>-<domain>-<service>`. Read what it would change, then sync it. The bucket needs Google's storage service, which is on in every new project. A later change to the request waits for the next sync. If it asks for less, sync with Prune, or the old access stays. Nothing here deletes a bucket: take the service out of the list and the bucket stays, with its data and its cost.

### Public web addresses

Only an environment marked `production: true` can be public. In its declaration, here [prod.json](apps/files/prod.json), set both fields, or remove both to keep it private:

- `publicDomain`: a domain you control. This project uses `juniperbaylabs.com`, which belongs to a made-up company.
- `publicClientCas`: the root certificates the gateway trusts. It refuses every caller without a client certificate that one of them signed. They are public. Keep every private key out of Git.

Put a proxy that holds the client certificate in front of the gateway. [ADR-0029](https://github.com/platform-factory/platform-factory/blob/main/docs/adr/0029-cloudflare-in-front-of-production.md) explains why this project uses Cloudflare, and why visitors sign in there first.

The address itself comes from `prod/edge.yaml` in platform-network. Use the same domain there, and sync it before you request production. The writer waits for these objects, all named `prod-edge`, or `<folder>-edge` for another environment:

- A global IP address.
- A certificate for every name directly under the domain.
- A Cloud Armor web firewall that blocks SQL injection. It skips Cloudflare's sign-in cookie, whose random token looks like an attack, and checks everything else. Cloudflare checks that cookie only on addresses that require sign-in. Before you open an address to everyone, confirm that its service reads no cookies. If it does, give it a firewall policy without this exception.

  The firewall also logs, but does not yet refuse, requests that come from outside Cloudflare's addresses. This is a backup in case the client certificate's key leaks. It cannot replace the certificate, because every Cloudflare customer shares those addresses. If you use another proxy, replace Cloudflare's addresses in `prod/edge.yaml` with its own.

  To see what it would refuse, search the platform project's logs for `jsonPayload.previewSecurityPolicy.outcome="DENY"`. Before you enforce it, sign in from several places, confirm that search finds none of those visits, and compare the ranges with [Cloudflare's list](https://www.cloudflare.com/ips-v4). Once it is enforced, a missing range means some visitors get a 403.

The installer passes both fields to the production cluster, which adds the gateway. [edge-config](https://github.com/platform-factory/edge-config) decides which services get an address.

Management does not change DNS or Cloudflare. Once the writer finishes, read the two values:

```sh
gcloud compute addresses describe prod-edge --global --project "$PLATFORM_PROJECT" --format='value(address)'
gcloud certificate-manager dns-authorizations describe prod-edge --project "$PLATFORM_PROJECT" --format='value(dnsResourceRecord.name,dnsResourceRecord.data)'
```

Then, where the domain's DNS is managed:

1. Add the name the second command prints as a CNAME record with the value it prints. In Cloudflare, set it to DNS only. Keep it for good, because Google needs it to renew the certificate.
2. Wait for Google to issue the certificate. HTTPS does not work before then. Config Connector asks for the certificate before your record exists, so Google's first check can fail. Google tries again by itself, which took about 40 minutes in December 2026. Do not delete anything while you wait.
3. Call the address directly, with and without the client certificate. Stop here if a call without it gets any HTTP answer.
4. In Cloudflare, set encryption to Full (strict), add the client certificate and its key as a zone certificate under Authenticated Origin Pulls, and add a sign-in rule for `*.<publicDomain>`.
5. Add `*.<publicDomain>` as an A record with the address, set to Proxied.

Do step 5 last. Until then the domain does not lead to the gateway. Test again when the first service is published, while signed in: the web firewall only sees traffic once a service has an address. The load balancer and firewall cost money while they exist, even with no traffic.

### Spot machines

Set `spot` to `true` in an environment's declaration to run it on Spot machines. They cost less, but Google can take them back at any time. Development, staging and `shared-nonprod` use them. Production and `shared-prod` use regular machines. [ADR-0030](https://github.com/platform-factory/platform-factory/blob/main/docs/adr/0030-spot-machines-outside-production.md) explains why.

A Spot pool is named `<cluster>-spot` instead of `<cluster>-pool`, because Google cannot switch an existing pool. Changing `spot` later therefore adds a pool and leaves the old one running. To finish the move:

1. Wait for the new pool to be Ready, then drain the old machine and run the environment's live test.
2. Delete the old `ContainerNodePool` object in the management cluster. Its abandon policy leaves the pool itself in place.
3. Delete the old pool in Google Cloud. If you do this before step 2, Config Connector creates it again.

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

The second command fetches and verifies 7 [upstream CRDs](https://github.com/GoogleCloudPlatform/k8s-config-connector/tree/e054b6f9780990ef3e60aa0cd17be8fa964cfdc0/config/crds/resources) against the generated resources. For offline structural checks supply `--cache DIRECTORY` with the files in [schema-sha256.json](tests/schema-sha256.json). Neither test needs credentials or writes to a cluster. Generated fixtures contain synthetic project and billing IDs.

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
