-- Layer 40: counter deltas with reset handling, attributed to elementary intervals.
--
-- A read at time t carries the units counted in (t - 60 s, t]. The delta is the difference to
-- the previous read; a negative difference means the counter restarted after the previous
-- read, so the delta is the new reading. The delta is attributed to the elementary interval
-- containing t - 1 s. The first read of a line has no previous read and no delta.
--
-- Shift and order edges are minute-aligned, so counts per shift, order and day are exact. State
-- edges are not, so counts per category or per elementary interval are approximate (a minute
-- straddling a stop is booked to one side); do not read interval_counts by category.

CREATE OR REPLACE TABLE counter_deltas AS
WITH lagged AS (
    SELECT
        line_id,
        ts,
        total_counter,
        reject_counter,
        LAG(total_counter) OVER w AS prev_total,
        LAG(reject_counter) OVER w AS prev_reject
    FROM counter_reads
    WINDOW w AS (PARTITION BY line_id ORDER BY ts)
)
SELECT
    line_id,
    ts,
    ts - INTERVAL 1 SECOND AS attr_ts,
    total_counter,
    reject_counter,
    prev_total,
    prev_reject,
    CASE WHEN total_counter < prev_total THEN total_counter ELSE total_counter - prev_total
    END AS total_delta,
    CASE WHEN reject_counter < prev_reject THEN reject_counter ELSE reject_counter - prev_reject
    END AS reject_delta,
    total_counter < prev_total AS total_reset,
    reject_counter < prev_reject AS reject_reset
FROM lagged
WHERE prev_total IS NOT NULL;

CREATE OR REPLACE TABLE counter_resets AS
SELECT line_id, ts, 'total' AS counter, prev_total AS previous_reading, total_counter AS reading
FROM counter_deltas
WHERE total_reset
UNION ALL
SELECT line_id, ts, 'reject' AS counter, prev_reject AS previous_reading,
    reject_counter AS reading
FROM counter_deltas
WHERE reject_reset;

CREATE OR REPLACE TABLE interval_counts AS
SELECT
    e.line_id,
    e.start_ts,
    SUM(d.total_delta) AS total_delta,
    SUM(d.reject_delta) AS reject_delta
FROM counter_deltas AS d
ASOF JOIN elementary AS e
    ON d.line_id = e.line_id AND d.attr_ts >= e.start_ts
GROUP BY e.line_id, e.start_ts;
