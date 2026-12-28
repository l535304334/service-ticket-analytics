-- T2 最近八周首响达标率趋势
-- T2：以所选周为终点向前 8 个自然周（含）；每周独立 分子/分母，零分母/null 不画点（不补 0% 或 100%）。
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
       ROUND(SUM(s.first_reply_met) * 100.0 / NULLIF(SUM(s.first_reply_due), 0), 2) AS `首响达标率`
FROM weeks w
LEFT JOIN ops_report.v_weekly_summary s
  ON s.week_start = w.week_start
 AND (COALESCE(NULLIF({{site}}, ''), '全部') = '全部' OR s.site_code = {{site}} OR s.site_name = {{site}})
 AND (COALESCE(NULLIF({{team}}, ''), '全部') = '全部' OR s.team_code = {{team}} OR s.team_name = {{team}})
GROUP BY w.week_start
ORDER BY w.week_start;
