#!/usr/bin/env python3
"""M07 interruption and rollback drill for ServiceOpsBI.

Runs the complete M07 scenario against a dedicated, disposable instance
(default run id "m07", db port 13329, web port 13003) through the official
scripts/*.ps1 wrappers (and the same Python CLIs they wrap):

  0. preflight -> start -> setup-metabase
  1. crash stage "started" (golden): batch left started; backup refused;
     rerun golden recovers the stale batch (INTERRUPTED_BEFORE_COMMIT) and
     publishes v1; validate golden + verify_metabase --expect golden.
  2. import late -> v2; validate late + verify_metabase --expect late.
  3. crash stage "before_commit" (big): observe the uncommitted hold from a
     second connection (pointer stays v2, no candidate rows visible); after
     the crash backup is refused; rerun big recovers the batch and publishes
     v3; validate big + verify_metabase --expect big.
  4. renamed copy of late (duplicate, at v3) -> conflict fixture (rejected, at
     v3) -> late again (duplicate, at v3) -> rollback to v2 (late) -> rollback
     to v1 (golden) -> extra CREATE row -> v4 = v1 member events (golden) +
     extra.  Under the snapshot_batch membership model (DEF-03) _load_existing
     only reads batches that are members of the published version, so the
     duplicate/conflict checks run while v3 (golden+late+big) is published;
     after rolling back to v1 late is not a member and would publish v4 itself.
     validate/verify run at each state that has a matching fixture.  The
     version-isolated detail views v_ticket_timeline and v_event_detail are
     asserted at v3 (29826 member events), after rollback to v2 (12 events,
     late D REPLY visible, big rows hidden), after rollback to v1 (11 events,
     D REPLY and big rows hidden; 06-01 RESOLVE/REOPEN = 3 rows) and at v4
     (12 events = golden 11 + EXTRA-1, 06-08 week = F + EXTRA-1 only, no
     big-only tickets).
  5. fixture matrix (qa_fixture_matrix.py; destructive to ops_dw, runs last),
     stop, isolation checks, evidence collection.

Evidence is written to <runtime home>/evidence/m07-*.json|log (full local
details).  With --no-collect (used for the M07 rerun so that the primary
run's M01/M02/M08 evidence is not overwritten) src/collect_evidence.py is not
called and the m07-* files are collected later by the lead with
collect_evidence.py --run-id review01 --restore-run restore01.  No password or
encryption key is ever written to any evidence file.

Exit code: 0 = all phases and assertions passed; 1 = failed (see
m07-summary.json and m07-run.log); 2 = usage/precondition error.
"""
from __future__ import annotations

import argparse
import contextlib
import csv
import datetime as dt
import hashlib
import json
import os
import shutil
import socket
import subprocess
import sys
import time
import traceback
import urllib.error
import urllib.request
from pathlib import Path

_SRC_DIR = Path(__file__).resolve().parent
_REPO = _SRC_DIR.parent
for _p in (str(_REPO), str(_SRC_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import config  # noqa: E402

config.ensure_pydeps_on_path(config.home_root())

import db  # noqa: E402
import pymysql  # noqa: E402
from src import collect_evidence as ce  # noqa: E402

HOME = config.home_root()
EVIDENCE = HOME / "evidence"
QA_LOG_DIR = HOME / "logs" / "qa-m07"
REPO_EVIDENCE = _REPO / "evidence"
DEFAULT_RUN_ID = "m07"
DEFAULT_DB_PORT = 13329
DEFAULT_WEB_PORT = 13003
GOLDEN_WEEK = "2026-06-01"
EXTRA_WEEK = "2026-06-08"
EXTRA_TICKET_CODE = "helpdesk:EXTRA-1"
WEEK_KEYS = (
    "open_at_start",
    "new_tickets",
    "resolved_count",
    "reopened_count",
    "open_at_end",
    "first_reply_met",
    "first_reply_due",
    "first_reply_pending",
    "overdue_unreplied",
)
RECORD_FILES = {
    "preflight": "m07-preflight.json",
    "interrupt_started": "m07-interrupt-started.json",
    "hold_observation": "m07-hold-observation.json",
    "rollback": "m07-rollback.json",
    "snapshot_log": "m07-snapshot-log.json",
}
_DB_PORT: int | None = None


class DrillFailure(RuntimeError):
    """An assertion or step failed; the drill stops and reports."""


# --------------------------------------------------------------------------
# small helpers
# --------------------------------------------------------------------------
def utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def to_jsonable(value):
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, dict):
        return {str(k): to_jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [to_jsonable(v) for v in value]
    return str(value)


def read_json_file(path):
    p = Path(path)
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return None


def write_json_file(path, obj) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(to_jsonable(obj), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def sha256_file(path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def decode_bytes(data) -> str:
    if data is None:
        return ""
    if isinstance(data, (bytes, bytearray)):
        return data.decode("utf-8", "replace")
    return str(data)


def py_exe() -> str:
    return sys.executable or "python"


def _ps_exe() -> str:
    exe = shutil.which("pwsh") or shutil.which("powershell")
    if not exe:
        raise DrillFailure("PowerShell (pwsh or powershell) not found on PATH")
    return exe


def child_env() -> dict:
    env = dict(os.environ)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUNBUFFERED"] = "1"
    return env


def extract_json(text):
    """Return the first JSON object embedded in text (or None)."""
    if isinstance(text, dict):
        return text
    if not text:
        return None
    t = str(text).strip()
    decoder = json.JSONDecoder()
    for i, ch in enumerate(t):
        if ch == "{":
            try:
                obj, _ = decoder.raw_decode(t[i:])
                return obj
            except ValueError:
                continue
    try:
        return json.loads(t)
    except (ValueError, TypeError):
        return None


def _safe_digest(value, depth: int = 0):
    """Copy a JSON-like structure with secret-looking fields redacted."""
    if depth > 4:
        return "..."
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            lk = str(k).lower()
            if any(tok in lk for tok in ("pass", "secret", "token", "cookie", "encryption_key")):
                out[str(k)] = "<redacted>"
            else:
                out[str(k)] = _safe_digest(v, depth + 1)
        return out
    if isinstance(value, (list, tuple)):
        return [_safe_digest(v, depth + 1) for v in value[:40]]
    return value


def port_open(port: int, host: str = "127.0.0.1") -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        return s.connect_ex((host, int(port))) == 0


def http_health(port: int, timeout: float = 3.0) -> dict:
    try:
        with urllib.request.urlopen("http://127.0.0.1:%d/api/health" % int(port), timeout=timeout) as resp:
            body = resp.read().decode("utf-8", "replace")
            return {"ok": int(resp.status) == 200, "status": int(resp.status), "body": body[:300]}
    except (OSError, urllib.error.URLError, TimeoutError, ValueError) as exc:
        return {"ok": False, "error": "%s: %s" % (type(exc).__name__, exc)}


def wait_http_health(port: int, timeout: float = 5.0, attempts: int = 6, delay: float = 1.5) -> dict:
    """Probe /api/health with bounded retries; return the full attempt record.

    A single 3s probe proved flaky while another ServiceOpsBI instance and the
    browser calibration competed for memory (M07 attempt11, 22:44Z: the JVM was
    alive and /api/health never reached Jetty's access log, i.e. a transient
    connect/read timeout under GC/paging pressure, not a 503).  The semantic
    stays strict: every attempt must fail before the assertion fails, and each
    attempt's error/latency is kept in the evidence for diagnosis.
    """
    history = []
    last = {}
    t0 = time.monotonic()
    for i in range(1, attempts + 1):
        t1 = time.monotonic()
        h = http_health(port, timeout=timeout)
        history.append({
            "attempt": i, "ok": bool(h.get("ok")), "status": h.get("status"),
            "error": h.get("error"), "seconds": round(time.monotonic() - t1, 3),
        })
        last = h
        if h.get("ok"):
            return {"ok": True, "attempts": i, "timeout": timeout, "delay": delay,
                    "elapsed_seconds": round(time.monotonic() - t0, 3),
                    "status": h.get("status"), "body": h.get("body"), "history": history}
        if i < attempts:
            time.sleep(delay)
    return {"ok": False, "attempts": attempts, "timeout": timeout, "delay": delay,
            "elapsed_seconds": round(time.monotonic() - t0, 3),
            "error": last.get("error"), "status": last.get("status"), "history": history}


def check_health(d: "Drill", label: str) -> dict:
    """Assert Metabase /api/health is ok (with bounded retries) and return the probe record."""
    h = wait_http_health(d.web_port)
    d.check(
        label,
        h.get("ok") is True,
        "attempts=%r elapsed_seconds=%r timeout=%r history=%r" % (
            h.get("attempts"), h.get("elapsed_seconds"), h.get("timeout"), h.get("history")),
    )
    return h


def system_memory() -> dict:
    """Best-effort physical memory snapshot (MB) used as concurrency diagnostics."""
    try:
        ps = _ps_exe()
    except DrillFailure as exc:
        return {"ok": False, "error": str(exc)}
    script = (
        "$os = Get-CimInstance Win32_OperatingSystem; "
        "[pscustomobject]@{ free_mb = [math]::Round($os.FreePhysicalMemory / 1024, 1); "
        "total_mb = [math]::Round($os.TotalVisibleMemorySize / 1024, 1) } | "
        "ConvertTo-Json -Compress"
    )
    try:
        r = subprocess.run(
            [ps, "-NoProfile", "-Command", script], capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=60, env=child_env(),
        )
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        return {"ok": False, "error": "%s: %s" % (type(exc).__name__, exc)}
    try:
        data = json.loads((r.stdout or "").strip() or "{}")
    except ValueError:
        data = {}
    if not isinstance(data, dict):
        data = {}
    out = {"ok": True, "free_mb": data.get("free_mb"), "total_mb": data.get("total_mb")}
    try:
        if out["free_mb"] is not None and out["total_mb"]:
            out["free_pct"] = round(float(out["free_mb"]) / float(out["total_mb"]) * 100.0, 1)
    except (TypeError, ValueError, ZeroDivisionError) as exc:
        out["free_pct"] = None
        out["free_pct_error"] = str(exc)
    return out


def system_processes() -> dict:
    """Snapshot mysqld.exe / java.exe processes (pid, name, exe, command line)."""
    try:
        ps = _ps_exe()
    except DrillFailure as exc:
        return {"ok": False, "error": str(exc), "processes": []}
    script = (
        "Get-CimInstance Win32_Process -Filter \"Name='mysqld.exe' OR Name='java.exe'\" | "
        "Select-Object ProcessId,Name,ExecutablePath,CommandLine | ConvertTo-Json -Depth 3 -Compress"
    )
    try:
        r = subprocess.run(
            [ps, "-NoProfile", "-Command", script],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=90,
            env=child_env(),
        )
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        return {"ok": False, "error": "%s: %s" % (type(exc).__name__, exc), "processes": []}
    procs = []
    txt = (r.stdout or "").strip()
    if txt:
        try:
            data = json.loads(txt)
        except ValueError:
            data = []
        if isinstance(data, dict):
            data = [data]
        for p in data or []:
            if not isinstance(p, dict):
                continue
            procs.append({
                "pid": int(p.get("ProcessId") or 0),
                "name": p.get("Name"),
                "exe": p.get("ExecutablePath"),
                "cmd": (p.get("CommandLine") or "")[:240],
            })
    procs.sort(key=lambda x: ((x["name"] or ""), x["pid"]))
    return {"ok": True, "processes": procs}


def list_backup_dirs(run_id: str) -> list:
    base = HOME / "backups" / run_id
    if not base.is_dir():
        return []
    return sorted(p.name for p in base.iterdir() if p.is_dir())


def read_instance(run_id: str) -> dict:
    return read_json_file(HOME / "instances" / run_id / "instance.json") or {}


# --------------------------------------------------------------------------
# database reads (PyMySQL through src/db.py)
# --------------------------------------------------------------------------
def db_rows(role: str, database, sql: str, params=()):
    port = int(_DB_PORT)
    conn = db.connect(role, database, port=port, autocommit=True)
    try:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            return [dict(r) for r in cur.fetchall()]
    finally:
        try:
            conn.close()
        except (pymysql.Error, OSError) as exc:
            print(f"WARNING: closing DB connection failed: {exc}", file=sys.stderr)


def db_one(role: str, database, sql: str, params=()):
    rows = db_rows(role, database, sql, params)
    return rows[0] if rows else None


def db_snapshot() -> dict:
    """Coherent-enough snapshot of ops_dw state plus published report views."""
    snap = {"captured_at_utc": utc_now(), "db_port": int(_DB_PORT)}
    snap["import_batches"] = db_rows(
        "migrate", "ops_dw",
        "SELECT batch_id, run_id, fixture_name, file_name, file_sha256, actor, status, input_rows, new_rows, "
        "duplicate_rows, rejected_rows, blocked_rows, before_version, after_version, error_code, error_message, "
        "started_at_utc, finished_at_utc FROM import_batch ORDER BY batch_id",
    )
    snap["raw_event_by_batch"] = db_rows(
        "migrate", "ops_dw",
        "SELECT batch_id, parse_status, COUNT(*) AS n, MIN(row_no) AS min_row_no, MAX(row_no) AS max_row_no "
        "FROM raw_event GROUP BY batch_id, parse_status ORDER BY batch_id, parse_status",
    )
    snap["reject_rows"] = db_rows(
        "migrate", "ops_dw",
        "SELECT batch_id, row_no, error_code, field_name FROM reject_row ORDER BY batch_id, row_no, reject_id",
    )
    snap["ticket_event_count"] = int(db_one("migrate", "ops_dw", "SELECT COUNT(*) AS n FROM ticket_event")["n"])
    snap["ticket_event_by_batch"] = db_rows(
        "migrate", "ops_dw", "SELECT batch_id, COUNT(*) AS n FROM ticket_event GROUP BY batch_id ORDER BY batch_id"
    )
    snap["extra_ticket_event"] = db_rows(
        "migrate", "ops_dw",
        "SELECT event_pk, source, event_id, ticket_id, site_code, team_code, priority, event_type, occurred_at_utc "
        "FROM ticket_event WHERE source = 'helpdesk' AND event_id = 'EXTRA-CREATE-1'",
    )
    snap["conflict_ticket_event_count"] = int(
        db_one("migrate", "ops_dw", "SELECT COUNT(*) AS n FROM ticket_event WHERE source = 'helpdesk' AND ticket_id = 'G'")["n"]
    )
    snap["snapshot_versions"] = db_rows(
        "migrate", "ops_dw",
        "SELECT snapshot_version, data_cutoff_utc, batch_id, event_count, ticket_count, week_count, status, "
        "created_at_utc, superseded_at_utc FROM snapshot_version ORDER BY snapshot_version",
    )
    snap["published"] = db_one(
        "migrate", "ops_dw",
        "SELECT singleton_id, snapshot_version, published_at_utc, published_by_batch FROM published_snapshot WHERE singleton_id = 1",
    )
    # DEF-03 membership: which batches compose each snapshot version (inherited + new)
    snap["snapshot_batch"] = db_rows(
        "migrate", "ops_dw",
        "SELECT snapshot_version, batch_id FROM snapshot_batch ORDER BY snapshot_version, batch_id",
    )
    snap["version_member_events"] = db_rows(
        "migrate", "ops_dw",
        "SELECT sb.snapshot_version, COUNT(e.event_pk) AS n FROM snapshot_batch sb "
        "LEFT JOIN ticket_event e ON e.batch_id = sb.batch_id GROUP BY sb.snapshot_version ORDER BY sb.snapshot_version",
    )
    snap["snapshot_log"] = db_rows(
        "migrate", "ops_dw",
        "SELECT log_id, snapshot_version, action, from_version, to_version, actor, reason, batch_id, created_at_utc "
        "FROM snapshot_log ORDER BY log_id",
    )
    snap["weekly_ticket_by_version"] = db_rows(
        "migrate", "ops_dw",
        "SELECT snapshot_version, COUNT(*) AS rows_count, COUNT(DISTINCT CONCAT(source, ':', ticket_id)) AS ticket_keys, "
        "MIN(week_start) AS first_week, MAX(week_start) AS last_week FROM weekly_ticket GROUP BY snapshot_version "
        "ORDER BY snapshot_version",
    )
    snap["extra_weekly_ticket"] = db_rows(
        "migrate", "ops_dw",
        "SELECT snapshot_version, week_start, source, ticket_id, priority, is_new, open_at_end, is_overdue_unreplied, "
        "is_first_reply_met, is_first_reply_due, is_first_reply_pending FROM weekly_ticket "
        "WHERE source = 'helpdesk' AND ticket_id = 'EXTRA-1' ORDER BY snapshot_version, week_start",
    )
    # --- published report views (bi_reader) ---
    snap["published_status"] = db_rows(
        "reader", "ops_report",
        "SELECT snapshot_version, data_cutoff_utc, data_cutoff_local, data_cutoff_text, fixture_name, file_name, "
        "batch_id, event_count, ticket_count, week_count, latest_week_start_text, latest_week_label, latest_is_complete "
        "FROM v_published_status",
    )
    snap["weekly_totals"] = db_rows(
        "reader", "ops_report",
        "SELECT week_start, CAST(SUM(new_tickets) AS UNSIGNED) AS new_tickets, "
        "CAST(SUM(resolved_count) AS UNSIGNED) AS resolved_count, CAST(SUM(reopened_count) AS UNSIGNED) AS reopened_count, "
        "CAST(SUM(open_at_start) AS UNSIGNED) AS open_at_start, CAST(SUM(open_at_end) AS UNSIGNED) AS open_at_end, "
        "CAST(SUM(first_reply_met) AS UNSIGNED) AS first_reply_met, CAST(SUM(first_reply_due) AS UNSIGNED) AS first_reply_due, "
        "CAST(SUM(first_reply_pending) AS UNSIGNED) AS first_reply_pending, "
        "CAST(SUM(overdue_unreplied) AS UNSIGNED) AS overdue_unreplied, "
        "ROUND(100.0 * SUM(first_reply_met) / NULLIF(SUM(first_reply_due), 0), 2) AS first_reply_rate_pct "
        "FROM v_weekly_summary GROUP BY week_start ORDER BY week_start",
    )
    snap["followup_0601"] = db_rows(
        "reader", "ops_report",
        "SELECT week_start, ticket_code, source, ticket_id, priority, is_overdue_unreplied, is_first_reply_pending, "
        "open_at_end, last_status_text FROM v_followup_list WHERE week_start = %s ORDER BY ticket_code",
        (GOLDEN_WEEK,),
    )
    snap["pending_0601"] = db_rows(
        "reader", "ops_report",
        "SELECT week_start, ticket_code, source, ticket_id, open_at_end, last_status_text, due_local "
        "FROM v_pending_list WHERE week_start = %s ORDER BY ticket_code",
        (GOLDEN_WEEK,),
    )
    snap["pending_extra"] = db_rows(
        "reader", "ops_report",
        "SELECT week_start, ticket_code, source, ticket_id, open_at_end, last_status_text, due_local "
        "FROM v_pending_list WHERE week_start = %s AND ticket_code = %s ORDER BY ticket_code",
        (EXTRA_WEEK, EXTRA_TICKET_CODE),
    )
    snap["followup_extra"] = db_rows(
        "reader", "ops_report",
        "SELECT week_start, ticket_code, is_overdue_unreplied, is_first_reply_pending, open_at_end, last_status_text "
        "FROM v_followup_list WHERE week_start = %s AND ticket_code = %s ORDER BY ticket_code",
        (EXTRA_WEEK, EXTRA_TICKET_CODE),
    )
    snap["followup_extra_week"] = db_rows(
        "reader", "ops_report",
        "SELECT week_start, ticket_code, is_overdue_unreplied, is_first_reply_pending, open_at_end, last_status_text "
        "FROM v_followup_list WHERE week_start = %s ORDER BY ticket_code",
        (EXTRA_WEEK,),
    )
    snap["pending_extra_week"] = db_rows(
        "reader", "ops_report",
        "SELECT week_start, ticket_code, open_at_end, last_status_text, due_local "
        "FROM v_pending_list WHERE week_start = %s ORDER BY ticket_code",
        (EXTRA_WEEK,),
    )
    snap["weekly_new_counts"] = db_rows(
        "reader", "ops_report",
        "SELECT week_start, COUNT(*) AS n FROM v_weekly_new_list GROUP BY week_start ORDER BY week_start",
    )
    snap["weekly_new_0601"] = [
        r["ticket_code"] for r in db_rows(
            "reader", "ops_report",
            "SELECT ticket_code FROM v_weekly_new_list WHERE week_start = %s ORDER BY ticket_code", (GOLDEN_WEEK,),
        )
    ]
    snap["weekly_new_extra_week"] = [
        r["ticket_code"] for r in db_rows(
            "reader", "ops_report",
            "SELECT ticket_code FROM v_weekly_new_list WHERE week_start = %s ORDER BY ticket_code", (EXTRA_WEEK,),
        )
    ]
    # --- version-isolated detail views: v_ticket_timeline / v_event_detail (DEF-03) ---
    # Both views filter ticket_event by the published pointer + snapshot_batch membership
    # (and occurred_at_utc <= current cutoff), so they must only expose events whose batch
    # is a member of the currently published version. Rollback moves the pointer only;
    # superseded batch rows stay in ticket_event but must not appear here.
    snap["timeline_summary"] = db_one(
        "reader", "ops_report",
        "SELECT COUNT(*) AS n, COUNT(DISTINCT batch_id) AS batch_count, "
        "COUNT(DISTINCT CONCAT(source, ':', ticket_id)) AS ticket_keys, "
        "MIN(snapshot_version) AS v_min, MAX(snapshot_version) AS v_max FROM v_ticket_timeline",
    )
    snap["timeline_by_batch"] = db_rows(
        "reader", "ops_report",
        "SELECT batch_id, COUNT(*) AS n, MIN(introduced_version) AS introduced_version "
        "FROM v_ticket_timeline GROUP BY batch_id ORDER BY batch_id",
    )
    tl_n = int((snap["timeline_summary"] or {}).get("n") or 0)
    snap["timeline_event_ids"] = (
        [str(r["event_id"]) for r in db_rows("reader", "ops_report", "SELECT event_id FROM v_ticket_timeline ORDER BY event_id")]
        if tl_n <= 100 else None
    )
    tl_special = db_rows(
        "reader", "ops_report",
        "SELECT source, ticket_code, event_id, event_type, batch_id, introduced_version, occurred_local "
        "FROM v_ticket_timeline WHERE event_id IN ('EVT-HELPDESK-D-02', 'EXTRA-CREATE-1') ORDER BY event_id",
    )
    snap["timeline_d02_event"] = [r for r in tl_special if str(r.get("event_id")) == "EVT-HELPDESK-D-02"]
    snap["timeline_extra_event"] = [r for r in tl_special if str(r.get("event_id")) == "EXTRA-CREATE-1"]
    snap["event_detail_summary"] = db_one(
        "reader", "ops_report",
        "SELECT COUNT(*) AS n, COUNT(DISTINCT batch_id) AS batch_count, "
        "COUNT(DISTINCT CONCAT(source, ':', ticket_id)) AS ticket_keys, "
        "MIN(snapshot_version) AS v_min, MAX(snapshot_version) AS v_max, "
        "MIN(week_start_text) AS first_week, MAX(week_start_text) AS last_week FROM v_event_detail",
    )
    snap["event_detail_by_batch"] = db_rows(
        "reader", "ops_report",
        "SELECT batch_id, COUNT(*) AS n FROM v_event_detail GROUP BY batch_id ORDER BY batch_id",
    )
    ed_n = int((snap["event_detail_summary"] or {}).get("n") or 0)
    snap["event_detail_event_ids"] = (
        [str(r["event_id"]) for r in db_rows("reader", "ops_report", "SELECT event_id FROM v_event_detail ORDER BY event_id")]
        if ed_n <= 100 else None
    )
    ed_special = db_rows(
        "reader", "ops_report",
        "SELECT source, ticket_code, event_id, event_type, batch_id, introduced_version, week_start_text, occurred_local "
        "FROM v_event_detail WHERE event_id IN ('EVT-HELPDESK-D-02', 'EXTRA-CREATE-1') ORDER BY event_id",
    )
    snap["event_detail_d02_event"] = [r for r in ed_special if str(r.get("event_id")) == "EVT-HELPDESK-D-02"]
    snap["event_detail_extra_event"] = [r for r in ed_special if str(r.get("event_id")) == "EXTRA-CREATE-1"]
    snap["event_detail_0601_resolve_reopen"] = db_rows(
        "reader", "ops_report",
        "SELECT week_start_text, ticket_code, event_id, event_type, batch_id, introduced_version, occurred_local "
        "FROM v_event_detail WHERE week_start_text = %s AND event_type IN ('RESOLVE', 'REOPEN') "
        "ORDER BY occurred_at_utc, event_id",
        (GOLDEN_WEEK,),
    )
    snap["event_detail_week_0608_count"] = int(
        db_one("reader", "ops_report", "SELECT COUNT(*) AS n FROM v_event_detail WHERE week_start_text = %s", (EXTRA_WEEK,))["n"]
    )
    snap["event_detail_week_0608_rows"] = (
        db_rows(
            "reader", "ops_report",
            "SELECT week_start_text, ticket_code, event_id, event_type, batch_id, introduced_version, occurred_local "
            "FROM v_event_detail WHERE week_start_text = %s ORDER BY occurred_at_utc, event_id",
            (EXTRA_WEEK,),
        )
        if snap["event_detail_week_0608_count"] <= 50 else None
    )
    return snap


# --- accessors over a snapshot ------------------------------------------------
def snap_published_version(snap: dict):
    p = snap.get("published")
    return int(p["snapshot_version"]) if p else None


def snap_batch(snap: dict, batch_id):
    for b in snap.get("import_batches") or []:
        if int(b["batch_id"]) == int(batch_id):
            return b
    return None


def snap_version(snap: dict, version):
    for v in snap.get("snapshot_versions") or []:
        if int(v["snapshot_version"]) == int(version):
            return v
    return None


def snap_week(snap: dict, week_start: str):
    for w in snap.get("weekly_totals") or []:
        if str(w["week_start"]) == str(week_start):
            return w
    return None


def snap_week_new_count(snap: dict, week_start: str):
    for w in snap.get("weekly_new_counts") or []:
        if str(w["week_start"]) == str(week_start):
            return int(w["n"])
    return 0


def snap_overdue_codes(snap: dict) -> list:
    return sorted(r["ticket_code"] for r in (snap.get("followup_0601") or []) if int(r.get("is_overdue_unreplied") or 0) == 1)


def snap_pending_codes(snap: dict) -> list:
    return sorted(r["ticket_code"] for r in (snap.get("pending_0601") or []))


def snap_published_status(snap: dict):
    rows = snap.get("published_status") or []
    return rows[0] if rows else None


def snap_last_log(snap: dict):
    logs = snap.get("snapshot_log") or []
    return logs[-1] if logs else None


def snap_log_actions(snap: dict) -> list:
    return [(str(r["action"]), r.get("from_version"), r.get("to_version")) for r in (snap.get("snapshot_log") or [])]


def snap_weekly_version_rows(snap: dict, version):
    for r in snap.get("weekly_ticket_by_version") or []:
        if int(r["snapshot_version"]) == int(version):
            return r
    return None


def snap_version_members(snap: dict, version) -> list:
    return sorted(
        int(r["batch_id"]) for r in (snap.get("snapshot_batch") or [])
        if int(r["snapshot_version"]) == int(version)
    )


def snap_version_member_events(snap: dict, version):
    for r in snap.get("version_member_events") or []:
        if int(r["snapshot_version"]) == int(version):
            return int(r["n"])
    return None


def _fixture_event_ids(fixture: str) -> list:
    """Sorted event_id values from a fixture's events.csv (golden/late)."""
    path = config.fixture_dir(fixture) / "events.csv"
    with open(path, "r", encoding="utf-8", newline="") as fh:
        return sorted(str(r["event_id"]) for r in csv.DictReader(fh))


def expected_state(fixture: str) -> dict:
    exp = read_json_file(config.fixture_dir(fixture) / "expected.json") or {}
    return exp.get("state") or {}


# --- assertion groups ---------------------------------------------------------
def assert_week(d, prefix: str, snap: dict, week_start: str, totals: dict, expect_fixture: str):
    got = snap_week(snap, week_start)
    d.truthy(prefix + ": v_weekly_summary row for " + week_start, got is not None, "weeks=%r" % ([w["week_start"] for w in (snap.get("weekly_totals") or [])],))
    if got is None:
        return
    for key in WEEK_KEYS:
        if key in totals:
            d.eq("%s: week %s %s" % (prefix, week_start, key), int(got.get(key) or 0), int(totals[key]))
    rate = totals.get("first_reply_rate") or {}
    exp_rate = rate.get("rate_percent") if isinstance(rate, dict) else None
    got_rate = got.get("first_reply_rate_pct")
    if exp_rate is None:
        d.check("%s: week %s first_reply_rate_pct is NULL" % (prefix, week_start), got_rate is None, "actual=%r" % (got_rate,))
    else:
        d.check(
            "%s: week %s first_reply_rate_pct" % (prefix, week_start),
            got_rate is not None and abs(float(got_rate) - float(exp_rate)) < 0.005,
            "actual=%r expected=%r" % (got_rate, exp_rate),
        )


def assert_views_match_state(d, prefix: str, snap: dict, fixture: str):
    state = expected_state(fixture)
    pointer = snap_published_version(snap)
    ps = snap_published_status(snap)
    rows = snap.get("published_status") or []
    d.eq(prefix + ": v_published_status row count", len(rows), 1)
    d.truthy(prefix + ": published pointer present", pointer is not None, "published=%r" % (snap.get("published"),))
    if ps is None:
        return
    d.eq(prefix + ": view snapshot_version == pointer", int(ps["snapshot_version"]), pointer)
    d.eq(prefix + ": view fixture_name", str(ps.get("fixture_name") or ""), fixture)
    d.eq(prefix + ": view data_cutoff_text", str(ps.get("data_cutoff_text") or ""), str(state.get("cutoff_local")))
    d.eq(prefix + ": view event_count", int(ps.get("event_count") or 0), int(state.get("event_count") or 0))
    d.eq(prefix + ": view ticket_count", int(ps.get("ticket_count") or 0), int(state.get("ticket_count") or 0))
    weeks = state.get("weeks") or []
    d.eq(prefix + ": view week_count", int(ps.get("week_count") or 0), len(weeks))
    got_weeks = [str(w["week_start"]) for w in (snap.get("weekly_totals") or [])]
    d.eq(prefix + ": v_weekly_summary weeks", got_weeks, [w["week_start"] for w in weeks])
    if weeks:
        d.eq(prefix + ": view latest_week_start_text", str(ps.get("latest_week_start_text") or ""), str(weeks[-1]["week_start"]))
        d.eq(prefix + ": view latest_is_complete", int(ps.get("latest_is_complete") or 0), 1 if weeks[-1].get("is_complete") else 0)
    for w in weeks:
        assert_week(d, prefix, snap, w["week_start"], w.get("totals") or {}, fixture)


def assert_f1_golden(d, snap: dict):
    w = snap_week(snap, GOLDEN_WEEK)
    d.eq("golden: 06-01 K6 first-reply met/due", (int(w["first_reply_met"]), int(w["first_reply_due"])), (1, 3))
    d.check("golden: 06-01 first_reply_rate_pct == 33.33", abs(float(w["first_reply_rate_pct"]) - 33.33) < 0.005, "actual=%r" % (w["first_reply_rate_pct"],))
    d.eq("golden: 06-01 followup overdue tickets", snap_overdue_codes(snap), ["helpdesk:A", "helpdesk:D"])
    d.eq("golden: 06-01 pending tickets", snap_pending_codes(snap), ["helpdesk:E"])
    d.eq("golden: 06-01 new tickets", snap.get("weekly_new_0601"), ["helpdesk:B", "helpdesk:C", "helpdesk:D", "helpdesk:E"])
    status = snap_published_status(snap) or {}
    d.eq("golden: latest week start", str(status.get("latest_week_start_text") or ""), "2026-06-08")
    d.eq("golden: latest week is partial (latest_is_complete)", int(status.get("latest_is_complete") or 0), 0)


def assert_f1_late(d, snap: dict):
    w = snap_week(snap, GOLDEN_WEEK)
    d.eq("late: 06-01 K6 first-reply met/due", (int(w["first_reply_met"]), int(w["first_reply_due"])), (2, 3))
    d.check("late: 06-01 first_reply_rate_pct == 66.67", abs(float(w["first_reply_rate_pct"]) - 66.67) < 0.005, "actual=%r" % (w["first_reply_rate_pct"],))
    d.eq("late: 06-01 followup overdue tickets", snap_overdue_codes(snap), ["helpdesk:A"])
    d.eq("late: 06-01 pending tickets", snap_pending_codes(snap), ["helpdesk:E"])


def assert_big_detail_views(d, prefix: str, snap: dict):
    """v3 (big) isolation: v_ticket_timeline / v_event_detail expose only the v3 member batches (2, 3, 5)."""
    tl = snap.get("timeline_summary") or {}
    ed = snap.get("event_detail_summary") or {}
    d.eq(prefix + ": v_ticket_timeline snapshot_version (min,max)", (int(tl.get("v_min") or 0), int(tl.get("v_max") or 0)), (3, 3))
    d.eq(prefix + ": v_ticket_timeline row count == member events (29826)", int(tl.get("n") or 0), 29826)
    d.eq(prefix + ": v_ticket_timeline ticket keys", int(tl.get("ticket_keys") or 0), 10507)
    d.eq(prefix + ": v_ticket_timeline batch ids", [(int(r["batch_id"]), int(r["n"])) for r in (snap.get("timeline_by_batch") or [])], [(2, 11), (3, 1), (5, 29814)])
    d.check(prefix + ": v_ticket_timeline event id list skipped for large version", snap.get("timeline_event_ids") is None, "timeline_event_ids=%r" % (snap.get("timeline_event_ids"),))
    d.eq(prefix + ": v_event_detail snapshot_version (min,max)", (int(ed.get("v_min") or 0), int(ed.get("v_max") or 0)), (3, 3))
    d.eq(prefix + ": v_event_detail row count == member events (29826)", int(ed.get("n") or 0), 29826)
    d.eq(prefix + ": v_event_detail ticket keys", int(ed.get("ticket_keys") or 0), 10507)
    d.eq(prefix + ": v_event_detail batch ids", [(int(r["batch_id"]), int(r["n"])) for r in (snap.get("event_detail_by_batch") or [])], [(2, 11), (3, 1), (5, 29814)])
    d.eq(prefix + ": v_event_detail week range", (str(ed.get("first_week") or ""), str(ed.get("last_week") or "")), ("2026-05-25", "2026-07-20"))
    d.check(prefix + ": v_event_detail 06-08 week contains big tickets (count > 100)", int(snap.get("event_detail_week_0608_count") or 0) > 100, "count=%r" % (snap.get("event_detail_week_0608_count"),))
    d.check(prefix + ": v_event_detail 06-08 week rows skipped for large version", snap.get("event_detail_week_0608_rows") is None, "rows not None")
    d.eq(prefix + ": late D REPLY present in v_ticket_timeline (batch3, introduced v2)", [(str(r["event_id"]), str(r["ticket_code"]), str(r["event_type"]), int(r["batch_id"]), int(r["introduced_version"]), str(r["occurred_local"])) for r in (snap.get("timeline_d02_event") or [])], [("EVT-HELPDESK-D-02", "helpdesk:D", "REPLY", 3, 2, "2026-06-04 09:30:00")])
    d.eq(prefix + ": EXTRA-1 absent from v_ticket_timeline", snap.get("timeline_extra_event") or [], [])
    d.eq(prefix + ": v_event_detail 06-01 RESOLVE/REOPEN rows", [(str(r["event_id"]), str(r["ticket_code"]), str(r["event_type"]), int(r["batch_id"]), int(r["introduced_version"])) for r in (snap.get("event_detail_0601_resolve_reopen") or [])], [("EVT-HELPDESK-B-03", "helpdesk:B", "RESOLVE", 2, 1), ("EVT-HELPDESK-C-03", "helpdesk:C", "RESOLVE", 2, 1), ("EVT-HELPDESK-C-04", "helpdesk:C", "REOPEN", 2, 1)])


def assert_detail_views(d, prefix: str, snap: dict, *, version: int, event_ids: list, ticket_keys: int,
                        timeline_batches: list, detail_batches: list, week_0608_rows: list,
                        include_d02: bool, include_extra: bool):
    """Small-version isolation for v_ticket_timeline / v_event_detail (v1 golden, v2 late, v4 golden+extra).

    For these versions v_event_detail has <= 50 rows, so the full event id list and the
    06-08 week rows are captured and compared: big-only tickets (T-xxxxx / BIG-BND-01) never
    leak into a rolled-back version or into v4 (which inherits only v1's batch set).
    """
    tl = snap.get("timeline_summary") or {}
    ed = snap.get("event_detail_summary") or {}
    expected_ids = sorted(str(e) for e in event_ids)
    d.eq(prefix + ": v_ticket_timeline snapshot_version (min,max)", (int(tl.get("v_min") or 0), int(tl.get("v_max") or 0)), (version, version))
    d.eq(prefix + ": v_ticket_timeline row count == expected member events", int(tl.get("n") or 0), len(expected_ids))
    d.eq(prefix + ": v_ticket_timeline ticket keys", int(tl.get("ticket_keys") or 0), ticket_keys)
    d.eq(prefix + ": v_ticket_timeline batch ids", [(int(r["batch_id"]), int(r["n"])) for r in (snap.get("timeline_by_batch") or [])], timeline_batches)
    d.eq(prefix + ": v_ticket_timeline event ids (only member batches, within cutoff)", snap.get("timeline_event_ids"), expected_ids)
    d.eq(prefix + ": v_event_detail snapshot_version (min,max)", (int(ed.get("v_min") or 0), int(ed.get("v_max") or 0)), (version, version))
    d.eq(prefix + ": v_event_detail row count == expected member events", int(ed.get("n") or 0), len(expected_ids))
    d.eq(prefix + ": v_event_detail ticket keys", int(ed.get("ticket_keys") or 0), ticket_keys)
    d.eq(prefix + ": v_event_detail batch ids", [(int(r["batch_id"]), int(r["n"])) for r in (snap.get("event_detail_by_batch") or [])], detail_batches)
    d.eq(prefix + ": v_event_detail event ids (only member batches, within cutoff)", snap.get("event_detail_event_ids"), expected_ids)
    d.eq(prefix + ": v_event_detail 06-01 RESOLVE/REOPEN rows (B-03, C-03, C-04)", [(str(r["event_id"]), str(r["ticket_code"]), str(r["event_type"]), int(r["batch_id"]), int(r["introduced_version"])) for r in (snap.get("event_detail_0601_resolve_reopen") or [])], [("EVT-HELPDESK-B-03", "helpdesk:B", "RESOLVE", 2, 1), ("EVT-HELPDESK-C-03", "helpdesk:C", "RESOLVE", 2, 1), ("EVT-HELPDESK-C-04", "helpdesk:C", "REOPEN", 2, 1)])
    got_w = [(str(r["ticket_code"]), str(r["event_id"]), str(r["event_type"]), int(r["batch_id"]), int(r["introduced_version"]), str(r["occurred_local"])) for r in (snap.get("event_detail_week_0608_rows") or [])]
    d.eq(prefix + ": v_event_detail 06-08 week row count", int(snap.get("event_detail_week_0608_count") or 0), len(week_0608_rows))
    d.eq(prefix + ": v_event_detail 06-08 week rows", got_w, week_0608_rows)
    d.eq(prefix + ": v_weekly_new_list 06-08 tickets", snap.get("weekly_new_extra_week"), sorted(r[0] for r in week_0608_rows))
    week_tickets = [r[0].split(":", 1)[1] for r in got_w]
    d.check(prefix + ": v_event_detail 06-08 week excludes big-only tickets", all(t in ("F", "EXTRA-1") for t in week_tickets), "tickets=%r" % (week_tickets,))
    d02 = snap.get("timeline_d02_event") or []
    d02d = snap.get("event_detail_d02_event") or []
    if include_d02:
        d.eq(prefix + ": v_ticket_timeline includes late D REPLY (batch3, introduced v2)", [(str(r["source"]), str(r["ticket_code"]), str(r["event_id"]), str(r["event_type"]), int(r["batch_id"]), int(r["introduced_version"]), str(r["occurred_local"])) for r in d02], [("helpdesk", "helpdesk:D", "EVT-HELPDESK-D-02", "REPLY", 3, 2, "2026-06-04 09:30:00")])
        d.eq(prefix + ": v_event_detail includes late D REPLY (batch3, introduced v2, week 06-01)", [(str(r["event_id"]), int(r["batch_id"]), int(r["introduced_version"]), str(r["week_start_text"]), str(r["occurred_local"])) for r in d02d], [("EVT-HELPDESK-D-02", 3, 2, GOLDEN_WEEK, "2026-06-04 09:30:00")])
    else:
        d.eq(prefix + ": v_ticket_timeline excludes late D REPLY (batch3 not a member of v%d)" % version, d02, [])
        d.eq(prefix + ": v_event_detail excludes late D REPLY (batch3 not a member of v%d)" % version, d02d, [])
    ex = snap.get("timeline_extra_event") or []
    exd = snap.get("event_detail_extra_event") or []
    if include_extra:
        d.eq(prefix + ": v_ticket_timeline includes EXTRA-1 CREATE (batch9, introduced v4)", [(str(r["source"]), str(r["ticket_code"]), str(r["event_id"]), str(r["event_type"]), int(r["batch_id"]), int(r["introduced_version"]), str(r["occurred_local"])) for r in ex], [("helpdesk", "helpdesk:EXTRA-1", "EXTRA-CREATE-1", "CREATE", 9, 4, "2026-06-08 09:00:00")])
        d.eq(prefix + ": v_event_detail includes EXTRA-1 CREATE (batch9, introduced v4, week 06-08)", [(str(r["event_id"]), int(r["batch_id"]), int(r["introduced_version"]), str(r["week_start_text"]), str(r["occurred_local"])) for r in exd], [("EXTRA-CREATE-1", 9, 4, EXTRA_WEEK, "2026-06-08 09:00:00")])
    else:
        d.eq(prefix + ": v_ticket_timeline excludes EXTRA-1 (extra not imported yet)", ex, [])
        d.eq(prefix + ": v_event_detail excludes EXTRA-1 (extra not imported yet)", exd, [])


def _fail_count(obj):
    f = (obj or {}).get("failures") if isinstance(obj, dict) else None
    if isinstance(f, list):
        return len(f)
    if f is None:
        return None
    return int(f)


def _verify_digest(obj):
    obj = obj or {}
    state = obj.get("state") or {}
    st = {}
    if isinstance(state, dict):
        for k in ("snapshot_version", "fixture_name", "data_cutoff_text", "ticket_count", "event_count", "week_count"):
            if k in state:
                st[k] = state[k]
    anchors = obj.get("anchors")
    if isinstance(anchors, list) and len(anchors) > 60:
        anchors = [a for a in anchors if not (isinstance(a, dict) and a.get("ok") is True)][:30] + ["..."]
    failed_checks = [c for c in (obj.get("checks") or []) if isinstance(c, dict) and c.get("ok") is False][:20]
    return {
        "ok": obj.get("ok"),
        "total": obj.get("total"),
        "passed": obj.get("passed"),
        "failed": obj.get("failed"),
        "mode": obj.get("mode"),
        "state": st,
        "anchors": anchors if len(json.dumps(anchors or [], ensure_ascii=False, default=str)) <= 8000 else "omitted (large)",
        "failed_checks": failed_checks,
    }


def _candidate_version(rep):
    """Derive the next snapshot version from a load.py report (without changing load.py).

    load.py report contract:
      committed        -> after_version (== publish.to_version); no candidate_version key
      interrupted      -> candidate_version for crash_stage=before_commit; None for crash_stage=started
      rejected         -> before_version only (the batch never gets a version; next candidate = before+1)
      duplicate        -> after_version == before_version (no new version; next candidate = before+1)
    """
    if not isinstance(rep, dict):
        return None
    v = rep.get("candidate_version")
    if v is not None:
        return int(v)
    outcome = rep.get("outcome")
    if outcome == "committed" and rep.get("after_version") is not None:
        return int(rep["after_version"])
    if outcome in ("rejected", "duplicate"):
        return int(rep.get("before_version") or 0) + 1
    if rep.get("after_version") is not None:
        return int(rep["after_version"])
    if rep.get("before_version") is not None:
        return int(rep["before_version"]) + 1
    return None


# --------------------------------------------------------------------------
# Drill: bookkeeping + process helpers
# --------------------------------------------------------------------------
class Drill:
    def __init__(self, args):
        self.args = args
        self.run_id = args.run_id
        self.db_port = int(args.db_port)
        self.web_port = int(args.web_port)
        self.started_at = utc_now()
        self.t_started = time.monotonic()
        self.finished_at = None
        self.total_seconds = None
        self.phase = "setup"
        self.phase_seconds = {}
        self.commands = []
        self.assertions = []
        self.records = {}
        self.checkpoints = {}
        self.notes = []
        self.warnings = []
        self.evidence_files = {}
        self.repo_collection = {"state": "skipped"}
        self.deviations = []
        self.error = None
        self.traceback = None
        self.ok = False
        self.stopped = False
        self.sys_before = {"ok": False, "processes": []}
        self.sys_after = {"ok": False, "processes": []}

    # -- logging / assertions ------------------------------------------------
    def note(self, text: str):
        line = "%s %s" % (utc_now(), text)
        self.notes.append(line)
        if not self.args.json:
            print("[m07] " + text, flush=True)

    @contextlib.contextmanager
    def phase_ctx(self, name: str):
        self.phase = name
        t = time.monotonic()
        self.note("phase " + name + " started")
        try:
            yield
        finally:
            self.phase_seconds[name] = round(time.monotonic() - t, 2)
            self.note("phase " + name + " finished in %.1fs" % self.phase_seconds[name])

    def check(self, name: str, ok, detail: str = ""):
        entry = {"phase": self.phase, "name": name, "ok": bool(ok), "detail": str(detail)[:1000]}
        self.assertions.append(entry)
        if not ok:
            raise DrillFailure("ASSERT FAILED [%s] %s%s" % (self.phase, name, (" :: " + str(detail)[:1000]) if detail else ""))
        return True

    def eq(self, name: str, actual, expected):
        return self.check(name, actual == expected, "actual=%r expected=%r" % (actual, expected))

    def truthy(self, name: str, value, detail: str = ""):
        return self.check(name, bool(value), detail or ("actual=%r" % (value,)))

    def checkpoint(self, name: str, snap: dict | None = None):
        snap = snap if snap is not None else db_snapshot()
        self.checkpoints[name] = {
            "captured_at_utc": snap.get("captured_at_utc"),
            "published": snap.get("published"),
            "import_batches": snap.get("import_batches"),
            "snapshot_versions": snap.get("snapshot_versions"),
            "snapshot_log": snap.get("snapshot_log"),
            "ticket_event_count": snap.get("ticket_event_count"),
            "ticket_event_by_batch": snap.get("ticket_event_by_batch"),
            "weekly_ticket_by_version": snap.get("weekly_ticket_by_version"),
            "published_status": snap.get("published_status"),
        }
        return snap

    # -- command runners -----------------------------------------------------
    def _log_path(self, name: str, log_dir=None) -> Path:
        base = Path(log_dir) if log_dir else EVIDENCE
        base.mkdir(parents=True, exist_ok=True)
        safe = "".join(c if (c.isalnum() or c in "-_.") else "-" for c in str(name))
        return base / ("m07-" + safe + ".log")

    def _write_log(self, path: Path, argv, rc, seconds, out: str, err: str):
        head = ["argv: " + " ".join(('"' + str(a) + '"') if (" " in str(a) or "\\" in str(a)) else str(a) for a in argv),
                "rc: %s" % rc, "seconds: %s" % seconds,
                "----- STDOUT -----", out or "", "----- STDERR -----", err or ""]
        path.write_text("\n".join(head) + "\n", encoding="utf-8")

    def run_command(self, name: str, argv, timeout: int = 300, check_rc=(0,), log_dir=None, log_name=None):
        log_path = self._log_path(log_name or name, log_dir=log_dir)
        t = time.monotonic()
        timed_out = False
        try:
            proc = subprocess.run(
                [str(a) for a in argv],
                cwd=str(_REPO),
                env=child_env(),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=timeout,
            )
            rc = proc.returncode
            out = decode_bytes(proc.stdout)
            err = decode_bytes(proc.stderr)
        except subprocess.TimeoutExpired as exc:
            timed_out = True
            rc = 124
            out = decode_bytes(exc.stdout or b"")
            err = decode_bytes(exc.stderr or b"") + "\nTIMEOUT: command exceeded %ss" % timeout
        seconds = round(time.monotonic() - t, 2)
        self._write_log(log_path, argv, rc, seconds, out, err)
        entry = {"name": name, "phase": self.phase, "argv": [str(a) for a in argv], "rc": rc, "seconds": seconds, "log": str(log_path)}
        self.commands.append(entry)
        self.note("cmd %s -> rc=%s (%.1fs) log=%s" % (name, rc, seconds, log_path.name))
        if timed_out:
            raise DrillFailure("command timed out after %ss: %s" % (timeout, name))
        if check_rc is not None and rc not in check_rc:
            tail = (err.strip() or out.strip())[-1500:]
            raise DrillFailure("%s exited rc=%s (expected %s); output tail: %s" % (name, rc, list(check_rc), tail))
        return rc, out, err

    def run_ps(self, script: str, ps_args, log_name=None, check_rc=(0,), timeout: int = 300, log_dir=None):
        argv = [
            _ps_exe(), "-NoProfile", "-ExecutionPolicy", "Bypass",
            "-File", str(_REPO / "scripts" / (script + ".ps1")),
        ] + [str(a) for a in ps_args]
        rc, out, err = self.run_command(log_name or script, argv, timeout=timeout, check_rc=check_rc, log_dir=log_dir, log_name=log_name or script)
        return rc, extract_json(out), out, err

    def run_py(self, name: str, py_args, report_path=None, check_rc=(0,), timeout: int = 300, log_dir=None):
        argv = [py_exe(), "-X", "utf8"] + [str(a) for a in py_args]
        rc, out, err = self.run_command(name, argv, timeout=timeout, check_rc=check_rc, log_dir=log_dir, log_name=name)
        obj = None
        if report_path is not None and Path(report_path).exists():
            obj = read_json_file(report_path)
        if obj is None:
            obj = extract_json(out)
        return rc, obj, out, err

    def run_import(self, label: str, fixture: str, csv_path=None, crash_stage=None, hold_seconds=None,
                   report_path=None, check_rc=(0,), timeout: int = 300, actor=None):
        ps_args = ["-RunId", self.run_id, "-Fixture", fixture]
        if csv_path is not None:
            ps_args += ["-CsvPath", str(csv_path)]
        if actor:
            ps_args += ["-Actor", actor]
        if crash_stage:
            ps_args += ["-CrashStage", crash_stage]
        if hold_seconds is not None:
            ps_args += ["-HoldSeconds", str(hold_seconds)]
        if report_path is not None:
            ps_args += ["-ReportPath", str(report_path)]
        rc, obj, out, err = self.run_ps("import", ps_args, log_name=label, check_rc=check_rc, timeout=timeout)
        rep = read_json_file(report_path) if (report_path is not None and Path(report_path).exists()) else None
        if rep is None and isinstance(obj, dict):
            rep = obj
        rep = rep or {}
        entry = {
            "label": label,
            "fixture": fixture,
            "csv": str(csv_path) if csv_path is not None else None,
            "crash_stage": crash_stage,
            "rc": rc,
            "outcome": rep.get("outcome"),
            "status": rep.get("status"),
            "batch_id": rep.get("batch_id"),
            "before_version": rep.get("before_version"),
            "after_version": rep.get("after_version"),
            "candidate_version": _candidate_version(rep),
            "published": rep.get("published"),
            "input_rows": rep.get("input_rows"),
            "new_rows": rep.get("new_rows"),
            "duplicate_rows": rep.get("duplicate_rows"),
            "rejected_rows": rep.get("rejected_rows"),
            "blocked_rows": rep.get("blocked_rows"),
            "error_code": rep.get("error_code"),
            "interrupted_stage": rep.get("interrupted_stage"),
            "recovered_stale_batches": rep.get("recovered_stale_batches"),
            "reject_rows": rep.get("reject_rows"),
            "file_name": rep.get("file_name"),
            "fixture_name": rep.get("fixture_name"),
            "report": str(report_path) if report_path is not None else None,
            "log": next((c["log"] for c in reversed(self.commands) if c["name"] == label), None),
        }
        return entry, rep

    def start_background_import(self, label: str, fixture: str, crash_stage: str, hold_seconds: float,
                                report_path: Path, timeout: int = 300):
        log_path = self._log_path(label)
        ps_argv = [
            _ps_exe(), "-NoProfile", "-ExecutionPolicy", "Bypass",
            "-File", str(_REPO / "scripts" / "import.ps1"),
            "-RunId", self.run_id, "-Fixture", fixture,
            "-CrashStage", crash_stage, "-HoldSeconds", str(hold_seconds),
            "-ReportPath", str(report_path),
        ]
        fh = open(log_path, "wb")
        t = time.monotonic()
        proc = subprocess.Popen(ps_argv, cwd=str(_REPO), env=child_env(), stdout=fh, stderr=subprocess.STDOUT)
        self.commands.append({
            "name": label, "phase": self.phase, "argv": [str(a) for a in ps_argv],
            "rc": None, "seconds": None, "log": str(log_path), "background": True, "pid": proc.pid,
        })
        self.note("bg %s started (pid %s)" % (label, proc.pid))
        return {"proc": proc, "fh": fh, "log": log_path, "t": t, "name": label, "timeout": timeout}

    def finish_background(self, bg: dict):
        proc = bg["proc"]
        try:
            rc = proc.wait(timeout=bg.get("timeout", 300))
        except subprocess.TimeoutExpired:
            proc.kill()
            rc = proc.wait(timeout=30)
            bg["fh"].close()
            raise DrillFailure("background command timed out: " + bg["name"])
        seconds = round(time.monotonic() - bg["t"], 2)
        try:
            bg["fh"].close()
        except OSError as exc:
            print(f"WARNING: closing background log handle failed: {exc}", file=sys.stderr)
        for c in self.commands:
            if c.get("background") and c.get("pid") == proc.pid and c.get("rc") is None:
                c["rc"] = rc
                c["seconds"] = seconds
        out = bg["log"].read_text(encoding="utf-8", errors="replace") if bg["log"].exists() else ""
        self.note("bg %s exited rc=%s (%.1fs)" % (bg["name"], rc, seconds))
        return rc, out, seconds

    def stop_if_needed(self):
        if self.stopped or self.args.keep_on_failure:
            return
        inst_dir = HOME / "instances" / self.run_id
        if not inst_dir.exists():
            return
        self.note("failure cleanup: stopping instance " + self.run_id)
        try:
            rc, obj, out, err = self.run_ps("stop", ["-RunId", self.run_id, "-Json"], log_name="stop-on-failure", check_rc=None, timeout=240)
            if rc == 0:
                self.stopped = True
            else:
                self.warnings.append("cleanup stop failed rc=%s: %s" % (rc, (err or out or "")[-500:]))
        except (OSError, subprocess.SubprocessError, DrillFailure) as exc:
            self.warnings.append("cleanup stop raised %s: %s" % (type(exc).__name__, exc))


# --------------------------------------------------------------------------
# phase helpers
# --------------------------------------------------------------------------
def run_validate(d: Drill, tag: str, fixture: str, check_ok: bool = True) -> dict:
    rp = EVIDENCE / ("m07-validate-%s.json" % tag)
    rc, obj, out, err = d.run_py(
        "validate-" + tag,
        [_REPO / "src" / "validate.py", "--run-id", d.run_id, "--port", str(d.db_port),
         "--fixture", fixture, "--report", rp],
        report_path=rp, check_rc=(0, 1), timeout=240, log_dir=QA_LOG_DIR,
    )
    obj = obj or {}
    res = {
        "tag": tag, "fixture": fixture, "rc": rc,
        "passed": obj.get("passed"), "total": obj.get("total"),
        "failures": _fail_count(obj), "warnings": obj.get("warnings"),
        "report": str(rp),
    }
    if check_ok:
        d.eq("validate %s rc" % tag, rc, 0)
        d.check("validate %s passed" % tag, obj.get("passed") is True, "total=%r failures=%r" % (obj.get("total"), _fail_count(obj)))
        d.eq("validate %s failure count" % tag, _fail_count(obj) or 0, 0)
    return res


def run_verify(d: Drill, tag: str, expect: str, check_ok: bool = True) -> dict:
    rp = EVIDENCE / ("m07-verify-%s.json" % tag)
    rc, obj, out, err = d.run_py(
        "verify-" + tag,
        [_REPO / "src" / "verify_metabase.py", "--run-id", d.run_id, "--db-port", str(d.db_port),
         "--web-port", str(d.web_port), "--expect", expect, "--report", rp],
        report_path=rp, check_rc=(0, 1), timeout=900, log_dir=QA_LOG_DIR,
    )
    obj = obj or {}
    res = {"tag": tag, "expect": expect, "rc": rc, "report": str(rp), "digest": _verify_digest(obj)}
    if check_ok:
        d.eq("verify %s rc" % tag, rc, 0)
        d.check(
            "verify %s ok (expect=%s)" % (tag, expect),
            obj.get("ok") is True,
            "total=%r passed=%r failed=%r" % (obj.get("total"), obj.get("passed"), obj.get("failed")),
        )
        if obj.get("failed"):
            failed = [c for c in (obj.get("checks") or []) if isinstance(c, dict) and c.get("ok") is False][:10]
            d.check("verify %s failed checks" % tag, False, "failed=%r" % (failed,))
    return res


def attempt_backup_refused(d: Drill, label: str) -> dict:
    """Call backup.ps1 and assert it refuses because a started import exists."""
    before_dirs = list_backup_dirs(d.run_id)
    before_health = wait_http_health(d.web_port)
    rc, obj, out, err = d.run_ps("backup", ["-RunId", d.run_id, "-Json"], log_name="backup-refused-" + label, check_rc=None, timeout=240)
    msg = ""
    if isinstance(obj, dict):
        msg = str(obj.get("error") or "")
    if not msg:
        msg = (err or "") + "\n" + (out or "")
    d.check("backup refused with non-zero rc (%s)" % label, rc != 0, "rc=%r" % (rc,))
    d.check("backup refusal ok=false (%s)" % label, isinstance(obj, dict) and obj.get("ok") is False, "parsed=%r" % (obj,))
    d.check(
        "backup refusal mentions started import batch (%s)" % label,
        ("refused" in msg.lower()) and ("started" in msg.lower()),
        "message=%r" % (msg[:800],),
    )
    after_dirs = list_backup_dirs(d.run_id)
    d.eq("no backup package created (%s)" % label, after_dirs, before_dirs)
    after_health = wait_http_health(d.web_port)
    d.check("Metabase still healthy after refused backup (%s)" % label, after_health.get("ok") is True, "health=%r" % (after_health,))
    inst = read_instance(d.run_id)
    d.eq("instance still running after refused backup (%s)" % label, inst.get("status"), "running")
    d.check(
        "backup refusal happened before stopping Metabase (%s)" % label,
        before_health.get("ok") is True and after_health.get("ok") is True,
        "before=%r after=%r" % (before_health, after_health),
    )
    d.note("backup refused as expected (%s): %s" % (label, msg[:160]))
    return {
        "label": label, "rc": rc, "error": msg[:1200],
        "response": _safe_digest(obj) if isinstance(obj, dict) else None,
        "stderr_tail": (err or "")[-800:],
        "backup_dirs_before": before_dirs, "backup_dirs_after": after_dirs,
        "metabase_health_before": before_health, "metabase_health_after": after_health,
        "instance_status_after": inst.get("status"),
    }


# --------------------------------------------------------------------------
# phase helpers (part 2)
# --------------------------------------------------------------------------
def run_status_cmd(d: Drill, tag: str, log_dir=None) -> dict:
    rc, obj, out, err = d.run_ps(
        "status", ["-RunId", d.run_id, "-Json"],
        log_name="status-" + tag, check_rc=(0,), timeout=180, log_dir=log_dir,
    )
    inst = None
    if isinstance(obj, dict):
        for i in (obj.get("instances") or []):
            if isinstance(i, dict) and i.get("run_id") == d.run_id:
                inst = i
                break
    if inst is None:
        raise DrillFailure("status output for run %s missing instance entry (rc=%r): %s" % (d.run_id, rc, (err or out or "")[-800:]))
    return inst


def _status_digest(inst: dict) -> dict:
    m = inst.get("mysql") or {}
    mb = inst.get("metabase") or {}
    pub = m.get("published")
    return {
        "run_id": inst.get("run_id"),
        "role": inst.get("role"),
        "recorded_status": inst.get("recorded_status"),
        "live_state": inst.get("live_state"),
        "db_port": inst.get("db_port"),
        "web_port": inst.get("web_port"),
        "db_port_listening": inst.get("db_port_listening"),
        "web_port_listening": inst.get("web_port_listening"),
        "pids": inst.get("pids"),
        "metabase_ok": mb.get("ok"),
        "metabase_http_status": mb.get("http_status"),
        "metabase_url": inst.get("metabase_url"),
        "mysql_reachable": m.get("reachable"),
        "mysql_version": m.get("version"),
        "published_version": (pub or {}).get("snapshot_version") if isinstance(pub, dict) else None,
        "published_by_batch": (pub or {}).get("published_by_batch") if isinstance(pub, dict) else None,
        "active_imports": m.get("active_imports"),
        "import_batches": m.get("import_batches"),
        "ops_dw_tables": m.get("ops_dw_tables"),
        "ops_report_views": m.get("ops_report_views"),
        "mb_app_tables": m.get("mb_app_tables"),
        "schema_migrations": m.get("schema_migrations"),
        "metabase_stopped_for_backup": inst.get("metabase_stopped_for_backup"),
        "started_at_utc": inst.get("started_at_utc"),
        "stopped_at_utc": inst.get("stopped_at_utc"),
        "last_backup": inst.get("last_backup"),
        "instance_json": inst.get("instance_json"),
    }


def _file_ref(path) -> dict:
    p = Path(path)
    return {
        "file": p.name,
        "path": str(p),
        "bytes": p.stat().st_size if p.exists() else None,
        "sha256": sha256_file(p) if p.exists() else None,
    }


def _write_record(d: Drill, key: str, obj) -> dict:
    obj = to_jsonable(obj)
    path = EVIDENCE / RECORD_FILES[key]
    write_json_file(path, obj)
    d.records[key] = _file_ref(path)
    d.evidence_files[key] = str(path)
    return d.records[key]


def _write_evidence(d: Drill, name: str, obj) -> dict:
    path = EVIDENCE / name
    write_json_file(path, to_jsonable(obj))
    d.evidence_files[name] = str(path)
    return _file_ref(path)


def _norm_path_text(text) -> str:
    return str(text or "").replace("\\", "/").lower()


def _find_proc(procs, pid):
    if not pid:
        return None
    for p in (procs or []):
        try:
            if int(p.get("pid") or 0) == int(pid):
                return p
        except (TypeError, ValueError):
            continue
    return None


def _home_runtime_proc(p: dict) -> bool:
    blob = _norm_path_text(str(p.get("exe") or "") + " " + str(p.get("cmd") or ""))
    home_norm = _norm_path_text(str(HOME))
    return (home_norm in blob) and any(tok in blob for tok in ("/tools/", "/metabase/", "/instances/"))


def _tracked_other_pids(exclude_run_id: str) -> set:
    pids = set()
    base = HOME / "instances"
    try:
        entries = list(base.iterdir()) if base.is_dir() else []
    except OSError:
        entries = []
    for p in entries:
        if p.name == exclude_run_id:
            continue
        inst = read_json_file(p / "instance.json") or {}
        for v in (inst.get("pids") or {}).values():
            try:
                if v:
                    pids.add(int(v))
            except (TypeError, ValueError):
                continue
    return pids


def _assert_process_owner(d: Drill, prefix: str, inst: dict, procs: dict) -> dict:
    pids = inst.get("pids") or {}
    plist = procs.get("processes") or []
    p_mysql = _find_proc(plist, pids.get("mysqld"))
    p_java = _find_proc(plist, pids.get("metabase"))
    d.truthy(prefix + ": mysqld pid alive", p_mysql is not None, "pid=%r" % (pids.get("mysqld"),))
    d.truthy(prefix + ": metabase java pid alive", p_java is not None, "pid=%r" % (pids.get("metabase"),))
    tools_norm = _norm_path_text(str(HOME / "tools"))
    datadir_norm = _norm_path_text(str(inst.get("datadir") or ""))
    if p_mysql:
        d.check(prefix + ": mysqld exe under runtime home tools", tools_norm in _norm_path_text(p_mysql.get("exe") or ""), "exe=%r" % (p_mysql.get("exe"),))
        blob = _norm_path_text(str(p_mysql.get("exe") or "") + " " + str(p_mysql.get("cmd") or ""))
        d.check(
            prefix + ": mysqld belongs to this instance (datadir/defaults-file)",
            (datadir_norm in blob) or (("/instances/" + d.run_id.lower()) in blob),
            "cmd=%r" % ((p_mysql.get("cmd") or "")[:300],),
        )
    if p_java:
        d.check(prefix + ": metabase java exe under runtime home tools", tools_norm in _norm_path_text(p_java.get("exe") or ""), "exe=%r" % (p_java.get("exe"),))
    return {"mysqld": p_mysql, "metabase": p_java}


# --------------------------------------------------------------------------
# phase 0: preflight -> start -> setup-metabase
# --------------------------------------------------------------------------
def phase0_bootstrap(d: Drill) -> dict:
    rec: dict = {}
    with d.phase_ctx("phase0_bootstrap"):
        d.sys_before = system_processes()
        # system process snapshots are recorded for context only; the drill's hard isolation checks are
        # home-runtime processes, home-managed ports and the instance's own recorded PIDs
        if d.sys_before.get("ok") is not True:
            d.warnings.append("process snapshot before start failed (recorded only): %r" % (d.sys_before.get("error"),))
        before_home = [p for p in (d.sys_before.get("processes") or []) if _home_runtime_proc(p)]
        rec["system_before"] = {
            "ok": d.sys_before.get("ok"),
            "process_count": len(d.sys_before.get("processes") or []),
            "home_runtime_processes": before_home,
            "processes": d.sys_before.get("processes") or [],
        }
        # 1) preflight (read-only; -NoEvidence so the shared M01 preflight evidence is not overwritten)
        rc, pre, out, err = d.run_ps(
            "preflight",
            ["-RunId", d.run_id, "-DbPort", str(d.db_port), "-WebPort", str(d.web_port), "-NoEvidence", "-Json"],
            log_name="preflight", check_rc=(0, 1), timeout=300,
        )
        pre = pre or {}
        pre_rec = {
            "run_id": d.run_id,
            "captured_at_utc": utc_now(),
            "rc": rc,
            "ok": pre.get("ok"),
            "summary": pre.get("summary"),
            "checks": pre.get("checks"),
            "ports": pre.get("ports"),
            "versions": pre.get("versions"),
            "system": pre.get("system"),
            "existing_instances": pre.get("existing_instances"),
            "evidence": pre.get("evidence"),
            "note": "preflight.ps1 -NoEvidence -Json: the shared <home>/evidence/preflight.json (M01 artifact of the primary run) is not overwritten by this drill",
        }
        _write_record(d, "preflight", pre_rec)
        d.eq("preflight rc", rc, 0)
        d.eq("preflight ok", pre.get("ok"), True)
        fails = [c for c in (pre.get("checks") or []) if isinstance(c, dict) and c.get("status") == "FAIL"]
        d.eq("preflight FAIL check count", len(fails), 0)
        rec["preflight"] = {"rc": rc, "ok": pre.get("ok"), "summary": pre.get("summary"), "fail_count": len(fails)}
        # 2) start a brand-new disposable instance (-Fresh -ConfirmName <run>)
        rc, st, out, err = d.run_ps(
            "start",
            ["-RunId", d.run_id, "-DbPort", str(d.db_port), "-WebPort", str(d.web_port),
             "-Fresh", "-ConfirmName", d.run_id, "-Json"],
            log_name="start", check_rc=None, timeout=1500,
        )
        st = st or {}
        inst = read_instance(d.run_id)
        d.eq("start rc", rc, 0)
        d.eq("start ok", st.get("ok"), True)
        d.eq("start run_id", st.get("run_id"), d.run_id)
        d.eq("start status", st.get("status"), "running")
        d.eq("start db_port", st.get("db_port"), d.db_port)
        d.eq("start web_port", st.get("web_port"), d.web_port)
        d.eq("start reused_existing", st.get("reused_existing"), False)
        mh = st.get("metabase_health") or {}
        d.eq("start metabase_health.ok", mh.get("ok"), True)
        d.eq("start metabase loopback_only", mh.get("loopback_only"), True)
        d.check("start metabase startup_seconds recorded", isinstance(mh.get("startup_seconds"), (int, float)) and mh.get("startup_seconds") > 0, "startup_seconds=%r" % (mh.get("startup_seconds"),))
        d.check("start mb_app tables > 0 (MySQL app DB, not H2)", int(mh.get("mb_app_table_count") or 0) > 0, "mb_app_table_count=%r" % (mh.get("mb_app_table_count"),))
        d.truthy("instance.json written", inst)
        d.eq("instance status running", inst.get("status"), "running")
        d.eq("instance host", inst.get("host"), "127.0.0.1")
        d.eq("instance db_port", int(inst.get("db_port") or 0), d.db_port)
        d.eq("instance web_port", int(inst.get("web_port") or 0), d.web_port)
        vers = inst.get("versions") or {}
        d.eq("instance versions mysql", vers.get("mysql"), "8.4.7")
        d.eq("instance versions java", vers.get("java"), "25.0.5.1")
        d.check("instance versions metabase", str(vers.get("metabase") or "").startswith("v0.66.3"), "metabase=%r" % (vers.get("metabase"),))
        pids = inst.get("pids") or {}
        d.truthy("instance mysqld pid recorded", pids.get("mysqld"))
        d.truthy("instance metabase pid recorded", pids.get("metabase"))
        d.truthy("instance_uuid recorded", inst.get("instance_uuid"))
        mb_url = str(inst.get("metabase_url") or "")
        d.check("instance metabase_url is loopback", mb_url.startswith("http://127.0.0.1:%d" % d.web_port), "metabase_url=%r" % (mb_url,))
        d.check(
            "instance datadir inside this run directory",
            _norm_path_text(str(inst.get("datadir") or "")).startswith(_norm_path_text(str(HOME / "instances" / d.run_id))),
            "datadir=%r" % (inst.get("datadir"),),
        )
        my_ini_path = Path((inst.get("log_paths") or {}).get("my_ini") or (HOME / "instances" / d.run_id / "mysql" / "my.ini"))
        if not my_ini_path.is_file():
            my_ini_path = HOME / "instances" / d.run_id / "mysql" / "my.ini"
        d.truthy("my.ini exists", my_ini_path.is_file(), "path=%s" % my_ini_path)
        ini = my_ini_path.read_text(encoding="utf-8", errors="replace") if my_ini_path.is_file() else ""
        for token in ("skip-name-resolve", "bind-address=127.0.0.1", "port=%d" % d.db_port,
                      "mysqlx=OFF", "performance_schema=OFF", "skip-log-bin",
                      "character-set-server=utf8mb4", "collation-server=utf8mb4_unicode_ci",
                      "default-time-zone='+00:00'", "local_infile=OFF", "secure_file_priv=NULL",
                      "innodb_buffer_pool_size=256M", "max_connections=60"):
            d.check("my.ini contains " + token, token in ini, "my.ini=%s" % my_ini_path)
        d.check("my.ini datadir is under this run", _norm_path_text(str(HOME / "instances" / d.run_id)) in _norm_path_text(ini), "my.ini=%s" % my_ini_path)
        mv = inst.get("mysql_vars") or {}
        d.eq("mysql skip_name_resolve=1", int(mv.get("skip_name_resolve") or 0), 1)
        d.eq("mysql local_infile=0", int(mv.get("local_infile") or 0), 0)
        d.eq("mysql secure_file_priv NULL", str(mv.get("secure_file_priv")), "NULL")
        d.eq("mysql performance_schema=0", int(mv.get("performance_schema") or 0), 0)
        d.eq("mysql log_bin=0", int(mv.get("log_bin") or 0), 0)
        d.eq("mysql innodb_buffer_pool_size", int(mv.get("innodb_buffer_pool_size") or 0), 268435456)
        d.eq("mysql max_connections", int(mv.get("max_connections") or 0), 60)
        d.eq("mysql bind_address", str(mv.get("bind_address")), "127.0.0.1")
        d.eq("mysql character_set_server", str(mv.get("character_set_server")), "utf8mb4")
        d.eq("mysql collation_server", str(mv.get("collation_server")), "utf8mb4_unicode_ci")
        d.check("mysqlx disabled (no mysqlx_* server variables)", not (inst.get("mysqlx_vars") or {}), "mysqlx_vars=%r" % (inst.get("mysqlx_vars"),))
        procs_now = system_processes()
        d.check("process snapshot after start ok", procs_now.get("ok") is True, "error=%r" % (procs_now.get("error"),))
        owner = _assert_process_owner(d, "start", inst, procs_now)
        h = check_health(d, "GET /api/health ok after start")
        st_inst = run_status_cmd(d, "after-start")
        st_d = _status_digest(st_inst)
        d.eq("status live_state running", st_d["live_state"], "running")
        d.eq("status recorded_status running", st_d["recorded_status"], "running")
        d.eq("status db_port_listening", st_d["db_port_listening"], True)
        d.eq("status web_port_listening", st_d["web_port_listening"], True)
        d.eq("status metabase_ok", st_d["metabase_ok"], True)
        d.eq("status published_version (fresh instance)", st_d["published_version"], None)
        d.eq("status active_imports (fresh instance)", st_d["active_imports"], 0)
        d.check("status ops_dw base tables >= 12", int(st_d["ops_dw_tables"] or 0) >= 12, "ops_dw_tables=%r" % (st_d["ops_dw_tables"],))
        d.check("status ops_report views >= 5", int(st_d["ops_report_views"] or 0) >= 5, "ops_report_views=%r" % (st_d["ops_report_views"],))
        d.check("status mb_app tables > 0", int(st_d["mb_app_tables"] or 0) > 0, "mb_app_tables=%r" % (st_d["mb_app_tables"],))
        d.check("status schema_migrations >= 2", int(st_d["schema_migrations"] or 0) >= 2, "schema_migrations=%r" % (st_d["schema_migrations"],))
        rec["start"] = {
            "rc": rc,
            "seconds": None,
            "run_id": st.get("run_id"),
            "reused_existing": st.get("reused_existing"),
            "instance_uuid": inst.get("instance_uuid"),
            "mysql_server_uuid": inst.get("mysql_server_uuid"),
            "db_port": d.db_port,
            "web_port": d.web_port,
            "pids": pids,
            "versions": vers,
            "timings": st.get("timings"),
            "migrations": st.get("migrations"),
            "metabase_health": mh,
            "instance_json": str(HOME / "instances" / d.run_id / "instance.json"),
            "status_digest": st_d,
        }
        # 3) Metabase setup via the python script directly (the .ps1 wrapper would overwrite repo evidence/M08/setup-metabase.json)
        setup_report_path = QA_LOG_DIR / "setup-metabase-report.json"
        rc, sobj, out, err = d.run_py(
            "setup-metabase",
            [_REPO / "src" / "setup_metabase.py", "--run-id", d.run_id, "--db-port", str(d.db_port),
             "--web-port", str(d.web_port), "--timeout", "300", "--report", str(setup_report_path)],
            report_path=setup_report_path, check_rc=(0, 1), timeout=900, log_dir=EVIDENCE,
        )
        sobj = sobj or {}
        d.eq("setup_metabase rc", rc, 0)
        d.eq("setup_metabase ok", sobj.get("ok"), True)
        admin = sobj.get("admin") or {}
        d.check("setup_metabase admin email", "@" in str(admin.get("email") or ""), "admin=%r" % (admin,))
        dbobj = sobj.get("database") or {}
        d.check(
            "setup_metabase datasource is ops_report",
            ("ops_report" in str(dbobj.get("dbname") or "")) or ("知识库" not in str(dbobj.get("name") or "")) or ("服务工单" in str(dbobj.get("name") or "")),
            "database=%r" % (dbobj,),
        )
        d.check("setup_metabase cards created >= 8", len(sobj.get("cards") or []) >= 8, "cards=%d" % len(sobj.get("cards") or []))
        d.check("setup_metabase dashboards created >= 2", len(sobj.get("dashboards") or []) >= 2, "dashboards=%d" % len(sobj.get("dashboards") or []))
        access = sobj.get("access") or {}
        d.check("setup_metabase access applied (not skipped)", access.get("skipped") is not True, "access=%r" % (access,))
        setup_rec = {
            "run_id": d.run_id,
            "captured_at_utc": utc_now(),
            "rc": rc,
            "note": "src/setup_metabase.py invoked directly (not via scripts/setup-metabase.ps1) so the shared repo evidence/M08/setup-metabase.json from the primary run is not overwritten",
            "setup": _safe_digest(sobj),
        }
        _write_evidence(d, "m07-setup-metabase.json", setup_rec)
        rec["setup_metabase"] = {"rc": rc, "ok": sobj.get("ok"), "admin": admin, "database": dbobj,
                                  "collection": sobj.get("collection"), "cards": len(sobj.get("cards") or []),
                                  "dashboards": sobj.get("dashboards"), "access": _safe_digest(access)}
        h = check_health(d, "GET /api/health ok after setup-metabase")
        _write_evidence(d, "m07-start.json", rec)
    return rec


# --------------------------------------------------------------------------
# phase 1: crash at stage 'started' (golden), backup refusal, recovery -> v1
# --------------------------------------------------------------------------
def phase1_interrupt_started(d: Drill) -> dict:
    rec: dict = {}
    with d.phase_ctx("phase1_interrupt_started"):
        d.note("phase1: injecting crash_stage=started with fixture golden")
        entry, rep = d.run_import(
            "crash-started-golden", "golden",
            crash_stage="started", report_path=EVIDENCE / "m07-import-crash-started.json",
            check_rc=(3,), timeout=240,
        )
        d.eq("started-crash: import.ps1 exit code", entry["rc"], 3)
        d.eq("started-crash: report outcome", entry["outcome"], "interrupted")
        d.eq("started-crash: report interrupted_stage", entry["interrupted_stage"], "started")
        crash_batch = entry.get("batch_id")
        d.truthy("started-crash: batch_id recorded", crash_batch)
        d.check("started-crash: before_version None (no pointer yet)", entry.get("before_version") is None, "before_version=%r" % (entry.get("before_version"),))
        snap_a = db_snapshot()
        d.checkpoint("phase1_after_crash_started", snap_a)
        d.eq("started-crash: import_batch rows", len(snap_a["import_batches"]), 1)
        b = snap_batch(snap_a, crash_batch) or {}
        d.eq("started-crash: DB batch status", b.get("status"), "started")
        d.eq("started-crash: DB batch fixture_name", b.get("fixture_name"), "golden")
        d.eq("started-crash: DB batch file_name", b.get("file_name"), "events.csv")
        d.check("started-crash: DB batch after_version NULL", b.get("after_version") is None, "after_version=%r" % (b.get("after_version"),))
        d.check("started-crash: DB batch finished_at_utc NULL", b.get("finished_at_utc") is None, "finished_at_utc=%r" % (b.get("finished_at_utc"),))
        d.check("started-crash: DB batch new_rows 0/NULL", int(b.get("new_rows") or 0) == 0, "new_rows=%r" % (b.get("new_rows"),))
        d.eq("started-crash: raw_event rows", sum(int(r["n"]) for r in snap_a["raw_event_by_batch"]), 0)
        d.eq("started-crash: reject_row rows", len(snap_a["reject_rows"]), 0)
        d.eq("started-crash: ticket_event rows", snap_a["ticket_event_count"], 0)
        d.eq("started-crash: snapshot_version rows", len(snap_a["snapshot_versions"]), 0)
        d.check("started-crash: published_snapshot empty", snap_a["published"] is None, "published=%r" % (snap_a["published"],))
        d.eq("started-crash: snapshot_log rows", snap_a["snapshot_log"], [])
        d.eq("started-crash: weekly_ticket rows", snap_a["weekly_ticket_by_version"], [])
        d.eq("started-crash: v_published_status rows", len(snap_a["published_status"]), 0)
        d.eq("started-crash: v_weekly_summary rows", len(snap_a["weekly_totals"]), 0)
        d.eq("started-crash: v_followup_list rows", len(snap_a["followup_0601"]), 0)
        d.eq("started-crash: v_pending_list rows", len(snap_a["pending_0601"]), 0)
        st_a = run_status_cmd(d, "after-crash-started")
        st_ad = _status_digest(st_a)
        d.eq("started-crash: status live_state", st_ad["live_state"], "running")
        d.eq("started-crash: status active_imports", st_ad["active_imports"], 1)
        d.eq("started-crash: status published_version", st_ad["published_version"], None)
        h = check_health(d, "started-crash: Metabase still healthy")
        refusal = attempt_backup_refused(d, "started")
        # recovery: rerun golden normally; the stale started batch must be recovered and v1 published
        entry_g, rep_g = d.run_import(
            "golden-v1", "golden",
            report_path=EVIDENCE / "m07-import-golden-v1.json", check_rc=(0,), timeout=300,
        )
        d.eq("golden-v1: import.ps1 exit code", entry_g["rc"], 0)
        d.eq("golden-v1: outcome", entry_g["outcome"], "committed")
        d.eq("golden-v1: status", entry_g["status"], "committed")
        d.eq("golden-v1: published", entry_g["published"], True)
        d.check("golden-v1: before_version None", entry_g["before_version"] is None, "before_version=%r" % (entry_g["before_version"],))
        d.eq("golden-v1: after_version", entry_g["after_version"], 1)
        d.eq("golden-v1: candidate_version (derived: committed -> after_version)", entry_g["candidate_version"], 1)
        d.eq("golden-v1: counts (input,new,dup,rej,blk)", (entry_g["input_rows"], entry_g["new_rows"], entry_g["duplicate_rows"], entry_g["rejected_rows"], entry_g["blocked_rows"]), (11, 11, 0, 0, 0))
        d.check("golden-v1: error_code NULL", entry_g["error_code"] is None, "error_code=%r" % (entry_g["error_code"],))
        stale = entry_g.get("recovered_stale_batches") or []
        d.eq("golden-v1: recovered stale batch count", len(stale), 1)
        if stale:
            s0 = stale[0] or {}
            d.eq("golden-v1: recovered batch_id == crashed batch", int(s0.get("batch_id") or 0), int(crash_batch))
            d.eq("golden-v1: recovered error_code", s0.get("error_code"), "INTERRUPTED_BEFORE_COMMIT")
            d.eq("golden-v1: recovered fixture_name", s0.get("fixture_name"), "golden")
            d.eq("golden-v1: recovered orphan_snapshot_rows", int(s0.get("orphan_snapshot_rows") or 0), 0)
        pub = rep_g.get("publish") or {}
        d.eq("golden-v1: publish action", pub.get("action"), "PUBLISH")
        d.check("golden-v1: publish from_version None", pub.get("from_version") is None, "from_version=%r" % (pub.get("from_version"),))
        d.eq("golden-v1: publish to_version", pub.get("to_version"), 1)
        d.eq("golden-v1: publish counts (event,ticket,week)", (pub.get("event_count"), pub.get("ticket_count"), pub.get("week_count")), (11, 6, 3))
        cand = rep_g.get("candidate") or {}
        d.check("golden-v1: candidate cutoff_local starts 2026-06-08", str(cand.get("data_cutoff_local") or "").startswith("2026-06-08"), "data_cutoff_local=%r" % (cand.get("data_cutoff_local"),))
        d.check("golden-v1: candidate reconciliation clean", not (cand.get("reconciliation_errors") or []), "errors=%r" % (cand.get("reconciliation_errors"),))
        snap_b = db_snapshot()
        d.checkpoint("phase1_after_golden", snap_b)
        d.eq("golden-v1: pointer -> v1", snap_published_version(snap_b), 1)
        v1 = snap_version(snap_b, 1) or {}
        d.eq("golden-v1: v1 status", v1.get("status"), "published")
        d.eq("golden-v1: v1 batch_id == golden batch", int(v1.get("batch_id") or 0), int(entry_g.get("batch_id") or 0))
        d.eq("golden-v1: snapshot_version rows", len(snap_b["snapshot_versions"]), 1)
        d.eq("golden-v1: snapshot_log actions", snap_log_actions(snap_b), [("PUBLISH", None, 1)])
        crash_row = snap_batch(snap_b, crash_batch) or {}
        d.eq("golden-v1: crashed batch recovered -> rejected", crash_row.get("status"), "rejected")
        d.eq("golden-v1: crashed batch error_code", crash_row.get("error_code"), "INTERRUPTED_BEFORE_COMMIT")
        d.check("golden-v1: crashed batch after_version NULL", crash_row.get("after_version") is None, "after_version=%r" % (crash_row.get("after_version"),))
        d.check("golden-v1: crashed batch finished_at_utc set", crash_row.get("finished_at_utc") is not None, "finished_at_utc=%r" % (crash_row.get("finished_at_utc"),))
        d.eq("golden-v1: crashed batch counts", (int(crash_row.get("new_rows") or 0), int(crash_row.get("duplicate_rows") or 0)), (0, 0))
        crash_rejects = sorted((int(r["row_no"]), str(r["error_code"])) for r in snap_b["reject_rows"] if int(r["batch_id"]) == int(crash_batch))
        d.eq("golden-v1: crashed batch reject_row", crash_rejects, [(0, "INTERRUPTED_BEFORE_COMMIT")])
        crash_raw = [r for r in snap_b["raw_event_by_batch"] if int(r["batch_id"]) == int(crash_batch)]
        d.eq("golden-v1: crashed batch raw_event rows", crash_raw, [])
        d.eq("golden-v1: ticket_event rows", snap_b["ticket_event_count"], 11)
        d.eq("golden-v1: ticket_event by batch", [(int(r["batch_id"]), int(r["n"])) for r in snap_b["ticket_event_by_batch"]], [(int(entry_g.get("batch_id") or 0), 11)])
        gw = snap_weekly_version_rows(snap_b, 1) or {}
        d.eq("golden-v1: v1 weekly_ticket ticket_keys", int(gw.get("ticket_keys") or 0), 6)
        assert_views_match_state(d, "golden", snap_b, "golden")
        assert_f1_golden(d, snap_b)
        st_b = run_status_cmd(d, "after-golden-v1")
        st_bd = _status_digest(st_b)
        d.eq("golden-v1: status published_version", st_bd["published_version"], 1)
        d.eq("golden-v1: status active_imports", st_bd["active_imports"], 0)
        d.eq("golden-v1: status import_batches", st_bd["import_batches"], 2)
        h = check_health(d, "golden-v1: Metabase healthy")
        val = run_validate(d, "golden", "golden")
        ver = run_verify(d, "golden", "golden")
        rec = {
            "run_id": d.run_id,
            "db_port": d.db_port,
            "web_port": d.web_port,
            "scenario": "crash_stage=started -> stale started batch is visible, backup refused, rerun recovers and publishes v1",
            "crash_import": entry,
            "crash_report": rep,
            "state_after_crash": {
                "published_version": snap_published_version(snap_a),
                "import_batches": snap_a["import_batches"],
                "snapshot_versions": snap_a["snapshot_versions"],
                "snapshot_log": snap_a["snapshot_log"],
                "ticket_event_count": snap_a["ticket_event_count"],
                "raw_event_by_batch": snap_a["raw_event_by_batch"],
                "reject_rows": snap_a["reject_rows"],
                "weekly_ticket_by_version": snap_a["weekly_ticket_by_version"],
                "published_status": snap_a["published_status"],
                "weekly_totals": snap_a["weekly_totals"],
                "status": st_ad,
                "health": h,
            },
            "backup_refusal": refusal,
            "recovery_import": entry_g,
            "recovery_report": rep_g,
            "state_after_recovery": {
                "published_version": snap_published_version(snap_b),
                "import_batches": snap_b["import_batches"],
                "snapshot_versions": snap_b["snapshot_versions"],
                "snapshot_log": snap_b["snapshot_log"],
                "ticket_event_count": snap_b["ticket_event_count"],
                "ticket_event_by_batch": snap_b["ticket_event_by_batch"],
                "raw_event_by_batch": snap_b["raw_event_by_batch"],
                "reject_rows": snap_b["reject_rows"],
                "weekly_ticket_by_version": snap_b["weekly_ticket_by_version"],
                "published_status": snap_b["published_status"],
                "weekly_totals": snap_b["weekly_totals"],
                "followup_0601": snap_b["followup_0601"],
                "pending_0601": snap_b["pending_0601"],
                "status": st_bd,
            },
            "validate": val,
            "verify": ver,
        }
        _write_record(d, "interrupt_started", rec)
    return rec


# --------------------------------------------------------------------------
# phase 2: import late -> v2
# --------------------------------------------------------------------------
def phase2_late(d: Drill) -> dict:
    rec: dict = {}
    with d.phase_ctx("phase2_late"):
        entry, rep = d.run_import(
            "late-v2", "late",
            report_path=EVIDENCE / "m07-import-late-v2.json", check_rc=(0,), timeout=300,
        )
        d.eq("late-v2: import.ps1 exit code", entry["rc"], 0)
        d.eq("late-v2: outcome", entry["outcome"], "committed")
        d.eq("late-v2: published", entry["published"], True)
        d.eq("late-v2: before_version", entry["before_version"], 1)
        d.eq("late-v2: after_version", entry["after_version"], 2)
        d.eq("late-v2: counts (input,new,dup,rej,blk)", (entry["input_rows"], entry["new_rows"], entry["duplicate_rows"], entry["rejected_rows"], entry["blocked_rows"]), (1, 1, 0, 0, 0))
        pub = rep.get("publish") or {}
        d.eq("late-v2: publish action", pub.get("action"), "PUBLISH")
        d.eq("late-v2: publish from_version", pub.get("from_version"), 1)
        d.eq("late-v2: publish to_version", pub.get("to_version"), 2)
        d.eq("late-v2: publish counts (event,ticket,week)", (pub.get("event_count"), pub.get("ticket_count"), pub.get("week_count")), (12, 6, 3))
        snap = db_snapshot()
        d.checkpoint("phase2_late", snap)
        d.eq("late-v2: pointer -> v2", snap_published_version(snap), 2)
        v1 = snap_version(snap, 1) or {}
        v2 = snap_version(snap, 2) or {}
        d.eq("late-v2: v1 superseded", v1.get("status"), "superseded")
        d.eq("late-v2: v2 published", v2.get("status"), "published")
        d.eq("late-v2: v2 batch_id == late batch", int(v2.get("batch_id") or 0), int(entry.get("batch_id") or 0))
        d.eq("late-v2: snapshot_log actions", snap_log_actions(snap), [("PUBLISH", None, 1), ("PUBLISH", 1, 2)])
        d.eq("late-v2: ticket_event rows", snap["ticket_event_count"], 12)
        d.eq("late-v2: snapshot_version rows", len(snap["snapshot_versions"]), 2)
        assert_views_match_state(d, "late", snap, "late")
        assert_f1_late(d, snap)
        lw = snap_weekly_version_rows(snap, 2) or {}
        d.eq("late-v2: v2 weekly_ticket ticket_keys", int(lw.get("ticket_keys") or 0), 6)
        st = run_status_cmd(d, "after-late-v2")
        sd = _status_digest(st)
        d.eq("late-v2: status published_version", sd["published_version"], 2)
        d.eq("late-v2: status active_imports", sd["active_imports"], 0)
        check_health(d, "late-v2: Metabase healthy")
        val = run_validate(d, "late", "late")
        ver = run_verify(d, "late", "late")
        rec = {
            "run_id": d.run_id, "db_port": d.db_port, "web_port": d.web_port,
            "scenario": "late arrival import -> v2 (06-01 first-reply rate 66.67%, overdue [helpdesk:A])",
            "import": entry, "report": rep,
            "state": {
                "published_version": snap_published_version(snap),
                "import_batches": snap["import_batches"],
                "snapshot_versions": snap["snapshot_versions"],
                "snapshot_log": snap["snapshot_log"],
                "ticket_event_count": snap["ticket_event_count"],
                "ticket_event_by_batch": snap["ticket_event_by_batch"],
                "published_status": snap["published_status"],
                "weekly_totals": snap["weekly_totals"],
                "followup_0601": snap["followup_0601"],
                "pending_0601": snap["pending_0601"],
                "status": sd,
            },
            "validate": val, "verify": ver,
        }
        _write_evidence(d, "m07-late.json", rec)
    return rec


# --------------------------------------------------------------------------
# phase 3: crash at stage 'before_commit' (big), hold observation, backup refusal, recovery -> v3
# --------------------------------------------------------------------------
def phase3_before_commit(d: Drill) -> dict:
    rec: dict = {}
    with d.phase_ctx("phase3_before_commit"):
        crash_report_path = EVIDENCE / "m07-import-crash-before-commit.json"
        if crash_report_path.exists():
            crash_report_path.unlink()
        d.note("phase3: starting background import big with crash_stage=before_commit hold_seconds=20")
        bg = d.start_background_import("crash-before-commit-big", "big", "before_commit", 20, crash_report_path, timeout=300)
        # wait until load.py has written its hold report (written right before sleeping uncommitted)
        hold_report = None
        deadline = time.monotonic() + 180
        while time.monotonic() < deadline:
            if bg["proc"].poll() is not None:
                break
            if crash_report_path.exists():
                obj = read_json_file(crash_report_path)
                if isinstance(obj, dict) and obj.get("outcome") == "interrupted" and obj.get("interrupted_stage") == "before_commit":
                    hold_report = obj
                    break
            time.sleep(0.4)
        if hold_report is None:
            bg["proc"].poll()
            log_tail = ""
            try:
                log_tail = bg["log"].read_text(encoding="utf-8", errors="replace")[-1200:]
            except OSError as exc:
                log_tail = f"<log read failed: {exc}>"
            raise DrillFailure("before_commit hold was not reached: report=%r proc_rc=%r log_tail=%r" % (crash_report_path.exists(), bg["proc"].poll(), log_tail))
        d.truthy("before_commit: hold process still alive when report observed", bg["proc"].poll() is None, "poll=%r" % (bg["proc"].poll(),))
        crash_batch = hold_report.get("batch_id")
        d.truthy("before_commit: hold report has batch_id", crash_batch)
        d.eq("before_commit: hold report outcome", hold_report.get("outcome"), "interrupted")
        d.eq("before_commit: hold report interrupted_stage", hold_report.get("interrupted_stage"), "before_commit")
        d.eq("before_commit: hold report before_version", hold_report.get("before_version"), 2)
        d.eq("before_commit: hold report candidate_version", hold_report.get("candidate_version"), 3)
        d.check("before_commit: hold report hold_seconds >= 20", float(hold_report.get("hold_seconds") or 0) >= 20, "hold_seconds=%r" % (hold_report.get("hold_seconds"),))
        d.eq("before_commit: hold report input_rows", hold_report.get("input_rows"), 29826)
        d.eq("before_commit: hold report new/dup/rej/blk", (hold_report.get("new_rows"), hold_report.get("duplicate_rows"), hold_report.get("rejected_rows"), hold_report.get("blocked_rows")), (29814, 12, 0, 0))
        time.sleep(2.0)
        d.truthy("before_commit: import process still in hold during observation", bg["proc"].poll() is None, "poll=%r" % (bg["proc"].poll(),))
        mem_hold = system_memory()
        d.note("phase3: physical memory during uncommitted hold: free=%rMB/%rMB" % (mem_hold.get("free_mb"), mem_hold.get("total_mb")))
        snap_hold = db_snapshot()
        d.checkpoint("phase3_during_hold", snap_hold)
        hb = snap_batch(snap_hold, crash_batch) or {}
        d.eq("hold: crashed batch status still started", hb.get("status"), "started")
        d.eq("hold: crashed batch fixture_name", hb.get("fixture_name"), "big")
        # load.py inserts the started batch row with only run_id/fixture_name/file_name/file_sha256/actor/status/
        # started_at_utc; before_version/after_version/counts are written only when the outcome is recorded
        # (commit/reject/duplicate). An interrupted started/before_commit row therefore keeps before_version NULL
        # even after _recover_stale marks it rejected; the report (not the DB row) carries before_version=2.
        d.check("hold: crashed batch before_version NULL (not yet recorded; report carries before_version=2)",
                hb.get("before_version") is None, "before_version=%r report_before_version=%r" % (hb.get("before_version"), hold_report.get("before_version")))
        d.check("hold: crashed batch after_version NULL", hb.get("after_version") is None, "after_version=%r" % (hb.get("after_version"),))
        d.check("hold: crashed batch new_rows NULL/0 (uncommitted)", int(hb.get("new_rows") or 0) == 0, "new_rows=%r" % (hb.get("new_rows"),))
        d.check("hold: crashed batch counts all NULL/0", all(int(hb.get(k) or 0) == 0 for k in ("input_rows", "new_rows", "duplicate_rows", "rejected_rows", "blocked_rows")), "row=%r" % ({k: hb.get(k) for k in ("input_rows", "new_rows", "duplicate_rows", "rejected_rows", "blocked_rows")},))
        # batches so far: 1 crashed-golden (started, still unrecovered), 2 golden, 3 late, 4 crashed-big (started)
        d.eq("hold: import_batch rows (4 = crashed-golden, golden, late, crashed-big; the big batch's committed row is uncommitted)", len(snap_hold["import_batches"]), 4)
        d.eq("hold: published pointer still v2", snap_published_version(snap_hold), 2)
        d.eq("hold: snapshot_version rows still 2 (no v3)", len(snap_hold["snapshot_versions"]), 2)
        d.check("hold: no v3 snapshot_version row", snap_version(snap_hold, 3) is None, "versions=%r" % ([v["snapshot_version"] for v in snap_hold["snapshot_versions"]],))
        d.eq("hold: snapshot_log actions unchanged", snap_log_actions(snap_hold), [("PUBLISH", None, 1), ("PUBLISH", 1, 2)])
        d.eq("hold: ticket_event rows still 12 (v2)", snap_hold["ticket_event_count"], 12)
        d.eq("hold: ticket_event by batch still golden+late only", [(int(r["batch_id"]), int(r["n"])) for r in snap_hold["ticket_event_by_batch"]], [(2, 11), (3, 1)])
        d.eq("hold: v3 weekly_ticket rows not visible", snap_weekly_version_rows(snap_hold, 3), None)
        d.check("hold: crashed batch has no visible raw_event rows", [r for r in snap_hold["raw_event_by_batch"] if int(r["batch_id"]) == int(crash_batch)] == [], "raw=%r" % (snap_hold["raw_event_by_batch"],))
        d.eq("hold: v_published_status still v2/late", (int((snap_published_status(snap_hold) or {}).get("snapshot_version") or 0), str((snap_published_status(snap_hold) or {}).get("fixture_name") or "")), (2, "late"))
        assert_views_match_state(d, "hold", snap_hold, "late")
        assert_f1_late(d, snap_hold)
        h = check_health(d, "hold: Metabase healthy during uncommitted hold")
        st_hold = run_status_cmd(d, "during-hold")
        st_hd = _status_digest(st_hold)
        d.eq("hold: status live_state", st_hd["live_state"], "running")
        d.eq("hold: status published_version", st_hd["published_version"], 2)
        d.eq("hold: status active_imports", st_hd["active_imports"], 1)
        d.eq("hold: status import_batches", st_hd["import_batches"], 4)
        # let the crashing import finish
        rc_bg, out_bg, secs_bg = d.finish_background(bg)
        d.eq("before_commit: background import exit code", rc_bg, 3)
        d.check("before_commit: held about 20s before exit", secs_bg >= 15, "seconds=%r" % (secs_bg,))
        d.check("before_commit: crash log mentions holding uncommitted", ("holding uncommitted" in (out_bg or "")), "tail=%r" % ((out_bg or "")[-400:],))
        snap_after = db_snapshot()
        d.checkpoint("phase3_after_crash", snap_after)
        ab = snap_batch(snap_after, crash_batch) or {}
        d.eq("after-crash: crashed batch still started", ab.get("status"), "started")
        d.eq("after-crash: import_batch rows still 4", len(snap_after["import_batches"]), 4)
        d.eq("after-crash: pointer still v2", snap_published_version(snap_after), 2)
        d.eq("after-crash: snapshot_version rows still 2", len(snap_after["snapshot_versions"]), 2)
        d.eq("after-crash: snapshot_log actions unchanged", snap_log_actions(snap_after), [("PUBLISH", None, 1), ("PUBLISH", 1, 2)])
        d.eq("after-crash: ticket_event rows still 12", snap_after["ticket_event_count"], 12)
        d.eq("after-crash: ticket_event by batch", [(int(r["batch_id"]), int(r["n"])) for r in snap_after["ticket_event_by_batch"]], [(2, 11), (3, 1)])
        d.eq("after-crash: v3 snapshot_version absent", snap_version(snap_after, 3), None)
        d.eq("after-crash: no v3 weekly_ticket rows", snap_weekly_version_rows(snap_after, 3), None)
        d.eq("after-crash: crashed batch raw_event rows invisible", [r for r in snap_after["raw_event_by_batch"] if int(r["batch_id"]) == int(crash_batch)], [])
        d.eq("after-crash: crashed batch reject_row rows", [r for r in snap_after["reject_rows"] if int(r["batch_id"]) == int(crash_batch)], [])
        d.eq("after-crash: v_published_status still v2/late", (int((snap_published_status(snap_after) or {}).get("snapshot_version") or 0), str((snap_published_status(snap_after) or {}).get("fixture_name") or "")), (2, "late"))
        assert_views_match_state(d, "after-crash", snap_after, "late")
        assert_f1_late(d, snap_after)
        st_ac = run_status_cmd(d, "after-crash-before-commit")
        st_acd = _status_digest(st_ac)
        d.eq("after-crash: status active_imports", st_acd["active_imports"], 1)
        d.eq("after-crash: status published_version", st_acd["published_version"], 2)
        check_health(d, "after-crash: Metabase healthy")
        hold_rec = {
            "run_id": d.run_id, "db_port": d.db_port, "web_port": d.web_port,
            "scenario": "crash_stage=before_commit with hold_seconds=20: the candidate transaction stays uncommitted; a second autocommit connection sees started batch + old pointer only; os._exit(3) rolls the transaction back",
            "crash_report": hold_report,
            "background": {"rc": rc_bg, "seconds": secs_bg, "log": str(bg["log"])},
            "during_hold": {
                "captured_at_utc": snap_hold["captured_at_utc"],
                "import_batch_rows": snap_hold["import_batches"],
                "snapshot_versions": snap_hold["snapshot_versions"],
                "snapshot_log": snap_hold["snapshot_log"],
                "ticket_event_count": snap_hold["ticket_event_count"],
                "ticket_event_by_batch": snap_hold["ticket_event_by_batch"],
                "raw_event_by_batch": snap_hold["raw_event_by_batch"],
                "weekly_ticket_by_version": snap_hold["weekly_ticket_by_version"],
                "published_status": snap_hold["published_status"],
                "weekly_totals": snap_hold["weekly_totals"],
                "followup_0601": snap_hold["followup_0601"],
                "pending_0601": snap_hold["pending_0601"],
                "system_memory": mem_hold,
                "health": h,
                "status": st_hd,
            },
            "after_crash_before_recovery": {
                "captured_at_utc": snap_after["captured_at_utc"],
                "import_batch_rows": snap_after["import_batches"],
                "snapshot_versions": snap_after["snapshot_versions"],
                "snapshot_log": snap_after["snapshot_log"],
                "ticket_event_count": snap_after["ticket_event_count"],
                "ticket_event_by_batch": snap_after["ticket_event_by_batch"],
                "raw_event_by_batch": snap_after["raw_event_by_batch"],
                "reject_rows": snap_after["reject_rows"],
                "weekly_ticket_by_version": snap_after["weekly_ticket_by_version"],
                "published_status": snap_after["published_status"],
                "weekly_totals": snap_after["weekly_totals"],
                "followup_0601": snap_after["followup_0601"],
                "pending_0601": snap_after["pending_0601"],
                "status": st_acd,
            },
        }
        _write_record(d, "hold_observation", hold_rec)
        refusal = attempt_backup_refused(d, "before_commit")
        # recovery: rerun big normally; stale batch recovered and v3 published
        entry_b, rep_b = d.run_import(
            "big-v3", "big",
            report_path=EVIDENCE / "m07-import-big-v3.json", check_rc=(0,), timeout=600,
        )
        d.eq("big-v3: import.ps1 exit code", entry_b["rc"], 0)
        d.eq("big-v3: outcome", entry_b["outcome"], "committed")
        d.eq("big-v3: published", entry_b["published"], True)
        d.eq("big-v3: before_version", entry_b["before_version"], 2)
        d.eq("big-v3: after_version", entry_b["after_version"], 3)
        d.eq("big-v3: counts (input,new,dup,rej,blk)", (entry_b["input_rows"], entry_b["new_rows"], entry_b["duplicate_rows"], entry_b["rejected_rows"], entry_b["blocked_rows"]), (29826, 29814, 12, 0, 0))
        stale = entry_b.get("recovered_stale_batches") or []
        d.eq("big-v3: recovered stale batch count", len(stale), 1)
        if stale:
            s0 = stale[0] or {}
            d.eq("big-v3: recovered batch_id == crashed batch", int(s0.get("batch_id") or 0), int(crash_batch))
            d.eq("big-v3: recovered error_code", s0.get("error_code"), "INTERRUPTED_BEFORE_COMMIT")
            d.eq("big-v3: recovered fixture_name", s0.get("fixture_name"), "big")
            d.eq("big-v3: recovered orphan_snapshot_rows", int(s0.get("orphan_snapshot_rows") or 0), 0)
        pub = rep_b.get("publish") or {}
        d.eq("big-v3: publish action", pub.get("action"), "PUBLISH")
        d.eq("big-v3: publish from_version", pub.get("from_version"), 2)
        d.eq("big-v3: publish to_version", pub.get("to_version"), 3)
        d.eq("big-v3: publish counts (event,ticket,week)", (pub.get("event_count"), pub.get("ticket_count"), pub.get("week_count")), (29826, 10507, 9))
        cand = rep_b.get("candidate") or {}
        d.check("big-v3: candidate cutoff_local starts 2026-07-20", str(cand.get("data_cutoff_local") or "").startswith("2026-07-20"), "data_cutoff_local=%r" % (cand.get("data_cutoff_local"),))
        d.check("big-v3: candidate reconciliation clean", not (cand.get("reconciliation_errors") or []), "errors=%r" % (cand.get("reconciliation_errors"),))
        snap_big = db_snapshot()
        d.checkpoint("phase3_after_big", snap_big)
        d.eq("big-v3: pointer -> v3", snap_published_version(snap_big), 3)
        v1 = snap_version(snap_big, 1) or {}
        v2 = snap_version(snap_big, 2) or {}
        v3 = snap_version(snap_big, 3) or {}
        d.eq("big-v3: v1 superseded", v1.get("status"), "superseded")
        d.eq("big-v3: v2 superseded", v2.get("status"), "superseded")
        d.eq("big-v3: v3 published", v3.get("status"), "published")
        d.eq("big-v3: v3 batch_id == big batch", int(v3.get("batch_id") or 0), int(entry_b.get("batch_id") or 0))
        d.eq("big-v3: v3 counts (event,ticket,week)", (int(v3.get("event_count") or 0), int(v3.get("ticket_count") or 0), int(v3.get("week_count") or 0)), (29826, 10507, 9))
        d.eq("big-v3: snapshot_version rows", len(snap_big["snapshot_versions"]), 3)
        d.eq("big-v3: snapshot_log actions", snap_log_actions(snap_big), [("PUBLISH", None, 1), ("PUBLISH", 1, 2), ("PUBLISH", 2, 3)])
        c_row = snap_batch(snap_big, crash_batch) or {}
        d.eq("big-v3: crashed batch recovered -> rejected", c_row.get("status"), "rejected")
        d.eq("big-v3: crashed batch error_code", c_row.get("error_code"), "INTERRUPTED_BEFORE_COMMIT")
        d.check("big-v3: crashed batch after_version NULL", c_row.get("after_version") is None, "after_version=%r" % (c_row.get("after_version"),))
        d.check("big-v3: crashed batch finished_at_utc set", c_row.get("finished_at_utc") is not None, "finished_at_utc=%r" % (c_row.get("finished_at_utc"),))
        d.eq("big-v3: crashed batch reject_row", sorted((int(r["row_no"]), str(r["error_code"])) for r in snap_big["reject_rows"] if int(r["batch_id"]) == int(crash_batch)), [(0, "INTERRUPTED_BEFORE_COMMIT")])
        d.eq("big-v3: crashed batch raw_event rows", [r for r in snap_big["raw_event_by_batch"] if int(r["batch_id"]) == int(crash_batch)], [])
        d.eq("big-v3: ticket_event rows", snap_big["ticket_event_count"], 29826)
        d.eq("big-v3: snapshot_version rows", len(snap_big["snapshot_versions"]), 3)
        d.eq("big-v3: v3 weekly_ticket ticket_keys", int((snap_weekly_version_rows(snap_big, 3) or {}).get("ticket_keys") or 0), 10507)
        # rules.materialize emits one row per week for every ticket already created before that week's end:
        # cumulative new tickets per week = 1, 5, 1764, 3481, 5218, 6972, 8763, 10506, 10507 -> sum 47217
        d.eq("big-v3: v3 weekly_ticket rows_count (sum of cumulative created tickets per week)", int((snap_weekly_version_rows(snap_big, 3) or {}).get("rows_count") or 0), 47217)
        assert_views_match_state(d, "big", snap_big, "big")
        st = run_status_cmd(d, "after-big-v3")
        sd = _status_digest(st)
        d.eq("big-v3: status published_version", sd["published_version"], 3)
        d.eq("big-v3: status active_imports", sd["active_imports"], 0)
        d.eq("big-v3: status import_batches", sd["import_batches"], 5)
        check_health(d, "big-v3: Metabase healthy")
        val = run_validate(d, "big", "big")
        ver = run_verify(d, "big", "big")
        rec = {
            "run_id": d.run_id, "db_port": d.db_port, "web_port": d.web_port,
            "scenario": "crash_stage=before_commit with 20s hold, observed from a second connection, then recovered and published as v3 (29826 events / 10507 tickets / 9 weeks)",
            "crash_import": {"report": hold_report, "rc": rc_bg, "seconds": secs_bg, "log": str(bg["log"]), "out": (out_bg or "")[-4000:]},
            "backup_refusal": refusal,
            "recovery_import": entry_b,
            "recovery_report": rep_b,
            "state_after_recovery": {
                "published_version": snap_published_version(snap_big),
                "import_batches": snap_big["import_batches"],
                "snapshot_versions": snap_big["snapshot_versions"],
                "snapshot_log": snap_big["snapshot_log"],
                "ticket_event_count": snap_big["ticket_event_count"],
                "ticket_event_by_batch": snap_big["ticket_event_by_batch"],
                "raw_event_by_batch": snap_big["raw_event_by_batch"],
                "reject_rows": snap_big["reject_rows"],
                "weekly_ticket_by_version": snap_big["weekly_ticket_by_version"],
                "published_status": snap_big["published_status"],
                "weekly_totals": snap_big["weekly_totals"],
                "followup_0601": snap_big["followup_0601"],
                "pending_0601": snap_big["pending_0601"],
                "status": sd,
            },
            "validate": val, "verify": ver,
        }
        _write_evidence(d, "m07-interrupt-before-commit.json", rec)
    return rec


# --------------------------------------------------------------------------
# phase 4: rollback 3->2, 2->1, renamed duplicate, conflict, late duplicate, extra -> v4
# --------------------------------------------------------------------------
def _rollback_step(d: Drill, to_version: int, actor: str, reason: str, report_path: Path, log_name: str) -> dict:
    rc, obj, out, err = d.run_ps(
        "rollback",
        ["-RunId", d.run_id, "-ToVersion", str(to_version), "-Actor", actor, "-Reason", reason,
         "-ReportPath", str(report_path), "-Json"],
        log_name=log_name, check_rc=(0,), timeout=240,
    )
    obj = obj or {}
    d.eq("rollback to v%d: rollback.ps1 rc" % to_version, rc, 0)
    d.eq("rollback to v%d: ok" % to_version, obj.get("ok"), True)
    d.eq("rollback to v%d: to_version" % to_version, obj.get("to_version"), to_version)
    snap = obj.get("snapshot") or {}
    d.eq("rollback to v%d: snapshot action" % to_version, snap.get("action"), "ROLLBACK")
    d.eq("rollback to v%d: snapshot to_version" % to_version, snap.get("to_version"), to_version)
    return {"rc": rc, "to_version": to_version, "actor": actor, "reason": reason, "result": obj, "snapshot_result": snap, "report": str(report_path)}


def _assert_rollback_state(d: Drill, prefix: str, snap: dict, to_version: int, from_version: int, actor: str, reason: str,
                           fixture: str, log_count: int):
    d.eq(prefix + ": pointer -> v%d" % to_version, snap_published_version(snap), to_version)
    tgt = snap_version(snap, to_version) or {}
    d.eq(prefix + ": target v%d published" % to_version, tgt.get("status"), "published")
    d.check(prefix + ": target v%d superseded_at NULL" % to_version, tgt.get("superseded_at_utc") is None, "superseded_at_utc=%r" % (tgt.get("superseded_at_utc"),))
    for v in snap["snapshot_versions"]:
        ver = int(v["snapshot_version"])
        if ver == to_version:
            continue
        d.eq("%s: v%d superseded" % (prefix, ver), v.get("status"), "superseded")
        d.check("%s: v%d superseded_at_utc set" % (prefix, ver), v.get("superseded_at_utc") is not None, "superseded_at_utc=%r" % (v.get("superseded_at_utc"),))
    logs = snap["snapshot_log"]
    d.eq(prefix + ": snapshot_log rows", len(logs), log_count)
    last = snap_last_log(snap) or {}
    d.eq(prefix + ": last log action", last.get("action"), "ROLLBACK")
    d.eq(prefix + ": last log snapshot_version", int(last.get("snapshot_version") or 0), to_version)
    d.eq(prefix + ": last log from_version", int(last.get("from_version") or 0), from_version)
    d.eq(prefix + ": last log to_version", int(last.get("to_version") or 0), to_version)
    d.eq(prefix + ": last log actor", last.get("actor"), actor)
    d.eq(prefix + ": last log reason", last.get("reason"), reason)
    d.check(prefix + ": last log batch_id NULL", last.get("batch_id") is None, "batch_id=%r" % (last.get("batch_id"),))
    d.check(prefix + ": last log created_at_utc set", last.get("created_at_utc") is not None, "created_at_utc=%r" % (last.get("created_at_utc"),))
    ps = snap_published_status(snap) or {}
    d.eq(prefix + ": v_published_status snapshot_version", int(ps.get("snapshot_version") or 0), to_version)
    d.eq(prefix + ": v_published_status fixture_name", str(ps.get("fixture_name") or ""), fixture)
    assert_views_match_state(d, prefix, snap, fixture)


def _state_summary(snap: dict) -> dict:
    return {
        "captured_at_utc": snap.get("captured_at_utc"),
        "published_version": snap_published_version(snap),
        "snapshot_versions": snap["snapshot_versions"],
        "snapshot_batch": snap["snapshot_batch"],
        "version_member_events": snap["version_member_events"],
        "snapshot_log": snap["snapshot_log"],
        "import_batches": snap["import_batches"],
        "ticket_event_count": snap["ticket_event_count"],
        "ticket_event_by_batch": snap["ticket_event_by_batch"],
        "published_status": snap["published_status"],
        # DEF-03 detail-view isolation evidence (v_ticket_timeline / v_event_detail)
        "timeline_summary": snap["timeline_summary"],
        "timeline_by_batch": snap["timeline_by_batch"],
        "timeline_event_ids": snap["timeline_event_ids"],
        "timeline_d02_event": snap["timeline_d02_event"],
        "timeline_extra_event": snap["timeline_extra_event"],
        "event_detail_summary": snap["event_detail_summary"],
        "event_detail_by_batch": snap["event_detail_by_batch"],
        "event_detail_event_ids": snap["event_detail_event_ids"],
        "event_detail_d02_event": snap["event_detail_d02_event"],
        "event_detail_extra_event": snap["event_detail_extra_event"],
        "event_detail_0601_resolve_reopen": snap["event_detail_0601_resolve_reopen"],
        "event_detail_week_0608_count": snap["event_detail_week_0608_count"],
        "event_detail_week_0608_rows": snap["event_detail_week_0608_rows"],
    }


def phase4_rollback_and_extra(d: Drill) -> dict:
    rec: dict = {}
    actor = "m07-drill"
    with d.phase_ctx("phase4_rollback_and_extra"):
        # DEF-03 semantics: the event set of a published version is the set of batches
        # recorded in snapshot_batch (inherited from the pointer version plus the
        # publishing batch). Rollback only moves published_snapshot; ticket_event keeps
        # every physical row from superseded batches. Therefore duplicate/conflict checks
        # against the late/golden rows run while v3 (golden+late+big) is published; after
        # rolling back to v1 a re-import of late would NOT be a duplicate (the late batch
        # is not a member of v1) and would publish a new version.
        d.note("phase4: renamed-late duplicate, conflict and late-again duplicate at v3 (big); then rollback 3->2 (late), rollback 2->1 (golden), then extra -> v4 (v1 members + extra)")
        # baseline state after phase 3: v3 published (members batch2 golden + batch3 late + batch5 big)
        snap_start = db_snapshot()
        d.eq("phase4 start: pointer is v3", snap_published_version(snap_start), 3)
        d.eq("phase4 start: snapshot_log rows", len(snap_start["snapshot_log"]), 3)
        d.eq("phase4 start: import_batch rows", len(snap_start["import_batches"]), 5)
        d.eq("phase4 start: ticket_event rows", snap_start["ticket_event_count"], 29826)
        d.eq("phase4 start: snapshot_version rows", len(snap_start["snapshot_versions"]), 3)
        d.eq("phase4 start: v1 member batches", snap_version_members(snap_start, 1), [2])
        d.eq("phase4 start: v2 member batches", snap_version_members(snap_start, 2), [2, 3])
        d.eq("phase4 start: v3 member batches", snap_version_members(snap_start, 3), [2, 3, 5])
        d.eq("phase4 start: member event counts v1/v2/v3", [snap_version_member_events(snap_start, v) for v in (1, 2, 3)], [11, 12, 29826])
        assert_big_detail_views(d, "phase4 start (v3 big)", snap_start)
        # ---- (a) renamed copy of the late CSV while v3 is published -> duplicate, nothing published ----
        late_csv = config.fixture_dir("late") / "events.csv"
        renamed_dir = HOME / "downloads" / "renamed-m07" / "late"
        renamed_dir.mkdir(parents=True, exist_ok=True)
        renamed_csv = renamed_dir / "events-late-renamed.csv"
        shutil.copyfile(late_csv, renamed_csv)
        d.check("renamed-late: copy sha256 equals fixtures/late/events.csv", sha256_file(renamed_csv) == sha256_file(late_csv), "copy=%s orig=%s" % (sha256_file(renamed_csv), sha256_file(late_csv)))
        entry_a, rep_a = d.run_import(
            "renamed-late-duplicate", "late", csv_path=renamed_csv,
            report_path=EVIDENCE / "m07-renamed-late-duplicate.json", check_rc=(0,), timeout=300,
        )
        d.eq("renamed-late: import.ps1 exit code", entry_a["rc"], 0)
        d.eq("renamed-late: outcome", entry_a["outcome"], "duplicate")
        d.eq("renamed-late: status", entry_a["status"], "duplicate")
        d.eq("renamed-late: published", entry_a["published"], False)
        d.eq("renamed-late: fixture_name", entry_a["fixture_name"], "late")
        d.eq("renamed-late: file_name", entry_a["file_name"], "events-late-renamed.csv")
        d.eq("renamed-late: before_version (current published v3)", entry_a["before_version"], 3)
        d.eq("renamed-late: after_version", entry_a["after_version"], 3)
        d.eq("renamed-late: candidate_version (derived: duplicate -> before_version+1)", entry_a["candidate_version"], 4)
        d.eq("renamed-late: counts (input,new,dup,rej,blk)", (entry_a["input_rows"], entry_a["new_rows"], entry_a["duplicate_rows"], entry_a["rejected_rows"], entry_a["blocked_rows"]), (1, 0, 1, 0, 0))
        d.check("renamed-late: error_code NULL", entry_a["error_code"] is None, "error_code=%r" % (entry_a["error_code"],))
        snap_r = db_snapshot()
        d.checkpoint("phase4_renamed_late_duplicate", snap_r)
        d.eq("renamed-late: pointer unchanged at v3", snap_published_version(snap_r), 3)
        d.eq("renamed-late: snapshot_version rows unchanged", len(snap_r["snapshot_versions"]), 3)
        d.eq("renamed-late: snapshot_log unchanged", snap_log_actions(snap_r), snap_log_actions(snap_start))
        d.eq("renamed-late: snapshot_log row count", len(snap_r["snapshot_log"]), 3)
        d.eq("renamed-late: snapshot_batch unchanged", snap_r["snapshot_batch"], snap_start["snapshot_batch"])
        d.eq("renamed-late: ticket_event rows unchanged", snap_r["ticket_event_count"], snap_start["ticket_event_count"])
        d.eq("renamed-late: import_batch rows", len(snap_r["import_batches"]), 6)
        rb_a = snap_batch(snap_r, entry_a.get("batch_id")) or {}
        d.eq("renamed-late: DB batch status", rb_a.get("status"), "duplicate")
        d.eq("renamed-late: DB batch file_name", rb_a.get("file_name"), "events-late-renamed.csv")
        d.eq("renamed-late: DB batch before/after version", (rb_a.get("before_version"), rb_a.get("after_version")), (3, 3))
        d.eq("renamed-late: DB batch duplicate_rows", int(rb_a.get("duplicate_rows") or 0), 1)
        d.eq("renamed-late: DB batch new_rows", int(rb_a.get("new_rows") or 0), 0)
        assert_views_match_state(d, "renamed-late", snap_r, "big")
        check_health(d, "renamed-late: Metabase healthy")
        val_a = run_validate(d, "renamed-late-big", "big")
        # ---- (b) conflict fixture (same key, different content) -> rejected atomically at v3 ----
        conflict_exp = read_json_file(config.fixture_dir("conflict") / "expected.json") or {}
        exp_pairs = None
        for variant in (conflict_exp.get("batches") or []):
            if variant.get("outcome") == "rejected" and variant.get("input_rows") == 3 and variant.get("rejected_rows") == 2 and variant.get("blocked_rows") == 1:
                exp_pairs = sorted((int(r["row_no"]), str(r["error_code"])) for r in (variant.get("reject_rows") or []))
                break
        d.check("conflict: expected reject_rows loaded from expected.json", exp_pairs == [(0, "BATCH_REJECTED"), (2, "CONFLICT_KEY_CONTENT"), (3, "BLOCKED_BY_BATCH"), (4, "CONFLICT_KEY_CONTENT")], "pairs=%r" % (exp_pairs,))
        snap_cf0 = db_snapshot()
        entry_b, rep_b = d.run_import(
            "conflict-rejected", "conflict",
            report_path=EVIDENCE / "m07-conflict-rejected.json", check_rc=(0,), timeout=300,
        )
        d.eq("conflict: import.ps1 exit code", entry_b["rc"], 0)
        d.eq("conflict: outcome", entry_b["outcome"], "rejected")
        d.eq("conflict: status", entry_b["status"], "rejected")
        d.eq("conflict: published", entry_b["published"], False)
        d.eq("conflict: error_code", entry_b["error_code"], "BATCH_REJECTED")
        d.eq("conflict: before_version (current published v3)", entry_b["before_version"], 3)
        d.check("conflict: after_version NULL", entry_b["after_version"] is None, "after_version=%r" % (entry_b["after_version"],))
        d.eq("conflict: candidate_version (derived: rejected -> before_version+1)", entry_b["candidate_version"], 4)
        d.eq("conflict: counts (input,new,dup,rej,blk)", (entry_b["input_rows"], entry_b["new_rows"], entry_b["duplicate_rows"], entry_b["rejected_rows"], entry_b["blocked_rows"]), (3, 0, 0, 2, 1))
        got_pairs = sorted((int(r["row_no"]), str(r["error_code"])) for r in (entry_b.get("reject_rows") or []))
        d.eq("conflict: report reject_rows (row_no, error_code)", got_pairs, exp_pairs)
        snap_cf = db_snapshot()
        d.checkpoint("phase4_conflict_rejected", snap_cf)
        d.eq("conflict: pointer unchanged at v3", snap_published_version(snap_cf), 3)
        d.eq("conflict: snapshot_version rows unchanged", len(snap_cf["snapshot_versions"]), 3)
        d.eq("conflict: snapshot_log unchanged", snap_log_actions(snap_cf), snap_log_actions(snap_cf0))
        d.eq("conflict: snapshot_batch unchanged", snap_cf["snapshot_batch"], snap_cf0["snapshot_batch"])
        d.eq("conflict: ticket_event rows unchanged", snap_cf["ticket_event_count"], snap_cf0["ticket_event_count"])
        d.eq("conflict: ticket G not in ticket_event", snap_cf["conflict_ticket_event_count"], 0)
        d.eq("conflict: import_batch rows", len(snap_cf["import_batches"]), 7)
        rb_b = snap_batch(snap_cf, entry_b.get("batch_id")) or {}
        d.eq("conflict: DB batch status", rb_b.get("status"), "rejected")
        d.eq("conflict: DB batch error_code", rb_b.get("error_code"), "BATCH_REJECTED")
        d.eq("conflict: DB batch counts (in,new,dup,rej,blk)", (int(rb_b.get("input_rows") or 0), int(rb_b.get("new_rows") or 0), int(rb_b.get("duplicate_rows") or 0), int(rb_b.get("rejected_rows") or 0), int(rb_b.get("blocked_rows") or 0)), (3, 0, 0, 2, 1))
        d.eq("conflict: DB reject_row rows", sorted((int(r["row_no"]), str(r["error_code"])) for r in snap_cf["reject_rows"] if int(r["batch_id"]) == int(entry_b.get("batch_id") or 0)), exp_pairs)
        raw_cf = db_rows("migrate", "ops_dw", "SELECT row_no, parse_status, error_code FROM raw_event WHERE batch_id = %s ORDER BY row_no", (entry_b.get("batch_id"),))
        d.eq("conflict: raw_event parse_status by row", sorted((int(r["row_no"]), str(r["parse_status"])) for r in raw_cf), [(2, "rejected"), (3, "blocked"), (4, "rejected")])
        assert_views_match_state(d, "conflict", snap_cf, "big")
        check_health(d, "conflict: Metabase healthy")
        val_b = run_validate(d, "conflict-big", "big")
        # ---- (c) re-import late while v3 is published: duplicate because batch3 is a member of v3 ----
        snap_la0 = db_snapshot()
        entry_c, rep_c = d.run_import(
            "late-again-duplicate", "late",
            report_path=EVIDENCE / "m07-late-again-duplicate.json", check_rc=(0,), timeout=300,
        )
        d.eq("late-again: import.ps1 exit code", entry_c["rc"], 0)
        d.eq("late-again: outcome", entry_c["outcome"], "duplicate")
        d.eq("late-again: status", entry_c["status"], "duplicate")
        d.eq("late-again: published", entry_c["published"], False)
        d.eq("late-again: before/after version", (entry_c["before_version"], entry_c["after_version"]), (3, 3))
        d.eq("late-again: candidate_version (derived: duplicate -> before_version+1)", entry_c["candidate_version"], 4)
        d.eq("late-again: counts (input,new,dup,rej,blk)", (entry_c["input_rows"], entry_c["new_rows"], entry_c["duplicate_rows"], entry_c["rejected_rows"], entry_c["blocked_rows"]), (1, 0, 1, 0, 0))
        snap_la = db_snapshot()
        d.checkpoint("phase4_late_again_duplicate", snap_la)
        d.eq("late-again: pointer still v3", snap_published_version(snap_la), 3)
        d.eq("late-again: snapshot_version rows unchanged", len(snap_la["snapshot_versions"]), 3)
        d.eq("late-again: snapshot_log unchanged", snap_log_actions(snap_la), snap_log_actions(snap_la0))
        d.eq("late-again: snapshot_batch unchanged", snap_la["snapshot_batch"], snap_la0["snapshot_batch"])
        d.eq("late-again: ticket_event rows unchanged", snap_la["ticket_event_count"], snap_la0["ticket_event_count"])
        d.eq("late-again: import_batch rows", len(snap_la["import_batches"]), 8)
        rb_c = snap_batch(snap_la, entry_c.get("batch_id")) or {}
        d.eq("late-again: DB batch status", rb_c.get("status"), "duplicate")
        d.eq("late-again: DB batch before/after version", (rb_c.get("before_version"), rb_c.get("after_version")), (3, 3))
        assert_views_match_state(d, "late-again", snap_la, "big")
        val_c = run_validate(d, "late-again-big", "big")
        # ---- (d) rollback 3 -> 2 (late): pointer only, membership untouched ----
        reason_d = "M07 drill: rollback v3 -> v2 (late) to verify published pointer + views revert (snapshot_batch unchanged)"
        rb_d = _rollback_step(d, 2, actor, reason_d, EVIDENCE / "m07-rollback-3to2.json", "rollback-3to2")
        d.eq("rollback 3->2: snapshot from_version", rb_d["snapshot_result"].get("from_version"), 3)
        snap_rb2 = db_snapshot()
        d.checkpoint("phase4_rollback_to_v2", snap_rb2)
        _assert_rollback_state(d, "rollback-to-v2", snap_rb2, 2, 3, actor, reason_d, "late", 4)
        assert_f1_late(d, snap_rb2)
        d.eq("rollback-to-v2: ticket_event rows unchanged (physical history kept)", snap_rb2["ticket_event_count"], 29826)
        d.eq("rollback-to-v2: snapshot_version rows unchanged", len(snap_rb2["snapshot_versions"]), 3)
        d.eq("rollback-to-v2: snapshot_batch unchanged by rollback", snap_rb2["snapshot_batch"], snap_la["snapshot_batch"])
        d.eq("rollback-to-v2: v2 member batches", snap_version_members(snap_rb2, 2), [2, 3])
        d.eq("rollback-to-v2: member event counts v1/v2/v3", [snap_version_member_events(snap_rb2, v) for v in (1, 2, 3)], [11, 12, 29826])
        st_d = run_status_cmd(d, "after-rollback-to-v2")
        st_dd = _status_digest(st_d)
        d.eq("rollback-to-v2: status published_version", st_dd["published_version"], 2)
        d.eq("rollback-to-v2: status active_imports", st_dd["active_imports"], 0)
        check_health(d, "rollback-to-v2: Metabase healthy")
        # view isolation at v2: only batches 2 (golden) + 3 (late) are exposed (12 events); big rows invisible
        assert_detail_views(
            d, "rollback-to-v2", snap_rb2, version=2,
            event_ids=_fixture_event_ids("golden") + _fixture_event_ids("late"),
            ticket_keys=6,
            timeline_batches=[(2, 11), (3, 1)], detail_batches=[(2, 11), (3, 1)],
            week_0608_rows=[("helpdesk:F", "EVT-HELPDESK-F-01", "CREATE", 2, 1, "2026-06-08 00:00:00")],
            include_d02=True, include_extra=False,
        )
        val_d = run_validate(d, "rollback-to-v2-late", "late")
        ver_d = run_verify(d, "rollback-to-v2-late", "late")
        # ---- (e) rollback 2 -> 1 (golden): pointer only, late/big rows stay physically in ticket_event ----
        reason_e = "M07 drill: rollback v2 -> v1 (golden) to verify rollback chain (snapshot_batch unchanged)"
        rb_e = _rollback_step(d, 1, actor, reason_e, EVIDENCE / "m07-rollback-2to1.json", "rollback-2to1")
        d.eq("rollback 2->1: snapshot from_version", rb_e["snapshot_result"].get("from_version"), 2)
        snap_rb1 = db_snapshot()
        d.checkpoint("phase4_rollback_to_v1", snap_rb1)
        _assert_rollback_state(d, "rollback-to-v1", snap_rb1, 1, 2, actor, reason_e, "golden", 5)
        assert_f1_golden(d, snap_rb1)
        d.eq("rollback-to-v1: snapshot_log actions", snap_log_actions(snap_rb1), [("PUBLISH", None, 1), ("PUBLISH", 1, 2), ("PUBLISH", 2, 3), ("ROLLBACK", 3, 2), ("ROLLBACK", 2, 1)])
        d.eq("rollback-to-v1: ticket_event rows unchanged (late/big rows still physically present)", snap_rb1["ticket_event_count"], 29826)
        d.eq("rollback-to-v1: ticket_event by batch", [(int(r["batch_id"]), int(r["n"])) for r in snap_rb1["ticket_event_by_batch"] if int(r["n"]) > 0], [(2, 11), (3, 1), (5, 29814)])
        d.eq("rollback-to-v1: snapshot_batch unchanged by rollback", snap_rb1["snapshot_batch"], snap_la["snapshot_batch"])
        d.eq("rollback-to-v1: v1 member batches", snap_version_members(snap_rb1, 1), [2])
        d.eq("rollback-to-v1: member event counts v1/v2/v3", [snap_version_member_events(snap_rb1, v) for v in (1, 2, 3)], [11, 12, 29826])
        d.eq("rollback-to-v1: v1 weekly_ticket ticket_keys (old materialization kept)", int((snap_weekly_version_rows(snap_rb1, 1) or {}).get("ticket_keys") or 0), 6)
        st_e = run_status_cmd(d, "after-rollback-to-v1")
        st_ed = _status_digest(st_e)
        d.eq("rollback-to-v1: status published_version", st_ed["published_version"], 1)
        d.eq("rollback-to-v1: status active_imports", st_ed["active_imports"], 0)
        check_health(d, "rollback-to-v1: Metabase healthy")
        # view isolation at v1: only batch 2 (golden, 11 events); late D REPLY and big rows invisible
        assert_detail_views(
            d, "rollback-to-v1", snap_rb1, version=1,
            event_ids=_fixture_event_ids("golden"),
            ticket_keys=6,
            timeline_batches=[(2, 11)], detail_batches=[(2, 11)],
            week_0608_rows=[("helpdesk:F", "EVT-HELPDESK-F-01", "CREATE", 2, 1, "2026-06-08 00:00:00")],
            include_d02=False, include_extra=False,
        )
        val_e = run_validate(d, "rollback-to-v1-golden", "golden")
        ver_e = run_verify(d, "rollback-to-v1-golden", "golden")
        # ---- (f) extra CREATE row on top of rolled-back v1 -> new version v4 = v1 members + extra ----
        extra_dir = EVIDENCE / "m07-extra"
        extra_dir.mkdir(parents=True, exist_ok=True)
        extra_csv = extra_dir / "rollback_extra.csv"
        golden_csv = config.fixture_dir("golden") / "events.csv"
        with open(golden_csv, "r", encoding="utf-8", newline="") as fh:
            header = next(csv.reader(fh))
        extra_values = {
            "source": "helpdesk",
            "event_id": "EXTRA-CREATE-1",
            "ticket_id": "EXTRA-1",
            "site": "华东站点",
            "team": "实施一组",
            "priority": "P2",
            "event_type": "CREATE",
            "occurred_at": "2026-06-08T09:00:00+08:00",
            "ingested_at": "2026-06-08T09:00:30+08:00",
        }
        d.eq("extra: golden CSV header", header, list(extra_values.keys()))
        with open(extra_csv, "w", encoding="utf-8", newline="") as fh:
            w = csv.writer(fh, lineterminator="\n")
            w.writerow(header)
            w.writerow([extra_values[h] for h in header])
        d.evidence_files["rollback_extra.csv"] = str(extra_csv)
        snap_f0 = db_snapshot()
        entry_f, rep_f = d.run_import(
            "extra-v4", "extra", csv_path=extra_csv,
            report_path=EVIDENCE / "m07-extra-v4.json", check_rc=(0,), timeout=300,
        )
        d.eq("extra-v4: import.ps1 exit code", entry_f["rc"], 0)
        d.eq("extra-v4: outcome", entry_f["outcome"], "committed")
        d.eq("extra-v4: published", entry_f["published"], True)
        d.eq("extra-v4: fixture_name", entry_f["fixture_name"], "extra")
        d.eq("extra-v4: file_name", entry_f["file_name"], "rollback_extra.csv")
        d.eq("extra-v4: before_version (rolled-back pointer v1)", entry_f["before_version"], 1)
        d.eq("extra-v4: after_version (MAX(snapshot_version)+1 = 4)", entry_f["after_version"], 4)
        d.eq("extra-v4: candidate_version (derived: committed -> after_version)", entry_f["candidate_version"], 4)
        d.eq("extra-v4: counts (input,new,dup,rej,blk)", (entry_f["input_rows"], entry_f["new_rows"], entry_f["duplicate_rows"], entry_f["rejected_rows"], entry_f["blocked_rows"]), (1, 1, 0, 0, 0))
        d.check("extra-v4: error_code NULL", entry_f["error_code"] is None, "error_code=%r" % (entry_f["error_code"],))
        pub = rep_f.get("publish") or {}
        d.eq("extra-v4: publish action", pub.get("action"), "PUBLISH")
        d.eq("extra-v4: publish from_version", pub.get("from_version"), 1)
        d.eq("extra-v4: publish to_version", pub.get("to_version"), 4)
        cand = rep_f.get("candidate") or {}
        d.eq("extra-v4: candidate counts (event,ticket,week) = golden v1 events + EXTRA-1", (cand.get("event_count"), cand.get("ticket_count"), cand.get("week_count")), (12, 7, 3))
        # load.py reports candidate/publish timestamps in ISO-8601 Z form ("2026-06-08T01:00:00Z"); DB DATETIME
        # columns (snapshot_version / views) use the space form ("2026-06-08 01:00:00"). Normalize the ISO report
        # values here instead of mixing the two formats (attempt 7 failed on the wrong format expectation).
        d.eq("extra-v4: candidate cutoff_utc (ISO report value)", str(cand.get("data_cutoff_utc") or ""), "2026-06-08T01:00:00Z")
        d.eq("extra-v4: candidate cutoff_local starts 2026-06-08 09:00", str(cand.get("data_cutoff_local") or "").replace("T", " ")[:16], "2026-06-08 09:00")
        d.check("extra-v4: candidate reconciliation clean", not (cand.get("reconciliation_errors") or []), "errors=%r" % (cand.get("reconciliation_errors"),))
        snap_v4 = db_snapshot()
        d.checkpoint("phase4_v4_extra", snap_v4)
        d.eq("extra-v4: pointer -> v4", snap_published_version(snap_v4), 4)
        for v in (1, 2, 3):
            rowv = snap_version(snap_v4, v) or {}
            d.eq("extra-v4: v%d superseded" % v, rowv.get("status"), "superseded")
            d.check("extra-v4: v%d superseded_at_utc set" % v, rowv.get("superseded_at_utc") is not None, "superseded_at_utc=%r" % (rowv.get("superseded_at_utc"),))
        v4 = snap_version(snap_v4, 4) or {}
        d.eq("extra-v4: v4 published", v4.get("status"), "published")
        d.eq("extra-v4: v4 batch_id == extra batch", int(v4.get("batch_id") or 0), int(entry_f.get("batch_id") or 0))
        d.eq("extra-v4: v4 counts (event,ticket,week)", (int(v4.get("event_count") or 0), int(v4.get("ticket_count") or 0), int(v4.get("week_count") or 0)), (12, 7, 3))
        d.eq("extra-v4: v4 data_cutoff_utc", str(v4.get("data_cutoff_utc") or ""), "2026-06-08 01:00:00")
        d.eq("extra-v4: snapshot_version rows", len(snap_v4["snapshot_versions"]), 4)
        d.eq("extra-v4: snapshot_log actions", snap_log_actions(snap_v4), [("PUBLISH", None, 1), ("PUBLISH", 1, 2), ("PUBLISH", 2, 3), ("ROLLBACK", 3, 2), ("ROLLBACK", 2, 1), ("PUBLISH", 1, 4)])
        last = snap_last_log(snap_v4) or {}
        d.eq("extra-v4: last log action", last.get("action"), "PUBLISH")
        d.eq("extra-v4: last log snapshot_version", int(last.get("snapshot_version") or 0), 4)
        d.eq("extra-v4: last log from_version", int(last.get("from_version") or 0), 1)
        d.eq("extra-v4: last log to_version", int(last.get("to_version") or 0), 4)
        d.eq("extra-v4: last log batch_id == extra batch", int(last.get("batch_id") or 0), int(entry_f.get("batch_id") or 0))
        d.check("extra-v4: last log actor set", bool(last.get("actor")), "actor=%r" % (last.get("actor"),))
        # DEF-03 membership: v4 is built on top of the rolled-back pointer version v1, whose only member is
        # batch2 (golden); load.py copies the before_version members into snapshot_batch for the new version and
        # adds the new batch, so v4 gets BOTH (4, batch2) and (4, batch9).  Superseded batches 3 (late) and
        # 5 (big) stay physically in ticket_event but are never members of v4.
        # (attempt8 fix: the earlier expectation below forgot (4, batch2); the actual rows are correct.)
        d.eq("extra-v4: snapshot_batch rows", snap_v4["snapshot_batch"], snap_f0["snapshot_batch"] + [{"snapshot_version": 4, "batch_id": 2}, {"snapshot_version": 4, "batch_id": int(entry_f.get("batch_id") or 0)}])
        d.eq("extra-v4: v4 member batches = v1 members + extra batch", snap_version_members(snap_v4, 4), [2, int(entry_f.get("batch_id") or 0)])
        d.eq("extra-v4: member event counts v1/v2/v3/v4", [snap_version_member_events(snap_v4, v) for v in (1, 2, 3, 4)], [11, 12, 29826, 12])
        d.eq("extra-v4: ticket_event rows (physical history keeps late/big rows)", snap_v4["ticket_event_count"], 29827)
        d.eq("extra-v4: ticket_event by batch", [(int(r["batch_id"]), int(r["n"])) for r in snap_v4["ticket_event_by_batch"] if int(r["n"]) > 0], [(2, 11), (3, 1), (5, 29814), (9, 1)])
        d.eq("extra-v4: EXTRA-1 ticket_event row count", len(snap_v4["extra_ticket_event"]), 1)
        if snap_v4["extra_ticket_event"]:
            et = snap_v4["extra_ticket_event"][0]
            # ticket_event stores the normalized dimension CODES (east/team1); the Chinese names live in dim_site/dim_team
            d.eq("extra-v4: EXTRA-1 event fields (site_code/team_code are dim codes)", (et.get("source"), et.get("event_id"), et.get("ticket_id"), et.get("site_code"), et.get("team_code"), et.get("priority"), et.get("event_type")), ("helpdesk", "EXTRA-CREATE-1", "EXTRA-1", "east", "team1", "P2", "CREATE"))
        d.eq("extra-v4: conflict ticket G still absent", snap_v4["conflict_ticket_event_count"], 0)
        d.eq("extra-v4: import_batch rows", len(snap_v4["import_batches"]), 9)
        d.eq("extra-v4: v4 weekly_ticket ticket_keys", int((snap_weekly_version_rows(snap_v4, 4) or {}).get("ticket_keys") or 0), 7)
        d.eq("extra-v4: v4 weekly_ticket rows_count", int((snap_weekly_version_rows(snap_v4, 4) or {}).get("rows_count") or 0), 13)
        # views: v4 = golden + EXTRA-1 only (v1 members + extra batch); late/big rows are not resurrected
        ps = snap_published_status(snap_v4) or {}
        golden_state = expected_state("golden")
        d.eq("extra-v4: v_published_status snapshot_version", int(ps.get("snapshot_version") or 0), 4)
        d.eq("extra-v4: v_published_status fixture_name", str(ps.get("fixture_name") or ""), "extra")
        d.eq("extra-v4: v_published_status file_name", str(ps.get("file_name") or ""), "rollback_extra.csv")
        d.eq("extra-v4: v_published_status counts (event,ticket,week)", (int(ps.get("event_count") or 0), int(ps.get("ticket_count") or 0), int(ps.get("week_count") or 0)), (12, 7, 3))
        d.eq("extra-v4: v_published_status data_cutoff_utc", str(ps.get("data_cutoff_utc") or ""), "2026-06-08 01:00:00")
        d.eq("extra-v4: v_published_status data_cutoff_local", str(ps.get("data_cutoff_local") or ""), "2026-06-08 09:00:00")
        d.eq("extra-v4: v_published_status data_cutoff_text", str(ps.get("data_cutoff_text") or ""), "2026-06-08 09:00")
        d.eq("extra-v4: v_published_status latest_week_start_text", str(ps.get("latest_week_start_text") or ""), "2026-06-08")
        d.eq("extra-v4: v_published_status latest_is_complete", int(ps.get("latest_is_complete") or 0), 0)
        golden_weeks = golden_state.get("weeks") or []
        got_weeks = [str(w["week_start"]) for w in (snap_v4["weekly_totals"] or [])]
        d.eq("extra-v4: v_weekly_summary weeks", got_weeks, [w["week_start"] for w in golden_weeks])
        d.eq("extra-v4: v_weekly_summary week count", len(got_weeks), 3)
        for w in golden_weeks:
            wk = w["week_start"]
            t = dict(w.get("totals") or {})
            if wk < EXTRA_WEEK:
                assert_week(d, "extra-v4 (unchanged from golden)", snap_v4, wk, t, "golden")
                continue
            # 06-08 is NOT golden's totals + a quiet EXTRA-1 row: v4's cutoff moves from 06-08 00:00 to
            # 06-08 09:00 Beijing (EXTRA-1's CREATE), which makes golden's still-unreplied tickets due/overdue:
            #   E  CREATE 06-07 23:30 P2 -> due 06-08 03:30 <= 09:00, open, no reply, not new this week -> overdue
            #   F  CREATE 06-08 00:00 P1 -> due 06-08 01:00 <= 09:00, open, no reply -> first_reply_due=1, overdue=1 (pending=0)
            #   EXTRA-1 CREATE 06-08 09:00 P2 -> due 06-08 13:00 > 09:00, open, no reply -> pending=1 (not due/overdue)
            # totals: open_start 4 (A,C,D,E), new 2 (F,EXTRA-1), resolved 0, reopened 0, open_end 6 (A,C,D,E,F,EXTRA-1),
            # met 0, due 1 (F), pending 1 (EXTRA-1), overdue 4 (A,D,E,F), first_reply_rate 0/1 = 0.00% (NOT NULL).
            adjusted = {
                "open_at_start": 4, "new_tickets": 2, "resolved_count": 0, "reopened_count": 0,
                "open_at_end": 6, "first_reply_met": 0, "first_reply_due": 1,
                "first_reply_pending": 1, "overdue_unreplied": 4,
                "first_reply_rate": {"rate_percent": 0.0},
            }
            assert_week(d, "extra-v4 (+EXTRA-1)", snap_v4, wk, adjusted, "golden")
        w_extra = snap_week(snap_v4, EXTRA_WEEK) or {}
        d.check("extra-v4: 06-08 first_reply_rate_pct is 0.0 (0/1)", w_extra.get("first_reply_rate_pct") is not None and abs(float(w_extra.get("first_reply_rate_pct")) - 0.0) < 0.005, "actual=%r" % (w_extra.get("first_reply_rate_pct"),))
        d.eq("extra-v4: 06-08 totals (open_start,new,res,reo,open_end,met,due,pending,overdue)", (int(w_extra.get("open_at_start") or 0), int(w_extra.get("new_tickets") or 0), int(w_extra.get("resolved_count") or 0), int(w_extra.get("reopened_count") or 0), int(w_extra.get("open_at_end") or 0), int(w_extra.get("first_reply_met") or 0), int(w_extra.get("first_reply_due") or 0), int(w_extra.get("first_reply_pending") or 0), int(w_extra.get("overdue_unreplied") or 0)), (4, 2, 0, 0, 6, 0, 1, 1, 4))
        d.eq("extra-v4: weekly_new_counts", [(str(r["week_start"]), int(r["n"])) for r in (snap_v4["weekly_new_counts"] or [])], [("2026-05-25", 1), ("2026-06-01", 4), ("2026-06-08", 2)])
        d.eq("extra-v4: v_weekly_new_list 06-08", snap_v4.get("weekly_new_extra_week"), ["helpdesk:EXTRA-1", "helpdesk:F"])
        d.eq("extra-v4: 06-01 weekly_new_list unchanged (4 tickets)", snap_v4.get("weekly_new_0601"), ["helpdesk:B", "helpdesk:C", "helpdesk:D", "helpdesk:E"])
        fw = snap_v4.get("followup_extra_week") or []
        d.eq("extra-v4: v_followup_list 06-08 ticket codes", [str(r["ticket_code"]) for r in fw], ["helpdesk:A", "helpdesk:C", "helpdesk:D", "helpdesk:E", "helpdesk:EXTRA-1", "helpdesk:F"])
        # cutoff 09:00 makes E (due 03:30) and F (due 01:00) overdue; only EXTRA-1 (due 13:00) is still pending
        d.eq("extra-v4: v_followup_list 06-08 overdue codes", sorted(str(r["ticket_code"]) for r in fw if int(r.get("is_overdue_unreplied") or 0) == 1), ["helpdesk:A", "helpdesk:D", "helpdesk:E", "helpdesk:F"])
        d.eq("extra-v4: v_followup_list 06-08 pending codes", sorted(str(r["ticket_code"]) for r in fw if int(r.get("is_first_reply_pending") or 0) == 1), ["helpdesk:EXTRA-1"])
        f_up = snap_v4.get("followup_extra") or []
        d.eq("extra-v4: v_followup_list 06-08 EXTRA-1 rows", len(f_up), 1)
        if f_up:
            fu = f_up[0]
            d.eq("extra-v4: EXTRA-1 followup flags (open,overdue,pending,last_status)", (int(fu.get("open_at_end") or 0), int(fu.get("is_overdue_unreplied") or 0), int(fu.get("is_first_reply_pending") or 0), str(fu.get("last_status_text") or "")), (1, 0, 1, "开放"))
        f_f = [r for r in fw if str(r.get("ticket_code")) == "helpdesk:F"]
        d.eq("extra-v4: v_followup_list 06-08 F row count", len(f_f), 1)
        if f_f:
            d.eq("extra-v4: F followup flags (open,overdue,pending,last_status)", (int(f_f[0].get("open_at_end") or 0), int(f_f[0].get("is_overdue_unreplied") or 0), int(f_f[0].get("is_first_reply_pending") or 0), str(f_f[0].get("last_status_text") or "")), (1, 1, 0, "开放"))
        pw = snap_v4.get("pending_extra_week") or []
        d.eq("extra-v4: v_pending_list 06-08 ticket codes", [str(r["ticket_code"]) for r in pw], ["helpdesk:EXTRA-1"])
        p_up = snap_v4.get("pending_extra") or []
        d.eq("extra-v4: v_pending_list 06-08 EXTRA-1 rows", len(p_up), 1)
        if p_up:
            pu = p_up[0]
            d.eq("extra-v4: EXTRA-1 pending row (open,last_status,due_local)", (int(pu.get("open_at_end") or 0), str(pu.get("last_status_text") or ""), str(pu.get("due_local") or "")), (1, "开放", "2026-06-08 13:00"))
        et_rows = snap_v4.get("extra_weekly_ticket") or []
        d.eq("extra-v4: weekly_ticket rows for EXTRA-1", len(et_rows), 1)
        if et_rows:
            r0 = et_rows[0]
            d.eq("extra-v4: EXTRA-1 weekly_ticket row (version,week,is_new,open,met,due,pending,overdue)", (int(r0.get("snapshot_version") or 0), str(r0.get("week_start") or ""), int(r0.get("is_new") or 0), int(r0.get("open_at_end") or 0), int(r0.get("is_first_reply_met") or 0), int(r0.get("is_first_reply_due") or 0), int(r0.get("is_first_reply_pending") or 0), int(r0.get("is_overdue_unreplied") or 0)), (4, "2026-06-08", 1, 1, 0, 0, 1, 0))
        st_f = run_status_cmd(d, "after-v4-extra")
        st_fd = _status_digest(st_f)
        d.eq("extra-v4: status published_version", st_fd["published_version"], 4)
        d.eq("extra-v4: status published_by_batch == extra batch", st_fd.get("published_by_batch"), int(entry_f.get("batch_id") or 0))
        d.eq("extra-v4: status active_imports", st_fd["active_imports"], 0)
        d.eq("extra-v4: status import_batches", st_fd["import_batches"], 9)
        check_health(d, "extra-v4: Metabase healthy")
        # view isolation at v4 (DEF-03): only v1 member batch 2 + extra batch 9 are exposed (12 events);
        # the superseded late (batch3) and big (batch5) physical rows must not leak into any view
        assert_detail_views(
            d, "extra-v4", snap_v4, version=4,
            event_ids=_fixture_event_ids("golden") + ["EXTRA-CREATE-1"],
            ticket_keys=7,
            timeline_batches=[(2, 11), (9, 1)], detail_batches=[(2, 11), (9, 1)],
            week_0608_rows=[
                ("helpdesk:F", "EVT-HELPDESK-F-01", "CREATE", 2, 1, "2026-06-08 00:00:00"),
                ("helpdesk:EXTRA-1", "EXTRA-CREATE-1", "CREATE", 9, 4, "2026-06-08 09:00:00"),
            ],
            include_d02=False, include_extra=True,
        )
        d.note("phase4: DEF-03 semantics verified: v4 = v1 member events (golden, 11) + EXTRA-1 (1) = 12 events / 7 tickets / 3 weeks / cutoff 2026-06-08 09:00 Beijing; late and big rows remain physically in ticket_event (29827 rows) but are not members of v4 (snapshot_batch v4 = [batch2, batch9]); 06-08 week with cutoff 09:00 = open_start 4, new 2, open_end 6, met 0, due 1 (F), pending 1 (EXTRA-1), overdue 4 (A,D,E,F), rate 0/1 = 0.00%; validate is not run after v4 because validate_state compares the expected fixture state")
        d.deviations.append({
            "item": "phase4 order: duplicate/conflict checks before rollback (DEF-03)",
            "expected_in_plan": "rollback 3->2 -> rollback 2->1 -> renamed late duplicate -> conflict -> late again duplicate -> extra",
            "actual": "renamed late duplicate, conflict rejected and late-again duplicate run while v3 (big) is published; then rollback 3->2 (late), rollback 2->1 (golden); then extra -> v4",
            "why": "under the new snapshot_batch membership (DEF-03) _load_existing only reads rows whose batch is a member of the published version. After rolling back to v1 the late batch is not a member, so re-importing late would COMMIT a new version instead of duplicate. At v3 the late row (batch3) is a member and the golden rows (batch2) are members, so duplicate/conflict detection is still exercised against real rows; the rollback steps then verify pointer + view reversion (and that snapshot_batch is unchanged).",
        })
        d.deviations.append({
            "item": "v4 materialization after rollback (DEF-03)",
            "expected_in_plan": "v4 = rolled-back target version (golden, 11 events) + extra row = 12 events / 7 tickets / 3 weeks / cutoff 2026-06-08 09:00 Beijing",
            "actual": "v4 = golden + EXTRA-1 = 12 events / 7 tickets / 3 weeks / cutoff 2026-06-08 09:00 Beijing; ticket_event keeps superseded late/big rows (29827 physical rows); snapshot_batch v4 = [batch2, batch9]; 06-08 = open_start 4, new 2, open_end 6, met 0, due 1, pending 1, overdue 4, rate 0/1 = 0.00%; 05-25 and 06-01 identical to golden",
            "why": "load.py builds the candidate from ticket_event rows whose batch is in snapshot_batch for the pointer version, inherits the pointer version members into snapshot_batch for the new version and numbers the version MAX(snapshot_version)+1 (4); rollback only moves published_snapshot and never deletes ticket_event rows.",
        })
        d.deviations.append({
            "item": "validate --fixture golden after v4",
            "expected_in_plan": "validate golden after extra import",
            "actual": "not run after v4",
            "why": "validate_state compares the published state against the expected fixture state; v4 is golden+extra (7 tickets / 12 events), so validate would fail on expected-vs-actual. DB/view assertions cover v4 instead.",
        })
        d.deviations.append({
            "item": "snapshot_log row count wording (6 rows, not 7)",
            "expected_in_plan": "snapshot_log 7 rows with 2 ROLLBACK entries",
            "actual": "snapshot_log has 6 rows (log_id 1, 2, 4, 5, 6, 7) including 2 ROLLBACK rows; max(log_id)=7",
            "why": "the crashed before_commit transaction in phase 3 consumed auto-increment log_id 3 and was rolled back, so log_id 3 is a gap. The 6 rows are PUBLISH x4 (None->1, 1->2, 2->3, 1->4) + ROLLBACK x2 (3->2, 2->1), consistent with uat.md B9; the '7' figure refers to max(log_id)=7 / the #7 entry (PUBLISH 1->4).",
        })
        d.deviations.append({
            "item": "setup-metabase invoked directly",
            "expected_in_plan": "scripts/setup-metabase.ps1",
            "actual": "python src/setup_metabase.py --run-id m07 ... --report <home>/logs/qa-m07/setup-metabase-report.json",
            "why": "scripts/setup-metabase.ps1 copies its report into repo evidence/M08/setup-metabase.json even when -RunId m07; calling the same Python CLI directly avoids overwriting the primary run M08 evidence",
        })
        d.deviations.append({
            "item": "preflight evidence flag",
            "expected_in_plan": "preflight.ps1 -RunId m07",
            "actual": "preflight.ps1 -RunId m07 -DbPort 13329 -WebPort 13003 -NoEvidence -Json (summary saved as m07-preflight.json)",
            "why": "plain preflight would overwrite the shared <home>/evidence/preflight.json that collect_evidence maps to M01/preflight.json",
        })
        d.deviations.append({
            "item": "candidate_version in import assertions (attempt 1 fix)",
            "expected_in_plan": "import report carries candidate_version on every outcome",
            "actual": "derived in the drill script: committed -> after_version (== publish.to_version); interrupted before_commit -> report candidate_version; rejected/duplicate -> before_version+1. load.py was not modified.",
            "why": "load.py only writes candidate_version in the crash_stage=before_commit interrupted report; committed reports use after_version and rejected reports only have before_version. Attempt 1 stopped at the first assertion (golden-v1 candidate_version=None); fixed by deriving the value in the drill script.",
        })
        d.deviations.append({
            "item": "extra-v4 06-08 week expectations (attempt 9 fix)",
            "expected_in_plan": "v4 06-08 week derived from golden 06-08 totals + EXTRA-1 (pending 2, overdue 2, due 0, rate NULL)",
            "actual": "06-08 = open_start 4, new 2 (F, EXTRA-1), open_end 6, met 0, due 1, pending 1, overdue 4, rate 0/1 = 0.00%",
            "why": "golden's cutoff is 2026-06-08 00:00 Beijing, but v4's cutoff is EXTRA-1's occurred_at = 2026-06-08 09:00 Beijing. That 9-hour shift makes E (CREATE 06-07 23:30 P2, due 03:30) and F (CREATE 06-08 00:00 P1, due 01:00) due-and-overdue instead of not-yet-due; only EXTRA-1 (CREATE 09:00 P2, due 13:00) is pending. The product code and DB/view values were correct; the test expectation copied golden's 00:00 numbers. Attempt 9 stopped at extra-v4 first_reply_due (actual=1 expected=0, 1316/1317).",
        })
        rec = {
            "run_id": d.run_id, "db_port": d.db_port, "web_port": d.web_port,
            "actor": actor,
            "renamed_late_duplicate": {"import": entry_a, "report": rep_a, "csv": str(renamed_csv), "csv_sha256": sha256_file(renamed_csv),
                                       "validate": val_a,
                                       "state": _state_summary(snap_r)},
            "conflict_rejected": {"import": entry_b, "report": rep_b, "validate": val_b,
                                   "expected_reject_rows": [{"row_no": r, "error_code": c} for r, c in (exp_pairs or [])],
                                   "state": dict(_state_summary(snap_cf), conflict_ticket_event_count=snap_cf["conflict_ticket_event_count"],
                                                   reject_rows=[r for r in snap_cf["reject_rows"] if int(r["batch_id"]) == int(entry_b.get("batch_id") or 0)])},
            "late_again_duplicate": {"import": entry_c, "report": rep_c, "validate": val_c,
                                      "state": _state_summary(snap_la)},
            "rollback_3_to_2": {"step": rb_d, "validate": val_d, "verify": ver_d,
                                 "state": dict(_state_summary(snap_rb2), status=st_dd, weekly_totals=snap_rb2["weekly_totals"],
                                                followup_0601=snap_rb2["followup_0601"], pending_0601=snap_rb2["pending_0601"])},
            "rollback_2_to_1": {"step": rb_e, "validate": val_e, "verify": ver_e,
                                 "state": dict(_state_summary(snap_rb1), status=st_ed, weekly_totals=snap_rb1["weekly_totals"],
                                                followup_0601=snap_rb1["followup_0601"], pending_0601=snap_rb1["pending_0601"])},
            "extra_v4": {"import": entry_f, "report": rep_f, "csv": str(extra_csv), "csv_sha256": sha256_file(extra_csv),
                         "csv_content": extra_csv.read_text(encoding="utf-8"),
                         "state": dict(_state_summary(snap_v4), status=st_fd, extra_ticket_event=snap_v4["extra_ticket_event"],
                                        weekly_totals=snap_v4["weekly_totals"], followup_0601=snap_v4["followup_0601"],
                                        pending_0601=snap_v4["pending_0601"], followup_extra=snap_v4["followup_extra"],
                                        pending_extra=snap_v4["pending_extra"], followup_extra_week=snap_v4["followup_extra_week"],
                                        pending_extra_week=snap_v4["pending_extra_week"], extra_weekly_ticket=snap_v4["extra_weekly_ticket"],
                                        weekly_new_counts=snap_v4["weekly_new_counts"], weekly_new_0601=snap_v4["weekly_new_0601"],
                                        weekly_new_extra_week=snap_v4["weekly_new_extra_week"])},
            "deviations": list(d.deviations),
        }
        _write_record(d, "rollback", rec)
        snap_log_rec = {
            "run_id": d.run_id, "db_port": d.db_port, "captured_at_utc": utc_now(),
            "note": "complete snapshot_log after the rollback chain and v4; ROLLBACK rows carry actor/reason and batch_id NULL; PUBLISH rows carry the publishing batch_id",
            "snapshot_log": snap_v4["snapshot_log"],
            "published": snap_v4["published"],
            "snapshot_versions": snap_v4["snapshot_versions"],
            "snapshot_batch": snap_v4["snapshot_batch"],
            "version_member_events": snap_v4["version_member_events"],
            "log_row_count": len(snap_v4["snapshot_log"]),
            "log_id_sequence": [int(r["log_id"]) for r in snap_v4["snapshot_log"]],
            "rollback_row_count": len([r for r in snap_v4["snapshot_log"] if str(r["action"]) == "ROLLBACK"]),
            "view_isolation_v4": {
                "timeline_summary": snap_v4["timeline_summary"],
                "timeline_by_batch": snap_v4["timeline_by_batch"],
                "timeline_event_ids": snap_v4["timeline_event_ids"],
                "event_detail_summary": snap_v4["event_detail_summary"],
                "event_detail_by_batch": snap_v4["event_detail_by_batch"],
                "event_detail_event_ids": snap_v4["event_detail_event_ids"],
                "event_detail_0601_resolve_reopen": snap_v4["event_detail_0601_resolve_reopen"],
                "event_detail_week_0608_rows": snap_v4["event_detail_week_0608_rows"],
            },
        }
        _write_record(d, "snapshot_log", snap_log_rec)
    return rec


# --------------------------------------------------------------------------
# phase 5: fixture matrix (destructive to ops_dw, runs last), stop, isolation
# --------------------------------------------------------------------------
def phase5_matrix_and_stop(d: Drill) -> dict:
    rec: dict = {}
    with d.phase_ctx("phase5_matrix_and_stop"):
        matrix_dir = EVIDENCE / "qa"
        matrix_dir.mkdir(parents=True, exist_ok=True)
        matrix_path = matrix_dir / "fixture-matrix.json"
        if matrix_path.exists():
            matrix_path.unlink()
        d.note("phase5: running qa_fixture_matrix.py on the live m07 MySQL port (drops/recreates ops_dw)")
        rc, mobj, out, err = d.run_py(
            "matrix",
            [_REPO / "src" / "qa_fixture_matrix.py", "--run-id", d.run_id + "-matrix", "--port", str(d.db_port), "--out", str(matrix_path)],
            report_path=matrix_path, check_rc=(0, 1), timeout=900, log_dir=EVIDENCE,
        )
        mobj = mobj or {}
        d.eq("fixture-matrix: rc", rc, 0)
        d.eq("fixture-matrix: passed", mobj.get("passed"), True)
        d.eq("fixture-matrix: groups_total", mobj.get("groups_total"), 13)
        d.eq("fixture-matrix: groups_failed", mobj.get("groups_failed"), 0)
        results = mobj.get("results") or []
        d.eq("fixture-matrix: results length", len(results), 13)
        bad = [r.get("group") for r in results if not r.get("ok")]
        d.eq("fixture-matrix: failed groups", bad, [])
        d.check("fixture-matrix: file exists", matrix_path.is_file(), "path=%s" % matrix_path)
        matrix_rec = {
            "run_id": d.run_id + "-matrix",
            "db_port": d.db_port,
            "note": "src/qa_fixture_matrix.py ran against the live m07 MySQL port after all M07 DB assertions were captured; it drops/recreates ops_dw (published state after this step is the matrix last group, not v4)",
            "rc": rc,
            "outcome": {k: mobj.get(k) for k in ("run_id", "db_port", "checked_at_utc", "groups_total", "groups_failed", "passed")},
            "groups": [{"group": r.get("group"), "ok": r.get("ok")} for r in results],
            "report": str(matrix_path),
            "report_sha256": sha256_file(matrix_path) if matrix_path.is_file() else None,
            "raw": mobj,
        }
        _write_evidence(d, "m07-fixture-matrix.json", matrix_rec)
        # ---- stop the instance via the official wrapper ----
        rc, st, out, err = d.run_ps("stop", ["-RunId", d.run_id, "-Json"], log_name="stop", check_rc=(0, 1), timeout=360)
        st = st or {}
        d.eq("stop: stop.ps1 rc", rc, 0)
        d.eq("stop: ok", st.get("ok"), True)
        d.eq("stop: run_id", st.get("run_id"), d.run_id)
        d.eq("stop: status", st.get("status"), "stopped")
        mb = st.get("metabase") or {}
        my = st.get("mysqld") or {}
        d.eq("stop: metabase alive_after", mb.get("alive_after"), False)
        d.eq("stop: metabase port_released", mb.get("port_released"), True)
        d.eq("stop: mysqld alive_after", my.get("alive_after"), False)
        d.eq("stop: mysqld port_released", my.get("port_released"), True)
        d.eq("stop: mysqld clean_shutdown", my.get("clean_shutdown"), True)
        d.check("stop: metabase method recorded", bool(mb.get("method")), "method=%r" % (mb.get("method"),))
        d.check("stop: mysqld method recorded", bool(my.get("method")), "method=%r" % (my.get("method"),))
        d.eq("stop: residual_processes empty", st.get("residual_processes") or [], [])
        pla = st.get("ports_listening_after") or {}
        d.eq("stop: no db listener after stop", pla.get("db") or [], [])
        d.eq("stop: no web listener after stop", pla.get("web") or [], [])
        d.stopped = True
        d.check("stop: port %d closed" % d.db_port, not port_open(d.db_port), "port %d still open" % d.db_port)
        d.check("stop: port %d closed" % d.web_port, not port_open(d.web_port), "port %d still open" % d.web_port)
        inst = read_instance(d.run_id) or {}
        d.eq("stop: instance.json status", inst.get("status"), "stopped")
        d.check("stop: instance.json stopped_at_utc set", inst.get("stopped_at_utc") is not None, "stopped_at_utc=%r" % (inst.get("stopped_at_utc"),))
        d.eq("stop: instance.json pids cleared", (inst.get("pids") or {}).get("mysqld"), None)
        d.eq("stop: instance.json metabase pid cleared", (inst.get("pids") or {}).get("metabase"), None)
        d.eq("stop: instance.json metabase_stopped_for_backup", inst.get("metabase_stopped_for_backup"), False)
        st_cmd = run_status_cmd(d, "after-stop")
        st_d = _status_digest(st_cmd)
        d.eq("after-stop: status recorded_status", st_d["recorded_status"], "stopped")
        d.eq("after-stop: status live_state", st_d["live_state"], "stopped")
        d.eq("after-stop: status db_port_listening", st_d["db_port_listening"], False)
        d.eq("after-stop: status web_port_listening", st_d["web_port_listening"], False)
        # status.ps1 reports metabase: null when the process is not running -> metabase_ok is None (not False)
        d.check("after-stop: status metabase_ok not ok", st_d["metabase_ok"] in (False, None), "metabase_ok=%r" % (st_d["metabase_ok"],))
        # status pids shape: {mysqld: <live pid|null>, metabase: <live pid|null>, recorded: {mysqld, metabase, mysqld_launcher}}
        sp = st_d.get("pids") or {}
        sp_rec = sp.get("recorded") or {}
        d.check("after-stop: status live pids cleared", sp.get("mysqld") is None and sp.get("metabase") is None, "pids=%r" % (sp,))
        d.check("after-stop: status recorded mysqld/metabase pids cleared", sp_rec.get("mysqld") is None and sp_rec.get("metabase") is None, "recorded=%r" % (sp_rec,))
        # ---- stop idempotency: a second stop must succeed cleanly ----
        rc2, st2, out2, err2 = d.run_ps("stop", ["-RunId", d.run_id, "-Json"], log_name="stop-again", check_rc=(0, 1), timeout=180)
        st2 = st2 or {}
        d.eq("stop-again: stop.ps1 rc", rc2, 0)
        d.eq("stop-again: ok", st2.get("ok"), True)
        d.eq("stop-again: status", st2.get("status"), "stopped")
        d.check("stop-again: port %d still closed" % d.db_port, not port_open(d.db_port), "port %d open" % d.db_port)
        d.check("stop-again: port %d still closed" % d.web_port, not port_open(d.web_port), "port %d open" % d.web_port)
        # ---- isolation: only our own processes were stopped ----
        d.sys_after = system_processes()
        if d.sys_after.get("ok") is not True:
            d.warnings.append("process snapshot after stop failed (recorded only): %r" % (d.sys_after.get("error"),))
        before = d.sys_before.get("processes") or []
        after = d.sys_after.get("processes") or []
        after_by_pid = {}
        for p in after:
            try:
                after_by_pid[int(p.get("pid") or 0)] = p
            except (TypeError, ValueError):
                continue
        # other managed instances under the same runtime home (e.g. a live review/restore instance)
        # are tracked PIDs that the drill must leave alone; they are not drill residue.
        other_pids = _tracked_other_pids(d.run_id)
        home_all_after = [p for p in after if _home_runtime_proc(p)]
        other_home_after = [p for p in home_all_after if int(p.get("pid") or 0) in other_pids]
        home_after = [p for p in home_all_after if int(p.get("pid") or 0) not in other_pids]
        d.eq("isolation: no runtime-home processes remain", [{"pid": p.get("pid"), "name": p.get("name"), "exe": p.get("exe")} for p in home_after], [])
        # every non-home process that existed before must still exist (we never touched system MySQL/Java/others)
        missing = []
        for p in before:
            if _home_runtime_proc(p):
                continue
            pid = int(p.get("pid") or 0)
            if pid and pid not in after_by_pid:
                missing.append({"pid": pid, "name": p.get("name"), "exe": p.get("exe")})
        # foreign (non runtime-home) processes come and go on this workstation for unrelated reasons:
        # record only; they never affect the pass/fail decision
        if missing:
            d.warnings.append("foreign non-runtime-home processes seen before and gone after (recorded only): %r" % (missing[:10],))
        system_mysql = [p for p in after if "mysql" in str(p.get("name") or "").lower() and not _home_runtime_proc(p)]
        system_java = [p for p in after if "java" in str(p.get("name") or "").lower() and not _home_runtime_proc(p)]
        # tracked PIDs of other managed instances recorded before the drill must still be alive
        before_pids = {int(p.get("pid") or 0) for p in before}
        tracked_before = sorted(other_pids & before_pids)
        tracked_missing = [pid for pid in tracked_before if pid not in after_by_pid]
        d.eq("isolation: other managed-instance PIDs still alive", tracked_missing, [])
        foreign_after = [{"pid": p.get("pid"), "name": p.get("name"), "exe": p.get("exe")} for p in after if not _home_runtime_proc(p)]
        rec = {
            "run_id": d.run_id, "db_port": d.db_port, "web_port": d.web_port,
            "matrix": {"rc": rc, "groups_total": mobj.get("groups_total"), "groups_failed": mobj.get("groups_failed"), "passed": mobj.get("passed"), "report": str(matrix_path), "report_sha256": matrix_rec["report_sha256"]},
            "stop": st,
            "stop_again": st2,
            "status_after_stop": st_d,
            "ports_closed": {"db_port": d.db_port, "db_open": port_open(d.db_port), "web_port": d.web_port, "web_open": port_open(d.web_port)},
            "isolation": {
                "sys_before_ok": d.sys_before.get("ok"),
                "sys_after_ok": d.sys_after.get("ok"),
                "before_process_count": len(before),
                "after_process_count": len(after),
                "home_runtime_processes_before": [p for p in before if _home_runtime_proc(p)],
                "home_runtime_processes_after": home_after,
                "other_managed_instance_processes_after": other_home_after,
                "foreign_processes_missing_after": missing,
                "other_managed_instance_tracked_pids_before": tracked_before,
                "other_managed_instance_tracked_pids_missing": tracked_missing,
                "system_mysql_processes_after": system_mysql,
                "system_java_processes_after": system_java,
                "foreign_processes_after": foreign_after,
            },
        }
        _write_evidence(d, "m07-stop.json", rec)
    return rec


# --------------------------------------------------------------------------
# finalize: run log, summary, evidence collection into the repo
# --------------------------------------------------------------------------
def _write_run_log(d: Drill, path: Path):
    lines = []
    lines.append("M07 interruption and rollback drill — %s" % d.run_id)
    lines.append("started_at_utc: %s" % d.started_at)
    lines.append("finished_at_utc: %s" % d.finished_at)
    lines.append("total_seconds: %s" % d.total_seconds)
    lines.append("ok: %s" % d.ok)
    if d.error:
        lines.append("error: %s" % d.error)
    if d.traceback:
        lines.append("----- traceback -----")
        lines.append(d.traceback)
    lines.append("")
    lines.append("== assertions (%d) ==" % len(d.assertions))
    for a in d.assertions:
        lines.append("[%s] %s %s%s" % ("PASS" if a["ok"] else "FAIL", a["phase"], a["name"], (" :: " + a["detail"]) if a.get("detail") else ""))
    lines.append("")
    lines.append("== commands (%d) ==" % len(d.commands))
    for c in d.commands:
        lines.append("[%s] %s rc=%s seconds=%s log=%s argv=%s" % (c.get("phase"), c.get("name"), c.get("rc"), c.get("seconds"), c.get("log"), " ".join(c.get("argv") or [])))
    lines.append("")
    lines.append("== notes ==")
    for n in d.notes:
        lines.append(n)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _summary_dict(d: Drill, args, exit_code: int) -> dict:
    failed = [a for a in d.assertions if not a["ok"]]
    ck = []
    for name, snap in d.checkpoints.items():
        ck.append({"name": name, "captured_at_utc": snap.get("captured_at_utc"), "published_version": snap_published_version(snap)})
    return {
        "report_schema": "service-ops-bi.m07-drill.v1",
        "drill": "M07 interruption and rollback drill",
        "run_id": d.run_id,
        "db_port": d.db_port,
        "web_port": d.web_port,
        "ok": d.ok,
        "exit_code": exit_code,
        "started_at_utc": d.started_at,
        "finished_at_utc": d.finished_at,
        "total_seconds": d.total_seconds,
        "phase_seconds": d.phase_seconds,
        "error": d.error,
        "traceback": d.traceback,
        "checks": {
            "total": len(d.assertions),
            "passed": len(d.assertions) - len(failed),
            "failed": len(failed),
            "failed_assertions": failed[:20],
        },
        "checkpoints": ck,
        "commands": [{"name": c.get("name"), "phase": c.get("phase"), "rc": c.get("rc"), "seconds": c.get("seconds"), "log": c.get("log"), "argv": c.get("argv"), "background": c.get("background")} for c in d.commands],
        "warnings": d.warnings,
        "deviations": d.deviations,
        "records": d.records,
        "evidence_dir": str(EVIDENCE),
        "evidence_files": d.evidence_files,
        "repo_collection": d.repo_collection,
        "isolation": {
            "sys_before_ok": d.sys_before.get("ok"),
            "sys_after_ok": d.sys_after.get("ok"),
            "home_runtime_processes_after": [p for p in (d.sys_after.get("processes") or []) if _home_runtime_proc(p)],
        },
    }


def finalize(d: Drill, args, exit_code: int) -> dict:
    d.finished_at = utc_now()
    d.total_seconds = round(time.monotonic() - d.t_started, 2)
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    QA_LOG_DIR.mkdir(parents=True, exist_ok=True)
    run_log = EVIDENCE / "m07-run.log"
    summary_path = EVIDENCE / "m07-summary.json"
    d.evidence_files["run_log"] = str(run_log)
    d.evidence_files["summary"] = str(summary_path)
    if d.ok and not args.no_collect:
        d.repo_collection = {"state": "pending", "run_id": d.run_id, "repo_evidence_dir": "evidence/M07"}
    summary = _summary_dict(d, args, exit_code)
    write_json_file(summary_path, summary)
    _write_run_log(d, run_log)
    if d.ok and not args.no_collect:
        try:
            d.note("collecting evidence into the repository (src/collect_evidence.py --run-id %s)" % d.run_id)
            rc1, out1, err1 = d.run_command(
                "collect-evidence",
                [py_exe(), "-X", "utf8", "-m", "src.collect_evidence", "--run-id", d.run_id],
                timeout=300, check_rc=None, log_name="collect",
            )
            # rollback_extra.csv lives in a subdirectory that collect_evidence does not walk: copy it explicitly
            csv_src = EVIDENCE / "m07-extra" / "rollback_extra.csv"
            csv_dst = REPO_EVIDENCE / "M07" / "rollback_extra.csv"
            csv_copied = False
            csv_sha = None
            if csv_src.is_file():
                csv_dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(csv_src, csv_dst)
                csv_copied = True
                csv_sha = sha256_file(csv_dst)
            rc2, out2, err2 = d.run_command(
                "collect-evidence-2",
                [py_exe(), "-X", "utf8", "-m", "src.collect_evidence", "--run-id", d.run_id],
                timeout=300, check_rc=None, log_name="collect-2",
            )
            m07_dir = REPO_EVIDENCE / "M07"
            repo_files = []
            if m07_dir.is_dir():
                for f in sorted(m07_dir.iterdir()):
                    if f.is_file():
                        repo_files.append({"file": f.name, "bytes": f.stat().st_size, "sha256": sha256_file(f)})
            d.repo_collection = {
                "state": "collected" if (rc1 == 0 and rc2 == 0) else "partial",
                "run_id": d.run_id,
                "collect_rc": rc1,
                "collect2_rc": rc2,
                "repo_evidence_dir": "evidence/M07",
                "extra_csv_copied": csv_copied,
                "extra_csv_sha256": csv_sha,
                "repo_m07_files": repo_files,
                "collect_log": str(EVIDENCE / "m07-collect.log"),
            }
            if rc1 != 0 or rc2 != 0:
                d.warnings.append("collect_evidence returned rc1=%s rc2=%s" % (rc1, rc2))
        except Exception as exc:  # noqa: BLE001
            d.repo_collection = {"state": "error", "error": "%s: %s" % (type(exc).__name__, exc)}
            d.warnings.append("evidence collection failed: %s: %s" % (type(exc).__name__, exc))
    summary = _summary_dict(d, args, exit_code)
    write_json_file(summary_path, summary)
    _write_run_log(d, run_log)
    return summary


# --------------------------------------------------------------------------
# main
# --------------------------------------------------------------------------
RESERVED_RUN_IDS = ("review01", "restore01", "dev01", "lead01")
RESERVED_PORTS = {13326, 13000, 13327, 13001, 13328, 13002}


def _precheck(args) -> None:
    if args.run_id.lower() in RESERVED_RUN_IDS:
        raise SystemExit("refusing to use reserved run id %r: this drill only touches its own disposable instance (default m07)" % args.run_id)
    if args.db_port in RESERVED_PORTS or args.web_port in RESERVED_PORTS:
        raise SystemExit("refusing reserved ports %r/%r (13326/13000 review01, 13327/13001 restore01, 13328/13002 lead01); pick dedicated ports such as 13329/13003" % (args.db_port, args.web_port))
    if args.db_port == args.web_port:
        raise SystemExit("db port and web port must differ (got %r)" % args.db_port)
    inst = read_instance(args.run_id)
    if inst and inst.get("status") == "running":
        raise SystemExit("instance %r is already running (db=%s web=%s); stop it first with scripts/stop.ps1 -RunId %s" % (args.run_id, inst.get("db_port"), inst.get("web_port"), args.run_id))


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="M07 interruption and rollback drill (dedicated disposable instance; default m07 on 13329/13003)",
    )
    p.add_argument("--run-id", default=DEFAULT_RUN_ID, help="disposable drill instance run id (default: m07)")
    p.add_argument("--db-port", type=int, default=DEFAULT_DB_PORT, help="MySQL port for the drill instance (default: 13329)")
    p.add_argument("--web-port", type=int, default=DEFAULT_WEB_PORT, help="Metabase port for the drill instance (default: 13003)")
    p.add_argument("--json", action="store_true", help="suppress progress lines; print only the final JSON summary")
    p.add_argument("--keep-on-failure", action="store_true", help="do not stop the drill instance when a phase fails (keep the scene for inspection)")
    p.add_argument("--no-collect", action="store_true", help="skip copying/sanitizing evidence into the repository")
    return p


def main(argv=None) -> int:
    global _DB_PORT
    args = build_parser().parse_args(argv)
    _precheck(args)
    _DB_PORT = int(args.db_port)
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    QA_LOG_DIR.mkdir(parents=True, exist_ok=True)
    d = Drill(args)
    d.note("M07 drill started: run_id=%s db_port=%d web_port=%d repo=%s" % (d.run_id, d.db_port, d.web_port, _REPO))
    exit_code = 1
    try:
        phase0_bootstrap(d)
        phase1_interrupt_started(d)
        phase2_late(d)
        phase3_before_commit(d)
        phase4_rollback_and_extra(d)
        phase5_matrix_and_stop(d)
        d.ok = True
        exit_code = 0
    except DrillFailure as exc:
        d.ok = False
        d.error = str(exc)
        d.traceback = traceback.format_exc()
        exit_code = 1
        print("M07 DRILL FAILED: " + str(exc), file=sys.stderr, flush=True)
    except Exception as exc:  # noqa: BLE001
        d.ok = False
        d.error = "%s: %s" % (type(exc).__name__, exc)
        d.traceback = traceback.format_exc()
        exit_code = 1
        print("M07 DRILL ERROR: %s: %s" % (type(exc).__name__, exc), file=sys.stderr, flush=True)
    if not d.ok:
        try:
            d.stop_if_needed()
        except Exception as exc:  # noqa: BLE001
            d.warnings.append("cleanup stop raised %s: %s" % (type(exc).__name__, exc))
        if not d.stopped and not args.keep_on_failure:
            d.warnings.append("drill instance %s may still be running; check scripts/status.ps1 -RunId %s" % (d.run_id, d.run_id))
        exit_code = 1
    summary = finalize(d, args, exit_code)
    failed = summary["checks"]["failed_assertions"]
    out = {
        "drill": "M07 interruption and rollback drill",
        "run_id": d.run_id,
        "ok": d.ok,
        "exit_code": exit_code,
        "total_seconds": d.total_seconds,
        "phase_seconds": d.phase_seconds,
        "checks": {"total": summary["checks"]["total"], "passed": summary["checks"]["passed"], "failed": summary["checks"]["failed"]},
        "error": d.error,
        "failed_assertions": failed,
        "warnings": d.warnings,
        "deviations": d.deviations,
        "checkpoints": summary["checkpoints"],
        "records": d.records,
        "evidence": {
            "home_dir": str(EVIDENCE),
            "summary": str(EVIDENCE / "m07-summary.json"),
            "run_log": str(EVIDENCE / "m07-run.log"),
            "repo_dir": "evidence/M07",
        },
        "repo_collection": d.repo_collection,
    }
    print("", flush=True)
    print("===== M07 SUMMARY =====", flush=True)
    print(json.dumps(to_jsonable(out), ensure_ascii=False, indent=2), flush=True)
    if not d.ok:
        print("M07 evidence (home): " + str(EVIDENCE / "m07-summary.json"))
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
