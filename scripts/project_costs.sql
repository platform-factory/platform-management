-- GoogleSQL. Replace the table identifier in a private copy.
-- @projects is ARRAY<STRING>. @since and @until are UTC DATE boundaries.
WITH requested AS (
  SELECT DISTINCT id
  FROM UNNEST(@projects) AS id
  WHERE id IS NOT NULL AND id != ''
), charges AS (
  SELECT
    project.id AS id,
    currency,
    service.description AS service,
    COUNT(*) AS line_items,
    MAX(usage_end_time) AS latest_usage_end,
    MAX(export_time) AS latest_export,
    SUM(CAST(cost AS NUMERIC)) AS before_credits,
    SUM(IFNULL((
      SELECT SUM(CAST(c.amount AS NUMERIC)) FROM UNNEST(credits) AS c
    ), 0)) AS applied_credits
  FROM `BILLING_PROJECT.DATASET.EXPORT_TABLE`
  WHERE project.id IN (SELECT id FROM requested)
    AND usage_start_time >= TIMESTAMP(@since)
    AND usage_start_time < TIMESTAMP(@until)
    -- Read later export partitions too, to include delayed charges.
    AND (_PARTITIONTIME >= TIMESTAMP(@since) OR _PARTITIONTIME IS NULL)
  GROUP BY id, currency, service
)
SELECT
  requested.id AS project_id,
  IF(charges.id IS NULL, 'NO_EXPORTED_ROWS', 'OBSERVED') AS coverage,
  currency, service, line_items, latest_usage_end, latest_export,
  before_credits, applied_credits,
  before_credits + applied_credits AS net_cost
FROM requested
LEFT JOIN charges USING (id)
ORDER BY project_id, currency, service
