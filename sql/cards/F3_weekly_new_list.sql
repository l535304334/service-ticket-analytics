-- F3 本周新增明细
-- F3：CREATE 发生在 [周初, 周末) 的工单；跨来源同号分别列出；不因重开重复列出。
-- DEF-05：为适配 1366px 视口免横向滚动，省略“团队”列（团队筛选仍生效，站点/团队对应见 S1 守恒表）。
-- Variables: {{week}} (YYYY-MM-DD any day of week, empty/latest = latest week), {{site}} (全部 or code/name), {{team}} (全部 or code/name)

WITH sel AS (
  SELECT COALESCE(
    CASE WHEN COALESCE(NULLIF({{week}}, ''), 'latest') IN ('', 'latest') THEN NULL
         ELSE DATE_SUB(DATE({{week}}), INTERVAL WEEKDAY(DATE({{week}})) DAY) END,
    (SELECT MAX(wd0.week_start) FROM ops_report.v_week_dim wd0)
  ) AS week_start
)
SELECT n.ticket_code AS `工单代号`, n.site_name AS `站点`, n.priority AS `优先级`,
       n.created_local AS `创建时间`, n.due_local AS `到期时间`, n.first_reply_local AS `首响时间`,
       n.has_reply_text AS `是否已响应`, n.first_reply_result_text AS `首响结果`, n.last_status_text AS `期末状态`
FROM ops_report.v_weekly_new_list n
JOIN sel ON n.week_start = sel.week_start
WHERE 1 = 1
  AND (COALESCE(NULLIF({{site}}, ''), '全部') = '全部' OR n.site_code = {{site}} OR n.site_name = {{site}})
  AND (COALESCE(NULLIF({{team}}, ''), '全部') = '全部' OR n.team_code = {{team}} OR n.team_name = {{team}})
ORDER BY n.priority ASC, n.created_at_utc ASC, n.ticket_code ASC;
