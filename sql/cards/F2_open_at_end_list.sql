-- F2 期末开放工单
-- F2：周末状态为开放的工单（含结转与本周新增/重开未解决）；不只是超时未响应清单。
-- DEF-05：为适配 1366px 视口免横向滚动，省略“团队”“到期时间”“首响时间”列（团队筛选仍生效；到期/首响时间见 F1/F3/F5）。
-- Variables: {{week}} (YYYY-MM-DD any day of week, empty/latest = latest week), {{site}} (全部 or code/name), {{team}} (全部 or code/name)

WITH sel AS (
  SELECT COALESCE(
    CASE WHEN COALESCE(NULLIF({{week}}, ''), 'latest') IN ('', 'latest') THEN NULL
         ELSE DATE_SUB(DATE({{week}}), INTERVAL WEEKDAY(DATE({{week}})) DAY) END,
    (SELECT MAX(wd0.week_start) FROM ops_report.v_week_dim wd0)
  ) AS week_start
)
SELECT f.ticket_code AS `工单代号`, f.site_name AS `站点`, f.priority AS `优先级`,
       f.created_local AS `创建时间`, f.has_reply_text AS `是否已响应`, f.last_status_text AS `最后状态`,
       f.backlog_age_text AS `积压时长`,
       f.is_overdue_text AS `是否超时未响应`,
       CASE WHEN f.is_first_reply_pending = 1 THEN '是' ELSE '否' END AS `是否待定`
FROM ops_report.v_followup_list f
JOIN sel ON f.week_start = sel.week_start
WHERE 1 = 1
  AND (COALESCE(NULLIF({{site}}, ''), '全部') = '全部' OR f.site_code = {{site}} OR f.site_name = {{site}})
  AND (COALESCE(NULLIF({{team}}, ''), '全部') = '全部' OR f.team_code = {{team}} OR f.team_name = {{team}})
ORDER BY f.priority ASC, f.backlog_age_minutes DESC, f.ticket_code ASC;
