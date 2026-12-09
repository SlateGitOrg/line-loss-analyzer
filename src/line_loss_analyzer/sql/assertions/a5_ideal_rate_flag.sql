-- Performance above 100% is only allowed on rows flagged as ideal-rate anomalies.
SELECT 'performance_above_one_unflagged' AS problem, line_id, grain || ':' || group_key AS detail
FROM loss_tree
WHERE performance > 1 AND NOT ideal_rate_anomaly;
