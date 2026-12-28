"""CSV import pipeline for service-ops-bi.

One import = one batch (import_batch).  The batch is validated as a whole against
committed history (src/rules.py); a valid batch is materialised into a new
snapshot version and published atomically in a single transaction together with
the pointer move, the PUBLISH log row, the staged raw rows and the batch status.
Invalid/conflicting batches, duplicate batches and interrupted batches never
touch the pointer or committed events; their failure is recorded in an
independent transaction (and a stale `started` batch is marked failed on the
next run after the lock is acquired).

Stages (used by tests and M07 evidence):
  --crash-stage started        exit right after the `started` batch row commits
  --crash-stage before_commit  write the candidate version, hold it uncommitted
                               for --hold-seconds, then exit without committing
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import config  # noqa: E402
import db  # noqa: E402
import rules  # noqa: E402
import snapshot  # noqa: E402

IMPORT_LOCK = snapshot.IMPORT_LOCK
EXIT_OK = 0
EXIT_ERROR = 1
EXIT_INTERRUPTED = 3


def utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def fmt(dt: datetime | None) -> str | None:
    return snapshot.fmt_utc(dt)


def _load_maps(conn) -> tuple[dict[str, str], dict[str, str], dict[str, str], dict[str, str]]:
    with conn.cursor() as cur:
        cur.execute("SELECT site_code, site_name FROM dim_site")
        sites = cur.fetchall()
        cur.execute("SELECT team_code, team_name FROM dim_team")
        teams = cur.fetchall()
    site_map = {r["site_name"]: r["site_code"] for r in sites}
    team_map = {r["team_name"]: r["team_code"] for r in teams}
    site_rev = {r["site_code"]: r["site_name"] for r in sites}
    team_rev = {r["team_code"]: r["team_name"] for r in teams}
    return site_map, team_map, site_rev, team_rev


def _load_existing(conn, site_rev: dict[str, str], team_rev: dict[str, str], version: int | None) -> list[dict]:
    """Load the history a new import builds on: events of the batches that
    compose the currently published snapshot version (snapshot_batch).
    Superseded batches kept for audit are never read back, so a rollback
    followed by an import cannot resurrect rolled-back events."""
    if version is None:
        return []
    with conn.cursor() as cur:
        cur.execute(
            "SELECT e.source, e.event_id, e.ticket_id, e.site_code, e.team_code, e.priority, e.event_type, "
            " e.occurred_at_utc, e.ingested_at_utc, e.payload_sha256 "
            "FROM ticket_event e JOIN snapshot_batch sb ON sb.batch_id = e.batch_id "
            "WHERE sb.snapshot_version = %s ORDER BY e.occurred_at_utc, e.event_pk",
            (int(version),),
        )
        rows = cur.fetchall()
    out = []
    for r in rows:
        out.append({
            "source": r["source"],
            "event_id": r["event_id"],
            "ticket_id": r["ticket_id"],
            "site_code": r["site_code"],
            "site_name": site_rev.get(r["site_code"], r["site_code"]),
            "team_code": r["team_code"],
            "team_name": team_rev.get(r["team_code"], r["team_code"]),
            "priority": r["priority"],
            "event_type": r["event_type"],
            "occurred_at_utc": r["occurred_at_utc"],
            "ingested_at_utc": r["ingested_at_utc"],
            "payload_sha256": r["payload_sha256"],
        })
    return out


def _insert_raw(cur, batch_id: int, row, now: datetime, force_blocked: bool) -> None:
    raw = row.raw or {}
    ev = row.event
    status = row.parse_status
    error = row.error_code
    if force_blocked and status == rules.STATUS_ACCEPTED:
        status = rules.STATUS_BLOCKED
        error = rules.ERR_BLOCKED
    cur.execute(
        "INSERT INTO raw_event (batch_id, row_no, source, event_id, ticket_id, site, team, priority, event_type, "
        " occurred_at_raw, ingested_at_raw, occurred_at_utc, ingested_at_utc, payload_sha256, parse_status, error_code, created_at_utc) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
        (
            batch_id, int(row.row_no), raw.get("source"), raw.get("event_id"), raw.get("ticket_id"),
            raw.get("site"), raw.get("team"), raw.get("priority"), raw.get("event_type"),
            raw.get("occurred_at"), raw.get("ingested_at"),
            ev["occurred_at_utc"] if ev else None, ev["ingested_at_utc"] if ev else None,
            ev["payload_sha256"] if ev else None, status, error, now,
        ),
    )


def _insert_reject(cur, batch_id: int, row_no: int, error_code: str, field_name: str | None, message: str, now: datetime) -> None:
    cur.execute(
        "INSERT INTO reject_row (batch_id, row_no, error_code, field_name, message, created_at_utc) VALUES (%s,%s,%s,%s,%s,%s)",
        (batch_id, int(row_no), (error_code or "UNKNOWN")[:64], (field_name or None), (message or "")[:500], now),
    )


def _record_validation_failure(conn, batch_id: int, plan: rules.BatchPlan, now: datetime) -> None:
    """Independent transaction: stage raw rows, rejection reasons and the failed batch."""
    with conn.cursor() as cur:
        for row in plan.rows:
            _insert_raw(cur, batch_id, row, now, force_blocked=True)
        reject_rows = plan.reject_rows
        if not reject_rows:
            reject_rows = [{"row_no": 0, "error_code": plan.error_code or rules.ERR_BATCH, "field_name": None, "message": plan.error_message or "batch rejected"}]
        for rr in reject_rows:
            _insert_reject(cur, batch_id, rr["row_no"], rr["error_code"], rr.get("field_name"), rr["message"], now)
        cur.execute(
            "UPDATE import_batch SET status = 'rejected', input_rows = %s, new_rows = 0, duplicate_rows = %s, rejected_rows = %s, "
            " blocked_rows = %s, error_code = %s, error_message = %s, finished_at_utc = %s WHERE batch_id = %s",
            (plan.input_rows, plan.duplicate_rows, plan.rejected_rows, plan.blocked_rows,
             (plan.error_code or rules.ERR_BATCH)[:64], (plan.error_message or "")[:500], now, batch_id),
        )
    conn.commit()


def _record_duplicate(conn, batch_id: int, plan: rules.BatchPlan, before_version: int | None, now: datetime) -> None:
    with conn.cursor() as cur:
        for row in plan.rows:
            _insert_raw(cur, batch_id, row, now, force_blocked=False)
        cur.execute(
            "UPDATE import_batch SET status = 'duplicate', input_rows = %s, new_rows = 0, duplicate_rows = %s, rejected_rows = 0, "
            " blocked_rows = 0, before_version = %s, after_version = %s, error_code = NULL, error_message = %s, finished_at_utc = %s "
            "WHERE batch_id = %s",
            (plan.input_rows, plan.duplicate_rows, before_version, before_version,
             (plan.error_message or "all rows are duplicates; no new version published")[:500], now, batch_id),
        )
    conn.commit()


def _record_commit_failure(conn, batch_id: int, plan: rules.BatchPlan, error_code: str, error_message: str, now: datetime) -> None:
    """After the publish transaction rolled back, record the failure independently."""
    with conn.cursor() as cur:
        for row in plan.rows:
            _insert_raw(cur, batch_id, row, now, force_blocked=True)
        _insert_reject(cur, batch_id, 0, error_code, None, error_message, now)
        for row in plan.rows:
            if row.parse_status == rules.STATUS_ACCEPTED:
                _insert_reject(cur, batch_id, row.row_no, rules.ERR_BLOCKED, None,
                               "valid row withheld: publish transaction failed and was rolled back", now)
        rejected = [r for r in plan.rows if r.parse_status in (rules.STATUS_REJECTED,)]
        cur.execute(
            "UPDATE import_batch SET status = 'rejected', input_rows = %s, new_rows = 0, duplicate_rows = 0, rejected_rows = %s, "
            " blocked_rows = %s, error_code = %s, error_message = %s, finished_at_utc = %s WHERE batch_id = %s",
            (plan.input_rows, len(rejected), sum(1 for r in plan.rows if r.parse_status == rules.STATUS_ACCEPTED),
             error_code[:64], error_message[:500], now, batch_id),
        )
    conn.commit()


def _recover_stale(conn, actor: str, now: datetime, report: dict) -> None:
    """Mark batches left in `started` by a crashed/killed import as failed."""
    with conn.cursor() as cur:
        cur.execute("SELECT batch_id, run_id, fixture_name, file_name, started_at_utc FROM import_batch WHERE status = 'started' ORDER BY batch_id")
        stale = cur.fetchall()
    conn.commit()
    for b in stale:
        bid = int(b["batch_id"])
        with conn.cursor() as cur:
            cur.execute("SELECT snapshot_version FROM snapshot_version WHERE batch_id = %s", (bid,))
            committed = cur.fetchall()
            cur.execute("SELECT snapshot_version FROM published_snapshot WHERE singleton_id = 1")
            ptr = cur.fetchone()
            msg = (f"batch {bid} was interrupted before commit (stale started batch); no events or snapshot version were published; "
                   f"published_snapshot remains at {('v' + str(ptr['snapshot_version'])) if ptr else 'none'}; batch marked failed for replay")
            cur.execute(
                "UPDATE import_batch SET status = 'rejected', error_code = 'INTERRUPTED_BEFORE_COMMIT', error_message = %s, finished_at_utc = %s "
                "WHERE batch_id = %s AND status = 'started'",
                (msg[:500], now, bid),
            )
            _insert_reject(cur, bid, 0, "INTERRUPTED_BEFORE_COMMIT", None, msg, now)
        conn.commit()
        report["recovered_stale_batches"].append({
            "batch_id": bid, "run_id": b["run_id"], "fixture_name": b["fixture_name"], "file_name": b["file_name"],
            "orphan_snapshot_rows": len(committed),
            "error_code": "INTERRUPTED_BEFORE_COMMIT",
        })
        print(f"NOTICE: recovered stale started batch #{bid} ({b['file_name']}) -> rejected/INTERRUPTED_BEFORE_COMMIT", flush=True)


def _check_schema(conn) -> None:
    needed = ["import_batch", "raw_event", "reject_row", "ticket_event", "snapshot_version", "published_snapshot",
              "weekly_period", "weekly_ticket", "snapshot_log", "snapshot_batch", "dim_site", "dim_team"]
    with conn.cursor() as cur:
        cur.execute("SELECT table_name FROM information_schema.tables WHERE table_schema = DATABASE()")
        have = {r["table_name"] if "table_name" in r else r["TABLE_NAME"] for r in cur.fetchall()}
    missing = [t for t in needed if t not in have]
    conn.commit()
    if missing:
        raise RuntimeError(
            f"ops_dw is missing tables {missing}; run python src/migrate.py apply (or scripts/start.ps1) first"
        )


def _insert_raw_and_reject_commit(cur, batch_id: int, plan: rules.BatchPlan, now: datetime) -> None:
    for row in plan.rows:
        _insert_raw(cur, batch_id, row, now, force_blocked=False)
    for rr in plan.reject_rows:
        _insert_reject(cur, batch_id, rr["row_no"], rr["error_code"], rr.get("field_name"), rr["message"], now)


def run_import(
    *,
    run_id: str,
    fixture: str | None,
    file_path: Path | None,
    actor: str,
    port: int | None,
    report_path: Path | None,
    crash_stage: str | None,
    hold_seconds: float,
    home: Path | None = None,
) -> int:
    started_monotonic = time.monotonic()
    cfg = db.settings(home)
    run_id = config.validate_run_id(run_id)
    if file_path is None:
        if not fixture:
            raise RuntimeError("either --fixture or --file is required")
        file_path = config.fixture_dir(fixture) / "events.csv"
    file_path = Path(file_path)
    if not file_path.is_file():
        raise RuntimeError(f"CSV not found: {file_path}")
    fixture_name = fixture or file_path.parent.name or None
    csv_bytes = file_path.read_bytes()
    file_sha = hashlib.sha256(csv_bytes).hexdigest()
    db_port = int(port or cfg["default_db_port"])
    report: dict = {
        "run_id": run_id,
        "fixture_name": fixture_name,
        "file_name": file_path.name,
        "file_path": str(file_path),
        "file_sha256": file_sha,
        "actor": actor,
        "db_port": db_port,
        "crash_stage": crash_stage,
        "recovered_stale_batches": [],
    }
    conn = db.connect("loader", "ops_dw", port=db_port, home=home, autocommit=False)
    report_path = Path(report_path) if report_path else None
    try:
        _check_schema(conn)
        with conn.cursor() as cur:
            cur.execute("SELECT GET_LOCK(%s, 30) AS got", (IMPORT_LOCK,))
            got = cur.fetchone()["got"]
        conn.commit()
        if got != 1:
            raise RuntimeError("another import or rollback holds the writer lock; single writer only")
        try:
            now = utc_now()
            _recover_stale(conn, actor, now, report)
            site_map, team_map, site_rev, team_rev = _load_maps(conn)
            with conn.cursor() as cur:
                pointer = snapshot.get_pointer(cur)
            before_version = int(pointer["snapshot_version"]) if pointer else None
            existing = _load_existing(conn, site_rev, team_rev, before_version)
            conn.commit()
            # 1) record the batch as started in its own transaction
            now = utc_now()
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO import_batch (run_id, fixture_name, file_name, file_sha256, actor, status, started_at_utc) "
                    "VALUES (%s, %s, %s, %s, %s, 'started', %s)",
                    (run_id, fixture_name, file_path.name, file_sha, actor[:64], now),
                )
                batch_id = int(cur.lastrowid)
            conn.commit()
            report.update({"batch_id": batch_id, "started_at_utc": fmt(now), "before_version": before_version})
            if crash_stage == "started":
                report.update({"outcome": "interrupted", "interrupted_stage": "started",
                               "message": "process exited right after the started batch row committed; candidate never built"})
                print(f"CRASH_STAGE=started batch_id={batch_id}: exiting without commit", flush=True)
                if report_path:
                    report["elapsed_ms"] = int((time.monotonic() - started_monotonic) * 1000)
                    config.write_json(report_path, report)
                os._exit(EXIT_INTERRUPTED)
            # 2) validate + plan against committed history
            try:
                plan = rules.plan_batch(csv_bytes, existing, site_map, team_map)
            except rules.BatchContractError as exc:
                plan = rules.BatchPlan()
                plan.outcome = rules.OUTCOME_REJECTED
                plan.error_code = rules.ERR_BATCH
                plan.error_message = str(exc)[:500]
                plan.reject_rows.append({"row_no": 0, "error_code": rules.ERR_BATCH, "field_name": None, "message": str(exc)[:500]})
            report.update({
                "outcome": plan.outcome,
                "input_rows": plan.input_rows,
                "new_rows": plan.new_rows,
                "duplicate_rows": plan.duplicate_rows,
                "rejected_rows": plan.rejected_rows,
                "blocked_rows": plan.blocked_rows,
                "error_code": plan.error_code,
                "error_message": plan.error_message,
                "reject_rows": [dict(r) for r in plan.reject_rows][:80],
            })
            if plan.outcome == rules.OUTCOME_REJECTED:
                now = utc_now()
                _record_validation_failure(conn, batch_id, plan, now)
                report.update({"status": "rejected", "finished_at_utc": fmt(now), "published": False})
            elif plan.outcome == rules.OUTCOME_DUPLICATE:
                now = utc_now()
                _record_duplicate(conn, batch_id, plan, before_version, now)
                report.update({"status": "duplicate", "after_version": before_version, "finished_at_utc": fmt(now), "published": False})
            else:
                # 3) materialise the candidate version and reconcile it before publishing
                mat = rules.materialize(plan.events)
                mat_errors = rules.verify_materialization(mat)
                agg = rules.aggregate(mat, site_map, team_map)
                agg_errors: list[str] = []
                for w in agg["weeks"]:
                    t = w["totals"]
                    if not t.get("conservation_ok", t["conservation_diff"] == 0):
                        agg_errors.append(f"{w['week_start']}: total conservation diff {t['conservation_diff']}")
                    if t["first_reply_met"] > t["first_reply_due"]:
                        agg_errors.append(f"{w['week_start']}: met {t['first_reply_met']} > due {t['first_reply_due']}")
                    site_sum_met = sum(s["first_reply_met"] for s in w["per_site"].values())
                    site_sum_due = sum(s["first_reply_due"] for s in w["per_site"].values())
                    site_sum_om = sum(s["open_at_end"] for s in w["per_site"].values())
                    if site_sum_met != t["first_reply_met"] or site_sum_due != t["first_reply_due"] or site_sum_om != t["open_at_end"]:
                        agg_errors.append(f"{w['week_start']}: per-site totals do not sum to totals")
                reconciliation_errors = mat_errors + agg_errors
                from datetime import timedelta as _td
                report["candidate"] = {
                    "data_cutoff_utc": fmt(mat["cutoff_utc"]),
                    "data_cutoff_local": fmt(mat["cutoff_utc"] + _td(hours=8)),
                    "week_count": len(mat["weeks"]),
                    "ticket_count": agg["ticket_count"],
                    "event_count": len(plan.events),
                    "weekly_ticket_rows": len(mat["rows"]),
                    "reconciliation_errors": reconciliation_errors[:40],
                }
                if reconciliation_errors:
                    now = utc_now()
                    msg = "candidate reconciliation failed: " + "; ".join(reconciliation_errors[:10])
                    _record_commit_failure(conn, batch_id, plan, "RECONCILIATION_FAILED", msg, now)
                    report.update({"status": "rejected", "error_code": "RECONCILIATION_FAILED", "error_message": msg[:500],
                                   "finished_at_utc": fmt(now), "published": False})
                    report["reject_rows"] = [{"row_no": 0, "error_code": "RECONCILIATION_FAILED", "message": msg[:500]}]
                else:
                    new_version = before_version + 1 if before_version is not None else 1
                    with conn.cursor() as cur:
                        cur.execute("SELECT COALESCE(MAX(snapshot_version), 0) AS mx FROM snapshot_version FOR UPDATE")
                        mx = int(cur.fetchone()["mx"])
                    new_version = max(new_version, mx + 1)
                    now = utc_now()
                    try:
                        with conn.cursor() as cur:
                            for row in plan.rows:
                                ev = row.event
                                if row.parse_status != rules.STATUS_ACCEPTED or ev is None:
                                    continue
                                cur.execute(
                                    "INSERT INTO ticket_event (source, event_id, ticket_id, site_code, team_code, priority, event_type, "
                                    " occurred_at_utc, occurred_at_raw, ingested_at_utc, ingested_at_raw, payload_sha256, batch_id, row_no, created_at_utc) "
                                    "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                                    (ev["source"], ev["event_id"], ev["ticket_id"], ev["site_code"], ev["team_code"], ev["priority"],
                                     ev["event_type"], ev["occurred_at_utc"], ev["occurred_at_raw"], ev["ingested_at_utc"],
                                     ev["ingested_at_raw"], ev["payload_sha256"], batch_id, int(row.row_no), now),
                                )
                            _insert_raw_and_reject_commit(cur, batch_id, plan, now)
                            cur.execute(
                                "INSERT INTO snapshot_version (snapshot_version, data_cutoff_utc, created_at_utc, batch_id, event_count, ticket_count, week_count, status) "
                                "VALUES (%s, %s, %s, %s, %s, %s, %s, 'published')",
                                (new_version, mat["cutoff_utc"], now, batch_id, len(plan.events), agg["ticket_count"], len(mat["weeks"])),
                            )
                            # Version membership: inherit the rolled-back/previous version's batches, then add this batch.
                            if before_version is not None:
                                cur.execute(
                                    "INSERT INTO snapshot_batch (snapshot_version, batch_id) "
                                    "SELECT %s, batch_id FROM snapshot_batch WHERE snapshot_version = %s",
                                    (new_version, before_version),
                                )
                            cur.execute(
                                "INSERT INTO snapshot_batch (snapshot_version, batch_id) VALUES (%s, %s)",
                                (new_version, batch_id),
                            )
                            cur.executemany(
                                "INSERT INTO weekly_period (snapshot_version, week_start, week_start_utc, week_end_utc, period_end_utc, is_complete) VALUES (%s,%s,%s,%s,%s,%s)",
                                [(new_version, wk["week_start"], wk["week_start_utc"], wk["week_end_utc"], wk["period_end_utc"], 1 if wk["is_complete"] else 0) for wk in mat["weeks"]],
                            )
                            wt_cols = ("snapshot_version", "week_start", "source", "ticket_id", "site_code", "team_code", "priority",
                                       "created_at_utc", "due_at_utc", "first_reply_at_utc", "last_status_at_end", "is_new", "is_reopened",
                                       "open_at_start", "open_at_end", "is_overdue_unreplied", "is_first_reply_met", "is_first_reply_due",
                                       "is_first_reply_pending", "resolve_count_in_week", "reopen_count_in_week", "backlog_age_minutes")
                            cur.executemany(
                                "INSERT INTO weekly_ticket (" + ", ".join(wt_cols) + ") VALUES (" + ",".join(["%s"] * len(wt_cols)) + ")",
                                [tuple([new_version] + [r[c] for c in wt_cols[1:]]) for r in mat["rows"]],
                            )
                            cur.execute("SELECT snapshot_version, published_by_batch FROM published_snapshot WHERE singleton_id = 1 FOR UPDATE")
                            pointer_row = cur.fetchone()
                            log = snapshot.apply_pointer_change(
                                cur, target_version=new_version, target_batch_id=batch_id, actor=actor[:64],
                                reason=(f"import batch #{batch_id} ({fixture_name or file_path.name})"),
                                action="PUBLISH", log_batch_id=batch_id, now=now, current=pointer_row,
                            )
                            cur.execute(
                                "UPDATE import_batch SET status = 'committed', input_rows = %s, new_rows = %s, duplicate_rows = %s, "
                                " rejected_rows = 0, blocked_rows = 0, before_version = %s, after_version = %s, error_code = NULL, "
                                " error_message = %s, finished_at_utc = %s WHERE batch_id = %s",
                                (plan.input_rows, plan.new_rows, plan.duplicate_rows, before_version, new_version,
                                 (plan.error_message or None), now, batch_id),
                            )
                        if crash_stage == "before_commit":
                            report.update({
                                "outcome": "interrupted", "interrupted_stage": "before_commit", "status": "started",
                                "candidate_version": new_version, "after_version": None,
                                "hold_seconds": hold_seconds,
                                "message": "candidate version written but uncommitted; pointer not switched; process will exit",
                            })
                            print(f"CRASH_STAGE=before_commit batch_id={batch_id} candidate_version=v{new_version} "
                                  f"holding uncommitted for {hold_seconds}s (old pointer v{before_version}); exit without commit", flush=True)
                            if report_path:
                                report["elapsed_ms"] = int((time.monotonic() - started_monotonic) * 1000)
                                config.write_json(report_path, report)
                            time.sleep(max(0.0, float(hold_seconds)))
                            os._exit(EXIT_INTERRUPTED)
                        conn.commit()
                    except Exception as exc:  # noqa: BLE001
                        try:
                            conn.rollback()
                        except Exception as rb_exc:  # noqa: BLE001
                            print(f"WARNING: rollback after publish failure also failed: {rb_exc}", file=sys.stderr, flush=True)
                        fail_now = utc_now()
                        msg = f"publish transaction failed and was rolled back: {type(exc).__name__}: {exc}"
                        try:
                            _record_commit_failure(conn, batch_id, plan, "COMMIT_FAILED", msg, fail_now)
                        except Exception as rec_exc:  # noqa: BLE001
                            print(f"WARNING: could not record commit failure: {rec_exc}", file=sys.stderr, flush=True)
                            try:
                                conn.rollback()
                            except Exception as rb_exc:  # noqa: BLE001
                                print(f"WARNING: rollback after failure-record error also failed: {rb_exc}", file=sys.stderr, flush=True)
                        report.update({"status": "rejected", "error_code": "COMMIT_FAILED", "error_message": msg[:500],
                                       "outcome": "rejected", "published": False, "finished_at_utc": fmt(fail_now)})
                        report["reject_rows"] = [{"row_no": 0, "error_code": "COMMIT_FAILED", "message": msg[:500]}]
                        raise
                    report.update({
                        "status": "committed", "after_version": new_version, "published": True,
                        "finished_at_utc": fmt(now),
                        "publish": {"action": "PUBLISH", "from_version": log["from_version"], "to_version": log["to_version"],
                                    "data_cutoff_utc": fmt(mat["cutoff_utc"]), "week_count": len(mat["weeks"]),
                                    "ticket_count": agg["ticket_count"], "event_count": len(plan.events)},
                    })
        finally:
            try:
                with conn.cursor() as cur:
                    cur.execute("SELECT RELEASE_LOCK(%s)", (IMPORT_LOCK,))
            except Exception as rel_exc:  # noqa: BLE001
                print(f"WARNING: could not release import lock explicitly (connection close will release it): {rel_exc}", file=sys.stderr, flush=True)
    finally:
        try:
            conn.close()
        except Exception as close_exc:  # noqa: BLE001
            print(f"WARNING: could not close connection cleanly: {close_exc}", file=sys.stderr, flush=True)
    report["elapsed_ms"] = int((time.monotonic() - started_monotonic) * 1000)
    if report_path:
        config.write_json(report_path, report)
    printable = {k: v for k, v in report.items() if k not in ("reject_rows",)}
    if report.get("reject_rows"):
        printable["reject_rows"] = report["reject_rows"][:20]
    print(json.dumps(printable, ensure_ascii=False, indent=2))
    return EXIT_OK


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Import one CSV batch into ops_dw and publish a snapshot version")
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--fixture", default=None, help="fixture name under fixtures/<name>/events.csv")
    parser.add_argument("--file", default=None, help="explicit CSV path (overrides --fixture file lookup)")
    parser.add_argument("--actor", default="service-ops-bi-import")
    parser.add_argument("--port", type=int, default=None)
    parser.add_argument("--report", default=None, help="write the JSON report to this path")
    parser.add_argument("--crash-stage", choices=["started", "before_commit"], default=None)
    parser.add_argument("--hold-seconds", type=float, default=20.0)
    args = parser.parse_args(argv)
    try:
        return run_import(
            run_id=args.run_id, fixture=args.fixture, file_path=Path(args.file) if args.file else None,
            actor=args.actor, port=args.port, report_path=Path(args.report) if args.report else None,
            crash_stage=args.crash_stage, hold_seconds=args.hold_seconds,
        )
    except Exception as exc:  # noqa: BLE001
        print(f"ERROR: {type(exc).__name__}: {exc}", file=sys.stderr)
        return EXIT_ERROR


if __name__ == "__main__":
    raise SystemExit(main())
