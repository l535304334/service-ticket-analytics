-- Additional report views in ops_report (bi_reader is granted SELECT on each).
-- v_ticket_timeline uses the snapshot_batch membership table: an event belongs
-- to snapshot v exactly when its batch is a member of v (inherited batches +
-- the batch that introduced v) and its occurred time is within v's cutoff.
-- A rollback switches the pointer to an older version's batch set; batches
-- introduced only in superseded versions never leak into the rolled-back or
-- later re-published versions.
CREATE OR REPLACE DEFINER = 'ops_view_owner'@'127.0.0.1' SQL SECURITY DEFINER VIEW ops_report.v_ticket_timeline AS
SELECT
  ps.snapshot_version AS snapshot_version,
  e.batch_id AS batch_id,
  ev.snapshot_version AS introduced_version,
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
JOIN ops_dw.snapshot_version cur ON cur.snapshot_version = ps.snapshot_version
JOIN ops_dw.snapshot_batch sb ON sb.snapshot_version = ps.snapshot_version AND sb.batch_id = e.batch_id
JOIN ops_dw.snapshot_version ev ON ev.batch_id = e.batch_id
WHERE e.occurred_at_utc <= cur.data_cutoff_utc;

-- Versioned event detail rows with their Beijing business week. Card SQL filters
-- event_type IN ('RESOLVE','REOPEN') AND week_start = selected week for the
-- weekly resolve/reopen detail list; the row counts match weekly_ticket sums.
CREATE OR REPLACE DEFINER = 'ops_view_owner'@'127.0.0.1' SQL SECURITY DEFINER VIEW ops_report.v_event_detail AS
SELECT
  ps.snapshot_version AS snapshot_version,
  ev.snapshot_version AS introduced_version,
  DATE_SUB(DATE(DATE_ADD(e.occurred_at_utc, INTERVAL 8 HOUR)), INTERVAL WEEKDAY(DATE_ADD(e.occurred_at_utc, INTERVAL 8 HOUR)) DAY) AS week_start,
  DATE_FORMAT(DATE_SUB(DATE(DATE_ADD(e.occurred_at_utc, INTERVAL 8 HOUR)), INTERVAL WEEKDAY(DATE_ADD(e.occurred_at_utc, INTERVAL 8 HOUR)) DAY), '%Y-%m-%d') AS week_start_text,
  e.batch_id AS batch_id,
  e.source AS source,
  e.ticket_id AS ticket_id,
  CONCAT(e.source, ':', e.ticket_id) AS ticket_code,
  e.event_id AS event_id,
  e.event_type AS event_type,
  e.site_code AS site_code,
  s.site_name AS site_name,
  s.display_order AS site_order,
  e.team_code AS team_code,
  t.team_name AS team_name,
  t.display_order AS team_order,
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
JOIN ops_dw.snapshot_version cur ON cur.snapshot_version = ps.snapshot_version
JOIN ops_dw.snapshot_batch sb ON sb.snapshot_version = ps.snapshot_version AND sb.batch_id = e.batch_id
JOIN ops_dw.snapshot_version ev ON ev.batch_id = e.batch_id
WHERE e.occurred_at_utc <= cur.data_cutoff_utc;

-- Tickets created in the selected week (new_tickets), with first-reply outcome
-- as of that week's period end (frozen, not rewritten by later weeks).
CREATE OR REPLACE DEFINER = 'ops_view_owner'@'127.0.0.1' SQL SECURITY DEFINER VIEW ops_report.v_weekly_new_list AS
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
  CASE WHEN wt.first_reply_at_utc IS NULL THEN '否' ELSE '是' END AS has_reply_text,
  wt.is_first_reply_met AS is_first_reply_met,
  wt.is_first_reply_due AS is_first_reply_due,
  wt.is_first_reply_pending AS is_first_reply_pending,
  CASE WHEN wt.is_first_reply_met = 1 THEN '达标' WHEN wt.is_first_reply_due = 1 THEN '不达标' WHEN wt.is_first_reply_pending = 1 THEN '待定' ELSE '—' END AS first_reply_result_text,
  CASE WHEN wt.open_at_end = 1 THEN '开放' ELSE '已解决' END AS last_status_text,
  wt.open_at_end AS open_at_end
FROM ops_dw.weekly_ticket wt
JOIN ops_report.v_week_dim wd ON wd.snapshot_version = wt.snapshot_version AND wd.week_start = wt.week_start
JOIN ops_dw.dim_site s ON s.site_code = wt.site_code
JOIN ops_dw.dim_team t ON t.team_code = wt.team_code
JOIN ops_dw.published_snapshot ps ON ps.singleton_id = 1 AND ps.snapshot_version = wt.snapshot_version
WHERE wt.is_new = 1;

-- Tickets open at the start of the selected week (opening carry-over list).
CREATE OR REPLACE DEFINER = 'ops_view_owner'@'127.0.0.1' SQL SECURITY DEFINER VIEW ops_report.v_opening_list AS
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
  CASE WHEN wt.first_reply_at_utc IS NULL THEN '否' ELSE '是' END AS has_reply_text,
  CASE WHEN wt.open_at_end = 1 THEN '开放' ELSE '已解决' END AS last_status_text,
  wt.open_at_end AS open_at_end,
  wt.is_overdue_unreplied AS is_overdue_unreplied,
  CASE WHEN wt.is_overdue_unreplied = 1 THEN '是' ELSE '否' END AS is_overdue_text,
  TIMESTAMPDIFF(MINUTE, wt.created_at_utc, wd.week_start_utc) AS opening_age_minutes,
  CONCAT(FLOOR(TIMESTAMPDIFF(MINUTE, wt.created_at_utc, wd.week_start_utc) / 1440), '天', FLOOR((TIMESTAMPDIFF(MINUTE, wt.created_at_utc, wd.week_start_utc) % 1440) / 60), '小时', (TIMESTAMPDIFF(MINUTE, wt.created_at_utc, wd.week_start_utc) % 60), '分') AS opening_age_text
FROM ops_dw.weekly_ticket wt
JOIN ops_report.v_week_dim wd ON wd.snapshot_version = wt.snapshot_version AND wd.week_start = wt.week_start
JOIN ops_dw.dim_site s ON s.site_code = wt.site_code
JOIN ops_dw.dim_team t ON t.team_code = wt.team_code
JOIN ops_dw.published_snapshot ps ON ps.singleton_id = 1 AND ps.snapshot_version = wt.snapshot_version
WHERE wt.open_at_start = 1;

-- Publish / rollback audit trail for the version & publish-record table.
CREATE OR REPLACE DEFINER = 'ops_view_owner'@'127.0.0.1' SQL SECURITY DEFINER VIEW ops_report.v_snapshot_log AS
SELECT
  l.log_id AS log_id,
  l.action AS action,
  l.from_version AS from_version,
  l.to_version AS to_version,
  l.snapshot_version AS snapshot_version,
  CASE WHEN l.from_version IS NULL THEN CONCAT(l.action, ' 初始发布 -> v', l.to_version)
       ELSE CONCAT(l.action, ' v', l.from_version, ' -> v', l.to_version) END AS action_text,
  l.actor AS actor,
  l.reason AS reason,
  l.created_at_utc AS logged_at_utc,
  DATE_FORMAT(DATE_ADD(l.created_at_utc, INTERVAL 8 HOUR), '%Y-%m-%d %H:%i:%s') AS logged_at_local,
  DATE_FORMAT(DATE_ADD(tgt.data_cutoff_utc, INTERVAL 8 HOUR), '%Y-%m-%d %H:%i') AS target_data_cutoff_local,
  DATE_FORMAT(DATE_ADD(tgt.created_at_utc, INTERVAL 8 HOUR), '%Y-%m-%d %H:%i:%s') AS target_version_created_local,
  tgt.batch_id AS target_batch_id,
  b.fixture_name AS target_fixture_name,
  b.file_name AS target_file_name,
  CASE WHEN ps.snapshot_version = l.to_version THEN 1 ELSE 0 END AS is_current_pointer
FROM ops_dw.snapshot_log l
JOIN ops_dw.snapshot_version tgt ON tgt.snapshot_version = l.to_version
JOIN ops_dw.import_batch b ON b.batch_id = tgt.batch_id
LEFT JOIN ops_dw.published_snapshot ps ON ps.singleton_id = 1
ORDER BY l.log_id DESC;
