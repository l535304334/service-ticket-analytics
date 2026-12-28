-- F4 本周解决与重开明细
-- F4：周内发生的 RESOLVE/REOPEN 事件（逐条事件，不合并）；解决行数=K3，重开行数=K4。
-- DEF-05：为适配 1366px 视口免横向滚动，省略“团队”列（团队筛选仍生效，站点/团队对应见 S1 守恒表）。
-- Variables: {{week}} (YYYY-MM-DD any day of week, empty/latest = latest week), {{site}} (全部 or code/name), {{team}} (全部 or code/name)

WITH sel AS (
  SELECT COALESCE(
    CASE WHEN COALESCE(NULLIF({{week}}, ''), 'latest') IN ('', 'latest') THEN NULL
         ELSE DATE_SUB(DATE({{week}}), INTERVAL WEEKDAY(DATE({{week}})) DAY) END,
    (SELECT MAX(wd0.week_start) FROM ops_report.v_week_dim wd0)
  ) AS week_start
)
SELECT e.ticket_code AS `工单代号`, e.site_name AS `站点`, e.priority AS `优先级`,
       CASE e.event_type WHEN 'RESOLVE' THEN '解决' WHEN 'REOPEN' THEN '重开' ELSE e.event_type END AS `事件类型`,
       e.occurred_local AS `发生时间（北京时间）`, e.event_id AS `事件编号`, e.introduced_version AS `引入版本`
FROM ops_report.v_event_detail e
JOIN sel ON e.week_start = sel.week_start
WHERE e.event_type IN ('RESOLVE', 'REOPEN')
  AND (COALESCE(NULLIF({{site}}, ''), '全部') = '全部' OR e.site_code = {{site}} OR e.site_name = {{site}})
  AND (COALESCE(NULLIF({{team}}, ''), '全部') = '全部' OR e.team_code = {{team}} OR e.team_name = {{team}})
ORDER BY e.occurred_at_utc ASC, e.ticket_code ASC, e.event_id ASC;
