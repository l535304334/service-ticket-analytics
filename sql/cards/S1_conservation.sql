-- S1 站点/团队守恒校验表
-- S1：全体、按站点、按团队三种分组的守恒校验与首响达标率；达标率=总分子/总分母，不得对分组率求平均。
-- Variables: {{week}} (YYYY-MM-DD any day of week, empty/latest = latest week), {{site}} (全部 or code/name), {{team}} (全部 or code/name)

WITH sel AS (
  SELECT COALESCE(
    CASE WHEN COALESCE(NULLIF({{week}}, ''), 'latest') IN ('', 'latest') THEN NULL
         ELSE DATE_SUB(DATE({{week}}), INTERVAL WEEKDAY(DATE({{week}})) DAY) END,
    (SELECT MAX(wd0.week_start) FROM ops_report.v_week_dim wd0)
  ) AS week_start
)
, f AS (
  SELECT s.*
  FROM ops_report.v_weekly_summary s
  JOIN sel ON s.week_start = sel.week_start
  WHERE (COALESCE(NULLIF({{site}}, ''), '全部') = '全部' OR s.site_code = {{site}} OR s.site_name = {{site}})
    AND (COALESCE(NULLIF({{team}}, ''), '全部') = '全部' OR s.team_code = {{team}} OR s.team_name = {{team}})
),
grp AS (
  SELECT 0 AS sort_group, 0 AS sort_order, '全体' AS sort_name, '全体' AS grp,
         COALESCE(SUM(open_at_start), 0) AS open_start, COALESCE(SUM(new_tickets), 0) AS new_cnt,
         COALESCE(SUM(resolved_count), 0) AS res_cnt, COALESCE(SUM(reopened_count), 0) AS reo_cnt,
         COALESCE(SUM(open_at_end), 0) AS open_end, COALESCE(SUM(first_reply_met), 0) AS met,
         COALESCE(SUM(first_reply_due), 0) AS due
  FROM f
  UNION ALL
  SELECT 1, MIN(site_order), MIN(site_name), CONCAT('站点：', site_name),
         SUM(open_at_start), SUM(new_tickets), SUM(resolved_count), SUM(reopened_count), SUM(open_at_end),
         SUM(first_reply_met), SUM(first_reply_due)
  FROM f GROUP BY site_code, site_name
  UNION ALL
  SELECT 2, MIN(team_order), MIN(team_name), CONCAT('团队：', team_name),
         SUM(open_at_start), SUM(new_tickets), SUM(resolved_count), SUM(reopened_count), SUM(open_at_end),
         SUM(first_reply_met), SUM(first_reply_due)
  FROM f GROUP BY team_code, team_name
)
SELECT grp AS `分组`, open_start AS `期初`, new_cnt AS `新增`, res_cnt AS `解决次数`, reo_cnt AS `重开次数`,
       open_end AS `期末`, (open_start + new_cnt - res_cnt + reo_cnt) AS `计算期末`,
       (open_end - (open_start + new_cnt - res_cnt + reo_cnt)) AS `差异`,
       CASE WHEN open_end = open_start + new_cnt - res_cnt + reo_cnt THEN '是' ELSE '否' END AS `是否通过`,
       met AS `达标分子`, due AS `到期分母`,
       CASE WHEN due = 0 THEN '暂无到期样本' ELSE CONCAT(FORMAT(ROUND(met * 100.0 / due, 2), 2), '%') END AS `首响达标率`
FROM grp
ORDER BY sort_group, sort_order, sort_name;
