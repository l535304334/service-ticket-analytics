-- service-ops-bi schema (business layer: ops_dw)
-- All timestamps are stored as naive UTC DATETIME(6). Display conversion to
-- Asia/Shanghai (+08:00) happens once, in report views / card SQL.

CREATE TABLE IF NOT EXISTS dim_site (
  site_code VARCHAR(16) NOT NULL,
  site_name VARCHAR(64) NOT NULL,
  display_order TINYINT UNSIGNED NOT NULL,
  PRIMARY KEY (site_code),
  UNIQUE KEY uq_site_name (site_name)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS dim_team (
  team_code VARCHAR(16) NOT NULL,
  team_name VARCHAR(64) NOT NULL,
  display_order TINYINT UNSIGNED NOT NULL,
  PRIMARY KEY (team_code),
  UNIQUE KEY uq_team_name (team_name)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

INSERT INTO dim_site (site_code, site_name, display_order) VALUES
  ('east', '华东站点', 1),
  ('south', '华南站点', 2),
  ('north', '华北站点', 3)
ON DUPLICATE KEY UPDATE site_name = VALUES(site_name), display_order = VALUES(display_order);

INSERT INTO dim_team (team_code, team_name, display_order) VALUES
  ('team1', '实施一组', 1),
  ('team2', '实施二组', 2),
  ('team3', '实施三组', 3)
ON DUPLICATE KEY UPDATE team_name = VALUES(team_name), display_order = VALUES(display_order);

-- One row per import attempt. The row is committed as 'started' before any
-- candidate data is written, so an interrupted attempt leaves a trace.
CREATE TABLE IF NOT EXISTS import_batch (
  batch_id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  run_id VARCHAR(32) NOT NULL,
  fixture_name VARCHAR(64) NULL,
  file_name VARCHAR(255) NOT NULL,
  file_sha256 CHAR(64) NOT NULL,
  actor VARCHAR(64) NOT NULL,
  status ENUM('started','committed','duplicate','rejected') NOT NULL,
  input_rows INT UNSIGNED NOT NULL DEFAULT 0,
  new_rows INT UNSIGNED NOT NULL DEFAULT 0,
  duplicate_rows INT UNSIGNED NOT NULL DEFAULT 0,
  rejected_rows INT UNSIGNED NOT NULL DEFAULT 0,
  blocked_rows INT UNSIGNED NOT NULL DEFAULT 0,
  before_version BIGINT UNSIGNED NULL,
  after_version BIGINT UNSIGNED NULL,
  error_code VARCHAR(64) NULL,
  error_message VARCHAR(500) NULL,
  started_at_utc DATETIME(6) NOT NULL,
  finished_at_utc DATETIME(6) NULL,
  PRIMARY KEY (batch_id),
  KEY ix_batch_status (status, started_at_utc)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Staging of every parsed input row (raw synthetic fields + parse result).
-- Kept for accepted, duplicate and rejected rows; never exposed to bi_reader.
CREATE TABLE IF NOT EXISTS raw_event (
  raw_id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  batch_id BIGINT UNSIGNED NOT NULL,
  row_no INT UNSIGNED NOT NULL,
  source TEXT NULL,
  event_id TEXT NULL,
  ticket_id TEXT NULL,
  site TEXT NULL,
  team TEXT NULL,
  priority TEXT NULL,
  event_type TEXT NULL,
  occurred_at_raw TEXT NULL,
  ingested_at_raw TEXT NULL,
  occurred_at_utc DATETIME(6) NULL,
  ingested_at_utc DATETIME(6) NULL,
  payload_sha256 CHAR(64) NULL,
  parse_status ENUM('accepted','duplicate','rejected','blocked') NOT NULL,
  error_code VARCHAR(64) NULL,
  created_at_utc DATETIME(6) NOT NULL,
  PRIMARY KEY (raw_id),
  UNIQUE KEY uq_raw_batch_row (batch_id, row_no),
  CONSTRAINT fk_raw_batch FOREIGN KEY (batch_id) REFERENCES import_batch (batch_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Row-level rejection reasons. row_no = CSV file line number (header is line 1);
-- row_no = 0 marks a batch-level rejection (header / empty input).
CREATE TABLE IF NOT EXISTS reject_row (
  reject_id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  batch_id BIGINT UNSIGNED NOT NULL,
  row_no INT UNSIGNED NOT NULL,
  error_code VARCHAR(64) NOT NULL,
  field_name VARCHAR(64) NULL,
  message VARCHAR(500) NOT NULL,
  created_at_utc DATETIME(6) NOT NULL,
  PRIMARY KEY (reject_id),
  KEY ix_reject_batch (batch_id, row_no),
  CONSTRAINT fk_reject_batch FOREIGN KEY (batch_id) REFERENCES import_batch (batch_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Official events: one row per (source, event_id). A ticket is identified by
-- (source, ticket_id); the same ticket number in another source is independent.
CREATE TABLE IF NOT EXISTS ticket_event (
  event_pk BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  source VARCHAR(16) NOT NULL,
  event_id VARCHAR(64) NOT NULL,
  ticket_id VARCHAR(64) NOT NULL,
  site_code VARCHAR(16) NOT NULL,
  team_code VARCHAR(16) NOT NULL,
  priority VARCHAR(8) NOT NULL,
  event_type VARCHAR(16) NOT NULL,
  occurred_at_utc DATETIME(6) NOT NULL,
  occurred_at_raw VARCHAR(64) NOT NULL,
  ingested_at_utc DATETIME(6) NOT NULL,
  ingested_at_raw VARCHAR(64) NOT NULL,
  payload_sha256 CHAR(64) NOT NULL,
  batch_id BIGINT UNSIGNED NOT NULL,
  row_no INT UNSIGNED NOT NULL,
  created_at_utc DATETIME(6) NOT NULL,
  PRIMARY KEY (event_pk),
  UNIQUE KEY uq_ticket_event_key (source, event_id),
  KEY ix_ticket_event_ticket_time (source, ticket_id, occurred_at_utc, event_id),
  KEY ix_ticket_event_time (occurred_at_utc),
  KEY ix_ticket_event_batch (batch_id),
  CONSTRAINT fk_event_batch FOREIGN KEY (batch_id) REFERENCES import_batch (batch_id),
  CONSTRAINT fk_event_site FOREIGN KEY (site_code) REFERENCES dim_site (site_code),
  CONSTRAINT fk_event_team FOREIGN KEY (team_code) REFERENCES dim_team (team_code)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Immutable published snapshot versions. Old versions stay queryable for audit.
CREATE TABLE IF NOT EXISTS snapshot_version (
  snapshot_version BIGINT UNSIGNED NOT NULL,
  data_cutoff_utc DATETIME(6) NOT NULL,
  created_at_utc DATETIME(6) NOT NULL,
  batch_id BIGINT UNSIGNED NOT NULL,
  event_count INT UNSIGNED NOT NULL,
  ticket_count INT UNSIGNED NOT NULL,
  week_count INT UNSIGNED NOT NULL,
  status ENUM('published','superseded') NOT NULL DEFAULT 'published',
  superseded_at_utc DATETIME(6) NULL,
  PRIMARY KEY (snapshot_version),
  KEY ix_snapshot_batch (batch_id),
  CONSTRAINT fk_snapshot_batch FOREIGN KEY (batch_id) REFERENCES import_batch (batch_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Single-row pointer to the published snapshot version.
CREATE TABLE IF NOT EXISTS published_snapshot (
  singleton_id TINYINT UNSIGNED NOT NULL,
  snapshot_version BIGINT UNSIGNED NOT NULL,
  published_at_utc DATETIME(6) NOT NULL,
  published_by_batch BIGINT UNSIGNED NOT NULL,
  PRIMARY KEY (singleton_id),
  CONSTRAINT ck_published_singleton CHECK (singleton_id = 1),
  CONSTRAINT fk_published_snapshot FOREIGN KEY (snapshot_version) REFERENCES snapshot_version (snapshot_version),
  CONSTRAINT fk_published_batch FOREIGN KEY (published_by_batch) REFERENCES import_batch (batch_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Materialised Beijing weeks of a snapshot version.
-- period_end_utc = min(week_end_utc, data_cutoff_utc); is_complete = (week_end_utc <= data_cutoff_utc).
CREATE TABLE IF NOT EXISTS weekly_period (
  snapshot_version BIGINT UNSIGNED NOT NULL,
  week_start DATE NOT NULL,
  week_start_utc DATETIME(6) NOT NULL,
  week_end_utc DATETIME(6) NOT NULL,
  period_end_utc DATETIME(6) NOT NULL,
  is_complete TINYINT(1) NOT NULL,
  PRIMARY KEY (snapshot_version, week_start),
  KEY ix_period_week (week_start),
  CONSTRAINT fk_period_snapshot FOREIGN KEY (snapshot_version) REFERENCES snapshot_version (snapshot_version)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- One row per (snapshot version, week, source, ticket) for tickets created
-- before the end of that week. Carries the full audit trail of weekly metrics.
CREATE TABLE IF NOT EXISTS weekly_ticket (
  snapshot_version BIGINT UNSIGNED NOT NULL,
  week_start DATE NOT NULL,
  source VARCHAR(16) NOT NULL,
  ticket_id VARCHAR(64) NOT NULL,
  site_code VARCHAR(16) NOT NULL,
  team_code VARCHAR(16) NOT NULL,
  priority VARCHAR(8) NOT NULL,
  created_at_utc DATETIME(6) NOT NULL,
  due_at_utc DATETIME(6) NOT NULL,
  first_reply_at_utc DATETIME(6) NULL,
  last_status_at_end ENUM('open','resolved') NOT NULL,
  is_new TINYINT(1) NOT NULL,
  is_reopened TINYINT(1) NOT NULL,
  open_at_start TINYINT(1) NOT NULL,
  open_at_end TINYINT(1) NOT NULL,
  is_overdue_unreplied TINYINT(1) NOT NULL,
  is_first_reply_met TINYINT(1) NOT NULL,
  is_first_reply_due TINYINT(1) NOT NULL,
  is_first_reply_pending TINYINT(1) NOT NULL,
  resolve_count_in_week SMALLINT UNSIGNED NOT NULL,
  reopen_count_in_week SMALLINT UNSIGNED NOT NULL,
  backlog_age_minutes INT UNSIGNED NULL,
  PRIMARY KEY (snapshot_version, week_start, source, ticket_id),
  KEY ix_weekly_ticket_followup (snapshot_version, week_start, is_overdue_unreplied, site_code, team_code, priority),
  KEY ix_weekly_ticket_summary (snapshot_version, week_start, site_code, team_code),
  KEY ix_weekly_ticket_pending (snapshot_version, week_start, is_first_reply_pending, site_code, team_code),
  CONSTRAINT fk_wt_snapshot FOREIGN KEY (snapshot_version) REFERENCES snapshot_version (snapshot_version),
  CONSTRAINT fk_wt_period FOREIGN KEY (snapshot_version, week_start) REFERENCES weekly_period (snapshot_version, week_start),
  CONSTRAINT fk_wt_site FOREIGN KEY (site_code) REFERENCES dim_site (site_code),
  CONSTRAINT fk_wt_team FOREIGN KEY (team_code) REFERENCES dim_team (team_code)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Applied migration / view files with content hash.
CREATE TABLE IF NOT EXISTS schema_migration (
  migration_file VARCHAR(255) NOT NULL,
  sha256 CHAR(64) NOT NULL,
  statement_count INT UNSIGNED NOT NULL,
  applied_at_utc DATETIME(6) NOT NULL,
  applied_by VARCHAR(64) NOT NULL,
  PRIMARY KEY (migration_file)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
