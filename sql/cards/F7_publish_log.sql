-- F7 发布与版本记录
-- F7：PUBLISH/ROLLBACK 指针变化审计（来自 snapshot_log）；不随周/站点/团队筛选变化；最新在上。
-- Variables: {{week}} (YYYY-MM-DD any day of week, empty/latest = latest week), {{site}} (全部 or code/name), {{team}} (全部 or code/name)

SELECT l.logged_at_local AS `时间（北京时间）`, l.action_text AS `动作`,
       l.target_data_cutoff_local AS `目标数据截至（北京时间）`,
       l.target_fixture_name AS `夹具`, l.actor AS `操作者`, l.reason AS `说明`,
       CASE WHEN l.is_current_pointer = 1 THEN '是' ELSE '否' END AS `当前指针`
FROM ops_report.v_snapshot_log l
ORDER BY l.log_id DESC;
