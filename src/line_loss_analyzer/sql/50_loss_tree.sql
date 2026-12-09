-- Layer 50: the closed loss tree per line x shift, line x order and line x day.
--
--   calendar time
--     planned downtime
--     planned production time (PPT)
--       availability losses: breakdown, changeover, adjustment, starved, blocked, idle_unplanned
--       run time = PPT - availability losses
--         performance loss = run time - total count x ideal cycle
--           minor stops (stops shorter than micro_stop_seconds)
--           speed loss = performance loss - minor stops
--         net run time = total count x ideal cycle
--           quality loss = rejects x ideal cycle
--           fully productive time = net run time - quality loss
--
-- Losses plus fully productive time add up to PPT by construction, and
-- OEE = fully productive / PPT = availability x performance x quality.

CREATE OR REPLACE TABLE order_cycle AS
SELECT
    o.line_id,
    o.order_id,
    o.sku,
    CAST(60.0 / k.ideal_rate_per_min AS DECIMAL(18, 6)) AS ideal_cycle_s
FROM production_orders AS o
LEFT JOIN skus AS k ON k.sku = o.sku;

CREATE OR REPLACE TABLE loss_cells AS
SELECT
    e.line_id,
    e.shift_id,
    CAST(sh.start_ts AS DATE) AS shift_date,
    regexp_extract(e.shift_id, '[^-]+$') AS shift_name,
    e.order_id,
    oc.sku,
    CAST(SUM(e.duration_s) AS BIGINT) AS calendar_s,
    CAST(SUM(CASE WHEN e.category = 'planned' THEN e.duration_s ELSE 0 END) AS BIGINT)
        AS planned_s,
    CAST(SUM(CASE WHEN e.category = 'breakdown' THEN e.duration_s ELSE 0 END) AS BIGINT)
        AS breakdown_s,
    CAST(SUM(CASE WHEN e.category = 'changeover' THEN e.duration_s ELSE 0 END) AS BIGINT)
        AS changeover_s,
    CAST(SUM(CASE WHEN e.category = 'adjustment' THEN e.duration_s ELSE 0 END) AS BIGINT)
        AS adjustment_s,
    CAST(SUM(CASE WHEN e.category = 'starved' THEN e.duration_s ELSE 0 END) AS BIGINT)
        AS starved_s,
    CAST(SUM(CASE WHEN e.category = 'blocked' THEN e.duration_s ELSE 0 END) AS BIGINT)
        AS blocked_s,
    CAST(SUM(CASE WHEN e.category = 'idle_unplanned' THEN e.duration_s ELSE 0 END) AS BIGINT)
        AS idle_unplanned_s,
    CAST(SUM(CASE WHEN e.category = 'minor_stop' THEN e.duration_s ELSE 0 END) AS BIGINT)
        AS minor_stop_s,
    CAST(SUM(CASE WHEN e.category = 'running' THEN e.duration_s ELSE 0 END) AS BIGINT)
        AS running_s,
    CAST(SUM(COALESCE(c.total_delta, 0)) AS BIGINT) AS total_count,
    CAST(SUM(COALESCE(c.reject_delta, 0)) AS BIGINT) AS reject_count,
    CAST(SUM(COALESCE(c.total_delta, 0) * COALESCE(oc.ideal_cycle_s, 0)) AS DECIMAL(18, 6))
        AS net_run_s,
    CAST(SUM(COALESCE(c.reject_delta, 0) * COALESCE(oc.ideal_cycle_s, 0)) AS DECIMAL(18, 6))
        AS reject_time_s
FROM elementary AS e
LEFT JOIN shifts AS sh ON sh.shift_id = e.shift_id
LEFT JOIN interval_counts AS c ON c.line_id = e.line_id AND c.start_ts = e.start_ts
LEFT JOIN order_cycle AS oc ON oc.line_id = e.line_id AND oc.order_id = e.order_id
GROUP BY e.line_id, e.shift_id, sh.start_ts, e.order_id, oc.sku;

CREATE OR REPLACE TABLE loss_tree AS
WITH agg AS (
    SELECT
        CASE
            WHEN GROUPING(shift_id) = 0 THEN 'shift'
            WHEN GROUPING(order_id) = 0 THEN 'order'
            ELSE 'day'
        END AS grain,
        line_id,
        shift_id,
        shift_date,
        shift_name,
        order_id,
        sku,
        CAST(SUM(calendar_s) AS BIGINT) AS calendar_s,
        CAST(SUM(planned_s) AS BIGINT) AS planned_s,
        CAST(SUM(breakdown_s) AS BIGINT) AS breakdown_s,
        CAST(SUM(changeover_s) AS BIGINT) AS changeover_s,
        CAST(SUM(adjustment_s) AS BIGINT) AS adjustment_s,
        CAST(SUM(starved_s) AS BIGINT) AS starved_s,
        CAST(SUM(blocked_s) AS BIGINT) AS blocked_s,
        CAST(SUM(idle_unplanned_s) AS BIGINT) AS idle_unplanned_s,
        CAST(SUM(minor_stop_s) AS BIGINT) AS minor_stop_s,
        CAST(SUM(running_s) AS BIGINT) AS running_s,
        CAST(SUM(total_count) AS BIGINT) AS total_count,
        CAST(SUM(reject_count) AS BIGINT) AS reject_count,
        CAST(SUM(net_run_s) AS DECIMAL(18, 6)) AS net_run_s,
        CAST(SUM(reject_time_s) AS DECIMAL(18, 6)) AS reject_time_s
    FROM loss_cells
    GROUP BY GROUPING SETS (
        (line_id, shift_id, shift_date, shift_name),
        (line_id, order_id, sku),
        (line_id, shift_date)
    )
),
base AS (
    SELECT
        *,
        calendar_s - planned_s AS ppt_s,
        breakdown_s + changeover_s + adjustment_s + starved_s + blocked_s + idle_unplanned_s
            AS availability_loss_s
    FROM agg
    WHERE NOT (grain = 'order' AND order_id IS NULL)
),
tree AS (
    SELECT
        *,
        ppt_s - availability_loss_s AS run_s,
        CAST(ppt_s - availability_loss_s AS DECIMAL(18, 6)) - net_run_s AS performance_loss_s,
        reject_time_s AS quality_loss_s,
        net_run_s - reject_time_s AS fully_productive_s
    FROM base
)
SELECT
    grain,
    line_id,
    CASE grain
        WHEN 'shift' THEN shift_id
        WHEN 'order' THEN order_id
        ELSE CAST(shift_date AS VARCHAR)
    END AS group_key,
    shift_id,
    shift_date,
    shift_name,
    order_id,
    sku,
    calendar_s,
    planned_s,
    ppt_s,
    breakdown_s,
    changeover_s,
    adjustment_s,
    starved_s,
    blocked_s,
    idle_unplanned_s,
    availability_loss_s,
    running_s,
    minor_stop_s,
    run_s,
    total_count,
    reject_count,
    net_run_s,
    performance_loss_s,
    performance_loss_s - minor_stop_s AS speed_loss_s,
    quality_loss_s,
    fully_productive_s,
    CASE WHEN ppt_s > 0 THEN CAST(run_s AS DOUBLE) / ppt_s END AS availability,
    CASE WHEN run_s > 0 THEN CAST(net_run_s AS DOUBLE) / run_s END AS performance,
    CASE WHEN net_run_s > 0 THEN CAST(fully_productive_s AS DOUBLE) / CAST(net_run_s AS DOUBLE)
    END AS quality,
    CASE WHEN ppt_s > 0 THEN CAST(fully_productive_s AS DOUBLE) / ppt_s END AS oee,
    FALSE AS ideal_rate_anomaly
FROM tree;
