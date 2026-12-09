-- Elementary intervals tile each line's timeline: no gap, no overlap, no empty piece,
-- starting at the window start and ending at the window end.
WITH ordered AS (
    SELECT
        line_id,
        start_ts,
        end_ts,
        LEAD(start_ts) OVER (PARTITION BY line_id ORDER BY start_ts, end_ts) AS next_start
    FROM elementary
)
SELECT 'gap_or_overlap' AS problem, line_id, CAST(end_ts AS VARCHAR) AS detail
FROM ordered
WHERE next_start IS NOT NULL AND next_start <> end_ts
UNION ALL
SELECT 'empty_interval', line_id, CAST(start_ts AS VARCHAR)
FROM elementary
WHERE end_ts <= start_ts
UNION ALL
SELECT 'window_start', e.line_id, CAST(MIN(e.start_ts) AS VARCHAR)
FROM elementary AS e
CROSS JOIN timeline_window AS w
GROUP BY e.line_id, w.window_start
HAVING MIN(e.start_ts) <> w.window_start
UNION ALL
SELECT 'window_end', e.line_id, CAST(MAX(e.end_ts) AS VARCHAR)
FROM elementary AS e
CROSS JOIN timeline_window AS w
GROUP BY e.line_id, w.window_end
HAVING MAX(e.end_ts) <> w.window_end
UNION ALL
SELECT 'line_without_intervals', l.line_id, ''
FROM lines AS l
WHERE l.line_id NOT IN (SELECT line_id FROM elementary);
