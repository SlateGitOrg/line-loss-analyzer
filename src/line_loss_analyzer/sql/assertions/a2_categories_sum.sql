-- Every category adds up to calendar time: per row, and per line x shift against the shift
-- calendar clipped to the data window.
SELECT 'categories_vs_calendar' AS problem, line_id, group_key AS detail
FROM loss_tree
WHERE planned_s + availability_loss_s + minor_stop_s + running_s <> calendar_s
UNION ALL
SELECT 'shift_calendar_mismatch', t.line_id, t.group_key
FROM loss_tree AS t
INNER JOIN shifts AS s ON s.shift_id = t.shift_id
CROSS JOIN timeline_window AS w
WHERE t.grain = 'shift'
  AND t.calendar_s <> date_diff(
      'second', GREATEST(s.start_ts, w.window_start), LEAST(s.end_ts, w.window_end)
  );
