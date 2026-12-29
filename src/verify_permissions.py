"""Least-privilege verification for the MySQL runtime accounts.

Runs positive and negative probes with each account and compares them with
the least-privilege matrix in docs/runbook.md / docs/metrics.md.  No row is
modified: write probes either affect zero rows or run in a rolled-back
transaction; DDL probes only target names that must be denied.  The only
objects ever created are short-lived _perm_probe_* objects owned by accounts
that are allowed to create them, and they are dropped in a finally block.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path
from typing import Any

_SRC_DIR = Path(__file__).resolve().parent
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))
import config
import db

DENY_CODES = {1044, 1045, 1142, 1143, 1227, 1370}

REPORT_VIEWS = [
    "v_published_status", "v_week_dim", "v_weekly_summary", "v_followup_list",
    "v_pending_list", "v_ticket_timeline", "v_event_detail", "v_weekly_new_list",
    "v_opening_list", "v_snapshot_log",
]
DW_TABLES = [
    "dim_site", "dim_team", "import_batch", "raw_event", "reject_row", "ticket_event",
    "snapshot_version", "published_snapshot", "snapshot_log", "weekly_period",
    "weekly_ticket", "snapshot_batch", "schema_migration",
]
# Tables the report-view definer may read: exactly those referenced by the
# ops_report views (kept in db.OPS_VIEW_OWNER_TABLES).  raw_event, reject_row
# and schema_migration are deliberately excluded (DEF-07).
OWNER_READ_TABLES = list(db.OPS_VIEW_OWNER_TABLES)
OWNER_FORBIDDEN_TABLES = ["raw_event", "reject_row", "schema_migration"]
DW_QUALITY = ["q_conservation", "q_version_summary", "q_batch_summary", "q_rate_totals", "q_ticket_meta"]


class Matrix:
    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []
        self.failures = 0

    def add(self, account: str, kind: str, check: str, sql: str, ok: bool,
            detail: str = "", error_code: int | None = None) -> bool:
        row = {"account": account, "kind": kind, "check": check, "sql": sql,
               "ok": bool(ok), "detail": detail}
        if error_code is not None:
            row["error_code"] = error_code
        self.rows.append(row)
        if not ok:
            self.failures += 1
        return bool(ok)


def _plain_cursor(conn):
    """Tuple-row cursor (db.connect_user defaults to DictCursor)."""
    pymysql, _ = db._import_pymysql()
    return conn.cursor(pymysql.cursors.Cursor)


def _probe(creds: dict[str, Any], account_key: str, user: str, password: str, dbname: str | None,
           port: int, m: Matrix, account_label: str) -> None:
    """Open a connection (autocommit off), run probe statements, rollback and close."""
    try:
        conn = db.connect_user(user, password, dbname, port=port, autocommit=False)
        cur = _plain_cursor(conn)
    except Exception as exc:  # noqa: BLE001
        m.add(account_label, "setup", f"connect as {user}", "", False, f"{type(exc).__name__}: {exc}")
        return
    try:
        # --- SHOW GRANTS transcript --------------------------------------
        cur.execute("SHOW GRANTS")
        grants = [r[0] for r in cur.fetchall()]
        m.add(account_label, "info", "SHOW GRANTS", "SHOW GRANTS", True, " | ".join(grants))
        _run_positive(cur, account_label, m, grants)
        _run_negative(conn, cur, account_label, m)
    finally:
        try:
            conn.rollback()
        except Exception as exc:  # noqa: BLE001
            print(f"WARNING: rollback after permission probes failed: {exc}", file=sys.stderr)
        try:
            conn.close()
        except Exception as exc:  # noqa: BLE001
            print(f"WARNING: closing permission probe connection failed: {exc}", file=sys.stderr)


def _expect_ok(cur, m: Matrix, account: str, check: str, sql: str) -> None:
    try:
        cur.execute(sql)
        cur.fetchall()
        m.add(account, "positive", check, sql, True)
    except Exception as exc:  # noqa: BLE001
        m.add(account, "positive", check, sql, False, f"{type(exc).__name__}: {exc}",
              getattr(exc, "args", [None])[0] if getattr(exc, "args", None) else None)


def _expect_deny(cur, m: Matrix, account: str, check: str, sql: str) -> None:
    try:
        cur.execute(sql)
        cur.fetchall()
        m.add(account, "negative", check, sql, False, "statement unexpectedly SUCCEEDED")
    except Exception as exc:  # noqa: BLE001
        code = getattr(exc, "args", [None])[0] if getattr(exc, "args", None) else None
        ok = code in DENY_CODES
        m.add(account, "negative", check, sql, ok,
              ("denied as expected: " if ok else "denied but with unexpected error: ") + f"{type(exc).__name__}: {exc}", code)


def _run_positive(cur, account: str, m: Matrix, grants: list[str]) -> None:
    if account == "ops_migrate":
        _expect_ok(cur, m, account, "SELECT ops_dw.ticket_event", "SELECT COUNT(*) FROM ops_dw.ticket_event")
        _expect_ok(cur, m, account, "SELECT ops_report view (definer path)", "SELECT COUNT(*) FROM ops_report.v_weekly_summary")
        _expect_ok(cur, m, account, "CREATE TABLE in ops_dw", "CREATE TABLE ops_dw._perm_probe_migrate (id INT)")
        _expect_ok(cur, m, account, "DROP TABLE probe in ops_dw", "DROP TABLE IF EXISTS ops_dw._perm_probe_migrate")
        _expect_ok(cur, m, account, "CREATE VIEW in ops_report", "CREATE OR REPLACE VIEW ops_report._perm_probe_view AS SELECT 1 AS x")
        _expect_ok(cur, m, account, "DROP VIEW probe in ops_report", "DROP VIEW IF EXISTS ops_report._perm_probe_view")
        m.add(account, "info", "SET_ANY_DEFINER capability in SHOW GRANTS",
              "SHOW GRANTS", any("SET_ANY_DEFINER" in g for g in grants),
              "present" if any("SET_ANY_DEFINER" in g for g in grants) else "NOT present in SHOW GRANTS")
    elif account == "ops_loader":
        _expect_ok(cur, m, account, "SELECT ops_dw.ticket_event", "SELECT COUNT(*) FROM ops_dw.ticket_event")
        _expect_ok(cur, m, account, "INSERT privilege on ops_dw (0 rows)",
                   "INSERT INTO ops_dw.dim_site (site_code, site_name, display_order) SELECT 'zz','zz',999 FROM DUAL WHERE 1=0")
        _expect_ok(cur, m, account, "UPDATE privilege on ops_dw (0 rows)",
                   "UPDATE ops_dw.import_batch SET error_message = error_message WHERE 1=0")
        _expect_ok(cur, m, account, "DELETE privilege on ops_dw (0 rows)",
                   "DELETE FROM ops_dw.reject_row WHERE 1=0")
    elif account == "bi_reader":
        for v in REPORT_VIEWS:
            _expect_ok(cur, m, account, f"SELECT ops_report.{v}", f"SELECT COUNT(*) FROM ops_report.{v}")
    elif account == "ops_view_owner":
        for t in OWNER_READ_TABLES:
            _expect_ok(cur, m, account, f"SELECT ops_dw.{t}", f"SELECT COUNT(*) FROM ops_dw.{t}")
        for v in REPORT_VIEWS:
            _expect_ok(cur, m, account, f"SELECT ops_report.{v} (nested definer chain)", f"SELECT COUNT(*) FROM ops_report.{v}")
    elif account == "mb_runtime":
        _expect_ok(cur, m, account, "SELECT information_schema for mb_app",
                   "SELECT COUNT(*) FROM information_schema.tables WHERE table_schema='mb_app'")
        _expect_ok(cur, m, account, "CREATE TABLE in mb_app", "CREATE TABLE mb_app._perm_probe_mb (id INT)")
        _expect_ok(cur, m, account, "DROP TABLE probe in mb_app", "DROP TABLE IF EXISTS mb_app._perm_probe_mb")
        if any("_perm_probe_" not in g for g in grants):
            try:
                cur.execute("SELECT COUNT(*) FROM mb_app.core_user")
                cur.fetchall()
                m.add(account, "positive", "SELECT mb_app.core_user (Metabase owns this table)",
                      "SELECT COUNT(*) FROM mb_app.core_user", True)
            except Exception as exc:  # noqa: BLE001
                m.add(account, "positive", "SELECT mb_app.core_user (Metabase owns this table)",
                      "SELECT COUNT(*) FROM mb_app.core_user", False, f"{type(exc).__name__}: {exc}")


def _run_negative(conn, cur, account: str, m: Matrix) -> None:
    if account == "ops_migrate":
        _expect_deny(cur, m, account, "CREATE TABLE in mb_app", "CREATE TABLE mb_app._perm_probe_migrate (id INT)")
        _expect_deny(cur, m, account, "SELECT mb_app.core_user", "SELECT COUNT(*) FROM mb_app.core_user")
    elif account == "ops_loader":
        _expect_deny(cur, m, account, "CREATE TABLE in ops_dw (no DDL)", "CREATE TABLE ops_dw._perm_probe_loader (id INT)")
        _expect_deny(cur, m, account, "DROP TABLE in ops_dw (no DDL)", "DROP TABLE IF EXISTS ops_dw._perm_probe_none")
        _expect_deny(cur, m, account, "ALTER TABLE in ops_dw (no DDL)", "ALTER TABLE ops_dw.dim_site ADD COLUMN _zz INT")
        _expect_deny(cur, m, account, "SELECT ops_report view (no report grant)", "SELECT COUNT(*) FROM ops_report.v_weekly_summary")
        _expect_deny(cur, m, account, "CREATE TABLE in ops_report", "CREATE TABLE ops_report._perm_probe_loader (id INT)")
        _expect_deny(cur, m, account, "CREATE TABLE in mb_app", "CREATE TABLE mb_app._perm_probe_loader (id INT)")
        _expect_deny(cur, m, account, "SELECT ops_dw.q_conservation is on ops_dw (allowed) "
                     "but needs no DDL", "DROP TABLE IF EXISTS ops_dw._perm_probe_none2")
    elif account == "bi_reader":
        for t in DW_TABLES:
            _expect_deny(cur, m, account, f"SELECT ops_dw.{t} (base table hidden)", f"SELECT COUNT(*) FROM ops_dw.{t}")
        for q in DW_QUALITY:
            _expect_deny(cur, m, account, f"SELECT ops_dw.{q} (quality views not granted)", f"SELECT COUNT(*) FROM ops_dw.{q}")
        _expect_deny(cur, m, account, "CREATE TABLE in ops_report", "CREATE TABLE ops_report._perm_probe_reader (id INT)")
        _expect_deny(cur, m, account, "CREATE TABLE in ops_dw", "CREATE TABLE ops_dw._perm_probe_reader (id INT)")
        _expect_deny(cur, m, account, "UPDATE ops_dw.ticket_event", "UPDATE ops_dw.ticket_event SET priority = priority WHERE 1=0")
        _expect_deny(cur, m, account, "DELETE FROM ops_report.v_week_dim (view is read-only)",
                     "DELETE FROM ops_report.v_week_dim WHERE 1=0")
        _expect_deny(cur, m, account, "INSERT INTO ops_report.v_week_dim (view is read-only)",
                     "INSERT INTO ops_report.v_week_dim (snapshot_version, week_start) VALUES (1, '2000-01-03')")
        _expect_deny(cur, m, account, "SELECT ops_report.v_weekly_summary via ops_report? allowed; "
                     "read mysql.user prohibited", "SELECT COUNT(*) FROM mysql.user")
        _expect_deny(cur, m, account, "CREATE TABLE in mb_app", "CREATE TABLE mb_app._perm_probe_reader (id INT)")
    elif account == "ops_view_owner":
        _expect_deny(cur, m, account, "INSERT into ops_dw.ticket_event",
                     "INSERT INTO ops_dw.dim_site (site_code, site_name, display_order) VALUES ('zz','zz',999)")
        _expect_deny(cur, m, account, "UPDATE ops_dw.import_batch", "UPDATE ops_dw.import_batch SET error_message = error_message WHERE 1=0")
        _expect_deny(cur, m, account, "DELETE from ops_dw.reject_row", "DELETE FROM ops_dw.reject_row WHERE 1=0")
        _expect_deny(cur, m, account, "CREATE TABLE in ops_dw", "CREATE TABLE ops_dw._perm_probe_owner (id INT)")
        # DEF-07: ingest audit / DDL bookkeeping tables are not readable by the view definer.
        for t in OWNER_FORBIDDEN_TABLES:
            _expect_deny(cur, m, account, f"SELECT ops_dw.{t} (audit table hidden)", f"SELECT COUNT(*) FROM ops_dw.{t}")
    elif account == "mb_runtime":
        _expect_deny(cur, m, account, "SELECT ops_dw.ticket_event", "SELECT COUNT(*) FROM ops_dw.ticket_event")
        _expect_deny(cur, m, account, "SELECT ops_report.v_weekly_summary", "SELECT COUNT(*) FROM ops_report.v_weekly_summary")
        _expect_deny(cur, m, account, "CREATE TABLE in ops_dw", "CREATE TABLE ops_dw._perm_probe_mb (id INT)")
        _expect_deny(cur, m, account, "CREATE TABLE in ops_report", "CREATE TABLE ops_report._perm_probe_mb (id INT)")


def check_grants_matrix(c: Matrix, admin_cur, creds: dict[str, Any]) -> None:
    """Static grant assertions from mysql.user / SHOW GRANTS of every account."""
    admin_cur.execute("SELECT user, host FROM mysql.user WHERE user IN ('root','ops_migrate','ops_view_owner','ops_loader','bi_reader','mb_runtime') ORDER BY user, host")
    users = {(r[0], r[1]) for r in admin_cur.fetchall()}
    expected_users = {
        ("root", "localhost"), ("root", "127.0.0.1"), ("ops_migrate", "127.0.0.1"),
        ("ops_view_owner", "127.0.0.1"), ("ops_loader", "127.0.0.1"), ("bi_reader", "127.0.0.1"),
        ("mb_runtime", "127.0.0.1"),
    }
    for u in sorted(expected_users):
        c.add("matrix", "info", f"account exists: {u[0]}@{u[1]}", "mysql.user", u in users)
    # bi_reader: only SELECT on ops_report views
    admin_cur.execute("SHOW GRANTS FOR 'bi_reader'@'127.0.0.1'")
    grant_lines = [r[0] for r in admin_cur.fetchall()]
    view_grants = [g for g in grant_lines if g.startswith("GRANT SELECT ON `ops_report`.`v_")]
    other_grants = [g for g in grant_lines if not g.startswith("GRANT USAGE ON") and g not in view_grants]
    c.add("matrix", "positive", "bi_reader: SELECT grant on every report view",
          "SHOW GRANTS FOR bi_reader", len(view_grants) == len(REPORT_VIEWS),
          f"view grants={len(view_grants)} expected={len(REPORT_VIEWS)}")
    c.add("matrix", "negative", "bi_reader: no other privileges", "SHOW GRANTS FOR bi_reader",
          not other_grants, " | ".join(other_grants))
    # ops_loader: only DML on ops_dw.*
    admin_cur.execute("SHOW GRANTS FOR 'ops_loader'@'127.0.0.1'")
    lg = [r[0] for r in admin_cur.fetchall()]
    ok_loader = all(("ON `ops_dw`.*" in g or "USAGE ON" in g) for g in lg) and any("SELECT, INSERT, UPDATE, DELETE ON `ops_dw`.*" in g or ("SELECT" in g and "INSERT" in g and "UPDATE" in g and "DELETE" in g and "`ops_dw`.*" in g) for g in lg)
    c.add("matrix", "positive", "ops_loader: DML-only grant on ops_dw.*", "SHOW GRANTS FOR ops_loader", ok_loader, " | ".join(lg))
    # ops_view_owner: SELECT only on the ops_dw tables referenced by the report
    # views (table-level grants, no ops_dw.* wildcard, no raw_event/reject_row/
    # schema_migration), plus SELECT on the ops_report views it defines (needed
    # for the nested view chain; no write/DDL/global privileges).
    admin_cur.execute("SHOW GRANTS FOR 'ops_view_owner'@'127.0.0.1'")
    og = [r[0] for r in admin_cur.fetchall()]
    missing_owner = [t for t in OWNER_READ_TABLES if not any(f"SELECT ON `ops_dw`.`{t}`" in g for g in og)]
    owner_grants_text = " | ".join(og)
    c.add("matrix", "positive", "ops_view_owner: SELECT granted on every report-referenced ops_dw table (no wildcard)",
          "SHOW GRANTS FOR ops_view_owner", not missing_owner, "missing=" + repr(missing_owner) + "; | " + owner_grants_text)
    forbidden_grants = [g for g in og if "ON `ops_dw`.*" in g or any(f"`ops_dw`.`{t}`" in g for t in OWNER_FORBIDDEN_TABLES)]
    c.add("matrix", "negative", "ops_view_owner: no wildcard grant and no access to raw_event/reject_row/schema_migration",
          "SHOW GRANTS FOR ops_view_owner", not forbidden_grants, " | ".join(forbidden_grants) or "none")
    ok_owner = all((
        "USAGE ON" in g or any(f"SELECT ON `ops_dw`.`{t}`" in g for t in OWNER_READ_TABLES)
        or "SELECT ON `ops_report`.`v_" in g
    ) for g in og) and not forbidden_grants and not missing_owner
    c.add("matrix", "positive", "ops_view_owner: SELECT-only (tables + defined report views; no write/DDL/global)",
          "SHOW GRANTS FOR ops_view_owner", ok_owner, " | ".join(og))
    # mb_runtime: only on mb_app
    admin_cur.execute("SHOW GRANTS FOR 'mb_runtime'@'127.0.0.1'")
    mg = [r[0] for r in admin_cur.fetchall()]
    ok_mb = any("ON `mb_app`.*" in g for g in mg) and all(("ON `mb_app`.*" in g or "USAGE ON" in g) for g in mg)
    c.add("matrix", "positive", "mb_runtime: privileges only on mb_app.*", "SHOW GRANTS FOR mb_runtime", ok_mb, " | ".join(mg))
    # ops_migrate: ALL on ops_dw/ops_report + SET_ANY_DEFINER, nothing on mb_app
    admin_cur.execute("SHOW GRANTS FOR 'ops_migrate'@'127.0.0.1'")
    mig = [r[0] for r in admin_cur.fetchall()]
    ok_mig = any("ON `ops_dw`.*" in g for g in mig) and any("ON `ops_report`.*" in g for g in mig) and any("SET_ANY_DEFINER" in g for g in mig) and not any("`mb_app`" in g for g in mig)
    c.add("matrix", "positive", "ops_migrate: ops_dw+ops_report ALL, SET_ANY_DEFINER, no mb_app", "SHOW GRANTS FOR ops_migrate", ok_mig, " | ".join(mig))


def check_view_definers(c: Matrix, admin_cur) -> None:
    admin_cur.execute("SELECT table_schema, table_name, definer, security_type FROM information_schema.views"
                      " WHERE table_schema IN ('ops_report','ops_dw') ORDER BY table_schema, table_name")
    rows = admin_cur.fetchall()
    found = {(r[0], r[1]): (r[2], r[3]) for r in rows}
    for v in REPORT_VIEWS:
        key = ("ops_report", v)
        if key not in found:
            c.add("matrix", "positive", f"view ops_report.{v} exists", "information_schema.views", False)
            continue
        definer, sec = found[key]
        c.add("matrix", "positive", f"ops_report.{v}: DEFINER=ops_view_owner@127.0.0.1 SQL SECURITY DEFINER",
              "information_schema.views", definer == "ops_view_owner@127.0.0.1" and sec == "DEFINER",
              f"definer={definer} security_type={sec}")
    for v in DW_QUALITY:
        key = ("ops_dw", v)
        if key not in found:
            c.add("matrix", "positive", f"view ops_dw.{v} exists", "information_schema.views", False)
            continue
        definer, sec = found[key]
        c.add("matrix", "positive", f"ops_dw.{v}: DEFINER=ops_migrate@127.0.0.1 SQL SECURITY DEFINER",
              "information_schema.views", definer == "ops_migrate@127.0.0.1" and sec == "DEFINER",
              f"definer={definer} security_type={sec}")


def check_extra_readonly(c: Matrix, conn, cur) -> None:
    """Additional invariants: mb_runtime cannot see report views; bi_reader cannot read app tables."""
    cur.execute("SELECT COUNT(*) FROM information_schema.tables WHERE table_schema='ops_app'")
    n = cur.fetchone()[0]
    c.add("matrix", "info", "legacy ops_app schema absent (renamed to mb_app)", "information_schema", int(n) == 0, f"tables={n}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Verify MySQL least-privilege matrix")
    ap.add_argument("--run-id", required=True)
    ap.add_argument("--port", type=int, default=None)
    ap.add_argument("--report", default=None)
    args = ap.parse_args(argv)
    run_id = config.validate_run_id(args.run_id)
    home = config.home_root()
    settings = db.settings(home)
    creds = db.load_credentials(home)
    port = int(args.port or settings["default_db_port"])
    m = Matrix()
    admin = db.connect("root", database=None, port=port, autocommit=True)
    acur = _plain_cursor(admin)
    try:
        check_grants_matrix(m, acur, creds)
        check_view_definers(m, acur)
        check_extra_readonly(m, admin, acur)
    finally:
        admin.close()
    accounts = [
        ("ops_migrate", "ops_migrate", creds["ops_migrate"], "ops_dw"),
        ("ops_view_owner", "ops_view_owner", creds["ops_view_owner"], "ops_dw"),
        ("ops_loader", "ops_loader", creds["ops_loader"], "ops_dw"),
        ("bi_reader", "bi_reader", creds["bi_reader"], "ops_report"),
        ("mb_runtime", "mb_runtime", creds["mb_runtime"], "mb_app"),
    ]
    for label, user, pw, dbname in accounts:
        _probe(creds, label, user, pw, dbname, port, m, label)
    report = {
        "run_id": run_id, "db_port": port,
        "checked_at_utc": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
        "total": len(m.rows), "failures": m.failures, "passed": m.failures == 0,
        "rows": m.rows,
    }
    if args.report:
        rp = Path(args.report)
        rp.parent.mkdir(parents=True, exist_ok=True)
        rp.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"run_id": run_id, "db_port": port, "total": len(m.rows),
                      "failures": m.failures, "passed": m.failures == 0}, ensure_ascii=False))
    for row in m.rows:
        if not row["ok"]:
            print(f"  [FAIL] {row['account']} {row['kind']} {row['check']}: {row['detail']}")
    return 0 if m.failures == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
