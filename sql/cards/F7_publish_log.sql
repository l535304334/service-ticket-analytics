-- F7 发布与版本记录
-- F7：PUBLISH/ROLLBACK 指针变化审计（来自 snapshot_log）；不随周/站点/团队筛选变化；最新在上。
-- 参数：无（config/cards.json 中本卡 params 为空）；SQL 不引用任何筛选变量，故此处不声明变量。

-- R2（2026-12-28）：列显示名由「时间（北京时间）」「目标数据截至（北京时间）」精简为
-- 「时间」「目标数据截至」，使 7 列在 1366×768 全宽卡内不横向溢出（值仍为北京时间）。
SELECT l.logged_at_local AS `时间`, l.action_text AS `动作`,
       l.target_data_cutoff_local AS `目标数据截至`,
       l.target_fixture_name AS `夹具`, l.actor AS `操作者`, l.reason AS `说明`,
       CASE WHEN l.is_current_pointer = 1 THEN '是' ELSE '否' END AS `当前指针`
FROM ops_report.v_snapshot_log l
ORDER BY l.log_id DESC;
