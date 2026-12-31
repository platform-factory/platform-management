# Migrate installed workload roots

Keep the existing installation jobs retired. The migration tool, `scripts/pin_child.py`, only prints a patch. It doesn't invoke Kubernetes or regenerate roles.

## Prepare the migration

Before you change any pin, follow these steps:

1. Save each root, cluster identity, effective Argo CD settings, health, release selection, and controller inventory. Preserve both application and rollback digests.
2. Check final owner approvals, and require the paired renders.
3. Review the health script for the child `Application` in `apps/files/child.py`. Existing installations need an independently approved update to the Argo CD health customization. The installer only supplies settings at initialization.
4. Verify that an unsynced controller, a wrong revision, and a progressing operation each block later waves.

## Change the pin

To change the pin, follow these steps:

1. Render the new chart twice with each environment's actual handoff. Start from an adopter-owned root that is already pinned and uses manual sync. The migration tool refuses the old upstream and branch-tracking roots.
2. Generate a guarded patch against one healthy child snapshot:

   ```bash
   python3 scripts/pin_child.py ROOT.json development CLUSTER_ID OBSERVED_SHA REVIEWED_SHA GITHUB_OWNER
   ```

   Replace the following:

   - `ROOT.json`: the file that holds the child root snapshot
   - `development`: the name of the environment to migrate
   - `CLUSTER_ID`: the ID of the child cluster
   - `OBSERVED_SHA`: the commit that the root is synced to
   - `REVIEWED_SHA`: the reviewed commit to move to
   - `GITHUB_OWNER`: the GitHub owner of the adopter's platform-config

   For a public cluster, the patch also carries the domain and trusted authorities from the environment's file in this checkout, such as [`prod.json`](../apps/files/prod.json). The JSON patch tests the object version, unique identifier (UID), and observed revision.
3. If the patch conflicts, export the root again and review it again.
4. Adopt the exact reviewed Git pin with a separately authorized operator. New private child settings require a trusted `fleetRevision`.
5. Verify actual synchronization separately.
6. Supply separate reviewed controller revisions and scope, as described in the `fleet` folder of platform-config.
7. Before you enable dependent workloads, observe environment-specific key custody and Collector delivery.
8. Record the health, revision, release, and retained objects that you read back.
9. Only after development succeeds, repeat in staging.
10. Confirm that the other child didn't change.

## Recover from a failure

If a step fails, follow these steps:

1. Stop promotion.
2. Revert to the last compatible approved fleet pin through a freshly reviewed change.
3. Independently verify that workloads, roles, and evidence are retained. Existing resources are deliberately retained.
4. Remove obsolete network exceptions, unsealer bindings, and addresses only after an explicit review and negative access tests.
