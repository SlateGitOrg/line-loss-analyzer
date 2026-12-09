-- Layer 30: cut every line's timeline at every boundary and label each piece.
--
-- Boundaries: state changes, planned downtime edges, shift edges, order edges and the window
-- edges. Between two consecutive boundaries nothing changes, so each elementary interval has
-- exactly one state, one planned kind, one shift and one order.
--
-- One precedence gives each interval exactly one category:
--   1. planned downtime (kind picked by break > planned_maintenance > no_orders)
--   2. STOPPED shorter than micro_stop_seconds (full event) -> minor_stop
--   3. STOPPED -> the reason code's category
--   4. IDLE outside planned downtime -> idle_unplanned
--   5. RUNNING -> running
-- The threshold comes from the session variable micro_stop_seconds (default 120).

CREATE OR REPLACE TABLE boundaries AS
WITH raw AS (
    SELECT line_id, ts FROM state_events
    UNION SELECT line_id, start_ts FROM planned_downtime
    UNION SELECT line_id, end_ts FROM planned_downtime
    UNION SELECT l.line_id, s.start_ts FROM lines AS l CROSS JOIN shifts AS s
    UNION SELECT l.line_id, s.end_ts FROM lines AS l CROSS JOIN shifts AS s
    UNION SELECT line_id, start_ts FROM production_orders
    UNION SELECT line_id, end_ts FROM production_orders
)
SELECT r.line_id, r.ts
FROM raw AS r
CROSS JOIN timeline_window AS w
WHERE r.ts >= w.window_start AND r.ts <= w.window_end;

CREATE OR REPLACE TABLE elementary_base AS
SELECT line_id, ts AS start_ts, LEAD(ts) OVER (PARTITION BY line_id ORDER BY ts) AS end_ts
FROM boundaries
QUALIFY end_ts IS NOT NULL;

CREATE OR REPLACE TABLE planned_labels AS
SELECT
    b.line_id,
    b.start_ts,
    arg_min(
        p.kind,
        CASE p.kind WHEN 'break' THEN 1 WHEN 'planned_maintenance' THEN 2 ELSE 3 END
    ) AS planned_kind
FROM elementary_base AS b
INNER JOIN planned_downtime AS p
    ON p.line_id = b.line_id AND b.start_ts >= p.start_ts AND b.start_ts < p.end_ts
GROUP BY b.line_id, b.start_ts;

CREATE OR REPLACE TABLE elementary AS
SELECT
    b.line_id,
    b.start_ts,
    b.end_ts,
    date_diff('second', b.start_ts, b.end_ts) AS duration_s,
    s.state,
    s.reason_code,
    s.duration_s AS event_duration_s,
    pl.planned_kind,
    sh.shift_id,
    o.order_id,
    CASE
        WHEN pl.planned_kind IS NOT NULL THEN 'planned'
        WHEN s.state = 'STOPPED' AND s.duration_s < getvariable('micro_stop_seconds')
            THEN 'minor_stop'
        WHEN s.state = 'STOPPED' THEN s.reason_category
        WHEN s.state = 'IDLE' THEN 'idle_unplanned'
        WHEN s.state = 'RUNNING' THEN 'running'
    END AS category
FROM elementary_base AS b
ASOF LEFT JOIN state_intervals AS s
    ON b.line_id = s.line_id AND b.start_ts >= s.start_ts
LEFT JOIN planned_labels AS pl
    ON pl.line_id = b.line_id AND pl.start_ts = b.start_ts
LEFT JOIN shifts AS sh
    ON b.start_ts >= sh.start_ts AND b.start_ts < sh.end_ts
LEFT JOIN production_orders AS o
    ON o.line_id = b.line_id AND b.start_ts >= o.start_ts AND b.start_ts < o.end_ts;
