-- 003: snapshot version membership (which import batches compose a version)
-- Rationale: a published snapshot is a set of batches inherited from the
-- version it was published on top of, plus the batch being published. After a
-- rollback, a new import must build on the rolled-back version's batch set
-- only; it must not resurrect events from superseded batches.
-- Also relaxes the ticket_event unique key to (batch_id, source, event_id):
-- a batch replayed after a rollback may re-introduce an event that already
-- exists in an older batch (kept for audit). Uniqueness inside one version is
-- still guaranteed by the import planner (all-or-nothing batch rejection).
CREATE TABLE IF NOT EXISTS snapshot_batch (
  snapshot_version BIGINT UNSIGNED NOT NULL,
  batch_id BIGINT UNSIGNED NOT NULL,
  PRIMARY KEY (snapshot_version, batch_id),
  KEY ix_snapshot_batch_batch (batch_id),
  CONSTRAINT fk_sb_snapshot FOREIGN KEY (snapshot_version) REFERENCES snapshot_version (snapshot_version),
  CONSTRAINT fk_sb_batch FOREIGN KEY (batch_id) REFERENCES import_batch (batch_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

ALTER TABLE ticket_event
  DROP INDEX uq_ticket_event_key,
  ADD UNIQUE KEY uq_ticket_event_batch_key (batch_id, source, event_id),
  ADD KEY ix_ticket_event_key (source, event_id);
