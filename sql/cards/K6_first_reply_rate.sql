-- K6 首响达标率
-- K6：分子=本周新建中首响<=到期；分母=本周新建中已回复或截至期末已到期；零分母显示“暂无到期样本”。
-- Variables: {{week}} (YYYY-MM-DD any day of week, empty/latest = latest week), {{site}} (全部 or code/name), {{team}} (全部 or code/name)

WITH sel AS (
  SELECT COALESCE(
    CASE WHEN COALESCE(NULLIF({{week}}, ''), 'latest') IN ('', 'latest') THEN NULL
         ELSE DATE_SUB(DATE({{week}}), INTERVAL WEEKDAY(DATE({{week}})) DAY) END,
    (SELECT MAX(wd0.week_start) FROM ops_report.v_week_dim wd0)
  ) AS week_start
)
, agg AS (
  SELECT COALESCE(SUM(s.first_reply_met), 0) AS met, COALESCE(SUM(s.first_reply_due), 0) AS due
  FROM sel
  LEFT JOIN ops_report.v_weekly_summary s
    ON s.week_start = sel.week_start
   AND (COALESCE(NULLIF({{site}}, ''), '全部') = '全部' OR s.site_code = {{site}} OR s.site_name = {{site}})
   AND (COALESCE(NULLIF({{team}}, ''), '全部') = '全部' OR s.team_code = {{team}} OR s.team_name = {{team}})
)
SELECT CASE WHEN due = 0 THEN '暂无到期样本'
            ELSE CONCAT(met, '/', due, ' = ', FORMAT(ROUND(met * 100.0 / due, 2), 2), '%') END AS value
FROM agg;
