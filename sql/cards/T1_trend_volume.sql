-- T1 最近八周新增与积压趋势
-- T1：以所选周为终点向前 8 个自然周（含）；每周新增工单数与期末积压数；无快照周为空点（不画 0 点）。
-- Variables: {{week}} (YYYY-MM-DD any day of week, empty/latest = latest week), {{site}} (全部 or code/name), {{team}} (全部 or code/name)

WITH RECURSIVE sel AS (
  SELECT COALESCE(
    CASE WHEN COALESCE(NULLIF({{week}}, ''), 'latest') IN ('', 'latest') THEN NULL
         ELSE DATE_SUB(DATE({{week}}), INTERVAL WEEKDAY(DATE({{week}})) DAY) END,
    (SELECT MAX(wd0.week_start) FROM ops_report.v_week_dim wd0)
  ) AS week_start
)
, weeks AS (
  SELECT DATE_SUB((SELECT week_start FROM sel), INTERVAL 7 WEEK) AS week_start, 0 AS n
  UNION ALL
  SELECT DATE_ADD(week_start, INTERVAL 1 WEEK), n + 1 FROM weeks WHERE n < 7
)
SELECT DATE_FORMAT(w.week_start, '%Y-%m-%d') AS `周起始`,
       CASE WHEN wd.week_start IS NULL THEN NULL ELSE COALESCE(SUM(s.new_tickets), 0) END AS `新增工单`,
       CASE WHEN wd.week_start IS NULL THEN NULL ELSE COALESCE(SUM(s.open_at_end), 0) END AS `期末积压`
FROM weeks w
LEFT JOIN ops_report.v_week_dim wd ON wd.week_start = w.week_start
LEFT JOIN ops_report.v_weekly_summary s
  ON s.week_start = w.week_start
 AND (COALESCE(NULLIF({{site}}, ''), '全部') = '全部' OR s.site_code = {{site}} OR s.site_name = {{site}})
 AND (COALESCE(NULLIF({{team}}, ''), '全部') = '全部' OR s.team_code = {{team}} OR s.team_name = {{team}})
GROUP BY w.week_start, wd.week_start
ORDER BY w.week_start;
