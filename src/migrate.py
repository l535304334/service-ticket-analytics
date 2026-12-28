"""Schema, view and quality-view migrations for service-ops-bi.

Usage:
  python src/migrate.py apply  [--port 13326]
  python src/migrate.py status [--port 13326]

Contract:
  * sql/migrations/*.sql are immutable once applied (sha256 recorded).  A
    changed migration fails loudly instead of being silently re-applied.
  * sql/views/*.sql (ops_report, DEFINER ops_view_owner, SQL SECURITY DEFINER)
    and sql/quality/*.sql (ops_dw, DEFINER ops_migrate) use CREATE OR REPLACE
    and are re-applied on every run; their sha256 is recorded in
    ops_dw.schema_migration.
  * bi_reader receives SELECT on each ops_report view only; no table grants.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

_SRC_DIR = Path(__file__).resolve().parent
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))
import config
import db

MIGRATION_DIR = config.repo_path("sql", "migrations")
VIEW_DIR = config.repo_path("sql", "views")
QUALITY_DIR = config.repo_path("sql", "quality")

SCHEMA_MIGRATION_DDL = """
CREATE TABLE IF NOT EXISTS schema_migration (
  migration_file VARCHAR(255) NOT NULL,
  sha256 CHAR(64) NOT NULL,
  statement_count INT UNSIGNED NOT NULL,
  applied_at_utc DATETIME(6) NOT NULL,
  applied_by VARCHAR(64) NOT NULL,
  PRIMARY KEY (migration_file)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
"""


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)


def split_statements(script: str) -> list[str]:
    """Split a SQL script on top-level semicolons, honouring quotes and comments."""
    statements: list[str] = []
    buf: list[str] = []
    i = 0
    n = len(script)
    quote: str | None = None
    while i < n:
        ch = script[i]
        nxt = script[i + 1] if i + 1 < n else ""
        if quote:
            buf.append(ch)
            if ch == "\\" and quote in ("'", '"') and i + 1 < n:
                buf.append(nxt)
                i += 2
                continue
            if ch == quote:
                if nxt == quote:
                    buf.append(nxt)
                    i += 2
                    continue
                quote = None
            i += 1
            continue
        if ch in ("'", '"', "`"):
            quote = ch
            buf.append(ch)
            i += 1
            continue
        if ch == "-" and nxt == "-" and (i + 2 >= n or script[i + 2] in " \t\r\n"):
            # line comment: skip to end of line, keep the newline
            j = script.find("\n", i)
            i = n if j == -1 else j
            continue
        if ch == "#":
            j = script.find("\n", i)
            i = n if j == -1 else j
            continue
        if ch == "/" and nxt == "*":
            j = script.find("*/", i + 2)
            i = n if j == -1 else j + 2
            continue
        if ch == ";":
            stmt = "".join(buf).strip()
            if stmt:
                statements.append(stmt)
            buf = []
            i += 1
            continue
        buf.append(ch)
        i += 1
    tail = "".join(buf).strip()
    if tail:
        statements.append(tail)
    return statements


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _rel(path: Path) -> str:
    return path.relative_to(config.repo_path("sql")).as_posix()


def _execute_file(conn, path: Path, label: str) -> int:
    text = path.read_text(encoding="utf-8")
    statements = split_statements(text)
    with conn.cursor() as cur:
        for stmt in statements:
            try:
                cur.execute(stmt)
            except Exception as exc:  # pragma: no cover - surfaced with context
                snippet = " ".join(stmt.split())[:220]
                raise RuntimeError(f"failed in {label}: {exc}\n--- statement ---\n{snippet}") from exc
    return len(statements)


def _recorded(conn) -> dict[str, dict]:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT migration_file, sha256, statement_count, applied_at_utc, applied_by "
            "FROM schema_migration ORDER BY migration_file"
        )
        rows = cur.fetchall()
    return {r["migration_file"]: r for r in rows}


def _record(conn, rel: str, sha: str, count: int, applied_by: str) -> None:
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO schema_migration (migration_file, sha256, statement_count, applied_at_utc, applied_by) "
            "VALUES (%s, %s, %s, %s, %s) "
            "ON DUPLICATE KEY UPDATE sha256 = VALUES(sha256), statement_count = VALUES(statement_count), "
            "applied_at_utc = VALUES(applied_at_utc), applied_by = VALUES(applied_by)",
            (rel, sha, count, utcnow(), applied_by),
        )


def _view_names(conn, schema: str) -> list[str]:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT table_name AS name FROM information_schema.views WHERE table_schema = %s ORDER BY table_name",
            (schema,),
        )
        return [r["name"] for r in cur.fetchall()]


def _current_grants(conn, user: str) -> list[str]:
    with conn.cursor() as cur:
        cur.execute("SHOW GRANTS FOR %s", (user,))
        rows = cur.fetchall()
    out: list[str] = []
    for row in rows:
        out.extend(str(v) for v in row.values())
    return out


def apply_migrations(port: int | None = None, home: Path | None = None) -> dict:
    cfg = db.settings(home)
    dbs = cfg["databases"]
    conn = db.connect("migrate", database=dbs["business"], port=port, home=home)
    report: dict = {"applied_migrations": [], "skipped_migrations": [], "views": [], "quality_views": [], "grants": [], "warnings": []}
    try:
        with conn.cursor() as cur:
            cur.execute(SCHEMA_MIGRATION_DDL)
        recorded = _recorded(conn)

        # 1. Immutable migrations.
        for path in sorted(MIGRATION_DIR.glob("*.sql")):
            rel = _rel(path)
            sha = _sha256_text(path.read_text(encoding="utf-8"))
            prior = recorded.get(rel)
            if prior:
                if prior["sha256"] != sha:
                    raise RuntimeError(
                        f"migration {rel} changed after being applied (recorded sha256 {prior['sha256']}, file {sha}). "
                        "Migrations are immutable; add a new numbered migration instead."
                    )
                report["skipped_migrations"].append(rel)
                continue
            count = _execute_file(conn, path, rel)
            _record(conn, rel, sha, count, "ops_migrate")
            report["applied_migrations"].append({"file": rel, "statements": count, "sha256": sha})

        # 1b. ops_view_owner must hold SELECT on exactly the ops_dw tables the
        #     report views reference BEFORE those views are created: MySQL
        #     validates a SQL SECURITY DEFINER view (and the nested views it
        #     references) with the definer's privileges at CREATE time; otherwise
        #     CREATE VIEW fails with error 1356. raw_event, reject_row and
        #     schema_migration are NOT granted (DEF-07).
        with conn.cursor() as cur:
            for table in db.OPS_VIEW_OWNER_TABLES:
                cur.execute(f"GRANT SELECT ON `{dbs['business']}`.`{table}` TO 'ops_view_owner'@'127.0.0.1'")
                report["grants"].append(f"SELECT ON {dbs['business']}.{table} -> ops_view_owner@127.0.0.1")

        # 2. Report views (re-applied each run, CREATE OR REPLACE, definer ops_view_owner).
        for path in sorted(VIEW_DIR.glob("*.sql")):
            rel = _rel(path)
            sha = _sha256_text(path.read_text(encoding="utf-8"))
            count = _execute_file(conn, path, rel)
            _record(conn, rel, sha, count, "ops_migrate")
            report["views"].append({"file": rel, "statements": count, "sha256": sha})

        # 3. Quality views in ops_dw (definer ops_migrate).
        for path in sorted(QUALITY_DIR.glob("*.sql")):
            rel = _rel(path)
            sha = _sha256_text(path.read_text(encoding="utf-8"))
            count = _execute_file(conn, path, rel)
            _record(conn, rel, sha, count, "ops_migrate")
            report["quality_views"].append({"file": rel, "statements": count, "sha256": sha})

        # 4. Grant privileges.
        # 4a. A SQL SECURITY DEFINER view that references another view in the
        #     report schema needs the definer to hold SELECT on that nested view;
        #     verified on MySQL 8.4.7: without these grants v_weekly_summary /
        #     v_followup_list fail with error 1356 "references invalid table(s)
        #     or ... definer ... lack rights".
        # 4b. bi_reader receives SELECT on each ops_report view only, no tables.
        views = _view_names(conn, dbs["report"])
        with conn.cursor() as cur:
            for view in views:
                cur.execute(f"GRANT SELECT ON `{dbs['report']}`.`{view}` TO 'ops_view_owner'@'127.0.0.1'")
                cur.execute(f"GRANT SELECT ON `{dbs['report']}`.`{view}` TO 'bi_reader'@'127.0.0.1'")
                report["grants"].append(f"SELECT ON {dbs['report']}.{view} -> ops_view_owner@127.0.0.1")
                report["grants"].append(f"SELECT ON {dbs['report']}.{view} -> bi_reader@127.0.0.1")
        # GRANT statements take effect immediately; FLUSH PRIVILEGES is not
        # required (and ops_migrate deliberately holds no RELOAD/FLUSH privilege).
        report["views_granted"] = views
    finally:
        conn.close()
    return report


def status(port: int | None = None, home: Path | None = None) -> dict:
    cfg = db.settings(home)
    dbs = cfg["databases"]
    conn = db.connect("root", port=port, home=home)
    out: dict = {}
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT table_schema, table_name, table_type FROM information_schema.tables "
                "WHERE table_schema IN (%s, %s) ORDER BY table_schema, table_type, table_name",
                (dbs["business"], dbs["report"]),
            )
            out["tables_and_views"] = [dict(r) for r in cur.fetchall()]
            cur.execute(
                "SELECT table_schema, table_name, definer, security_type FROM information_schema.views "
                "WHERE table_schema IN (%s, %s) ORDER BY table_schema, table_name",
                (dbs["business"], dbs["report"]),
            )
            out["view_definers"] = [dict(r) for r in cur.fetchall()]
            cur.execute("SELECT * FROM schema_migration ORDER BY migration_file")
            out["schema_migration"] = [
                {k: (v.isoformat(sep=" ") if isinstance(v, datetime) else v) for k, v in r.items()}
                for r in cur.fetchall()
            ]
        out["account_grants"] = {}
        for user in ("ops_migrate", "ops_view_owner", "ops_loader", "bi_reader", "mb_runtime"):
            out["account_grants"][user] = _current_grants(conn, f"'{user}'@'127.0.0.1'")
    finally:
        conn.close()
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="service-ops-bi migrations")
    parser.add_argument("command", choices=["apply", "status"])
    parser.add_argument("--port", type=int, default=None)
    parser.add_argument("--json", action="store_true", help="print JSON only")
    args = parser.parse_args(argv)
    try:
        if args.command == "apply":
            result = apply_migrations(args.port)
        else:
            result = status(args.port)
    except Exception as exc:
        print(f"ERROR: {exc}")
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
