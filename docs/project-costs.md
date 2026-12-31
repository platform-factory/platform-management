# Check the cost of an installation

Use the [read-only cost query](../scripts/project_costs.sql) with an existing detailed Cloud Billing export in a BigQuery table that is partitioned daily by ingestion time. It covers usage attributed to the requested projects. It excludes account-level charges and costs in shared projects outside this list. Keep the result and the billing table name private.

To produce a cost report, follow these steps:

1. Before retirement, record every management, platform, and domain project ID. Use a dedicated project for each part of a rehearsal so that unrelated workloads don't enter the total.
2. Make a private copy of the query. Replace the single table identifier with the export table that the operator has verified.
3. Bind the query parameters:
   - `projects`: an array of project ID strings.
   - `since`: the day of the earliest usage, as a UTC date.
   - `until`: the day after the last usage, as a UTC date.

   The query assigns each usage interval to its start date. Include any remaining storage or other charges after compute stops.
4. Set a limit on maximum bytes billed, and do a dry run.
5. Run the query in the dataset location. Use a data identity that is read-only and has permission to run query jobs.
6. Record the run time, window, projects, and returned rows.
7. Sum net cost within each currency separately. A credit typically has a negative amount. The query totals credits within each line before it sums the costs, so multiple credits can't multiply the base cost.
8. After delayed usage arrives, run the query again for the same window. A project with `NO_EXPORTED_ROWS` has unknown cost. Even `OBSERVED` can be incomplete.
9. Before you close the financial review, check export freshness and reconcile with billing records.

This report neither enforces a spending cap nor estimates future charges. Budget alerts and clean shutdown checks serve separate purposes. Don't send export credentials to the provisioning jobs.
