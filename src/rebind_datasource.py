"""Rebind the Metabase analytics datasource to a restored instance's port.

Used by scripts/restore.ps1 after Metabase has been started on the restored
business databases.  The restored mb_app keeps the original datasource row
(same encryption key), so the only change needed is host/port/dbname/user/
password plus a fresh schema sync.  Everything goes through the Metabase
admin API; the mb_app metadata tables are never edited directly.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any

_SRC_DIR = Path(__file__).resolve().parent
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))
import config
import db
from mb_client import MB, MBError, error_of, rows_of

DEFAULT_DB_NAME = "服务工单运营分析（ops_report 只读）"


def find_analytics_database(mb: MB) -> dict[str, Any] | None:
    dbs = mb.list_databases()
    items = dbs.get("data", dbs) if isinstance(dbs, dict) else dbs
    cands = [d for d in items if d.get("engine") == "mysql"]
    for d in cands:
        if d.get("name") == DEFAULT_DB_NAME:
            return d
    for d in cands:
        details = d.get("details") or {}
        if details.get("dbname") == "ops_report":
            return d
    return cands[0] if cands else None


def rebind(web_port: int, db_port: int, *, home: Path | None = None, run_id: str = "restore") -> dict[str, Any]:
    home = home or config.home_root()
    settings = db.settings(home)
    creds = db.load_credentials(home)
    admin = config.read_json(home / "secrets" / "metabase_admin.json")
    base_url = f"http://127.0.0.1:{int(web_port)}"
    mb = MB(base_url, timeout=90)
    health = mb.wait_health(total_timeout=180)
    mb.login(admin["email"], admin["password"])
    db_row = find_analytics_database(mb)
    if db_row is None:
        raise RuntimeError("analytics datasource not found in Metabase; run scripts/setup-metabase.ps1 on the restored instance")
    db_id = int(db_row["id"])
    existing_details = dict(db_row.get("details") or {})
    old_port = existing_details.get("port")
    # Preserve JDBC options (e.g. allowPublicKeyRetrieval=true required for
    # MySQL 8.4 caching_sha2_password over a non-TLS connection).  PUT replaces
    # the whole details object, so dropping this option breaks connectivity.
    details: dict[str, Any] = dict(existing_details)
    details.update({
        "host": "127.0.0.1",
        "port": int(db_port),
        "dbname": "ops_report",
        "user": "bi_reader",
        "password": creds["bi_reader"],
        "ssl": False,
    })
    if not str(details.get("additional-options") or "").strip():
        details["additional-options"] = "allowPublicKeyRetrieval=true"
    body = {
        "name": db_row.get("name", DEFAULT_DB_NAME),
        "engine": "mysql",
        "details": details,
        "is_full_sync": True,
        "is_on_demand": False,
        "schedules": (db_row.get("schedules") or {
            "metadata_sync": {"schedule_day": None, "schedule_frame": None, "schedule_hour": None, "schedule_type": "hourly"},
            "cache_field_values": {"schedule_day": None, "schedule_frame": None, "schedule_hour": 0, "schedule_type": "daily"},
        }),
    }
    upd = mb.request("PUT", f"/api/database/{db_id}", body=body)
    sync = mb.request("POST", f"/api/database/{db_id}/sync_schema", body={})
    deadline = time.time() + 150
    status = "unknown"
    tables = None
    while time.time() < deadline:
        time.sleep(2)
        cur = mb.request("GET", f"/api/database/{db_id}")
        status = str(cur.get("initial_sync_status") or cur.get("initial_sync_status_detail") or "")
        if status.lower() in ("complete", "done", "completed"):
            break
        if status.lower() in ("error", "failed"):
            break
    try:
        meta = mb.request("GET", f"/api/database/{db_id}/metadata")
        tables = len(meta.get("tables", [])) if isinstance(meta, dict) else None
    except MBError:
        tables = None
    # connectivity probe: run a trivial native query through the datasource
    probe = mb.run_dataset(db_id, "SELECT COUNT(*) AS n FROM ops_report.v_published_status")
    probe_ok = error_of(probe) is None and bool(rows_of(probe))
    return {
        "ok": bool(upd) and probe_ok,
        "database_id": db_id, "database_name": db_row.get("name"),
        "old_port": old_port, "new_port": int(db_port), "host": "127.0.0.1",
        "sync_status": status, "tables": tables, "probe_ok": probe_ok,
        "probe_rows": rows_of(probe) if probe_ok else None,
        "rebound_at": time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime()),
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Rebind Metabase analytics datasource port after restore")
    ap.add_argument("--run-id", required=True)
    ap.add_argument("--web-port", type=int, required=True)
    ap.add_argument("--db-port", type=int, required=True)
    ap.add_argument("--report", default=None)
    args = ap.parse_args(argv)
    run_id = config.validate_run_id(args.run_id)
    try:
        report = rebind(args.web_port, args.db_port, run_id=run_id)
    except Exception as exc:  # noqa: BLE001
        report = {"ok": False, "error": f"{type(exc).__name__}: {exc}", "run_id": run_id}
    report["run_id"] = run_id
    out = args.report or str(config.log_dir(run_id, config.home_root()) / f"rebind-{run_id}.json")
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    Path(out).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False))
    return 0 if report.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
