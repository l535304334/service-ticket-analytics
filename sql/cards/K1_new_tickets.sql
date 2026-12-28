-- K1_new_tickets 本周新增
-- K1：周内 CREATE 的不同工单数（重开不算新增）。
-- Variables: {{week}} (YYYY-MM-DD any day of week, empty/latest = latest week), {{site}} (全部 or code/name), {{team}} (全部 or code/name)

WITH sel AS (
  SELECT COALESCE(
    CASE WHEN COALESCE(NULLIF({{week}}, ''), 'latest') IN ('', 'latest') THEN NULL
         ELSE DATE_SUB(DATE({{week}}), INTERVAL WEEKDAY(DATE({{week}})) DAY) END,
    (SELECT MAX(wd0.week_start) FROM ops_report.v_week_dim wd0)
  ) AS week_start
)
SELECT COALESCE(SUM(s.new_tickets), 0) AS value
FROM sel
LEFT JOIN ops_report.v_weekly_summary s
  ON s.week_start = sel.week_start
 AND (COALESCE(NULLIF({{site}}, ''), '全部') = '全部' OR s.site_code = {{site}} OR s.site_name = {{site}})
 AND (COALESCE(NULLIF({{team}}, ''), '全部') = '全部' OR s.team_code = {{team}} OR s.team_name = {{team}});
