# Check the cost of an installation

Use the [read-only report](../scripts/project_costs.sql) with an existing detailed Cloud Billing export in a daily ingestion-time partitioned BigQuery table. It covers usage attributed to the requested projects. Account-level charges and costs in shared projects outside this list are excluded. Keep the result and the billing table name private.

1. Record every management, platform and domain project ID before retirement. Use a dedicated project for each part of a rehearsal so that unrelated workloads do not enter the total.
2. Make a private copy of the query. Replace the single table identifier with the operator-verified export table. Run in the dataset location with a read-only data identity and permission to run query jobs. Set a maximum bytes billed limit and dry-run first.
3. Bind `projects` as an array of project ID strings. Bind `since` and `until` as UTC dates. Use the day of the earliest usage and the day **after** the last usage. Each usage interval is assigned to its start date. Include any remaining storage or other charges after compute stops.
4. Record the run time, window, projects and returned rows. Sum net cost within each currency separately. A credit typically has a negative amount. The query totals credits within each line before summing the costs, so multiple credits cannot multiply the base cost.
5. Re-run the same window after delayed usage arrives. A project with `NO_EXPORTED_ROWS` has unknown cost. Even `OBSERVED` can be incomplete. Check export freshness and reconcile with billing records before closing the financial review.

This report neither enforces a spending cap nor estimates future charges. Budget alerts and clean shutdown checks serve separate purposes. Do not send export credentials to the provisioning jobs.
