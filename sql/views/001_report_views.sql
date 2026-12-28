-- Report views in ops_report. Definer: ops_view_owner@127.0.0.1 (SELECT-only
-- on the required ops_dw tables). bi_reader is granted SELECT on these views
-- only; it has no privilege on ops_dw or on the raw staging tables.
-- Every view is restricted to the currently published snapshot version.

CREATE OR REPLACE DEFINER = 'ops_view_owner'@'127.0.0.1' SQL SECURITY DEFINER VIEW ops_report.v_published_status AS
SELECT
  sv.snapshot_version AS snapshot_version,
  sv.data_cutoff_utc AS data_cutoff_utc,
  DATE_ADD(sv.data_cutoff_utc, INTERVAL 8 HOUR) AS data_cutoff_local,
  DATE_FORMAT(DATE_ADD(sv.data_cutoff_utc, INTERVAL 8 HOUR), '%Y-%m-%d %H:%i') AS data_cutoff_text,
  sv.created_at_utc AS version_created_utc,
  DATE_FORMAT(DATE_ADD(sv.created_at_utc, INTERVAL 8 HOUR), '%Y-%m-%d %H:%i:%s') AS version_created_local,
  ps.published_at_utc AS published_at_utc,
  DATE_FORMAT(DATE_ADD(ps.published_at_utc, INTERVAL 8 HOUR), '%Y-%m-%d %H:%i:%s') AS published_at_local,
  sv.batch_id AS batch_id,
  b.file_name AS file_name,
  b.fixture_name AS fixture_name,
  b.file_sha256 AS file_sha256,
  DATE_FORMAT(DATE_ADD(b.started_at_utc, INTERVAL 8 HOUR), '%Y-%m-%d %H:%i:%s') AS batch_started_local,
  DATE_FORMAT(DATE_ADD(b.finished_at_utc, INTERVAL 8 HOUR), '%Y-%m-%d %H:%i:%s') AS batch_finished_local,
  sv.event_count AS event_count,
  sv.ticket_count AS ticket_count,
  sv.week_count AS week_count,
  lp.week_start AS latest_week_start,
  DATE_FORMAT(lp.week_start, '%Y-%m-%d') AS latest_week_start_text,
  CONCAT(DATE_FORMAT(lp.week_start, '%Y-%m-%d'), '~', DATE_FORMAT(DATE_SUB(lp.week_start, INTERVAL 1 DAY) + INTERVAL 7 DAY, '%Y-%m-%d')) AS latest_week_label,
  lp.week_end_utc AS latest_week_end_utc,
  lp.period_end_utc AS latest_period_end_utc,
  DATE_FORMAT(DATE_ADD(lp.period_end_utc, INTERVAL 8 HOUR), '%Y-%m-%d %H:%i') AS latest_period_end_local,
  lp.is_complete AS latest_is_complete,
  (SELECT MIN(w.week_start) FROM ops_dw.weekly_period w WHERE w.snapshot_version = sv.snapshot_version) AS first_week_start
FROM ops_dw.published_snapshot ps
JOIN ops_dw.snapshot_version sv ON sv.snapshot_version = ps.snapshot_version
JOIN ops_dw.import_batch b ON b.batch_id = sv.batch_id
JOIN ops_dw.weekly_period lp
  ON lp.snapshot_version = sv.snapshot_version
 AND lp.week_start = (SELECT MAX(w2.week_start) FROM ops_dw.weekly_period w2 WHERE w2.snapshot_version = sv.snapshot_version)
WHERE ps.singleton_id = 1;

CREATE OR REPLACE DEFINER = 'ops_view_owner'@'127.0.0.1' SQL SECURITY DEFINER VIEW ops_report.v_week_dim AS
SELECT
  p.snapshot_version AS snapshot_version,
  p.week_start AS week_start,
  DATE_FORMAT(p.week_start, '%Y-%m-%d') AS week_start_text,
  CONCAT(DATE_FORMAT(p.week_start, '%m-%d'), '~', DATE_FORMAT(DATE_ADD(p.week_start, INTERVAL 6 DAY), '%m-%d')) AS week_short_label,
  CONCAT(DATE_FORMAT(p.week_start, '%Y-%m-%d'), '~', DATE_FORMAT(DATE_ADD(p.week_start, INTERVAL 6 DAY), '%Y-%m-%d')) AS week_label,
  DATE_ADD(p.week_start, INTERVAL 6 DAY) AS week_last_day,
  p.week_start_utc AS week_start_utc,
  p.week_end_utc AS week_end_utc,
  p.period_end_utc AS period_end_utc,
  DATE_FORMAT(DATE_ADD(p.period_end_utc, INTERVAL 8 HOUR), '%Y-%m-%d %H:%i') AS period_end_local,
  p.is_complete AS is_complete,
  CASE WHEN p.is_complete = 1 THEN '完整周' ELSE '部分周（截至数据时间）' END AS completeness_text,
  CASE WHEN p.week_start = (SELECT MAX(w2.week_start) FROM ops_dw.weekly_period w2 WHERE w2.snapshot_version = p.snapshot_version) THEN 1 ELSE 0 END AS is_latest
FROM ops_dw.weekly_period p
JOIN ops_dw.published_snapshot ps ON ps.singleton_id = 1 AND ps.snapshot_version = p.snapshot_version;

CREATE OR REPLACE DEFINER = 'ops_view_owner'@'127.0.0.1' SQL SECURITY DEFINER VIEW ops_report.v_weekly_summary AS
-- The grid is every published week x every site x every team (from the
-- dimension tables), LEFT JOINed to weekly_ticket.  A site/team with no
-- ticket rows in a week therefore still appears once with all-zero counters,
-- so "conservation per site/team" and dashboard site/team filters see the
-- complete set of buckets (and a zero denominator yields NULL rate, never
-- 100.00%).
SELECT
  p.snapshot_version AS snapshot_version,
  p.week_start AS week_start,
  wd.week_start_text AS week_start_text,
  wd.week_short_label AS week_short_label,
  wd.week_label AS week_label,
  wd.period_end_utc AS period_end_utc,
  wd.period_end_local AS period_end_local,
  wd.is_complete AS is_complete,
  wd.completeness_text AS completeness_text,
  s.site_code AS site_code,
  s.site_name AS site_name,
  s.display_order AS site_order,
  t.team_code AS team_code,
  t.team_name AS team_name,
  t.display_order AS team_order,
  COALESCE(SUM(wt.open_at_start), 0) AS open_at_start,
  COALESCE(SUM(wt.is_new), 0) AS new_tickets,
  COALESCE(SUM(wt.resolve_count_in_week), 0) AS resolved_count,
  COALESCE(SUM(wt.reopen_count_in_week), 0) AS reopened_count,
  COALESCE(SUM(wt.open_at_end), 0) AS open_at_end,
  COALESCE(SUM(wt.is_first_reply_met), 0) AS first_reply_met,
  COALESCE(SUM(wt.is_first_reply_due), 0) AS first_reply_due,
  COALESCE(SUM(wt.is_first_reply_pending), 0) AS first_reply_pending,
  COALESCE(SUM(wt.is_overdue_unreplied), 0) AS overdue_unreplied,
  COALESCE(SUM(wt.is_reopened), 0) AS reopened_tickets,
  (COALESCE(SUM(wt.open_at_start), 0) + COALESCE(SUM(wt.is_new), 0) - COALESCE(SUM(wt.resolve_count_in_week), 0) + COALESCE(SUM(wt.reopen_count_in_week), 0) - COALESCE(SUM(wt.open_at_end), 0)) AS conservation_diff,
  CASE WHEN COALESCE(SUM(wt.open_at_start), 0) + COALESCE(SUM(wt.is_new), 0) - COALESCE(SUM(wt.resolve_count_in_week), 0) + COALESCE(SUM(wt.reopen_count_in_week), 0) = COALESCE(SUM(wt.open_at_end), 0) THEN 1 ELSE 0 END AS conservation_ok,
  CASE WHEN COALESCE(SUM(wt.is_first_reply_due), 0) = 0 THEN NULL ELSE ROUND(COALESCE(SUM(wt.is_first_reply_met), 0) * 100.0 / COALESCE(SUM(wt.is_first_reply_due), 0), 2) END AS first_reply_rate_pct
FROM ops_dw.weekly_period p
JOIN ops_dw.published_snapshot ps ON ps.singleton_id = 1 AND ps.snapshot_version = p.snapshot_version
JOIN ops_report.v_week_dim wd ON wd.snapshot_version = p.snapshot_version AND wd.week_start = p.week_start
CROSS JOIN ops_dw.dim_site s
CROSS JOIN ops_dw.dim_team t
LEFT JOIN ops_dw.weekly_ticket wt
  ON wt.snapshot_version = p.snapshot_version
 AND wt.week_start = p.week_start
 AND wt.site_code = s.site_code
 AND wt.team_code = t.team_code
GROUP BY
  p.snapshot_version, p.week_start, wd.week_start_text, wd.week_short_label, wd.week_label,
  wd.period_end_utc, wd.period_end_local, wd.is_complete, wd.completeness_text,
  s.site_code, s.site_name, s.display_order, t.team_code, t.team_name, t.display_order;

CREATE OR REPLACE DEFINER = 'ops_view_owner'@'127.0.0.1' SQL SECURITY DEFINER VIEW ops_report.v_followup_list AS
SELECT
  wt.snapshot_version AS snapshot_version,
  wt.week_start AS week_start,
  wd.week_label AS week_label,
  wd.period_end_utc AS period_end_utc,
  DATE_FORMAT(DATE_ADD(wd.period_end_utc, INTERVAL 8 HOUR), '%Y-%m-%d %H:%i') AS period_end_local,
  wt.source AS source,
  wt.ticket_id AS ticket_id,
  CONCAT(wt.source, ':', wt.ticket_id) AS ticket_code,
  wt.site_code AS site_code,
  s.site_name AS site_name,
  s.display_order AS site_order,
  wt.team_code AS team_code,
  t.team_name AS team_name,
  t.display_order AS team_order,
  wt.priority AS priority,
  wt.created_at_utc AS created_at_utc,
  DATE_FORMAT(DATE_ADD(wt.created_at_utc, INTERVAL 8 HOUR), '%Y-%m-%d %H:%i') AS created_local,
  wt.due_at_utc AS due_at_utc,
  DATE_FORMAT(DATE_ADD(wt.due_at_utc, INTERVAL 8 HOUR), '%Y-%m-%d %H:%i') AS due_local,
  wt.first_reply_at_utc AS first_reply_at_utc,
  DATE_FORMAT(DATE_ADD(wt.first_reply_at_utc, INTERVAL 8 HOUR), '%Y-%m-%d %H:%i') AS first_reply_local,
  CASE WHEN wt.first_reply_at_utc IS NULL THEN 0 ELSE 1 END AS has_reply,
  CASE WHEN wt.first_reply_at_utc IS NULL THEN '否' ELSE '是' END AS has_reply_text,
  CASE WHEN wt.open_at_end = 1 THEN '开放' ELSE '已解决' END AS last_status_text,
  wt.open_at_end AS open_at_end,
  wt.is_overdue_unreplied AS is_overdue_unreplied,
  CASE WHEN wt.is_overdue_unreplied = 1 THEN '是' ELSE '否' END AS is_overdue_text,
  wt.backlog_age_minutes AS backlog_age_minutes,
  CONCAT(FLOOR(wt.backlog_age_minutes / 1440), '天', FLOOR((wt.backlog_age_minutes % 1440) / 60), '小时', (wt.backlog_age_minutes % 60), '分') AS backlog_age_text,
  CASE WHEN wt.is_overdue_unreplied = 1 THEN TIMESTAMPDIFF(MINUTE, wt.due_at_utc, wd.period_end_utc) ELSE NULL END AS overdue_minutes,
  CASE WHEN wt.is_overdue_unreplied = 1 THEN CONCAT(FLOOR(TIMESTAMPDIFF(MINUTE, wt.due_at_utc, wd.period_end_utc) / 1440), '天', FLOOR((TIMESTAMPDIFF(MINUTE, wt.due_at_utc, wd.period_end_utc) % 1440) / 60), '小时', (TIMESTAMPDIFF(MINUTE, wt.due_at_utc, wd.period_end_utc) % 60), '分') ELSE NULL END AS overdue_text,
  wt.is_first_reply_pending AS is_first_reply_pending
FROM ops_dw.weekly_ticket wt
JOIN ops_report.v_week_dim wd ON wd.snapshot_version = wt.snapshot_version AND wd.week_start = wt.week_start
JOIN ops_dw.dim_site s ON s.site_code = wt.site_code
JOIN ops_dw.dim_team t ON t.team_code = wt.team_code
JOIN ops_dw.published_snapshot ps ON ps.singleton_id = 1 AND ps.snapshot_version = wt.snapshot_version
WHERE wt.open_at_end = 1;

CREATE OR REPLACE DEFINER = 'ops_view_owner'@'127.0.0.1' SQL SECURITY DEFINER VIEW ops_report.v_pending_list AS
SELECT
  wt.snapshot_version AS snapshot_version,
  wt.week_start AS week_start,
  wt.source AS source,
  wt.ticket_id AS ticket_id,
  CONCAT(wt.source, ':', wt.ticket_id) AS ticket_code,
  wt.site_code AS site_code,
  s.site_name AS site_name,
  s.display_order AS site_order,
  wt.team_code AS team_code,
  t.team_name AS team_name,
  t.display_order AS team_order,
  wt.priority AS priority,
  wt.created_at_utc AS created_at_utc,
  DATE_FORMAT(DATE_ADD(wt.created_at_utc, INTERVAL 8 HOUR), '%Y-%m-%d %H:%i') AS created_local,
  wd.period_end_utc AS period_end_utc,
  wt.due_at_utc AS due_at_utc,
  DATE_FORMAT(DATE_ADD(wt.due_at_utc, INTERVAL 8 HOUR), '%Y-%m-%d %H:%i') AS due_local,
  TIMESTAMPDIFF(MINUTE, wd.period_end_utc, wt.due_at_utc) AS remaining_minutes,
  wt.backlog_age_minutes AS backlog_age_minutes,
  CONCAT(FLOOR(wt.backlog_age_minutes / 1440), '天', FLOOR((wt.backlog_age_minutes % 1440) / 60), '小时', (wt.backlog_age_minutes % 60), '分') AS backlog_age_text,
  wt.open_at_end AS open_at_end,
  '否' AS has_reply_text,
  CASE WHEN wt.open_at_end = 1 THEN '开放' ELSE '已解决' END AS last_status_text
FROM ops_dw.weekly_ticket wt
JOIN ops_report.v_week_dim wd ON wd.snapshot_version = wt.snapshot_version AND wd.week_start = wt.week_start
JOIN ops_dw.dim_site s ON s.site_code = wt.site_code
JOIN ops_dw.dim_team t ON t.team_code = wt.team_code
JOIN ops_dw.published_snapshot ps ON ps.singleton_id = 1 AND ps.snapshot_version = wt.snapshot_version
WHERE wt.is_first_reply_pending = 1;

CREATE OR REPLACE DEFINER = 'ops_view_owner'@'127.0.0.1' SQL SECURITY DEFINER VIEW ops_report.v_ticket_timeline AS
SELECT
  ps.snapshot_version AS snapshot_version,
  e.batch_id AS batch_id,
  e.source AS source,
  e.ticket_id AS ticket_id,
  CONCAT(e.source, ':', e.ticket_id) AS ticket_code,
  e.event_id AS event_id,
  e.event_type AS event_type,
  e.site_code AS site_code,
  s.site_name AS site_name,
  e.team_code AS team_code,
  t.team_name AS team_name,
  e.priority AS priority,
  e.occurred_at_utc AS occurred_at_utc,
  DATE_FORMAT(DATE_ADD(e.occurred_at_utc, INTERVAL 8 HOUR), '%Y-%m-%d %H:%i:%s') AS occurred_local,
  e.ingested_at_utc AS ingested_at_utc,
  DATE_FORMAT(DATE_ADD(e.ingested_at_utc, INTERVAL 8 HOUR), '%Y-%m-%d %H:%i:%s') AS ingested_local,
  e.row_no AS row_no
FROM ops_dw.ticket_event e
JOIN ops_dw.dim_site s ON s.site_code = e.site_code
JOIN ops_dw.dim_team t ON t.team_code = e.team_code
JOIN ops_dw.published_snapshot ps ON ps.singleton_id = 1
WHERE e.occurred_at_utc <= (SELECT sv.data_cutoff_utc FROM ops_dw.snapshot_version sv WHERE sv.snapshot_version = ps.snapshot_version);
