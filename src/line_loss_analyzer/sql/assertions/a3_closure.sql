-- The loss tree is closed: planned production time equals availability, performance and
-- quality losses plus fully productive time, and run time equals running plus minor stops.
-- performance_loss_s is derived as run time minus net run time, so the first check only guards
-- the arithmetic; the last three guard the content: fully productive time is not negative,
-- rejects do not exceed the counted output, and a negative speed loss only appears on rows
-- that ran a flagged ideal rate.
SELECT 'ppt_not_closed' AS problem, line_id, grain || ':' || group_key AS detail
FROM loss_tree
WHERE CAST(ppt_s AS DECIMAL(18, 6))
    <> availability_loss_s + performance_loss_s + quality_loss_s + fully_productive_s
UNION ALL
SELECT 'run_time_split', line_id, grain || ':' || group_key
FROM loss_tree
WHERE run_s <> running_s + minor_stop_s
UNION ALL
SELECT 'negative_fully_productive', line_id, grain || ':' || group_key
FROM loss_tree
WHERE fully_productive_s < 0
UNION ALL
SELECT 'quality_loss_above_net_run', line_id, grain || ':' || group_key
FROM loss_tree
WHERE quality_loss_s > net_run_s
UNION ALL
SELECT 'negative_speed_loss_unflagged', line_id, grain || ':' || group_key
FROM loss_tree
WHERE speed_loss_s < 0 AND NOT ideal_rate_anomaly;
