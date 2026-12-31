# Workload installer access

The management writer requests temporary `roles/container.admin` access for the child installer on the selected environment's platform project. Its Identity and Access Management (IAM) condition stops matching at the UTC cutoff, even if installation failed. Routine workload deployment runs through the child's own Argo CD. After a successful handoff, leave the grant expired.

## Inspect the proposed window offline

Start with a trusted management context and the approved private settings file outside Git. Independently confirm the intended management cluster and project. The script needs Python 3.11 or later and `kubectl`. From the repository root, check the window:

```bash
python3 scripts/installer_window.py "$MANAGEMENT_CONTEXT" "$PRIVATE_SETTINGS"
```

The command uses the following variables:

- `MANAGEMENT_CONTEXT`: the name of the management cluster's `kubectl` context
- `PRIVATE_SETTINGS`: the path of the approved private settings file

The script reads the named context from the local kubeconfig file, and compares the settings file's `installerExpiresAt` with the local UTC clock. It never calls a cluster, obtains tokens, reads Kubernetes Secrets, or changes access. It can't verify the server behind a context, the deployed settings, successful grant creation, or other IAM access.

The following table describes the script's exit codes:

| Exit code | Meaning |
| --- | --- |
| `0` | `ACTIVE`. The file has a future cutoff within six hours. A warning appears when less time remains than the combined writer and installer deadlines of 85 minutes. |
| `1` | `EXPIRED`. The cutoff has passed or falls exactly at the current time. |
| `2` | Stop. Check the local context, settings, maximum window, or changes beyond expiry. |

## Recover an incomplete handoff

To recover an incomplete handoff, follow these steps:

1. Verify the intended management cluster, the `argocd/management-root` source revision, and project ownership.
2. Before you retry, check for active attempts. In the `environments` namespace, inspect `environment-writer-ENVIRONMENT_FOLDER` and `child-installer-ENVIRONMENT_FOLDER` with that environment's settings file. `ENVIRONMENT_FOLDER` is the environment's short folder name, as in `environment-writer-dev`.
3. When the child's `argocd/workload-root` is available, verify it independently. If it is healthy, investigate application issues locally in the child.
4. Resolve the original failure. Stop on conflicting ownership, conflicting request fingerprints, or lost management state. Before you proceed, follow the guidance in [Retry and retirement](../README.md#retry-and-retirement). Never change project IDs, reservation mode, billing, groups, or ownership markers to force a retry.
5. For an expired, incomplete bootstrap, obtain a new one-time approval.
6. Preserve the approved settings privately. In a private copy, change only the UTC expiry, and compare the copy with the original:

   ```bash
   python3 scripts/installer_window.py "$MANAGEMENT_CONTEXT" "$PROPOSED_SETTINGS" \
     --previous "$PRIVATE_SETTINGS"
   ```

   `PROPOSED_SETTINGS` is the path of the changed copy.
7. Confirm that the previous window has closed and the new one is approved. A new cutoff requests a distinct conditional binding. It can't shorten or revoke earlier access.
8. Have an authorized operator install the approved copy, as described in [Authority and private settings](../README.md#authority-and-private-settings), and request a full `management-root` sync. Updating the Secret alone doesn't trigger the hooks.
9. Verify both jobs and the child root.
10. After handoff, retire the hooks: set `bootstrap: false`, merge the change, move `management-root` to the merged commit, and then sync it.
11. Record the revision, outcome, and cutoff in the private operations record.

Expired bindings can remain in policy. Review them separately during cleanup. Keep renewal out of scheduled jobs, workflows, and routine release procedures.
