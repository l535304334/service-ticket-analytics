-- V1 数据截至与发布版本
-- V1：所选周的数据截至（北京时间）、当前发布版本、快照发布时间与完整性；无快照周显示空态说明。
-- Variables: {{week}} (YYYY-MM-DD any day of week, empty/latest = latest week), {{site}} (全部 or code/name), {{team}} (全部 or code/name)

WITH sel AS (
  SELECT COALESCE(
    CASE WHEN COALESCE(NULLIF({{week}}, ''), 'latest') IN ('', 'latest') THEN NULL
         ELSE DATE_SUB(DATE({{week}}), INTERVAL WEEKDAY(DATE({{week}})) DAY) END,
    (SELECT MAX(wd0.week_start) FROM ops_report.v_week_dim wd0)
  ) AS week_start
)
SELECT CONCAT('v', ps.snapshot_version) AS `当前版本`,
       COALESCE(wd.week_label, CONCAT(DATE_FORMAT(sel.week_start, '%Y-%m-%d'), '（该周无快照）')) AS `数据周`,
       COALESCE(wd.period_end_local, '—') AS `数据截至（北京时间）`,
       COALESCE(wd.completeness_text, '该周无快照') AS `完整性`,
       ps.published_at_local AS `快照发布时间（北京时间）`,
       ps.data_cutoff_text AS `当前数据截止点（北京时间）`
FROM sel
JOIN ops_report.v_published_status ps ON 1 = 1
LEFT JOIN ops_report.v_week_dim wd ON wd.week_start = sel.week_start;
