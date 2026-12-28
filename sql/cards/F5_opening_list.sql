-- F5 期初结转明细
-- F5：周初状态为开放的工单（创建早于周初、周初前最后状态事件为 CREATE/REOPEN），含更早周结转。
-- Variables: {{week}} (YYYY-MM-DD any day of week, empty/latest = latest week), {{site}} (全部 or code/name), {{team}} (全部 or code/name)

WITH sel AS (
  SELECT COALESCE(
    CASE WHEN COALESCE(NULLIF({{week}}, ''), 'latest') IN ('', 'latest') THEN NULL
         ELSE DATE_SUB(DATE({{week}}), INTERVAL WEEKDAY(DATE({{week}})) DAY) END,
    (SELECT MAX(wd0.week_start) FROM ops_report.v_week_dim wd0)
  ) AS week_start
)
SELECT o.ticket_code AS `工单代号`, o.site_name AS `站点`, o.team_name AS `团队`, o.priority AS `优先级`,
       o.created_local AS `创建时间`, o.due_local AS `到期时间`, o.opening_age_text AS `周初已积压`,
       o.first_reply_local AS `首响时间`, o.has_reply_text AS `是否已响应`, '开放' AS `周初状态`,
       o.last_status_text AS `期末状态`, o.is_overdue_text AS `是否超时未响应`
FROM ops_report.v_opening_list o
JOIN sel ON o.week_start = sel.week_start
WHERE 1 = 1
  AND (COALESCE(NULLIF({{site}}, ''), '全部') = '全部' OR o.site_code = {{site}} OR o.site_name = {{site}})
  AND (COALESCE(NULLIF({{team}}, ''), '全部') = '全部' OR o.team_code = {{team}} OR o.team_name = {{team}})
ORDER BY o.priority ASC, o.created_at_utc ASC, o.ticket_code ASC;
