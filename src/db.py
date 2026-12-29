"""Database connectivity and credential management for service-ops-bi.

Accounts (all bound to 127.0.0.1; the server runs with skip-name-resolve):
  root          bootstrap only (schema creation, account creation)
  ops_migrate   owns DDL/migrations and report/quality views (SET_ANY_DEFINER)
  ops_view_owner SQL SECURITY DEFINER owner of report views; SELECT on ops_dw only
  ops_loader    DML on ops_dw (no DDL)
  bi_reader     SELECT on the ops_report views only (granted per view)
  mb_runtime    ALL on mb_app (Metabase application database)

Secrets live outside the repository in <runtime home>/secrets/credentials.json.
"""
from __future__ import annotations

import secrets
import string
import sys
from datetime import datetime, timezone
from pathlib import Path

_SRC_DIR = Path(__file__).resolve().parent
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))
import config

SETTINGS_FILE = config.repo_path("config", "settings.json")

ROLE_MAP = {
    "root": ("mysql_root", "root"),
    "migrate": ("ops_migrate", "ops_migrate"),
    "view_owner": ("ops_view_owner", "ops_view_owner"),
    "loader": ("ops_loader", "ops_loader"),
    "reader": ("bi_reader", "bi_reader"),
    "metabase": ("mb_runtime", "mb_runtime"),
}

_ALPHABET = string.ascii_letters + string.digits

# Tables ops_view_owner may SELECT: exactly the base/dimension tables referenced
# by the ops_report views. raw_event, reject_row and schema_migration hold
# ingest audit/DDL bookkeeping and are deliberately NOT readable by the view
# definer account.
OPS_VIEW_OWNER_TABLES = (
    "dim_site", "dim_team", "import_batch", "ticket_event", "snapshot_version",
    "published_snapshot", "weekly_period", "weekly_ticket", "snapshot_log", "snapshot_batch",
)


def settings(home: Path | None = None) -> dict:
    data = config.read_json(SETTINGS_FILE)
    if not data:
        raise RuntimeError(f"missing settings file: {SETTINGS_FILE}")
    return data


def _random_secret(length: int = 28) -> str:
    return "".join(secrets.choice(_ALPHABET) for _ in range(length))


def ensure_credentials(home: Path | None = None) -> dict:
    """Create the per-runtime credentials file on first use and return it."""
    path = config.credentials_path(home)
    creds = config.read_json(path)
    if creds:
        return creds
    creds = {
        "note": "Generated locally for the ServiceOpsBI runtime; never commit or copy into the repository/report bundle.",
        "mysql_host": "127.0.0.1",
        "mysql_root_localhost": _random_secret(),
        "mysql_root": _random_secret(),
        "ops_migrate": _random_secret(),
        "ops_view_owner": _random_secret(),
        "ops_loader": _random_secret(),
        "bi_reader": _random_secret(),
        "mb_runtime": _random_secret(),
        "metabase_encryption_key": _random_secret(40),
        "created_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    config.write_json(path, creds)
    try:
        path.chmod(0o600)
    except OSError as exc:
        print(f"WARNING: could not restrict permissions on {path}: {exc}", file=sys.stderr)
    return creds


def load_credentials(home: Path | None = None) -> dict:
    path = config.credentials_path(home)
    creds = config.read_json(path)
    if not creds:
        raise RuntimeError(
            f"credentials not found at {path}; run scripts/start.ps1 (or python src/db.py ensure-credentials) first"
        )
    return creds


def _import_pymysql():
    config.ensure_pydeps_on_path()
    try:
        import pymysql  # type: ignore
        from pymysql.cursors import DictCursor  # type: ignore
    except ImportError as exc:  # pragma: no cover - environment guard
        raise RuntimeError(
            "PyMySQL is not available; install it under <runtime home>/pydeps (see README)"
        ) from exc
    return pymysql, DictCursor


def connect_user(
    user: str,
    password: str,
    database: str | None = None,
    port: int | None = None,
    host: str | None = None,
    autocommit: bool = True,
    home: Path | None = None,
    charset: str = "utf8mb4",
):
    pymysql, DictCursor = _import_pymysql()
    cfg = settings(home)
    return pymysql.connect(
        host=host or cfg.get("host", "127.0.0.1"),
        port=int(port or cfg["default_db_port"]),
        user=user,
        password=password,
        database=database,
        charset=charset,
        autocommit=autocommit,
        cursorclass=DictCursor,
        connect_timeout=8,
        read_timeout=120,
        write_timeout=120,
    )


def connect(
    role: str,
    database: str | None = None,
    port: int | None = None,
    home: Path | None = None,
    autocommit: bool = True,
):
    """Connect as a named runtime role ('root', 'migrate', 'loader', 'reader', 'view_owner', 'metabase')."""
    if role not in ROLE_MAP:
        raise ValueError(f"unknown database role: {role}")
    cred_key, user = ROLE_MAP[role]
    creds = load_credentials(home)
    return connect_user(user, creds[cred_key], database=database, port=port, autocommit=autocommit, home=home)


def server_root_connect(port: int | None = None, home: Path | None = None):
    """Connect as root@127.0.0.1 (bootstrap/runtime administration)."""
    return connect("root", port=port, home=home)


def schema_names(home: Path | None = None) -> dict:
    return dict(settings(home)["databases"])


def _password_literal(creds: dict, key: str) -> str:
    """Return a generated password after proving it is safe to embed in DDL."""
    value = str(creds.get(key) or "")
    if not value or any(not (ch.isascii() and ch.isalnum()) for ch in value):
        raise RuntimeError(
            f"credential {key!r} must be non-empty ASCII alphanumeric; refusing to build account DDL from a hand-edited credentials file"
        )
    return value


def ensure_databases_and_accounts(port: int, home: Path | None = None) -> list[str]:
    """First-boot provisioning.  Connects as root@localhost with the initial empty password.

    Must run against a freshly initialised server that has NOT yet enabled
    skip-name-resolve, so that a TCP connection to 127.0.0.1 resolves to
    'localhost' and matches root@localhost.
    """
    cfg = settings(home)
    creds = ensure_credentials(home)
    dbs = cfg["databases"]
    pymysql, DictCursor = _import_pymysql()

    conn = pymysql.connect(
        host="127.0.0.1",
        port=int(port),
        user="root",
        password="",
        charset="utf8mb4",
        autocommit=True,
        cursorclass=DictCursor,
        connect_timeout=10,
    )
    # Passwords are generated from [A-Za-z0-9] only; validate them before they
    # are interpolated into account DDL (DDL cannot be parameterised).
    pw = {key: _password_literal(creds, key) for key in (
        "mysql_root", "mysql_root_localhost", "ops_migrate", "ops_view_owner",
        "ops_loader", "bi_reader", "mb_runtime")}
    statements = []
    for key in ("business", "report", "app"):
        name = dbs[key]
        statements.append(
            f"CREATE DATABASE IF NOT EXISTS `{name}` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"
        )
    statements.append(
        f"CREATE USER IF NOT EXISTS 'root'@'127.0.0.1' IDENTIFIED BY '{pw['mysql_root']}'"
    )
    statements.append("GRANT ALL PRIVILEGES ON *.* TO 'root'@'127.0.0.1' WITH GRANT OPTION")
    statements.append(
        f"ALTER USER 'root'@'localhost' IDENTIFIED BY '{pw['mysql_root_localhost']}'"
    )
    # Service accounts (all @127.0.0.1 because skip-name-resolve is enabled at runtime).
    statements += [
        f"CREATE USER IF NOT EXISTS 'ops_migrate'@'127.0.0.1' IDENTIFIED BY '{pw['ops_migrate']}'",
        f"CREATE USER IF NOT EXISTS 'ops_view_owner'@'127.0.0.1' IDENTIFIED BY '{pw['ops_view_owner']}'",
        f"CREATE USER IF NOT EXISTS 'ops_loader'@'127.0.0.1' IDENTIFIED BY '{pw['ops_loader']}'",
        f"CREATE USER IF NOT EXISTS 'bi_reader'@'127.0.0.1' IDENTIFIED BY '{pw['bi_reader']}'",
        f"CREATE USER IF NOT EXISTS 'mb_runtime'@'127.0.0.1' IDENTIFIED BY '{pw['mb_runtime']}'",
        # ops_migrate: DDL on both schemas, plus the ability to define views owned by ops_view_owner.
        f"GRANT ALL PRIVILEGES ON `{dbs['business']}`.* TO 'ops_migrate'@'127.0.0.1' WITH GRANT OPTION",
        f"GRANT ALL PRIVILEGES ON `{dbs['report']}`.* TO 'ops_migrate'@'127.0.0.1' WITH GRANT OPTION",
        "GRANT SET_ANY_DEFINER ON *.* TO 'ops_migrate'@'127.0.0.1'",
        # ops_view_owner: NO schema-wide grant here. It receives SELECT only on the
        # tables referenced by the ops_report views, table by table, from
        # src/migrate.py after the migrations have created them (DEF-07).
        # ops_loader: DML only on the business schema, no DDL.
        f"GRANT SELECT, INSERT, UPDATE, DELETE ON `{dbs['business']}`.* TO 'ops_loader'@'127.0.0.1'",
        # mb_runtime: Metabase application database only.
        f"GRANT ALL PRIVILEGES ON `{dbs['app']}`.* TO 'mb_runtime'@'127.0.0.1'",
    ]
    with conn.cursor() as cur:
        for stmt in statements:
            cur.execute(stmt)
    conn.close()
    return statements


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="service-ops-bi database helper")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("ensure-credentials")
    args = parser.parse_args()
    if args.cmd == "ensure-credentials":
        creds = ensure_credentials()
        print(f"credentials ready at {config.credentials_path()} (keys: {', '.join(k for k in creds if k not in ('note',))})")
