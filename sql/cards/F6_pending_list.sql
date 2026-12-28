-- F6 待定工单（未到期）
-- F6：本周新建、未回复且截至期末未到期；不进首响分母，用于后续跟进。
-- DEF-05：为适配 1366px 视口免横向滚动，省略“团队”列（团队筛选仍生效，站点/团队对应见 S1 守恒表）。
-- Variables: {{week}} (YYYY-MM-DD any day of week, empty/latest = latest week), {{site}} (全部 or code/name), {{team}} (全部 or code/name)

WITH sel AS (
  SELECT COALESCE(
    CASE WHEN COALESCE(NULLIF({{week}}, ''), 'latest') IN ('', 'latest') THEN NULL
         ELSE DATE_SUB(DATE({{week}}), INTERVAL WEEKDAY(DATE({{week}})) DAY) END,
    (SELECT MAX(wd0.week_start) FROM ops_report.v_week_dim wd0)
  ) AS week_start
)
SELECT p.ticket_code AS `工单代号`, p.site_name AS `站点`, p.priority AS `优先级`,
       p.created_local AS `创建时间`, p.due_local AS `到期时间`, p.backlog_age_text AS `积压时长`,
       CONCAT(FLOOR(p.remaining_minutes / 60), '小时', (p.remaining_minutes % 60), '分') AS `距到期剩余`,
       p.has_reply_text AS `是否已响应`, p.last_status_text AS `最后状态`
FROM ops_report.v_pending_list p
JOIN sel ON p.week_start = sel.week_start
WHERE 1 = 1
  AND (COALESCE(NULLIF({{site}}, ''), '全部') = '全部' OR p.site_code = {{site}} OR p.site_name = {{site}})
  AND (COALESCE(NULLIF({{team}}, ''), '全部') = '全部' OR p.team_code = {{team}} OR p.team_name = {{team}})
ORDER BY p.due_at_utc ASC, p.ticket_code ASC;
