-- Layer 60: findings the loss tree cannot explain by itself.
--
--  * sku_ideal_rate_check: a SKU whose count x ideal cycle exceeds its run time has an ideal
--    rate that is too low in master data (performance above 100%).
--  * ideal_rate_anomaly on loss_tree: rows that ran a flagged SKU.
--  * changeover_weekday: average changeover event duration per line and ISO weekday of the shift date
--    (the shift that contains the event start, so a 02:00 Tuesday start belongs to Monday's
--    shift C, as in the generator).

CREATE OR REPLACE TABLE sku_ideal_rate_check AS
SELECT
    c.sku,
    CAST(SUM(c.running_s + c.minor_stop_s) AS BIGINT) AS run_s,
    CAST(SUM(c.net_run_s) AS DECIMAL(18, 6)) AS net_run_s,
    CAST(SUM(c.net_run_s) AS DOUBLE) / NULLIF(SUM(c.running_s + c.minor_stop_s), 0)
        AS performance,
    COALESCE(
        CAST(SUM(c.net_run_s) AS DOUBLE) / NULLIF(SUM(c.running_s + c.minor_stop_s), 0) > 1,
        FALSE
    ) AS flagged
FROM loss_cells AS c
WHERE c.sku IS NOT NULL
GROUP BY c.sku;

UPDATE loss_tree
SET ideal_rate_anomaly = TRUE
WHERE grain = 'shift'
  AND (line_id, shift_id) IN (
      SELECT c.line_id, c.shift_id
      FROM loss_cells AS c
      INNER JOIN sku_ideal_rate_check AS k ON k.sku = c.sku
      WHERE k.flagged
  );

UPDATE loss_tree
SET ideal_rate_anomaly = TRUE
WHERE grain = 'order'
  AND (line_id, order_id) IN (
      SELECT c.line_id, c.order_id
      FROM loss_cells AS c
      INNER JOIN sku_ideal_rate_check AS k ON k.sku = c.sku
      WHERE k.flagged
  );

UPDATE loss_tree
SET ideal_rate_anomaly = TRUE
WHERE grain = 'day'
  AND (line_id, shift_date) IN (
      SELECT c.line_id, c.shift_date
      FROM loss_cells AS c
      INNER JOIN sku_ideal_rate_check AS k ON k.sku = c.sku
      WHERE k.flagged
  );

CREATE OR REPLACE TABLE changeover_weekday AS
SELECT
    i.line_id,
    CAST(isodow(CAST(sh.start_ts AS DATE)) AS INTEGER) AS iso_weekday,
    COUNT(*) AS events,
    AVG(i.duration_s) / 60.0 AS avg_minutes
FROM state_intervals AS i
INNER JOIN shifts AS sh ON i.start_ts >= sh.start_ts AND i.start_ts < sh.end_ts
WHERE i.reason_category = 'changeover'
GROUP BY i.line_id, isodow(CAST(sh.start_ts AS DATE));
