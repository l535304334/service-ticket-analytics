-- Snapshot publish/rollback audit log (one row per pointer change).
-- The loader appends a PUBLISH row for every new snapshot version; rollback.ps1
-- appends a ROLLBACK row and re-points published_snapshot. Old versions are kept.

CREATE TABLE IF NOT EXISTS snapshot_log (
  log_id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  snapshot_version BIGINT UNSIGNED NOT NULL,
  action ENUM('PUBLISH','ROLLBACK') NOT NULL,
  from_version BIGINT UNSIGNED NULL,
  to_version BIGINT UNSIGNED NOT NULL,
  actor VARCHAR(64) NOT NULL,
  reason VARCHAR(500) NULL,
  batch_id BIGINT UNSIGNED NULL,
  created_at_utc DATETIME(6) NOT NULL,
  PRIMARY KEY (log_id),
  KEY ix_snapshot_log_time (created_at_utc),
  KEY ix_snapshot_log_to (to_version),
  CONSTRAINT fk_snapshot_log_from FOREIGN KEY (from_version) REFERENCES snapshot_version (snapshot_version),
  CONSTRAINT fk_snapshot_log_to FOREIGN KEY (to_version) REFERENCES snapshot_version (snapshot_version),
  CONSTRAINT fk_snapshot_log_batch FOREIGN KEY (batch_id) REFERENCES import_batch (batch_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
