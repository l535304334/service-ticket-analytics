-- F0 清单摘要
-- F0：跟进清单摘要，与主管周报 KPI 同源、同筛选、同版本。
-- Variables: {{week}} (YYYY-MM-DD any day of week, empty/latest = latest week), {{site}} (全部 or code/name), {{team}} (全部 or code/name)

WITH sel AS (
  SELECT COALESCE(
    CASE WHEN COALESCE(NULLIF({{week}}, ''), 'latest') IN ('', 'latest') THEN NULL
         ELSE DATE_SUB(DATE({{week}}), INTERVAL WEEKDAY(DATE({{week}})) DAY) END,
    (SELECT MAX(wd0.week_start) FROM ops_report.v_week_dim wd0)
  ) AS week_start
)
, agg AS (
  SELECT COALESCE(SUM(s.open_at_end), 0) AS open_end, COALESCE(SUM(s.overdue_unreplied), 0) AS overdue,
         COALESCE(SUM(s.new_tickets), 0) AS new_cnt, COALESCE(SUM(s.first_reply_pending), 0) AS pending,
         COALESCE(SUM(s.open_at_start), 0) AS open_start, COALESCE(SUM(s.resolved_count), 0) AS res_cnt,
         COALESCE(SUM(s.reopened_count), 0) AS reo_cnt
  FROM sel
  LEFT JOIN ops_report.v_weekly_summary s
    ON s.week_start = sel.week_start
   AND (COALESCE(NULLIF({{site}}, ''), '全部') = '全部' OR s.site_code = {{site}} OR s.site_name = {{site}})
   AND (COALESCE(NULLIF({{team}}, ''), '全部') = '全部' OR s.team_code = {{team}} OR s.team_name = {{team}})
)
SELECT open_end AS `期末开放`, overdue AS `超时未响应`, new_cnt AS `本周新增`, pending AS `待定`,
       open_start AS `期初结转`, res_cnt AS `解决次数`, reo_cnt AS `重开次数`
FROM agg;
