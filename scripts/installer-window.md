# Workload installer access

The management writer requests temporary `roles/container.admin` access for the child installer on the selected environment's platform project. Its IAM condition stops matching at the UTC cutoff, even if installation failed. Routine workload deployment runs through the child's own Argo CD. **Leave the grant expired after a successful handoff.**

## Inspect the proposed window offline

Start with a trusted management context and the approved private settings file outside Git. Confirm the intended management cluster and project independently. Use Python 3.11+ and kubectl from the repository root.

```sh
python3 scripts/installer_window.py "$MANAGEMENT_CONTEXT" "$PRIVATE_SETTINGS"
```

This reads the named context from local kubeconfig and compares the file's `installerExpiresAt` with the local UTC clock. It never calls a cluster, obtains tokens, reads Kubernetes Secrets or changes access. It cannot verify the server behind a context, the deployed settings, successful grant creation or other IAM access.

| Exit | Meaning |
| --- | --- |
| 0 | ACTIVE. The file allows a future cutoff within six hours. A warning appears below the combined writer and installer deadlines of 85 minutes. |
| 1 | EXPIRED. The cutoff has passed or falls exactly at the current time. |
| 2 | Stop. Check the local context, settings, maximum window or changes beyond expiry. |

## Recover an incomplete handoff

1. Verify the intended management cluster, `argocd/management-root` source revision and project ownership. Inspect `environment-writer-dev` and `child-installer-dev` in `environments`. For staging or production use the `-staging` or `-prod` suffix and that environment's settings file. Check for active attempts before retrying. Verify the child's `argocd/workload-root` independently when available. If it is healthy, investigate application issues locally in the child.
2. Resolve the original failure. Stop on conflicting ownership, request fingerprints or lost management state. Follow the [recovery and retirement guidance](../README.md#retry-and-retirement) before proceeding. Never change project IDs, reservation mode, billing, groups or ownership markers to force a retry.
3. For an expired, incomplete bootstrap, obtain a new one-time approval. Preserve the approved settings privately. Change only the UTC expiry in a private copy and compare it with the original.

   ```sh
   python3 scripts/installer_window.py "$MANAGEMENT_CONTEXT" "$PROPOSED_SETTINGS" \
     --previous "$PRIVATE_SETTINGS"
   ```

4. A new cutoff requests a distinct conditional binding. It cannot shorten or revoke earlier access. Confirm the previous window has closed and the new one is approved. An authorized operator can then follow the [private settings procedure](../README.md#authority-and-private-settings) with the approved copy and request a full `management-root` sync. Updating the Secret alone does not trigger the hooks.
5. Verify both Jobs and the child root. Retire the hooks by setting `bootstrap: false` after handoff. Record the revision, outcome and cutoff in the private operations record. Expired bindings can remain in policy. Review them separately during cleanup. Keep renewal out of scheduled jobs, workflows and routine release procedures.
