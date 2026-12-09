-- Layer 20: PLC state events become [start_ts, end_ts) intervals per line.
-- Each interval keeps its full event duration; the micro-stop rule in layer 30 uses it,
-- so a stop that is later cut by a break or a shift edge is still judged as one event.

CREATE OR REPLACE TABLE timeline_window AS
SELECT MIN(start_ts) AS window_start, MAX(end_ts) AS window_end
FROM shifts;

-- Every line that appears in any line-keyed input, so a line with orders but no state events
-- still gets elementary intervals and is reported by the assertions instead of dropped.
CREATE OR REPLACE TABLE lines AS
SELECT line_id FROM state_events
UNION SELECT line_id FROM production_orders
UNION SELECT line_id FROM planned_downtime
UNION SELECT line_id FROM counter_reads;

CREATE OR REPLACE TABLE state_intervals AS
WITH timed AS (
    SELECT
        ev.line_id,
        ev.ts AS start_ts,
        COALESCE(LEAD(ev.ts) OVER (PARTITION BY ev.line_id ORDER BY ev.ts), w.window_end) AS end_ts,
        ev.state,
        ev.reason_code
    FROM state_events AS ev
    CROSS JOIN timeline_window AS w
)
SELECT
    t.line_id,
    t.start_ts,
    t.end_ts,
    date_diff('second', t.start_ts, t.end_ts) AS duration_s,
    t.state,
    t.reason_code,
    rc.category AS reason_category
FROM timed AS t
LEFT JOIN reason_codes AS rc ON rc.code = t.reason_code;
