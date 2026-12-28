-- F1 超时未响应清单
-- F1：期末仍开放、无人工回复且已到期（含结转）；排序 优先级→超时长度降序→创建时间→工单代号；行数=K8。
-- DEF-05：为适配 1366px 视口免横向滚动，省略“团队”列（团队筛选仍生效，站点/团队对应见 S1 守恒表）。
-- Variables: {{week}} (YYYY-MM-DD any day of week, empty/latest = latest week), {{site}} (全部 or code/name), {{team}} (全部 or code/name)

WITH sel AS (
  SELECT COALESCE(
    CASE WHEN COALESCE(NULLIF({{week}}, ''), 'latest') IN ('', 'latest') THEN NULL
         ELSE DATE_SUB(DATE({{week}}), INTERVAL WEEKDAY(DATE({{week}})) DAY) END,
    (SELECT MAX(wd0.week_start) FROM ops_report.v_week_dim wd0)
  ) AS week_start
)
SELECT f.ticket_code AS `工单代号`, f.site_name AS `站点`, f.priority AS `优先级`,
       f.created_local AS `创建时间`, f.due_local AS `到期时间`, f.backlog_age_text AS `积压时长`,
       f.overdue_text AS `超时长度`, f.has_reply_text AS `是否已响应`, f.last_status_text AS `最后状态`
FROM ops_report.v_followup_list f
JOIN sel ON f.week_start = sel.week_start
WHERE f.is_overdue_unreplied = 1
  AND (COALESCE(NULLIF({{site}}, ''), '全部') = '全部' OR f.site_code = {{site}} OR f.site_name = {{site}})
  AND (COALESCE(NULLIF({{team}}, ''), '全部') = '全部' OR f.team_code = {{team}} OR f.team_name = {{team}})
ORDER BY f.priority ASC, f.overdue_minutes DESC, f.created_at_utc ASC, f.ticket_code ASC;
