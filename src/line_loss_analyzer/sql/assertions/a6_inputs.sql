-- Input and label sanity: every interval is fully labelled, reason codes are known, events are
-- unique per line and timestamp, orders and shifts do not overlap, every line has state events,
-- and no counted units are lost in attribution.
SELECT 'missing_state' AS problem, line_id, CAST(start_ts AS VARCHAR) AS detail
FROM elementary
WHERE state IS NULL
UNION ALL
SELECT 'missing_shift', line_id, CAST(start_ts AS VARCHAR)
FROM elementary
WHERE shift_id IS NULL
UNION ALL
SELECT 'missing_category', line_id, CAST(start_ts AS VARCHAR) || ' ' || COALESCE(reason_code, '')
FROM elementary
WHERE category IS NULL
UNION ALL
SELECT 'missing_order', line_id, CAST(start_ts AS VARCHAR)
FROM elementary
WHERE order_id IS NULL AND planned_kind IS NULL
UNION ALL
SELECT 'duplicate_state_event', line_id, CAST(ts AS VARCHAR)
FROM state_events
GROUP BY line_id, ts
HAVING COUNT(*) > 1
UNION ALL
SELECT 'counts_without_order', e.line_id, CAST(e.start_ts AS VARCHAR)
FROM elementary AS e
INNER JOIN interval_counts AS c ON c.line_id = e.line_id AND c.start_ts = e.start_ts
WHERE e.order_id IS NULL AND (c.total_delta > 0 OR c.reject_delta > 0)
UNION ALL
SELECT 'order_without_sku_rate', o.line_id, o.order_id
FROM production_orders AS o
LEFT JOIN skus AS k ON k.sku = o.sku
WHERE k.sku IS NULL
UNION ALL
SELECT 'orders_overlap', a.line_id, a.order_id || ' ' || b.order_id
FROM production_orders AS a
INNER JOIN production_orders AS b
    ON a.line_id = b.line_id AND a.order_id < b.order_id
    AND a.start_ts < b.end_ts AND b.start_ts < a.end_ts
UNION ALL
SELECT 'shifts_overlap', '', a.shift_id || ' ' || b.shift_id
FROM shifts AS a
INNER JOIN shifts AS b ON a.shift_id < b.shift_id AND a.start_ts < b.end_ts AND b.start_ts < a.end_ts
UNION ALL
SELECT 'line_without_state_events', l.line_id, ''
FROM lines AS l
WHERE l.line_id NOT IN (SELECT line_id FROM state_events)
UNION ALL
SELECT 'counts_lost', d.line_id, 'delta ' || CAST(d.total AS VARCHAR)
FROM (
    SELECT line_id, SUM(total_delta) AS total FROM counter_deltas GROUP BY line_id
) AS d
LEFT JOIN (
    SELECT line_id, SUM(total_delta) AS total FROM interval_counts GROUP BY line_id
) AS i ON i.line_id = d.line_id
WHERE i.total IS NULL OR i.total <> d.total;
