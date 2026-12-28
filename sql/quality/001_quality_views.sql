-- Reconciliation views in ops_dw (business/audit side, not granted to bi_reader).
-- They check every version, not only the published one.

CREATE OR REPLACE DEFINER = 'ops_migrate'@'127.0.0.1' SQL SECURITY DEFINER VIEW ops_dw.q_conservation AS
SELECT
  wt.snapshot_version AS snapshot_version,
  wt.week_start AS week_start,
  wt.site_code AS site_code,
  SUM(wt.open_at_start) AS open_at_start,
  SUM(wt.is_new) AS new_tickets,
  SUM(wt.resolve_count_in_week) AS resolved_count,
  SUM(wt.reopen_count_in_week) AS reopened_count,
  SUM(wt.open_at_end) AS open_at_end,
  SUM(wt.open_at_start) + SUM(wt.is_new) - SUM(wt.resolve_count_in_week) + SUM(wt.reopen_count_in_week) - SUM(wt.open_at_end) AS diff,
  CASE WHEN SUM(wt.open_at_start) + SUM(wt.is_new) - SUM(wt.resolve_count_in_week) + SUM(wt.reopen_count_in_week) = SUM(wt.open_at_end) THEN 1 ELSE 0 END AS ok
FROM ops_dw.weekly_ticket wt
GROUP BY wt.snapshot_version, wt.week_start, wt.site_code;

CREATE OR REPLACE DEFINER = 'ops_migrate'@'127.0.0.1' SQL SECURITY DEFINER VIEW ops_dw.q_version_summary AS
SELECT
  sv.snapshot_version AS snapshot_version,
  sv.status AS status,
  sv.data_cutoff_utc AS data_cutoff_utc,
  sv.batch_id AS batch_id,
  sv.event_count AS event_count,
  sv.ticket_count AS ticket_count,
  sv.week_count AS week_count,
  sv.created_at_utc AS created_at_utc,
  (SELECT COUNT(*) FROM ops_dw.ticket_event e WHERE e.batch_id = sv.batch_id) AS events_added_by_batch,
  (SELECT COUNT(*) FROM ops_dw.weekly_ticket wt WHERE wt.snapshot_version = sv.snapshot_version) AS weekly_rows,
  (SELECT COUNT(*) FROM ops_dw.weekly_period p WHERE p.snapshot_version = sv.snapshot_version) AS period_rows,
  CASE WHEN ps.snapshot_version = sv.snapshot_version THEN 1 ELSE 0 END AS is_published
FROM ops_dw.snapshot_version sv
LEFT JOIN ops_dw.published_snapshot ps ON ps.singleton_id = 1;

CREATE OR REPLACE DEFINER = 'ops_migrate'@'127.0.0.1' SQL SECURITY DEFINER VIEW ops_dw.q_batch_summary AS
SELECT
  b.batch_id AS batch_id,
  b.run_id AS run_id,
  b.fixture_name AS fixture_name,
  b.file_name AS file_name,
  b.status AS status,
  b.input_rows AS input_rows,
  b.new_rows AS new_rows,
  b.duplicate_rows AS duplicate_rows,
  b.rejected_rows AS rejected_rows,
  b.blocked_rows AS blocked_rows,
  b.before_version AS before_version,
  b.after_version AS after_version,
  b.error_code AS error_code,
  b.started_at_utc AS started_at_utc,
  b.finished_at_utc AS finished_at_utc,
  (SELECT COUNT(*) FROM ops_dw.raw_event r WHERE r.batch_id = b.batch_id) AS raw_rows,
  (SELECT COUNT(*) FROM ops_dw.reject_row rr WHERE rr.batch_id = b.batch_id) AS reject_rows
FROM ops_dw.import_batch b;

CREATE OR REPLACE DEFINER = 'ops_migrate'@'127.0.0.1' SQL SECURITY DEFINER VIEW ops_dw.q_rate_totals AS
SELECT
  wt.snapshot_version AS snapshot_version,
  wt.week_start AS week_start,
  SUM(wt.is_first_reply_met) AS met,
  SUM(wt.is_first_reply_due) AS due,
  SUM(wt.is_first_reply_pending) AS pending,
  SUM(wt.is_overdue_unreplied) AS overdue_unreplied,
  CASE WHEN SUM(wt.is_first_reply_due) = 0 THEN NULL ELSE ROUND(SUM(wt.is_first_reply_met) * 100.0 / SUM(wt.is_first_reply_due), 2) END AS rate_pct
FROM ops_dw.weekly_ticket wt
GROUP BY wt.snapshot_version, wt.week_start;

CREATE OR REPLACE DEFINER = 'ops_migrate'@'127.0.0.1' SQL SECURITY DEFINER VIEW ops_dw.q_ticket_meta AS
SELECT
  e.source AS source,
  e.ticket_id AS ticket_id,
  MIN(CASE WHEN e.event_type = 'CREATE' THEN e.site_code END) AS create_site_code,
  MIN(CASE WHEN e.event_type = 'CREATE' THEN e.team_code END) AS create_team_code,
  MIN(CASE WHEN e.event_type = 'CREATE' THEN e.priority END) AS create_priority,
  COUNT(*) AS event_count,
  SUM(CASE WHEN e.event_type = 'CREATE' THEN 1 ELSE 0 END) AS create_count,
  COUNT(DISTINCT e.site_code) AS distinct_site_count,
  COUNT(DISTINCT e.team_code) AS distinct_team_count,
  COUNT(DISTINCT e.priority) AS distinct_priority_count,
  MAX(e.occurred_at_utc) AS last_event_utc,
  MIN(e.occurred_at_utc) AS first_event_utc,
  CASE
    WHEN SUM(CASE WHEN e.event_type = 'CREATE' THEN 1 ELSE 0 END) = 1
     AND COUNT(DISTINCT e.site_code) = 1
     AND COUNT(DISTINCT e.team_code) = 1
     AND COUNT(DISTINCT e.priority) = 1
    THEN 1 ELSE 0
  END AS meta_ok
FROM ops_dw.ticket_event e
GROUP BY e.source, e.ticket_id;
