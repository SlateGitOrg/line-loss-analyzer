-- OEE equals availability x performance x quality to within 1e-12.
SELECT 'oee_not_product' AS problem, line_id, grain || ':' || group_key AS detail
FROM loss_tree
WHERE availability IS NOT NULL
  AND performance IS NOT NULL
  AND quality IS NOT NULL
  AND abs(oee - availability * performance * quality) >= 1e-12;
