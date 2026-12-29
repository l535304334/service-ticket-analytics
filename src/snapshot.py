"""Snapshot pointer changes (publish / rollback) for service-ops-bi.

All writes go through the ops_loader role (DML on ops_dw only).  Every pointer
change appends exactly one row to snapshot_log in the same transaction.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import config  # noqa: E402
import db  # noqa: E402

IMPORT_LOCK = "service_ops_bi_import"


def now_utc() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def fmt_utc(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def get_pointer(cur, for_update: bool = False) -> dict | None:
    sql = "SELECT snapshot_version, published_at_utc, published_by_batch FROM published_snapshot WHERE singleton_id = 1"
    if for_update:
        sql += " FOR UPDATE"
    cur.execute(sql)
    return cur.fetchone()


def apply_pointer_change(
    cur,
    *,
    target_version: int,
    target_batch_id: int,
    actor: str,
    reason: str | None,
    action: str,
    log_batch_id: int | None,
    now: datetime,
    current: dict | None,
) -> dict:
    """Move published_snapshot to target_version and append the audit row.

    The caller owns the transaction.  `current` must be the FOR UPDATE pointer
    row (or None when no snapshot has been published yet).
    """
    from_version = int(current["snapshot_version"]) if current else None
    if from_version == target_version:
        raise RuntimeError(f"published_snapshot already points to v{target_version}")
    if from_version is not None:
        cur.execute(
            "UPDATE snapshot_version SET status = 'superseded', superseded_at_utc = %s WHERE snapshot_version = %s",
            (now, from_version),
        )
    cur.execute(
        "UPDATE snapshot_version SET status = 'published', superseded_at_utc = NULL WHERE snapshot_version = %s",
        (target_version,),
    )
    if current:
        cur.execute(
            "UPDATE published_snapshot SET snapshot_version = %s, published_at_utc = %s, published_by_batch = %s WHERE singleton_id = 1",
            (target_version, now, target_batch_id),
        )
    else:
        cur.execute(
            "INSERT INTO published_snapshot (singleton_id, snapshot_version, published_at_utc, published_by_batch) VALUES (1, %s, %s, %s)",
            (target_version, now, target_batch_id),
        )
    cur.execute(
        "INSERT INTO snapshot_log (snapshot_version, action, from_version, to_version, actor, reason, batch_id, created_at_utc) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
        (target_version, action, from_version, target_version, actor, (reason or "")[:500] or None, log_batch_id, now),
    )
    return {"action": action, "from_version": from_version, "to_version": target_version}


def list_versions(conn) -> list[dict]:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT sv.snapshot_version, sv.data_cutoff_utc, sv.created_at_utc, sv.batch_id, sv.event_count, sv.ticket_count, sv.week_count, sv.status, sv.superseded_at_utc, "
            "  ps.snapshot_version AS pointer_version, ps.published_at_utc, "
            "  (SELECT action FROM snapshot_log l WHERE l.to_version = sv.snapshot_version ORDER BY l.log_id DESC LIMIT 1) AS last_action "
            "FROM snapshot_version sv LEFT JOIN published_snapshot ps ON ps.singleton_id = 1 "
            "ORDER BY sv.snapshot_version DESC"
        )
        rows = cur.fetchall()
    out = []
    for r in rows:
        out.append({
            "version": int(r["snapshot_version"]),
            "is_current": r["pointer_version"] is not None and int(r["pointer_version"]) == int(r["snapshot_version"]),
            "status": r["status"],
            "data_cutoff_utc": fmt_utc(r["data_cutoff_utc"]),
            "created_at_utc": fmt_utc(r["created_at_utc"]),
            "superseded_at_utc": fmt_utc(r["superseded_at_utc"]),
            "published_at_utc": fmt_utc(r["published_at_utc"]),
            "batch_id": int(r["batch_id"]),
            "event_count": int(r["event_count"]),
            "ticket_count": int(r["ticket_count"]),
            "week_count": int(r["week_count"]),
            "last_action": r["last_action"],
        })
    return out


def rollback(to_version: int, *, actor: str, reason: str, run_id: str | None = None, port: int | None = None, home: Path | None = None) -> dict:
    cfg = db.settings(home)
    conn = db.connect("loader", "ops_dw", port=port, home=home, autocommit=False)
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT GET_LOCK(%s, 30) AS got", (IMPORT_LOCK,))
            got = cur.fetchone()["got"]
            if got != 1:
                raise RuntimeError("could not acquire the import/rollback lock within 30s")
            try:
                current = get_pointer(cur, for_update=True)
                if current is None:
                    raise RuntimeError("no published snapshot exists; nothing to roll back")
                cur.execute(
                    "SELECT snapshot_version, batch_id, status FROM snapshot_version WHERE snapshot_version = %s FOR UPDATE",
                    (to_version,),
                )
                target = cur.fetchone()
                if target is None:
                    raise RuntimeError(f"snapshot version v{to_version} does not exist")
                from_version = int(current["snapshot_version"])
                if from_version == to_version:
                    raise RuntimeError(f"published_snapshot already points to v{to_version}; nothing to roll back")
                now = now_utc()
                log = apply_pointer_change(
                    cur, target_version=to_version, target_batch_id=int(target["batch_id"]),
                    actor=actor, reason=reason, action="ROLLBACK", log_batch_id=None, now=now, current=current,
                )
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                try:
                    cur.execute("SELECT RELEASE_LOCK(%s)", (IMPORT_LOCK,))
                except Exception as exc:
                    print(f"WARNING: RELEASE_LOCK failed after rollback: {exc}", file=sys.stderr)
    finally:
        conn.close()
    result = {
        "action": "ROLLBACK",
        "run_id": run_id,
        "actor": actor,
        "reason": reason,
        "from_version": log["from_version"],
        "to_version": log["to_version"],
        "rolled_back_at_utc": fmt_utc(now),
        "db_port": int(port or cfg["default_db_port"]),
    }
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Snapshot versions and rollback for service-ops-bi")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_list = sub.add_parser("list", help="list snapshot versions and the current pointer")
    p_list.add_argument("--port", type=int, default=None)
    p_rb = sub.add_parser("rollback", help="point published_snapshot back to an older version")
    p_rb.add_argument("--to-version", type=int, required=True)
    p_rb.add_argument("--actor", default="ops_loader")
    p_rb.add_argument("--reason", default="")
    p_rb.add_argument("--run-id", default=None)
    p_rb.add_argument("--port", type=int, default=None)
    p_rb.add_argument("--report", default=None)
    args = parser.parse_args(argv)
    try:
        if args.cmd == "list":
            conn = db.connect("loader", "ops_dw", port=args.port, autocommit=True)
            try:
                versions = list_versions(conn)
            finally:
                conn.close()
            print(json.dumps({"versions": versions}, ensure_ascii=False, indent=2))
            return 0
        result = rollback(args.to_version, actor=args.actor, reason=args.reason, run_id=args.run_id, port=args.port)
        if args.report:
            config.write_json(Path(args.report), result)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except Exception as exc:  # noqa: BLE001
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
