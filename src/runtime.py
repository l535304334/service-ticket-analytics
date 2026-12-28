#!/usr/bin/env python3
"""ServiceOpsBI runtime lifecycle manager.

Responsibilities (all runtime data stays under the runtime home, never in the repo):
  preflight  read-only checks (tools, ports, memory/disk, credentials, repo hygiene)
  start      create / reuse one isolated MySQL 8.4.7 + Metabase 0.66 instance
  stop       stop Metabase then MySQL (graceful mysqladmin shutdown), verify ports
  status     live status of one or all instances
  backup     quiesce -> dump ops_dw/ops_report/mb_app -> manifest + recovery pack
  restore    fresh instance -> rebuild accounts -> import dumps -> rebind Metabase
  rollback   wrapper around src/snapshot.py rollback

The module only uses the Python standard library plus the project modules
(src/config.py, src/db.py, src/migrate.py, src/snapshot.py).  It never touches
the system MySQL 8.0 / system Java 17 installations.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path

SRC_DIR = Path(__file__).resolve().parent
REPO_ROOT = SRC_DIR.parent
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

import config  # noqa: E402
import db  # noqa: E402
import migrate  # noqa: E402

HOME = config.home_root()
config.ensure_pydeps_on_path(HOME)

IS_WINDOWS = os.name == "nt"
# Job-object breakaway (RISK-02): when the runtime is launched from a process that lives in a
# Windows Job object (agent shells / CI runners), children created without
# CREATE_BREAKAWAY_FROM_JOB are killed as soon as that job closes; DETACHED_PROCESS and
# CREATE_NEW_PROCESS_GROUP alone do not escape the job.  The flags below request breakaway.
# Some job objects forbid it (CreateProcess fails with ERROR_ACCESS_DENIED); _popen_detached()
# then retries once with DETACHED_FALLBACK_FLAGS and records the fallback in launch_info,
# instance.json and runtime.log so the actual launch mode is always traceable.
CREATE_BREAKAWAY_FROM_JOB = 0x01000000
DETACHED_FLAGS = (
    subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS | CREATE_BREAKAWAY_FROM_JOB
    if IS_WINDOWS
    else 0
)
DETACHED_FALLBACK_FLAGS = (
    subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS if IS_WINDOWS else 0
)
JSON_MODE = False
DEBUG_MODE = bool(os.environ.get("SERVICE_OPS_DEBUG"))

DB_NAMES = ("ops_dw", "ops_report", "mb_app")
PRIMARY_ACCOUNTS = (
    "root@127.0.0.1",
    "root@localhost",
    "ops_migrate@127.0.0.1",
    "ops_view_owner@127.0.0.1",
    "ops_loader@127.0.0.1",
    "bi_reader@127.0.0.1",
    "mb_runtime@127.0.0.1",
)
SECRET_ENV_KEYS = ("MB_DB_PASS", "MB_ENCRYPTION_SECRET_KEY")
HEALTH_TIMEOUT_SECONDS = 180
HEALTH_MAX_WAIT_SECONDS = 900
METABASE_JAR = "metabase.jar"


# --------------------------------------------------------------------------
# small utilities
# --------------------------------------------------------------------------
def debug(msg: str) -> None:
    """Diagnostic log for best-effort/cleanup paths; never changes control flow.

    Disabled by default: with SERVICE_OPS_DEBUG unset nothing is printed and no file is touched.
    With SERVICE_OPS_DEBUG=1 lines are written to stderr and <SERVICE_OPS_HOME>/logs/runtime-debug.log.
    """
    if not DEBUG_MODE:
        return
    try:
        line = "[%s] DEBUG %s\n" % (iso(), msg)
        sys.stderr.write(line)
        sys.stderr.flush()
        log_dir = HOME / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        with (log_dir / "runtime-debug.log").open("a", encoding="utf-8", newline="\n") as fh:
            fh.write(line)
    except (OSError, ValueError):
        return


def _configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, OSError, ValueError) as exc:
            debug("stdio reconfigure skipped for %r: %s: %s" % (stream, type(exc).__name__, exc))


def say(msg: str = "") -> None:
    if not JSON_MODE:
        print(msg, flush=True)


def warn(msg: str) -> None:
    print("WARN: " + msg, file=sys.stderr, flush=True)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime | None = None) -> str:
    return (dt or utcnow()).strftime("%Y-%m-%dT%H:%M:%SZ")


def ts_compact(dt: datetime | None = None) -> str:
    return (dt or utcnow()).strftime("%Y%m%dT%H%M%SZ")


def _dec(data: bytes | None) -> str:
    if not data:
        return ""
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        try:
            return data.decode("mbcs" if IS_WINDOWS else "latin-1", errors="replace")
        except LookupError:
            return data.decode("utf-8", errors="replace")


def run_capture(args, *, timeout: float = 60, env: dict | None = None, cwd=None,
                input_bytes: bytes | None = None, stdin_file=None):
    cmd = [str(a) for a in args]
    env = dict(env) if env is not None else dict(os.environ)
    env.setdefault("PYTHONUTF8", "1")
    env.setdefault("PYTHONIOENCODING", "utf-8")
    kwargs = dict(stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout, env=env, cwd=str(cwd) if cwd else None)
    if stdin_file is not None:
        with open(stdin_file, "rb") as fh:
            proc = subprocess.run(cmd, stdin=fh, **kwargs)
    elif input_bytes is not None:
        proc = subprocess.run(cmd, input=input_bytes, **kwargs)
    else:
        proc = subprocess.run(cmd, stdin=subprocess.DEVNULL, **kwargs)
    return {"rc": proc.returncode, "stdout": _dec(proc.stdout), "stderr": _dec(proc.stderr)}


def ps_exec(command: str, timeout: float = 30) -> str:
    exe = shutil.which("powershell.exe") or shutil.which("pwsh") or "powershell.exe"
    r = run_capture([exe, "-NoProfile", "-NonInteractive", "-Command", command], timeout=timeout)
    return r["stdout"].strip()


def sha256_file(path, chunk_size: int = 1024 * 1024) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            block = fh.read(chunk_size)
            if not block:
                break
            h.update(block)
    return h.hexdigest()


def file_info(path) -> dict:
    p = Path(path)
    return {
        "path": str(p),
        "exists": p.is_file(),
        "size_bytes": p.stat().st_size if p.is_file() else None,
        "sha256": sha256_file(p) if p.is_file() else None,
    }


def read_tail(path, lines: int = 60, max_bytes: int = 200_000, *, since_marker: bool = False, marker: str = "===== launch ") -> str:
    """Return the last `lines` lines of a log file.

    With since_marker=True only the segment after the last launch banner (e.g. "===== launch ...") is
    considered, so a failed/old launch never pollutes the error tail of the current launch.
    """
    try:
        p = Path(path)
        if not p.exists():
            return ""
        with p.open("rb") as fh:
            fh.seek(0, 2)
            size = fh.tell()
            fh.seek(max(0, size - max_bytes))
            data = fh.read()
        text = data.decode("utf-8", errors="replace")
        if since_marker:
            idx = text.rfind(marker)
            if idx >= 0:
                text = text[idx:]
        return "\n".join(text.splitlines()[-lines:])
    except Exception as exc:  # noqa: BLE001
        return "<could not read tail of %s: %s>" % (path, exc)


def write_text(path, text: str) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8", newline="\n")


def append_log(path, msg: str) -> None:
    try:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("a", encoding="utf-8", newline="\n") as fh:
            fh.write("[%s] %s\n" % (iso(), msg))
    except (OSError, ValueError) as exc:
        debug("append_log(%s) failed: %s: %s" % (path, type(exc).__name__, exc))


def wait_until(predicate, timeout: float, interval: float = 0.5) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            if predicate():
                return True
        except Exception as exc:  # noqa: BLE001 - predicate probes a process/port/socket that may still be starting
            debug("wait_until predicate raised %s: %s" % (type(exc).__name__, exc))
        time.sleep(interval)
    try:
        return bool(predicate())
    except Exception as exc:  # noqa: BLE001
        debug("wait_until final predicate raised %s: %s" % (type(exc).__name__, exc))
        return False


def emit(result: dict) -> None:
    # default=str keeps result output JSON-safe for values such as MySQL DATETIME
    # objects (e.g. published_snapshot.published_at_utc) without changing strings.
    text = json.dumps(result, ensure_ascii=False, indent=2, default=str)
    if JSON_MODE:
        print(text, flush=True)
    else:
        print("\n===== RESULT (JSON) =====", flush=True)
        print(text, flush=True)


def emit_text_table(rows, headers) -> None:
    if JSON_MODE:
        return
    widths = [len(str(h)) for h in headers]
    for row in rows:
        for i, cell in enumerate(row):
            widths[i] = max(widths[i], len(str(cell)))
    fmt = "  ".join("{:<%d}" % w for w in widths)
    print(fmt.format(*[str(h) for h in headers]), flush=True)
    print(fmt.format(*["-" * w for w in widths]), flush=True)
    for row in rows:
        print(fmt.format(*[str(c) for c in row]), flush=True)


# --------------------------------------------------------------------------
# process / port inspection (Windows native tools only)
# --------------------------------------------------------------------------
_PROC_NAME_CACHE: dict[int, str | None] = {}


def pid_alive(pid) -> bool:
    if not pid:
        return False
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    r = run_capture(["tasklist", "/FI", "PID eq %d" % pid, "/FO", "CSV", "/NH"], timeout=15)
    return ('"%d"' % pid) in r["stdout"]


def process_name(pid) -> str | None:
    if not pid:
        return None
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return None
    if pid in _PROC_NAME_CACHE:
        return _PROC_NAME_CACHE[pid]
    name = None
    r = run_capture(["tasklist", "/FI", "PID eq %d" % pid, "/FO", "CSV", "/NH"], timeout=15)
    for line in r["stdout"].splitlines():
        if not line.startswith('"'):
            continue
        parts = [p.strip('"') for p in line.split('","')]
        if len(parts) >= 2 and parts[1] == str(pid):
            name = parts[0]
            break
    _PROC_NAME_CACHE[pid] = name
    return name


def proc_info(pid) -> dict:
    out = {"pid": pid, "exe": None, "cmd": None}
    if not pid:
        return out
    cmd = (
        "[Console]::OutputEncoding=[Text.Encoding]::UTF8; "
        "$p = Get-CimInstance Win32_Process -Filter 'ProcessId=%d'; "
        "if ($p) { Write-Output ('EXE=' + $p.ExecutablePath); Write-Output ('CMD=' + $p.CommandLine) }"
        % int(pid)
    )
    text = ps_exec(cmd, timeout=25)
    for line in text.splitlines():
        if line.startswith("EXE="):
            out["exe"] = line[4:].strip() or None
        elif line.startswith("CMD="):
            out["cmd"] = line[4:].strip() or None
    return out


def netstat_tcp() -> list[dict]:
    r = run_capture(["netstat", "-ano", "-p", "TCP"], timeout=30)
    rows = []
    for line in r["stdout"].splitlines():
        parts = line.split()
        if len(parts) < 5 or parts[0].upper() != "TCP":
            continue
        local, foreign, state, pid = parts[1], parts[2], parts[3], parts[4]
        if not pid.isdigit():
            continue

        def split_addr(addr: str):
            if addr.startswith("["):
                idx = addr.rfind("]:")
                return addr[: idx + 1], addr[idx + 2:]
            host, _, port = addr.rpartition(":")
            return host, port

        lh, lp = split_addr(local)
        fh, fp = split_addr(foreign)
        listening = state.upper().startswith("LISTEN") or fp == "0" or state in ("侦听", "监听")
        rows.append({
            "local_host": lh,
            "local_port": int(lp) if lp.isdigit() else None,
            "remote_host": fh,
            "remote_port": int(fp) if fp.isdigit() else None,
            "state": state,
            "pid": int(pid),
            "listening": listening,
        })
    return rows


def listeners(port: int) -> list[dict]:
    return [r for r in netstat_tcp() if r["listening"] and r["local_port"] == int(port)]


def port_status(port: int) -> dict:
    ls = listeners(port)
    owners = []
    seen = set()
    for r in ls:
        key = (r["pid"], r["local_host"])
        if key in seen:
            continue
        seen.add(key)
        owners.append({
            "pid": r["pid"],
            "local": "%s:%s" % (r["local_host"], r["local_port"]),
            "process": process_name(r["pid"]),
        })
    return {
        "port": int(port),
        "listening": bool(ls),
        "owners": owners,
        "loopback_only": bool(ls) and all(o["local"].startswith("127.0.0.1:") for o in owners),
    }


def tcp_connect(port: int, host: str = "127.0.0.1", timeout: float = 0.5) -> bool:
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except OSError:
        return False


def http_request(method: str, url: str, *, body=None, token: str | None = None, timeout: float = 15) -> dict:
    data = None
    headers = {"Accept": "application/json"}
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    if token:
        headers["X-Metabase-Session"] = token
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            status = resp.status
    except urllib.error.HTTPError as exc:
        try:
            raw = exc.read().decode("utf-8", errors="replace")
        except Exception as rexc:  # noqa: BLE001 - best-effort read of an HTTP error body
            debug("http: could not read error body for %s: %s: %s" % (url, type(rexc).__name__, rexc))
            raw = ""
        status = exc.code
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "status": None, "error": "%s: %s" % (type(exc).__name__, exc), "body": None, "text": None}
    parsed = None
    try:
        parsed = json.loads(raw) if raw else None
    except (ValueError, TypeError) as exc:
        debug("http: response body from %s is not JSON (%s: %s)" % (url, type(exc).__name__, exc))
        parsed = None
    return {
        "ok": 200 <= int(status) < 300,
        "status": status,
        "body": parsed,
        "text": None if parsed is not None else raw[:2000],
    }


def http_health(web_port: int, timeout: float = 5) -> dict:
    r = http_request("GET", "http://127.0.0.1:%d/api/health" % int(web_port), timeout=timeout)
    body = r.get("body") if isinstance(r.get("body"), dict) else {}
    r["health_ok"] = bool(r["ok"] and body.get("status") == "ok")
    return r


# --------------------------------------------------------------------------
# instance layout / record
# --------------------------------------------------------------------------
def instance_paths(run_id: str, home: Path | None = None) -> dict:
    home = home or HOME
    idir = config.instance_dir(run_id, home)
    mysql_dir = idir / "mysql"
    mb_dir = idir / "metabase"
    mb_logs = mb_dir / "logs"
    return {
        "home": home,
        "run_id": run_id,
        "instance_dir": idir,
        "mysql_dir": mysql_dir,
        "data_dir": mysql_dir / "data",
        "my_ini": mysql_dir / "my.ini",
        "bootstrap_ini": mysql_dir / "my.bootstrap.ini",
        "mysql_log": mysql_dir / "mysql.log",
        "mysql_pid_file": mysql_dir / "mysqld.pid",
        "metabase_dir": mb_dir,
        "metabase_out": mb_logs / "metabase.out.log",
        "metabase_err": mb_logs / "metabase.err.log",
        "metabase_env": mb_dir / "env.json",
        "runtime_log": idir / "logs" / "runtime.log",
        "init_log": idir / "logs" / "initialize.log",
        "instance_json": idir / "instance.json",
    }


def read_instance(run_id: str, home: Path | None = None) -> dict | None:
    return config.read_json(instance_paths(run_id, home)["instance_json"])


def write_instance(inst: dict, home: Path | None = None) -> None:
    paths = instance_paths(inst["run_id"], home)
    config.write_json(paths["instance_json"], inst)


def instance_log(inst: dict, msg: str, home: Path | None = None) -> None:
    paths = instance_paths(inst["run_id"], home)
    append_log(paths["runtime_log"], msg)


def list_instance_ids(home: Path | None = None) -> list[str]:
    root = config.instances_dir(home)
    if not root.is_dir():
        return []
    return sorted(p.name for p in root.iterdir() if p.is_dir() and not p.name.startswith("_"))


# --------------------------------------------------------------------------
# ownership verification (never kill foreign processes)
# --------------------------------------------------------------------------
def _norm(p) -> str:
    return str(p or "").replace("/", "\\").lower()


def verify_mysqld_owner(inst: dict, pid) -> dict:
    if not pid:
        return {"owned": False, "pid": None, "reason": "no pid"}
    if not pid_alive(pid):
        return {"owned": False, "pid": int(pid), "reason": "process not running"}
    info = proc_info(pid)
    cmd, exe = _norm(info.get("cmd")), _norm(info.get("exe"))
    my_ini = _norm(instance_paths(inst["run_id"])["my_ini"])
    inst_dir = _norm(config.instance_dir(inst["run_id"]))
    mysql_home = _norm(config.mysql_home())
    ok = bool(cmd) and (my_ini in cmd or inst_dir in cmd) and (exe.startswith(mysql_home) or mysql_home in cmd)
    return {
        "owned": ok,
        "pid": int(pid),
        "cmdline": info.get("cmd"),
        "reason": None if ok else "cmdline/exe does not match this instance's my.ini under runtime home",
    }


def verify_metabase_owner(inst: dict, pid) -> dict:
    if not pid:
        return {"owned": False, "pid": None, "reason": "no pid"}
    if not pid_alive(pid):
        return {"owned": False, "pid": int(pid), "reason": "process not running"}
    info = proc_info(pid)
    cmd, exe = _norm(info.get("cmd")), _norm(info.get("exe"))
    java = _norm(config.java_exe())
    jar = _norm(config.metabase_jar())
    ok = (exe == java or java in cmd) and jar in cmd
    return {
        "owned": ok,
        "pid": int(pid),
        "cmdline": info.get("cmd"),
        "reason": None if ok else "java/jar does not match runtime JDK/jar",
    }


def discover_processes(inst: dict) -> dict:
    """Find live processes belonging to this instance (recorded PID first, then port owners)."""
    db_port = int(inst["db_port"])
    web_port = int(inst["web_port"])
    recorded = inst.get("pids") or {}
    out = {
        "mysqld": None,
        "metabase": None,
        "db_port_owners": [],
        "web_port_owners": [],
        "foreign_db_ports": [],
        "foreign_web_ports": [],
        "mysqld_check": None,
        "metabase_check": None,
    }
    # mysqld: the listening server process first (MySQL 8.4 on Windows launches a
    # parent/launcher mysqld.exe that spawns the real server child, so the Popen
    # pid differs from the listener pid), then recorded pids as fallback.
    candidates = []
    for l in listeners(db_port):
        if int(l["pid"]) not in candidates:
            candidates.append(int(l["pid"]))
    for key in ("mysqld", "mysqld_launcher"):
        if recorded.get(key) and int(recorded[key]) not in candidates:
            candidates.append(int(recorded[key]))
    for pid in candidates:
        chk = verify_mysqld_owner(inst, pid)
        if chk["owned"]:
            out["mysqld"] = pid
            out["mysqld_check"] = chk
            break
    # metabase
    candidates = []
    if recorded.get("metabase"):
        candidates.append(int(recorded["metabase"]))
    for l in listeners(web_port):
        if int(l["pid"]) not in candidates:
            candidates.append(int(l["pid"]))
    for pid in candidates:
        chk = verify_metabase_owner(inst, pid)
        if chk["owned"]:
            out["metabase"] = pid
            out["metabase_check"] = chk
            break
    for l in listeners(db_port):
        if out["mysqld"] and int(l["pid"]) == int(out["mysqld"]):
            out["db_port_owners"].append({"pid": int(l["pid"]), "local": "%s:%s" % (l["local_host"], l["local_port"])})
        else:
            out["foreign_db_ports"].append({"pid": int(l["pid"]), "local": "%s:%s" % (l["local_host"], l["local_port"]), "process": process_name(l["pid"])})
    for l in listeners(web_port):
        if out["metabase"] and int(l["pid"]) == int(out["metabase"]):
            out["web_port_owners"].append({"pid": int(l["pid"]), "local": "%s:%s" % (l["local_host"], l["local_port"])})
        else:
            out["foreign_web_ports"].append({"pid": int(l["pid"]), "local": "%s:%s" % (l["local_host"], l["local_port"]), "process": process_name(l["pid"])})
    out["state"] = "running" if (out["mysqld"] and out["metabase"]) else ("mysql_only" if out["mysqld"] else ("metabase_only" if out["metabase"] else "stopped"))
    return out


# --------------------------------------------------------------------------
# my.ini / mysqld helpers
# --------------------------------------------------------------------------
def _ini_value(value: str) -> str:
    s = str(value).replace("\\", "/")
    if any(ch in s for ch in (' ', '#', '"', "'", '\t')):
        return '"' + s.replace('"', '') + '"'
    return s


def render_my_ini(paths: dict, db_port: int, home: Path | None = None, *, bootstrap: bool = False) -> str:
    home = home or HOME
    lines = [
        "# Managed by service-ops-bi src/runtime.py -- do not edit by hand.",
        "# Bootstrap profile: no skip-name-resolve (first-boot root@localhost provisioning)." if bootstrap else "# Formal profile: skip-name-resolve enabled; all accounts are @127.0.0.1.",
        "[mysqld]",
        "basedir=" + _ini_value(config.mysql_home(home)),
        "datadir=" + _ini_value(paths["data_dir"]),
        "port=%d" % int(db_port),
        "bind-address=127.0.0.1",
        "mysqlx=OFF",
        "skip-log-bin",
        "performance_schema=OFF",
        "innodb_buffer_pool_size=256M",
        "max_connections=60",
        "local_infile=OFF",
        "secure_file_priv=NULL",
        "log_error_verbosity=2",
        "character-set-server=utf8mb4",
        "collation-server=utf8mb4_unicode_ci",
        "default-time-zone='+00:00'",
        "pid-file=" + _ini_value(paths["mysql_pid_file"]),
        "log-error=" + _ini_value(paths["mysql_log"]),
    ]
    if not bootstrap:
        lines.append("skip-name-resolve")
    lines += ["", "[client]", "default-character-set=utf8mb4", ""]
    return "\n".join(lines)


def _popen_detached(cmd: list, *, cwd=None, env: dict | None = None, stdin=None,
                    stdout=None, stderr=None) -> tuple[subprocess.Popen, dict]:
    """Start a long-lived child that must outlive this CLI process (RISK-02).

    Uses DETACHED_FLAGS (DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP | CREATE_BREAKAWAY_FROM_JOB).
    If Windows refuses the launch (e.g. the surrounding Job object does not allow breakaway, or
    any other OSError from CreateProcess), retry once with DETACHED_FALLBACK_FLAGS so startup
    still succeeds; the fallback and the original error are returned in launch_info so callers
    can persist them in instance.json / runtime.log.
    """
    stdin = subprocess.DEVNULL if stdin is None else stdin
    stdout = subprocess.DEVNULL if stdout is None else stdout
    stderr = subprocess.DEVNULL if stderr is None else stderr
    kwargs = dict(cwd=cwd, env=env, stdin=stdin, stdout=stdout, stderr=stderr, close_fds=True)
    info = {
        "creationflags": int(DETACHED_FLAGS),
        "creationflags_hex": "0x%08x" % int(DETACHED_FLAGS),
        "breakaway_from_job": bool(IS_WINDOWS),
        "fallback": False,
        "fallback_reason": None,
    }
    try:
        proc = subprocess.Popen(cmd, creationflags=DETACHED_FLAGS, **kwargs)
        return proc, info
    except OSError as exc:
        if not IS_WINDOWS or DETACHED_FLAGS == DETACHED_FALLBACK_FLAGS:
            raise
        info["fallback"] = True
        info["fallback_reason"] = "%s: %s" % (type(exc).__name__, exc)
        info["creationflags"] = int(DETACHED_FALLBACK_FLAGS)
        info["creationflags_hex"] = "0x%08x" % int(DETACHED_FALLBACK_FLAGS)
        info["breakaway_from_job"] = False
        debug("CREATE_BREAKAWAY_FROM_JOB launch failed (%s); retrying with plain DETACHED_PROCESS flags" % info["fallback_reason"])
        try:
            proc = subprocess.Popen(cmd, creationflags=DETACHED_FALLBACK_FLAGS, **kwargs)
        except OSError as exc2:
            info["fallback_error"] = "%s: %s" % (type(exc2).__name__, exc2)
            raise RuntimeError(
                "could not launch detached process %s: %s (breakaway attempt failed with: %s)"
                % (cmd[0], info["fallback_error"], info["fallback_reason"])
            ) from exc2
        return proc, info


def launch_mysqld(paths: dict, my_ini: Path, home: Path | None = None) -> tuple[subprocess.Popen, dict]:
    """Launch mysqld detached; returns (Popen, launch_info) where launch_info records breakaway/fallback."""
    home = home or HOME
    mysqld = config.mysql_bin("mysqld.exe", home)
    cmd = [str(mysqld), "--defaults-file=" + str(my_ini)]
    proc, launch_info = _popen_detached(cmd, cwd=str(paths["mysql_dir"]))
    launch_info["tool"] = "mysqld"
    launch_info["pid"] = proc.pid
    append_log(
        paths["runtime_log"],
        "launch mysqld: pid=%s flags=%s breakaway=%s fallback=%s%s cmd=%s"
        % (
            proc.pid,
            launch_info["creationflags_hex"],
            launch_info["breakaway_from_job"],
            launch_info["fallback"],
            (" reason=" + str(launch_info["fallback_reason"])) if launch_info["fallback"] else "",
            " ".join(cmd),
        ),
    )
    return proc, launch_info


def wait_mysql_ready(inst: dict, paths: dict, port: int, user: str, password: str, *, timeout: float = 90, launched_pid: int | None = None) -> dict:
    t0 = time.monotonic()
    last_error = None
    while time.monotonic() - t0 < timeout:
        owners = []
        for l in listeners(port):
            chk = verify_mysqld_owner(inst, l["pid"])
            if chk["owned"]:
                owners.append(int(l["pid"]))
        if not owners and launched_pid and not pid_alive(launched_pid):
            raise RuntimeError(
                "mysqld launcher pid %s exited before becoming ready; log tail:\n%s"
                % (launched_pid, read_tail(paths["mysql_log"], 40))
            )
        if owners:
            server_pid = owners[0]
            conn = None
            try:
                conn = db.connect_user(user, password, port=port, home=paths["home"])
                cur = conn.cursor()
                cur.execute("SELECT 1 AS ok")
                cur.fetchone()
                return {"seconds": round(time.monotonic() - t0, 2), "pid": server_pid, "launcher_pid": launched_pid, "port": int(port)}
            except Exception as exc:  # noqa: BLE001
                last_error = exc
            finally:
                if conn is not None:
                    try:
                        conn.close()
                    except Exception as exc:  # noqa: BLE001 - best-effort close of a probe connection
                        debug("wait_mysql_ready: closing probe connection failed: %s: %s" % (type(exc).__name__, exc))
        time.sleep(0.5)
    raise RuntimeError(
        "MySQL on port %d did not become ready within %ss (last error: %s); log tail:\n%s"
        % (port, timeout, last_error, read_tail(paths["mysql_log"], 40))
    )


def _initialize_log_doc(cmd: list, rc, seconds: float, stdout: str, stderr: str, *,
                        error: str | None = None, cleanup: dict | None = None) -> str:
    lines = [
        "command: %s" % " ".join(cmd),
        "rc: %s" % rc,
        "seconds: %.2f" % seconds,
        "at_utc: %s" % iso(),
    ]
    if error:
        lines.append("error: %s" % error)
    if cleanup is not None:
        lines.append("cleanup: %s" % json.dumps(cleanup, ensure_ascii=False))
    lines += ["--- stdout ---", stdout or "", "--- stderr ---", stderr or "", ""]
    return "\n".join(lines)


def _cleanup_failed_init(paths: dict, *, data_dir_preexisted: bool, bootstrap_ini_created: bool) -> dict:
    """Remove the half-initialized datadir and bootstrap my.ini created by a failed initialize."""
    result = {
        "data_dir": str(paths["data_dir"]),
        "data_dir_removed": False,
        "data_dir_preexisted": bool(data_dir_preexisted),
        "bootstrap_ini": str(paths["bootstrap_ini"]),
        "bootstrap_ini_removed": False,
        "errors": [],
    }
    try:
        if paths["data_dir"].exists():
            shutil.rmtree(paths["data_dir"])
            if data_dir_preexisted:
                # the caller supplied an empty directory; leave it empty again for a clean retry
                paths["data_dir"].mkdir(parents=True, exist_ok=True)
            result["data_dir_removed"] = True
    except OSError as exc:
        result["errors"].append("data_dir cleanup failed: %s: %s" % (type(exc).__name__, exc))
    try:
        if bootstrap_ini_created and paths["bootstrap_ini"].exists():
            paths["bootstrap_ini"].unlink()
            result["bootstrap_ini_removed"] = True
    except OSError as exc:
        result["errors"].append("bootstrap_ini cleanup failed: %s: %s" % (type(exc).__name__, exc))
    result["ok"] = not result["errors"]
    return result


def initialize_mysql_datadir(paths: dict, db_port: int, home: Path | None = None) -> dict:
    """Create a brand-new MySQL datadir with --initialize-insecure: phase 1 of the two-phase bootstrap.

    Why --initialize-insecure + two-phase bootstrap (see also docs/runtime.md):
      * MySQL 8.4 refuses to start a normally initialized server with an empty root password, so
        a secure --initialize cannot be used before the runtime knows the service passwords.
      * Phase 1 (this function): write the *bootstrap* my.ini, which deliberately omits
        skip-name-resolve, run `mysqld --initialize-insecure --console` to create the datadir,
        then let the caller start mysqld so root@localhost (empty password) can connect over
        127.0.0.1.  src/db.py sets the root password and creates root@127.0.0.1 plus the
        ops_migrate / ops_view_owner / ops_loader / bi_reader / mb_runtime accounts (@127.0.0.1).
      * Phase 2: shut the bootstrap server down cleanly and write the formal my.ini WITH
        skip-name-resolve; mysqld is then started and verified as root@127.0.0.1.
    On failure the datadir and bootstrap my.ini created by THIS call are removed immediately so a
    retry starts from a clean state; the error and cleanup result are recorded in the init log
    and included in the raised RuntimeError.
    """
    home = home or HOME
    paths["mysql_dir"].mkdir(parents=True, exist_ok=True)
    if paths["data_dir"].exists() and any(paths["data_dir"].iterdir()):
        raise RuntimeError("data directory is not empty: %s" % paths["data_dir"])
    data_dir_preexisted = paths["data_dir"].exists()
    bootstrap_ini_created = not paths["bootstrap_ini"].exists()
    mysqld = config.mysql_bin("mysqld.exe", home)
    cmd = [str(mysqld), "--defaults-file=" + str(paths["bootstrap_ini"]), "--initialize-insecure", "--console"]
    t0 = time.monotonic()
    try:
        paths["data_dir"].mkdir(parents=True, exist_ok=True)
        write_text(paths["bootstrap_ini"], render_my_ini(paths, db_port, home, bootstrap=True))
        r = run_capture(cmd, timeout=240, cwd=str(paths["mysql_dir"]))
    except Exception as exc:  # noqa: BLE001 - any init failure must clean up and be reported
        error = "%s: %s" % (type(exc).__name__, str(exc)[:800])
        cleanup = _cleanup_failed_init(paths, data_dir_preexisted=data_dir_preexisted, bootstrap_ini_created=bootstrap_ini_created)
        doc = _initialize_log_doc(cmd, None, time.monotonic() - t0, "", "", error=error, cleanup=cleanup)
        try:
            write_text(paths["init_log"], doc)
        except OSError as lexc:
            error += "; could not write init log %s: %s: %s" % (paths["init_log"], type(lexc).__name__, lexc)
        raise RuntimeError(
            "mysqld --initialize-insecure failed before completion (%s); cleaned up half-initialized state: %s; init log: %s"
            % (error, json.dumps(cleanup, ensure_ascii=False), paths["init_log"])
        ) from exc
    seconds = round(time.monotonic() - t0, 2)
    if r["rc"] != 0:
        tail = (r["stderr"] or r["stdout"] or "").strip()[-1200:]
        error = "mysqld --initialize-insecure exited rc=%s: %s" % (r["rc"], tail)
        cleanup = _cleanup_failed_init(paths, data_dir_preexisted=data_dir_preexisted, bootstrap_ini_created=bootstrap_ini_created)
        doc = _initialize_log_doc(cmd, r["rc"], seconds, r["stdout"], r["stderr"], error=error, cleanup=cleanup)
        try:
            write_text(paths["init_log"], doc)
        except OSError as lexc:
            error += "; could not write init log %s: %s: %s" % (paths["init_log"], type(lexc).__name__, lexc)
        raise RuntimeError(
            "mysqld --initialize-insecure failed rc=%s; half-initialized datadir and bootstrap my.ini removed (%s); see %s\n%s"
            % (r["rc"], json.dumps(cleanup, ensure_ascii=False), paths["init_log"], tail)
        )
    try:
        write_text(paths["init_log"], _initialize_log_doc(cmd, r["rc"], seconds, r["stdout"], r["stderr"]))
        log_path = str(paths["init_log"])
    except OSError as lexc:
        warn("initialized datadir but could not write init log %s: %s: %s" % (paths["init_log"], type(lexc).__name__, lexc))
        log_path = None
    return {"seconds": seconds, "rc": 0, "log": log_path}


def collect_server_info(port: int, creds: dict, home: Path | None = None) -> dict:
    home = home or HOME
    conn = db.connect_user("root", creds["mysql_root"], port=port, home=home)
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT VERSION() AS version, @@version_comment AS version_comment, @@port AS port, "
            "@@server_uuid AS server_uuid, @@datadir AS datadir, @@session.time_zone AS session_time_zone, "
            "@@global.time_zone AS global_time_zone, @@system_time_zone AS system_time_zone"
        )
        raw = dict(cur.fetchone())
        cur.execute(
            "SELECT @@skip_name_resolve AS skip_name_resolve, @@local_infile AS local_infile, "
            "@@secure_file_priv AS secure_file_priv, @@performance_schema AS performance_schema, "
            "@@log_bin AS log_bin, @@innodb_buffer_pool_size AS innodb_buffer_pool_size, "
            "@@max_connections AS max_connections, @@bind_address AS bind_address, "
            "@@character_set_server AS character_set_server, @@collation_server AS collation_server"
        )
        vars_ = dict(cur.fetchone())
        cur.execute("SHOW VARIABLES LIKE 'mysqlx%'")
        mysqlx_vars = {str(r["Variable_name"]): r["Value"] for r in cur.fetchall()}
    finally:
        conn.close()
    return {"raw": raw, "vars": vars_, "mysqlx_vars": mysqlx_vars}


def verify_server_info(info: dict, inst: dict, paths: dict, db_port: int, pid: int | None) -> list[str]:
    raw, vars_ = info["raw"], info["vars"]
    problems = []
    if int(raw.get("port") or -1) != int(db_port):
        problems.append("@@port=%s expected %s" % (raw.get("port"), db_port))
    got_dir = os.path.normcase(os.path.abspath(str(raw.get("datadir") or "")))
    want_dir = os.path.normcase(os.path.abspath(str(paths["data_dir"])))
    if got_dir != want_dir:
        problems.append("@@datadir=%s expected %s" % (got_dir, want_dir))
    if not raw.get("server_uuid"):
        problems.append("@@server_uuid empty")
    exp = {
        "skip_name_resolve": 1,
        "local_infile": 0,
        "log_bin": 0,
        "performance_schema": 0,
        "max_connections": 60,
        "innodb_buffer_pool_size": 256 * 1024 * 1024,
    }
    for key, want in exp.items():
        got = vars_.get(key)
        if isinstance(got, bool):
            got = int(got)
        if str(got) != str(want):
            problems.append("@@%s=%r expected %r" % (key, got, want))
    if str(vars_.get("bind_address")) != "127.0.0.1":
        problems.append("@@bind_address=%r expected '127.0.0.1'" % vars_.get("bind_address"))
    if str(vars_.get("character_set_server")) != "utf8mb4":
        problems.append("@@character_set_server=%r expected utf8mb4" % vars_.get("character_set_server"))
    if str(vars_.get("collation_server")) != "utf8mb4_unicode_ci":
        problems.append("@@collation_server=%r expected utf8mb4_unicode_ci" % vars_.get("collation_server"))
    if str(raw.get("session_time_zone")) != "+00:00":
        problems.append("@@session.time_zone=%r expected +00:00" % raw.get("session_time_zone"))
    if str(raw.get("global_time_zone")) != "+00:00":
        problems.append("@@global.time_zone=%r expected +00:00" % raw.get("global_time_zone"))
    sfp = vars_.get("secure_file_priv")
    # MySQL 8.4 on Windows reports the disabled sentinel as the literal string
    # 'NULL' (confirmed: SELECT ... INTO OUTFILE fails with ERROR 1290); the
    # empty string would mean "no restriction" and is NOT accepted.
    if sfp not in (None, "NULL"):
        problems.append("@@secure_file_priv=%r expected NULL/disabled" % sfp)
    if pid:
        ours = [l for l in listeners(db_port) if int(l["pid"]) == int(pid)]
        if not ours:
            problems.append("port %d is not listened by mysqld pid %s" % (db_port, pid))
        elif any(not str(l["local_host"]).startswith("127.0.0.1") for l in ours):
            problems.append("mysqld is not bound to loopback only: %r" % [l["local_host"] for l in ours])
        extra = sorted({int(l["local_port"]) for l in netstat_tcp() if l["listening"] and int(l["pid"]) == int(pid)} - {int(db_port)})
        if extra:
            problems.append("mysqld pid %s listens on unexpected extra ports: %r (mysqlx should be disabled)" % (pid, extra))
    return problems


def stop_mysqld(inst: dict, paths: dict, creds: dict, home: Path | None = None, *, timeout: float = 90) -> dict:
    """Stop this instance's mysqld: mysqladmin shutdown first, force only as a verified last resort."""
    home = home or HOME
    db_port = int(inst["db_port"])
    disc = discover_processes(inst)
    pid = disc["mysqld"]
    result = {
        "pid": pid,
        "port": db_port,
        "already_stopped": pid is None,
        "method": None,
        "clean_shutdown": False,
        "mysqladmin": None,
        "force_used": False,
        "alive_after": False,
        "port_released": not listeners(db_port),
        "listeners_after": [],
        "ownership": disc.get("mysqld_check"),
    }
    if pid is None:
        result["alive_after"] = False
        result["method"] = "not_running"
        if listeners(db_port):
            result["listeners_after"] = port_status(db_port)["owners"]
        return result
    mysqladmin = config.mysql_bin("mysqladmin.exe", home)
    attempts = []
    ok_shutdown = False
    for key in ("mysql_root", "mysql_root_localhost"):
        pw = creds.get(key)
        if not pw:
            continue
        env = os.environ.copy()
        env["MYSQL_PWD"] = pw
        r = run_capture(
            [str(mysqladmin), "--protocol=TCP", "-h", "127.0.0.1", "-P", str(db_port), "-u", "root", "shutdown"],
            timeout=60, env=env,
        )
        attempts.append({"cred": key, "rc": r["rc"], "stderr": r["stderr"].strip()[-400:], "stdout": r["stdout"].strip()[-400:]})
        if r["rc"] == 0:
            ok_shutdown = True
            break
        combined = (r["stderr"] + r["stdout"]).lower()
        if "access denied" not in combined:
            break
    result["mysqladmin"] = attempts
    if ok_shutdown:
        result["method"] = "mysqladmin_shutdown"
        result["clean_shutdown"] = True
        wait_until(lambda: not pid_alive(pid), timeout)
    if pid_alive(pid):
        # Clean shutdown failed or timed out: only force-kill the verified instance process.
        chk = verify_mysqld_owner(inst, pid)
        if not chk["owned"]:
            result["alive_after"] = True
            result["method"] = result["method"] or "shutdown_failed_refused_force"
            result["error"] = "refusing to force-kill pid %s: %s" % (pid, chk["reason"])
            result["port_released"] = not listeners(db_port)
            return result
        r = run_capture(["taskkill", "/PID", str(pid), "/F"], timeout=30)
        result["force"] = {"rc": r["rc"], "stdout": r["stdout"].strip()[-300:], "stderr": r["stderr"].strip()[-300:]}
        result["force_used"] = True
        result["method"] = (result["method"] or "shutdown_failed") + "+taskkill_force"
        wait_until(lambda: not pid_alive(pid), 30)
    result["alive_after"] = pid_alive(pid)
    result["port_released"] = wait_until(lambda: not listeners(db_port), 20)
    launcher = (inst.get("pids") or {}).get("mysqld_launcher")
    if launcher and int(launcher) != int(pid or 0) and pid_alive(launcher):
        lchk = verify_mysqld_owner(inst, launcher)
        if lchk["owned"]:
            r = run_capture(["taskkill", "/PID", str(int(launcher)), "/F"], timeout=30)
            result["launcher_cleanup"] = {"pid": int(launcher), "rc": r["rc"]}
            wait_until(lambda: not pid_alive(launcher), 15)
        result["launcher_alive_after"] = pid_alive(launcher)
    else:
        result["launcher_alive_after"] = False
    if listeners(db_port):
        result["listeners_after"] = port_status(db_port)["owners"]
    return result

# --------------------------------------------------------------------------
# Metabase helpers
# --------------------------------------------------------------------------
def read_metabase_version(jar: Path) -> dict:
    info = {"tag": None, "hash": None, "date": None, "source": "jar:version.properties"}
    try:
        with zipfile.ZipFile(jar) as zf:
            raw = zf.read("version.properties").decode("utf-8", errors="replace")
        props = {}
        for line in raw.splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                key, value = line.split("=", 1)
                props[key.strip()] = value.strip()
        info.update({"tag": props.get("tag"), "hash": props.get("hash"), "date": props.get("date"), "raw": raw.strip()})
    except Exception as exc:  # noqa: BLE001
        info["error"] = "%s: %s" % (type(exc).__name__, exc)
    return info


def collect_java_version(home: Path | None = None) -> dict:
    home = home or HOME
    java = config.java_exe(home)
    r = run_capture([str(java), "-version"], timeout=30)
    text = (r["stderr"] or r["stdout"]).strip()
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    version = None
    m = re.search(r'version "([^"]+)"', text)
    if m:
        version = m.group(1)
    return {"path": str(java), "version": version, "raw": lines[:6], "rc": r["rc"]}


def metabase_env(paths: dict, inst: dict, creds: dict, settings: dict, home: Path | None = None) -> tuple[dict, dict]:
    home = home or HOME
    db_port = int(inst["db_port"])
    web_port = int(inst["web_port"])
    app_db = (settings.get("databases") or {}).get("app") or "mb_app"
    env = {
        k: v for k, v in os.environ.items()
        if not k.startswith("MB_") and k not in ("JAVA_TOOL_OPTIONS", "_JAVA_OPTIONS", "JDK_JAVA_OPTIONS")
    }
    values = {
        "MB_DB_TYPE": "mysql",
        "MB_DB_CONNECTION_URI": (
            "jdbc:mysql://127.0.0.1:%d/%s?useSSL=false&allowPublicKeyRetrieval=true&serverTimezone=UTC"
            % (db_port, app_db)
        ),
        "MB_DB_HOST": "127.0.0.1",
        "MB_DB_PORT": str(db_port),
        "MB_DB_DBNAME": app_db,
        "MB_DB_USER": "mb_runtime",
        "MB_DB_PASS": creds["mb_runtime"],
        "MB_DB_CONNECTION_TIMEOUT_MS": "10000",
        "MB_JETTY_HOST": "127.0.0.1",
        "MB_JETTY_PORT": str(web_port),
        "MB_ENCRYPTION_SECRET_KEY": creds["metabase_encryption_key"],
        "MB_SITE_URL": "http://127.0.0.1:%d" % web_port,
        "MB_ANON_TRACKING_ENABLED": "false",
        "MB_CHECK_FOR_UPDATES": "false",
    }
    env.update(values)
    return env, values


def java_hosts_override(paths: dict) -> Path:
    """Write a per-instance JVM hosts override file for InetAddress.getLocalHost().

    Metabase 0.66 starts Quartz with SimpleInstanceIdGenerator, which calls
    InetAddress.getLocalHost().  On Windows the JDK obtains the local hostname
    through the ANSI code page; when the computer name contains characters that
    the system code page cannot represent (for example a Chinese hostname on a
    CP932/Japanese system), the JVM sees a lossy mojibake hostname such as
    "?睿?的?算机" and DNS lookup of it fails with UnknownHostException, aborting
    Metabase startup ("Cannot run without an instance id").

    This writes <instance>/metabase/hosts-java containing 127.0.0.1 mappings for
    "localhost", the real Unicode hostname and the ANSI round-tripped hostname,
    and passes it to the JVM with -Djdk.net.hosts.file.  It is a per-JVM option
    only: the system hosts file and DNS settings are never modified.
    """
    import locale

    names: list[str] = []
    try:
        real = socket.gethostname()
    except OSError:
        real = ""
    if real:
        names.append(real)
        for enc in (locale.getpreferredencoding(False), "mbcs"):
            try:
                alias = real.encode(enc, "replace").decode(enc, "replace")
            except (LookupError, UnicodeError):
                continue
            if alias and alias not in names:
                names.append(alias)
    lines = ["# JVM-only hosts override generated by src/runtime.py (system hosts file untouched).", "127.0.0.1 localhost"]
    for name in names:
        lines.append("127.0.0.1 " + name)
    target = paths["metabase_dir"] / "hosts-java"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return target


def write_metabase_env_json(paths: dict, inst: dict, values: dict, cmd: list[str], started_at: str) -> None:
    doc = {
        "note": "Secret values are injected at launch from <home>/secrets/credentials.json and are redacted here.",
        "run_id": inst["run_id"],
        "home": str(paths["home"]),
        "cwd": str(paths["metabase_dir"]),
        "cmd": cmd,
        "env": {k: ("***REDACTED***" if k in SECRET_ENV_KEYS else v) for k, v in sorted(values.items())},
        "redacted_keys": list(SECRET_ENV_KEYS),
        "pid": (inst.get("pids") or {}).get("metabase"),
        "started_at_utc": started_at,
        "log_paths": {"stdout": str(paths["metabase_out"]), "stderr": str(paths["metabase_err"])},
        "launch": inst.get("metabase_launch"),
    }
    config.write_json(paths["metabase_env"], doc)


def start_metabase(inst: dict, paths: dict, creds: dict, settings: dict, home: Path | None = None,
                   *, timeout: float = HEALTH_TIMEOUT_SECONDS, max_wait: float = HEALTH_MAX_WAIT_SECONDS) -> dict:
    """Launch Metabase detached and wait for /api/health == ok.

    Health wait is progress-aware: the launch fails after `timeout` seconds (default 180s) without any
    new output in the Metabase log files, and in any case after `max_wait` seconds (default 900s).
    This keeps the 180s budget for a normal boot while tolerating the one-time Liquibase schema
    bootstrap of an empty mb_app database on a slow disk (observed >180s).
    """
    home = home or HOME
    run_id = inst["run_id"]
    db_port = int(inst["db_port"])
    web_port = int(inst["web_port"])
    jar = config.metabase_jar(home)
    java = config.java_exe(home)
    if not java.is_file():
        raise RuntimeError("runtime Java 25 not found: %s" % java)
    if not jar.is_file():
        raise RuntimeError("metabase.jar not found: %s" % jar)
    memory_mb = int((settings.get("metabase") or {}).get("memory_mb") or 1400)
    env, values = metabase_env(paths, inst, creds, settings, home)
    paths["metabase_dir"].mkdir(parents=True, exist_ok=True)
    hosts_file = java_hosts_override(paths)
    inst["jvm_hosts_override"] = str(hosts_file)
    cmd = [
        str(java),
        "-Xms256m",
        "-Xmx%dm" % memory_mb,
        "-Djdk.net.hosts.file=%s" % str(hosts_file),
        "-jar",
        str(jar),
    ]
    paths["metabase_err"].parent.mkdir(parents=True, exist_ok=True)
    for logf in (paths["metabase_out"], paths["metabase_err"]):
        if not logf.exists():
            logf.touch()
    started_at = iso()
    t0 = time.monotonic()
    with open(paths["metabase_out"], "ab") as fout, open(paths["metabase_err"], "ab") as ferr:
        banner = ("\n===== launch %s run_id=%s pid_pending web_port=%d =====\n" % (started_at, run_id, web_port)).encode("utf-8")
        fout.write(banner)
        ferr.write(banner)
        fout.flush()
        ferr.flush()
        proc, launch_info = _popen_detached(
            cmd,
            cwd=str(paths["metabase_dir"]),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=fout,
            stderr=ferr,
        )
    pid = proc.pid
    launch_info["tool"] = "metabase"
    launch_info["pid"] = pid
    append_log(
        paths["runtime_log"],
        "launch metabase pid=%s flags=%s breakaway=%s fallback=%s%s cmd=%s"
        % (
            pid,
            launch_info["creationflags_hex"],
            launch_info["breakaway_from_job"],
            launch_info["fallback"],
            (" reason=" + str(launch_info["fallback_reason"])) if launch_info["fallback"] else "",
            " ".join(cmd),
        ),
    )
    inst.setdefault("pids", {})["metabase"] = pid
    inst["metabase_launch"] = launch_info
    inst["status"] = "starting"
    write_instance(inst, home)
    write_metabase_env_json(paths, inst, values, cmd, started_at)
    t_launch = time.monotonic()
    deadline = t_launch + max_wait
    last_progress = t_launch
    log_sizes = {p: (p.stat().st_size if p.exists() else 0) for p in (paths["metabase_out"], paths["metabase_err"])}
    attempts = 0
    last = None
    health_ok = False
    while time.monotonic() < deadline:
        attempts += 1
        if not pid_alive(pid):
            raise RuntimeError(
                "Metabase process exited during startup (pid %s, rc=%s).\n--- stderr tail ---\n%s\n--- stdout tail ---\n%s"
                % (pid, proc.poll(), read_tail(paths["metabase_err"], 80, since_marker=True), read_tail(paths["metabase_out"], 80, since_marker=True))
            )
        last = http_health(web_port, timeout=5)
        if last.get("health_ok"):
            health_ok = True
            break
        now = time.monotonic()
        grew = False
        for p in log_sizes:
            try:
                size = p.stat().st_size
            except OSError:
                size = log_sizes[p]
            if size != log_sizes[p]:
                log_sizes[p] = size
                grew = True
        if grew:
            last_progress = now
        if now - last_progress >= timeout:
            raise RuntimeError(
                "Metabase /api/health did not return ok within %ss without startup progress (waited %.0fs total; last response: %s).\n--- stderr tail ---\n%s\n--- stdout tail ---\n%s"
                % (
                    timeout,
                    now - t_launch,
                    {k: last.get(k) for k in ("status", "error", "text")} if last else None,
                    read_tail(paths["metabase_err"], 80, since_marker=True),
                    read_tail(paths["metabase_out"], 80, since_marker=True),
                )
            )
        time.sleep(2)
    if not health_ok:
        raise RuntimeError(
            "Metabase /api/health did not return ok within max wait %ss (last response: %s).\n--- stderr tail ---\n%s\n--- stdout tail ---\n%s"
            % (
                max_wait,
                {k: last.get(k) for k in ("status", "error", "text")} if last else None,
                read_tail(paths["metabase_err"], 80, since_marker=True),
                read_tail(paths["metabase_out"], 80, since_marker=True),
            )
        )
    startup_seconds = round(time.monotonic() - t0, 2)
    # loopback + owner checks
    ls = listeners(web_port)
    problems = []
    if not ls:
        problems.append("web port %d is not listening after health ok" % web_port)
    else:
        if not all(str(l["local_host"]).startswith("127.0.0.1") for l in ls):
            problems.append("Metabase is not bound to loopback only: %r" % [l["local_host"] for l in ls])
        if not any(int(l["pid"]) == int(pid) for l in ls):
            problems.append("web port %d is owned by pid(s) %r, not launched pid %s" % (web_port, sorted({l["pid"] for l in ls}), pid))
    if problems:
        raise RuntimeError("Metabase loopback/ownership check failed: " + "; ".join(problems))
    # app database metadata tables must exist in mb_app (proves MySQL backend, not H2)
    mb_tables = 0
    last_db_err = None
    deadline_db = time.monotonic() + 30
    while time.monotonic() < deadline_db:
        conn = None
        try:
            conn = db.connect_user("root", creds["mysql_root"], port=db_port, home=home)
            cur = conn.cursor()
            cur.execute("SELECT COUNT(*) AS n FROM information_schema.tables WHERE table_schema=%s", ("mb_app",))
            mb_tables = int(cur.fetchone()["n"])
            if mb_tables > 0:
                break
        except Exception as exc:  # noqa: BLE001
            last_db_err = exc
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception as exc:  # noqa: BLE001 - best-effort close of a probe connection
                    debug("start_metabase: closing mb_app probe connection failed: %s: %s" % (type(exc).__name__, exc))
        time.sleep(1)
    if mb_tables <= 0:
        raise RuntimeError("mb_app has no Metabase metadata tables after health ok (last error: %s)" % last_db_err)
    props = http_request("GET", "http://127.0.0.1:%d/api/session/properties" % web_port, timeout=15)
    pbody = props.get("body") if isinstance(props.get("body"), dict) else {}
    version_api = pbody.get("version") if isinstance(pbody.get("version"), dict) else None
    anon = pbody.get("anon-tracking-enabled")
    updates = pbody.get("check-for-updates")
    health = {
        "ok": True,
        "checked_at_utc": iso(),
        "startup_seconds": startup_seconds,
        "health_attempts": attempts,
        "url": "http://127.0.0.1:%d/api/health" % web_port,
        "http_status": last.get("status") if last else None,
        "loopback_only": True,
        "listener_pid": pid,
        "mb_app_table_count": mb_tables,
        "session_properties_ok": bool(props.get("ok")),
        "version_api": version_api,
        "anon_tracking_enabled": anon,
        "check_for_updates": updates,
        "site_name": pbody.get("site-name"),
        "launch": launch_info,
    }
    inst["pids"]["metabase"] = pid
    inst["metabase_health"] = health
    if version_api and version_api.get("tag"):
        inst["metabase_version"] = version_api["tag"]
    inst["metabase_url"] = "http://127.0.0.1:%d" % web_port
    write_instance(inst, home)
    return {"pid": pid, "startup_seconds": startup_seconds, "health": health}


def stop_metabase(inst: dict, paths: dict, home: Path | None = None, *,
                  graceful_wait: float = 15, force_wait: float = 30) -> dict:
    """Stop this instance's Metabase: try graceful taskkill, then /F; verify web port release."""
    home = home or HOME
    web_port = int(inst["web_port"])
    disc = discover_processes(inst)
    pid = disc["metabase"]
    result = {
        "pid": pid,
        "web_port": web_port,
        "already_stopped": pid is None,
        "graceful_supported": None,
        "method": None,
        "force_used": False,
        "force_reason": None,
        "graceful_note": None,
        "stop_policy": "taskkill /PID (no /F) for up to 15s; if still alive or graceful termination unsupported, taskkill /PID /F for up to 30s; then wait up to 20s for the web port to be released",
        "alive_after": False,
        "port_released": not listeners(web_port),
        "listeners_after": [],
        "ownership": disc.get("metabase_check"),
    }
    if pid is None:
        result["method"] = "not_running"
        if listeners(web_port):
            result["listeners_after"] = port_status(web_port)["owners"]
        return result
    r = run_capture(["taskkill", "/PID", str(pid)], timeout=30)
    combined = (r["stdout"] + " " + r["stderr"]).lower()
    result["graceful_attempt"] = {"rc": r["rc"], "stdout": r["stdout"].strip()[-300:], "stderr": r["stderr"].strip()[-300:]}
    force_hint = any(tok in combined for tok in ("forcefully", "only be terminated", "/f", "强制", "只能"))
    if r["rc"] == 0:
        result["graceful_supported"] = True
        wait_until(lambda: not pid_alive(pid), graceful_wait)
        if not pid_alive(pid):
            result["method"] = "taskkill_graceful"
            result["graceful_note"] = "taskkill /PID without /F exited rc=0 and the process exited within %ss" % graceful_wait
    else:
        result["graceful_supported"] = not force_hint
        if not force_hint:
            wait_until(lambda: not pid_alive(pid), graceful_wait)
            if not pid_alive(pid):
                result["method"] = "taskkill_graceful_rc_nonzero"
                result["graceful_note"] = "taskkill /PID without /F returned rc=%s but the process exited within %ss" % (r["rc"], graceful_wait)
    if pid_alive(pid):
        chk = verify_metabase_owner(inst, pid)
        if not chk["owned"]:
            result["alive_after"] = True
            result["method"] = (result["method"] or "still_running") + "+refused_force"
            result["force_reason"] = "ownership_check_failed"
            result["error"] = "refusing to force-kill pid %s: %s" % (pid, chk["reason"])
            result["port_released"] = not listeners(web_port)
            return result
        rf = run_capture(["taskkill", "/PID", str(pid), "/F"], timeout=30)
        result["force"] = {"rc": rf["rc"], "stdout": rf["stdout"].strip()[-300:], "stderr": rf["stderr"].strip()[-300:]}
        result["force_used"] = True
        if result["graceful_supported"]:
            result["method"] = "taskkill_force_after_graceful_timeout"
            result["force_reason"] = "graceful_timeout"
            result["graceful_note"] = "taskkill /PID without /F returned rc=0 but the process was still alive after %ss; taskkill /F used" % graceful_wait
        else:
            result["method"] = "taskkill_force_after_graceful_unsupported"
            result["force_reason"] = "graceful_unsupported"
            result["graceful_note"] = "taskkill /PID without /F (rc=%s) reported that the process can only be terminated forcefully; taskkill /F used" % r["rc"]
        wait_until(lambda: not pid_alive(pid), force_wait)
    result["alive_after"] = pid_alive(pid)
    result["port_released"] = wait_until(lambda: not listeners(web_port), 20)
    if listeners(web_port):
        result["listeners_after"] = port_status(web_port)["owners"]
    return result


def cleanup_instance(inst: dict, paths: dict, creds: dict, home: Path | None = None) -> dict:
    """Best-effort stop of both services of a half-started instance (never raises)."""
    home = home or HOME
    out = {"metabase": None, "mysqld": None}
    try:
        out["metabase"] = stop_metabase(inst, paths, home)
    except Exception as exc:  # noqa: BLE001
        out["metabase"] = {"error": "%s: %s" % (type(exc).__name__, exc)}
    try:
        out["mysqld"] = stop_mysqld(inst, paths, creds, home)
    except Exception as exc:  # noqa: BLE001
        out["mysqld"] = {"error": "%s: %s" % (type(exc).__name__, exc)}
    inst.setdefault("pids", {})
    inst["pids"]["metabase"] = None
    inst["pids"]["mysqld"] = None
    return out


# --------------------------------------------------------------------------
# start / stop / status
# --------------------------------------------------------------------------
def _validate_ports(db_port: int, web_port: int) -> None:
    for name, port in (("db_port", db_port), ("web_port", web_port)):
        if not (1024 <= int(port) <= 65535):
            raise RuntimeError("%s=%s is outside the allowed range 1024-65535" % (name, port))
    if int(db_port) == int(web_port):
        raise RuntimeError("db_port and web_port must differ (both %s)" % db_port)
    if {int(db_port), int(web_port)} & {3306, 33060}:
        raise RuntimeError("refusing to use the system MySQL ports 3306/33060; use dedicated ports such as 13326/13327 and 13000/13001")


def _assert_ports_free(items) -> None:
    problems = []
    for port, label in items:
        st = port_status(port)
        if st["listening"]:
            owners = ", ".join("%s (pid %s) on %s" % (o["process"], o["pid"], o["local"]) for o in st["owners"]) or "unknown owner"
            problems.append("%s port %d is already in use by %s" % (label, port, owners))
    if problems:
        raise RuntimeError("; ".join(problems) + ". Choose free ports (e.g. db 13327 / web 13001 for a second instance) or stop the conflicting process.")


def _summ_counts(mres: dict) -> dict:
    out = {}
    for key in ("applied_migrations", "skipped_migrations", "views", "quality_views", "grants", "views_granted", "warnings"):
        if key not in mres:
            continue
        value = mres[key]
        if isinstance(value, (list, tuple)):
            items = list(value)
            out[key] = {"count": len(items), "items": items[:100] + (["..."] if len(items) > 100 else [])}
        else:
            out[key] = value
    return out


def _basic_instance(run_id: str, db_port: int, web_port: int, paths: dict, settings: dict) -> dict:
    now = iso()
    return {
        "run_id": run_id,
        "role": "primary",
        "source_run_id": None,
        "instance_uuid": str(uuid.uuid4()),
        "mysql_server_uuid": None,
        "status": "initializing",
        "created_at_utc": now,
        "started_at_utc": None,
        "stopped_at_utc": None,
        "first_started_at_utc": None,
        "started_count": 0,
        "host": "127.0.0.1",
        "db_port": int(db_port),
        "web_port": int(web_port),
        "pids": {"mysqld": None, "metabase": None},
        "versions": {"java": None, "mysql": None, "metabase": None},
        "java_version": None,
        "mysql_version": None,
        "mysql_version_comment": None,
        "metabase_version": None,
        "metabase_version_info": None,
        "metabase_jar": str(config.metabase_jar(paths["home"])),
        "metabase_jar_sha256": None,
        "datadir": str(paths["data_dir"]),
        "basedir": str(config.mysql_home(paths["home"])),
        "my_ini": str(paths["my_ini"]),
        "log_paths": {
            "mysql_log": str(paths["mysql_log"]),
            "mysql_pid_file": str(paths["mysql_pid_file"]),
            "metabase_out": str(paths["metabase_out"]),
            "metabase_err": str(paths["metabase_err"]),
            "metabase_env": str(paths["metabase_env"]),
            "runtime_log": str(paths["runtime_log"]),
            "initialize_log": str(paths["init_log"]),
        },
        "metabase_url": "http://127.0.0.1:%d" % int(web_port),
        "server_info": None,
        "mysql_vars": None,
        "mysqlx_vars": None,
        "migrations": None,
        "metabase_health": None,
        "metabase_stopped_for_backup": False,
        "last_backup": None,
        "runtime_home": str(paths["home"]),
        "repo_root": str(REPO_ROOT),
        "settings": {
            "default_db_port": settings.get("default_db_port"),
            "default_web_port": settings.get("default_web_port"),
            "databases": settings.get("databases"),
            "memory_mb": (settings.get("metabase") or {}).get("memory_mb"),
        },
    }


def _fill_versions(inst: dict, home: Path | None = None) -> None:
    home = home or HOME
    jv = collect_java_version(home)
    inst["java_version"] = (jv["raw"][0] if jv["raw"] else None)
    inst["java_version_info"] = jv
    inst.setdefault("versions", {})["java"] = jv.get("version")
    jar = config.metabase_jar(home)
    mvinfo = read_metabase_version(jar)
    inst["metabase_version_info"] = mvinfo
    if mvinfo.get("tag"):
        inst["metabase_version"] = mvinfo["tag"]
    inst["metabase_jar"] = str(jar)
    inst["metabase_jar_size_bytes"] = jar.stat().st_size if jar.is_file() else None
    inst.setdefault("versions", {})["metabase"] = mvinfo.get("tag")
    inst["metabase_jar_sha256"] = _jar_sha256(home)


def run_start(args) -> dict:
    home = HOME
    settings = db.settings(home)
    for d in (home, home / "logs", config.instances_dir(home), config.backups_dir(home), config.secrets_dir(home), config.evidence_dir(home)):
        d.mkdir(parents=True, exist_ok=True)
    run_id = config.validate_run_id(args.run_id)
    paths = instance_paths(run_id, home)
    existing = read_instance(run_id, home)
    if args.fresh:
        if existing is not None:
            disc = discover_processes(existing)
            if disc["state"] != "stopped":
                raise RuntimeError("cannot --fresh: instance %s is still running (%s); run scripts/stop.ps1 -RunId %s first" % (run_id, disc["state"], run_id))
        if paths["instance_dir"].exists():
            confirm = args.confirm_name or ""
            if not confirm and sys.stdin.isatty():
                confirm = input("about to delete instance dir %s; type the run id to confirm: " % paths["instance_dir"]).strip()
            if confirm != run_id:
                raise RuntimeError("--fresh requires --confirm-name %s (got %r); nothing was deleted" % (run_id, confirm))
            target = paths["instance_dir"].resolve()
            allowed = config.instances_dir(home).resolve()
            if target.parent != allowed:
                raise RuntimeError("refusing to delete path outside the instances dir: %s" % target)
            say("removing existing instance directory %s" % target)
            shutil.rmtree(target)
        existing = None
    creds = db.ensure_credentials(home)
    settings_db = int(settings.get("default_db_port") or 13326)
    settings_web = int(settings.get("default_web_port") or 13000)

    if existing is not None:
        inst = existing
        if inst.get("run_id") != run_id:
            raise RuntimeError("instance.json run_id mismatch: %r vs %r" % (inst.get("run_id"), run_id))
        rec_db, rec_web = int(inst["db_port"]), int(inst["web_port"])
        if args.db_port is not None and int(args.db_port) != rec_db:
            raise RuntimeError("instance %s already exists with db_port=%s; pass a matching -DbPort or use -Fresh" % (run_id, rec_db))
        if args.web_port is not None and int(args.web_port) != rec_web:
            raise RuntimeError("instance %s already exists with web_port=%s; pass a matching -WebPort or use -Fresh" % (run_id, rec_web))
        _validate_ports(rec_db, rec_web)
        inst.setdefault("role", "primary")
        inst.setdefault("source_run_id", None)
        inst.setdefault("pids", {"mysqld": None, "metabase": None})
        say("found existing instance %s (recorded status: %s)" % (run_id, inst.get("status")))
        disc = discover_processes(inst)
        say("live processes: mysqld=%s metabase=%s" % (disc["mysqld"], disc["metabase"]))
        if disc["state"] == "running":
            raise RuntimeError(
                "instance %s is already running (mysqld pid %s on %d, metabase pid %s on %d); use scripts/stop.ps1 first or scripts/status.ps1"
                % (run_id, disc["mysqld"], rec_db, disc["metabase"], rec_web)
            )
        if disc["state"] == "metabase_only":
            say("MySQL is not running while Metabase is alive; stopping the stray Metabase first ...")
            stop_metabase(inst, paths, home)
            disc = discover_processes(inst)
        timing: dict = {}
        total_t0 = time.monotonic()
        try:
            if not paths["my_ini"].is_file():
                write_text(paths["my_ini"], render_my_ini(paths, rec_db, home, bootstrap=False))
            if disc["mysqld"]:
                pid = int(disc["mysqld"])
                inst["pids"]["mysqld"] = pid
                say("reusing running MySQL pid %s on 127.0.0.1:%d" % (pid, rec_db))
                info = collect_server_info(rec_db, creds, home)
                problems = verify_server_info(info, inst, paths, rec_db, pid)
                if problems:
                    raise RuntimeError("running MySQL does not match the instance record: " + "; ".join(problems))
                if inst.get("mysql_server_uuid") and info["raw"]["server_uuid"] != inst["mysql_server_uuid"]:
                    raise RuntimeError("running MySQL @@server_uuid=%s differs from recorded %s" % (info["raw"]["server_uuid"], inst["mysql_server_uuid"]))
                inst["server_info"] = info["raw"]
                inst["mysql_vars"] = info["vars"]
                inst["mysqlx_vars"] = info.get("mysqlx_vars")
                inst["mysql_server_uuid"] = info["raw"]["server_uuid"]
                inst["mysql_version"] = info["raw"]["version"]
                inst["mysql_version_comment"] = info["raw"]["version_comment"]
                inst.setdefault("versions", {})["mysql"] = info["raw"]["version"]
            else:
                _assert_ports_free([(rec_db, "MySQL"), (rec_web, "Metabase")])
                if not paths["data_dir"].is_dir() or not any(paths["data_dir"].iterdir()):
                    raise RuntimeError("instance dir exists but datadir is missing/empty (%s); use -Fresh to rebuild" % paths["data_dir"])
                say("starting MySQL from existing datadir (formal my.ini, skip-name-resolve) ...")
                t_mysql = time.monotonic()
                proc, launch_info = launch_mysqld(paths, paths["my_ini"], home)
                inst["mysql_launch"] = launch_info
                inst["pids"]["mysqld"] = proc.pid
                inst["pids"]["mysqld_launcher"] = proc.pid
                inst["status"] = "starting"
                write_instance(inst, home)
                ready = wait_mysql_ready(inst, paths, rec_db, "root", creds["mysql_root"], timeout=90, launched_pid=proc.pid)
                inst["pids"]["mysqld"] = ready["pid"]
                inst["pids"]["mysqld_launcher"] = proc.pid
                write_instance(inst, home)
                info = collect_server_info(rec_db, creds, home)
                problems = verify_server_info(info, inst, paths, rec_db, ready["pid"])
                if problems:
                    raise RuntimeError("MySQL server read-back verification failed: " + "; ".join(problems))
                if inst.get("mysql_server_uuid") and info["raw"]["server_uuid"] != inst["mysql_server_uuid"]:
                    raise RuntimeError("MySQL @@server_uuid=%s differs from recorded %s (datadir replaced?)" % (info["raw"]["server_uuid"], inst["mysql_server_uuid"]))
                inst["server_info"] = info["raw"]
                inst["mysql_vars"] = info["vars"]
                inst["mysqlx_vars"] = info.get("mysqlx_vars")
                inst["mysql_server_uuid"] = info["raw"]["server_uuid"]
                inst["mysql_version"] = info["raw"]["version"]
                inst["mysql_version_comment"] = info["raw"]["version_comment"]
                inst["datadir"] = info["raw"]["datadir"]
                inst.setdefault("versions", {})["mysql"] = info["raw"]["version"]
                timing["mysql_start_seconds"] = round(time.monotonic() - t_mysql, 2)
                say("MySQL ready in %.1fs (server pid %s, launcher pid %s, VERSION=%s, @@server_uuid=%s)" % (timing["mysql_start_seconds"], ready["pid"], proc.pid, info["raw"]["version"], info["raw"]["server_uuid"]))
            write_instance(inst, home)
            say("applying SQL migrations (idempotent) ...")
            mres = migrate.apply_migrations(port=rec_db, home=home)
            inst["migrations"] = {"applied_at_utc": iso(), "summary": _summ_counts(mres)}
            say("migrations: " + json.dumps(inst["migrations"]["summary"], ensure_ascii=False))
            write_instance(inst, home)
            say("starting Metabase on 127.0.0.1:%d (health wait: fail after %ss without log progress, hard cap %ss) ..." % (rec_web, HEALTH_TIMEOUT_SECONDS, HEALTH_MAX_WAIT_SECONDS))
            health = start_metabase(inst, paths, creds, settings, home)
            timing["metabase_start_seconds"] = health["startup_seconds"]
            say("Metabase healthy in %.1fs (pid %s, %s)" % (health["startup_seconds"], health["pid"], health["health"].get("version_api", {}).get("tag") if isinstance(health["health"].get("version_api"), dict) else health["health"].get("version_api")))
        except Exception as exc:
            cleanup = cleanup_instance(inst, paths, creds, home)
            inst["status"] = "failed"
            inst["stopped_at_utc"] = iso()
            inst["last_error"] = "%s: %s" % (type(exc).__name__, str(exc)[:1500])
            inst["failure_cleanup"] = cleanup
            write_instance(inst, home)
            raise RuntimeError(
                "%s\n(cleanup: %s)"
                % (exc, json.dumps({k: (v or {}).get("method") for k, v in cleanup.items()}, ensure_ascii=False))
            ) from exc
        now = iso()
        inst["status"] = "running"
        inst["started_at_utc"] = now
        inst["first_started_at_utc"] = inst.get("first_started_at_utc") or now
        inst["stopped_at_utc"] = None
        inst["metabase_stopped_for_backup"] = False
        inst["started_count"] = int(inst.get("started_count") or 0) + 1
        _fill_versions(inst, home)
        inst["metabase_url"] = "http://127.0.0.1:%d" % rec_web
        write_instance(inst, home)
        instance_log(inst, "start complete: " + json.dumps({"db_port": rec_db, "web_port": rec_web, "pids": inst["pids"]}, ensure_ascii=False))
        timing["total_seconds"] = round(time.monotonic() - total_t0, 2)
        return {
            "command": "start",
            "ok": True,
            "run_id": run_id,
            "reused_existing": True,
            "status": "running",
            "instance_uuid": inst["instance_uuid"],
            "mysql_server_uuid": inst["mysql_server_uuid"],
            "db_port": rec_db,
            "web_port": rec_web,
            "pids": inst["pids"],
            "launch": {
                "mysqld": inst.get("mysql_launch") or inst.get("bootstrap_launch"),
                "metabase": inst.get("metabase_launch"),
            },
            "versions": inst["versions"],
            "metabase_url": inst["metabase_url"],
            "metabase_health": inst.get("metabase_health"),
            "migrations": (inst.get("migrations") or {}).get("summary"),
            "timings": timing,
            "instance_json": str(paths["instance_json"]),
        }

    # ---- brand new instance -------------------------------------------------
    db_port = int(args.db_port if args.db_port is not None else settings_db)
    web_port = int(args.web_port if args.web_port is not None else settings_web)
    _validate_ports(db_port, web_port)
    _assert_ports_free([(db_port, "MySQL"), (web_port, "Metabase")])
    say("creating new instance %s: db_port=%d web_port=%d home=%s" % (run_id, db_port, web_port, home))
    for d in (paths["mysql_dir"], paths["metabase_dir"] / "logs", paths["instance_dir"] / "logs"):
        d.mkdir(parents=True, exist_ok=True)
    inst = _basic_instance(run_id, db_port, web_port, paths, settings)
    _fill_versions(inst, home)
    write_instance(inst, home)
    total_t0 = time.monotonic()
    timing = {}
    try:
        say("[1/6] initializing MySQL datadir (--initialize-insecure) ...")
        init = initialize_mysql_datadir(paths, db_port, home)
        inst["mysql_init"] = {"seconds": init["seconds"], "at_utc": iso(), "log": init["log"]}
        say("      datadir initialized in %.1fs" % init["seconds"])
        write_instance(inst, home)
        say("[2/6] launching bootstrap MySQL (temporary profile WITHOUT skip-name-resolve) ...")
        boot, boot_launch = launch_mysqld(paths, paths["bootstrap_ini"], home)
        inst["bootstrap_launch"] = boot_launch
        inst["pids"]["mysqld"] = boot.pid
        inst["pids"]["mysqld_launcher"] = boot.pid
        write_instance(inst, home)
        ready = wait_mysql_ready(inst, paths, db_port, "root", "", timeout=90, launched_pid=boot.pid)
        inst["pids"]["mysqld"] = ready["pid"]
        inst["pids"]["mysqld_launcher"] = boot.pid
        write_instance(inst, home)
        say("      bootstrap MySQL ready in %.1fs (server pid %s, launcher pid %s)" % (ready["seconds"], ready["pid"], boot.pid))
        say("[3/6] provisioning databases, accounts and grants via src/db.py ...")
        stmts = db.ensure_databases_and_accounts(db_port, home)
        n_stmts = len(stmts) if isinstance(stmts, (list, tuple)) else None
        say("      executed %s provisioning statements" % n_stmts)
        inst["bootstrap"] = {"at_utc": iso(), "ready_seconds": ready["seconds"], "provision_statements": n_stmts}
        write_instance(inst, home)
        say("[4/6] shutting down bootstrap MySQL cleanly (mysqladmin shutdown) ...")
        sres = stop_mysqld(inst, paths, creds, home, timeout=90)
        if sres.get("alive_after") or not sres.get("port_released"):
            raise RuntimeError("bootstrap MySQL did not shut down cleanly: " + json.dumps(sres, ensure_ascii=False))
        inst["pids"]["mysqld"] = None
        inst["pids"]["mysqld_launcher"] = None
        inst["bootstrap"]["shutdown_method"] = sres.get("method")
        write_instance(inst, home)
        say("      bootstrap MySQL stopped (%s)" % sres.get("method"))
        say("[5/6] writing formal my.ini (skip-name-resolve) and launching MySQL ...")
        write_text(paths["my_ini"], render_my_ini(paths, db_port, home, bootstrap=False))
        t_mysql = time.monotonic()
        proc, launch_info = launch_mysqld(paths, paths["my_ini"], home)
        inst["mysql_launch"] = launch_info
        inst["pids"]["mysqld"] = proc.pid
        inst["pids"]["mysqld_launcher"] = proc.pid
        write_instance(inst, home)
        ready2 = wait_mysql_ready(inst, paths, db_port, "root", creds["mysql_root"], timeout=90, launched_pid=proc.pid)
        inst["pids"]["mysqld"] = ready2["pid"]
        inst["pids"]["mysqld_launcher"] = proc.pid
        write_instance(inst, home)
        info = collect_server_info(db_port, creds, home)
        problems = verify_server_info(info, inst, paths, db_port, ready2["pid"])
        if problems:
            raise RuntimeError("MySQL server read-back verification failed: " + "; ".join(problems))
        timing["mysql_start_seconds"] = round(time.monotonic() - t_mysql, 2)
        inst["server_info"] = info["raw"]
        inst["mysql_vars"] = info["vars"]
        inst["mysqlx_vars"] = info.get("mysqlx_vars")
        inst["mysql_server_uuid"] = info["raw"]["server_uuid"]
        inst["mysql_version"] = info["raw"]["version"]
        inst["mysql_version_comment"] = info["raw"]["version_comment"]
        inst["datadir"] = info["raw"]["datadir"]
        inst["my_ini"] = str(paths["my_ini"])
        inst.setdefault("versions", {})["mysql"] = info["raw"]["version"]
        write_instance(inst, home)
        say(
            "      MySQL ready in %.1fs (server pid %s, launcher pid %s): VERSION=%s / %s; @@port=%s; @@server_uuid=%s; @@session.time_zone=%s; datadir=%s"
            % (timing["mysql_start_seconds"], ready2["pid"], proc.pid, info["raw"]["version"], info["raw"]["version_comment"], info["raw"]["port"], info["raw"]["server_uuid"], info["raw"]["session_time_zone"], info["raw"]["datadir"])
        )
        say("      mysql vars: " + json.dumps(info["vars"], ensure_ascii=False, default=str))
        say("[6/6] applying SQL migrations (ops_dw tables, ops_report views, quality views, bi_reader grants) ...")
        mres = migrate.apply_migrations(port=db_port, home=home)
        inst["migrations"] = {"applied_at_utc": iso(), "summary": _summ_counts(mres)}
        say("      migrations: " + json.dumps(inst["migrations"]["summary"], ensure_ascii=False))
        write_instance(inst, home)
        say("starting Metabase on 127.0.0.1:%d (health wait: fail after %ss without log progress, hard cap %ss; first boot runs Liquibase schema bootstrap and can exceed 180s on a slow disk) ..." % (web_port, HEALTH_TIMEOUT_SECONDS, HEALTH_MAX_WAIT_SECONDS))
        health = start_metabase(inst, paths, creds, settings, home)
        timing["metabase_start_seconds"] = health["startup_seconds"]
        say("Metabase healthy in %.1fs (pid %s)" % (health["startup_seconds"], health["pid"]))
    except Exception as exc:
        cleanup = cleanup_instance(inst, paths, creds, home)
        inst["status"] = "failed"
        inst["stopped_at_utc"] = iso()
        inst["last_error"] = "%s: %s" % (type(exc).__name__, str(exc)[:1500])
        inst["failure_cleanup"] = cleanup
        write_instance(inst, home)
        raise RuntimeError(
            "%s\n(cleanup: %s; logs kept under %s)"
            % (exc, json.dumps({k: (v or {}).get("method") for k, v in cleanup.items()}, ensure_ascii=False), paths["instance_dir"])
        ) from exc
    now = iso()
    inst["status"] = "running"
    inst["started_at_utc"] = now
    inst["first_started_at_utc"] = now
    inst["stopped_at_utc"] = None
    inst["metabase_stopped_for_backup"] = False
    inst["started_count"] = int(inst.get("started_count") or 0) + 1
    _fill_versions(inst, home)
    inst["versions"]["mysql"] = inst["mysql_version"]
    inst["metabase_url"] = "http://127.0.0.1:%d" % web_port
    write_instance(inst, home)
    instance_log(inst, "start complete: " + json.dumps({"db_port": db_port, "web_port": web_port, "pids": inst["pids"]}, ensure_ascii=False))
    timing["total_seconds"] = round(time.monotonic() - total_t0, 2)
    return {
        "command": "start",
        "ok": True,
        "run_id": run_id,
        "reused_existing": False,
        "status": "running",
        "instance_uuid": inst["instance_uuid"],
        "mysql_server_uuid": inst["mysql_server_uuid"],
        "db_port": db_port,
        "web_port": web_port,
        "pids": inst["pids"],
        "launch": {
            "mysqld": inst.get("mysql_launch") or inst.get("bootstrap_launch"),
            "metabase": inst.get("metabase_launch"),
        },
        "versions": inst["versions"],
        "server_info": inst.get("server_info"),
        "mysql_vars": inst.get("mysql_vars"),
        "metabase_url": inst["metabase_url"],
        "metabase_health": inst.get("metabase_health"),
        "migrations": (inst.get("migrations") or {}).get("summary"),
        "timings": timing,
        "instance_json": str(paths["instance_json"]),
    }


def run_stop(args) -> dict:
    home = HOME
    run_id = config.validate_run_id(args.run_id)
    paths = instance_paths(run_id, home)
    inst = read_instance(run_id, home)
    if inst is None:
        raise RuntimeError("no instance record for run_id %r under %s (nothing to stop)" % (run_id, config.instances_dir(home)))
    creds = db.load_credentials(home)
    disc = discover_processes(inst)
    db_port, web_port = int(inst["db_port"]), int(inst["web_port"])
    say("stopping instance %s (live: mysqld=%s metabase=%s)" % (run_id, disc["mysqld"], disc["metabase"]))
    if disc["metabase"]:
        say("stopping Metabase pid %s (graceful attempt, then force if needed) ..." % disc["metabase"])
        mb = stop_metabase(inst, paths, home)
        say("Metabase stop: method=%s graceful_supported=%s alive_after=%s port_released=%s" % (mb.get("method"), mb.get("graceful_supported"), mb.get("alive_after"), mb.get("port_released")))
    else:
        mb = {"already_stopped": True, "pid": None, "method": "not_running", "alive_after": False, "port_released": not listeners(web_port), "web_port": web_port}
        if listeners(web_port):
            mb["listeners_after"] = port_status(web_port)["owners"]
    if disc["mysqld"]:
        say("stopping MySQL pid %s via mysqladmin shutdown ..." % disc["mysqld"])
        my = stop_mysqld(inst, paths, creds, home, timeout=90)
        say("MySQL stop: method=%s clean_shutdown=%s alive_after=%s port_released=%s" % (my.get("method"), my.get("clean_shutdown"), my.get("alive_after"), my.get("port_released")))
    else:
        my = {"already_stopped": True, "pid": None, "method": "not_running", "alive_after": False, "port_released": not listeners(db_port), "port": db_port}
        if listeners(db_port):
            my["listeners_after"] = port_status(db_port)["owners"]
    time.sleep(0.3)
    db_list = listeners(db_port)
    web_list = listeners(web_port)
    residual = []
    for key in ("mysqld", "metabase"):
        pid = (inst.get("pids") or {}).get(key) or disc.get(key)
        if pid and pid_alive(pid):
            chk = verify_mysqld_owner(inst, pid) if key == "mysqld" else verify_metabase_owner(inst, pid)
            if chk["owned"]:
                residual.append({"service": key, "pid": int(pid)})
    now = iso()
    inst.setdefault("pids", {})
    inst["pids"]["mysqld"] = None
    inst["pids"]["metabase"] = None
    ok = not residual and not db_list and not web_list
    inst["status"] = "stopped" if ok else "stop_incomplete"
    if ok:
        inst["stopped_at_utc"] = now
    inst["metabase_stopped_for_backup"] = False
    inst["last_stop"] = {
        "at_utc": now,
        "metabase": mb,
        "mysqld": my,
        "residual_processes": residual,
        "ports_listening_after": {"db": [l["pid"] for l in db_list], "web": [l["pid"] for l in web_list]},
    }
    write_instance(inst, home)
    instance_log(inst, "stop: " + json.dumps({"ok": ok, "metabase": mb.get("method"), "mysqld": my.get("method"), "residual": residual}, ensure_ascii=False))
    result = {
        "command": "stop",
        "ok": ok,
        "run_id": run_id,
        "status": inst["status"],
        "db_port": db_port,
        "web_port": web_port,
        "metabase": mb,
        "mysqld": my,
        "residual_processes": residual,
        "ports_listening_after": {"db": [{"pid": l["pid"], "local": "%s:%s" % (l["local_host"], l["local_port"])} for l in db_list], "web": [{"pid": l["pid"], "local": "%s:%s" % (l["local_host"], l["local_port"])} for l in web_list]},
        "instance_json": str(paths["instance_json"]),
    }
    if not ok:
        result["error"] = "stop incomplete: residual processes=%r, db_port listeners=%r, web_port listeners=%r" % (residual, [l["pid"] for l in db_list], [l["pid"] for l in web_list])
    return result


def _status_one(inst: dict, home: Path | None = None) -> dict:
    home = home or HOME
    disc = discover_processes(inst)
    db_port, web_port = int(inst["db_port"]), int(inst["web_port"])
    health = None
    if disc["metabase"]:
        h = http_health(web_port, timeout=5)
        health = {"ok": h.get("health_ok"), "http_status": h.get("status"), "body": h.get("body") if h.get("health_ok") else {"error": h.get("error"), "text": h.get("text")}}
    mysql: dict = {"reachable": False}
    if disc["mysqld"]:
        conn = None
        try:
            creds = db.load_credentials(home)
            conn = db.connect_user("root", creds["mysql_root"], port=db_port, home=home)
            cur = conn.cursor()
            cur.execute("SELECT VERSION() AS version, @@port AS port, @@server_uuid AS server_uuid, @@datadir AS datadir, @@session.time_zone AS time_zone, @@skip_name_resolve AS skip_name_resolve, @@log_bin AS log_bin")
            mysql = {"reachable": True, **dict(cur.fetchone())}
            cur.execute("SELECT COUNT(*) AS n FROM information_schema.tables WHERE table_schema='ops_dw' AND table_type='BASE TABLE'")
            mysql["ops_dw_tables"] = int(cur.fetchone()["n"])
            cur.execute("SELECT COUNT(*) AS n FROM information_schema.views WHERE table_schema='ops_report'")
            mysql["ops_report_views"] = int(cur.fetchone()["n"])
            cur.execute("SELECT COUNT(*) AS n FROM information_schema.tables WHERE table_schema='mb_app'")
            mysql["mb_app_tables"] = int(cur.fetchone()["n"])
            cur.execute("SELECT COUNT(*) AS n FROM ops_dw.schema_migration")
            mysql["schema_migrations"] = int(cur.fetchone()["n"])
            cur.execute("SELECT snapshot_version, published_by_batch, published_at_utc FROM ops_dw.published_snapshot WHERE singleton_id=1")
            row = cur.fetchone()
            if row:
                pub = dict(row)
                pa = pub.get("published_at_utc")
                if pa is not None and hasattr(pa, "strftime"):
                    pub["published_at_utc"] = pa.strftime("%Y-%m-%dT%H:%M:%SZ")
                mysql["published"] = pub
            else:
                mysql["published"] = None
            cur.execute("SELECT COUNT(*) AS n FROM ops_dw.import_batch WHERE status='started'")
            mysql["active_imports"] = int(cur.fetchone()["n"])
            cur.execute("SELECT COUNT(*) AS n FROM ops_dw.import_batch")
            mysql["import_batches"] = int(cur.fetchone()["n"])
        except Exception as exc:  # noqa: BLE001
            mysql = {"reachable": False, "error": "%s: %s" % (type(exc).__name__, exc)}
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception as exc:  # noqa: BLE001 - best-effort close of a probe connection
                    debug("status: closing MySQL probe connection failed: %s: %s" % (type(exc).__name__, exc))
    live = disc["state"]
    if inst.get("status") == "failed" and live == "stopped":
        live = "failed"
    return {
        "run_id": inst["run_id"],
        "role": inst.get("role") or "primary",
        "source_run_id": inst.get("source_run_id"),
        "instance_uuid": inst.get("instance_uuid"),
        "mysql_server_uuid": inst.get("mysql_server_uuid"),
        "recorded_status": inst.get("status"),
        "live_state": live,
        "db_port": db_port,
        "web_port": web_port,
        "host": inst.get("host"),
        "db_port_listening": port_status(db_port)["listening"],
        "web_port_listening": port_status(web_port)["listening"],
        "pids": {"mysqld": disc["mysqld"], "metabase": disc["metabase"], "recorded": inst.get("pids")},
        "metabase": health,
        "metabase_url": inst.get("metabase_url"),
        "mysql": mysql,
        "metabase_stopped_for_backup": bool(inst.get("metabase_stopped_for_backup")),
        "started_at_utc": inst.get("started_at_utc"),
        "stopped_at_utc": inst.get("stopped_at_utc"),
        "created_at_utc": inst.get("created_at_utc"),
        "versions": inst.get("versions"),
        "log_paths": inst.get("log_paths"),
        "last_backup": ((inst.get("last_backup") or {}).get("backup_id") if isinstance(inst.get("last_backup"), dict) else None),
        "instance_json": str(instance_paths(inst["run_id"], home)["instance_json"]),
        "foreign_port_owners": {"db": disc["foreign_db_ports"], "web": disc["foreign_web_ports"]},
    }


def run_status(args) -> dict:
    home = HOME
    if args.run_id:
        run_id = config.validate_run_id(args.run_id)
        if not instance_paths(run_id, home)["instance_json"].is_file():
            raise RuntimeError("no instance record for run_id %r under %s" % (run_id, config.instances_dir(home)))
        run_ids = [run_id]
    else:
        run_ids = list_instance_ids(home)
    items = []
    for rid in run_ids:
        inst = read_instance(rid, home)
        if inst is None:
            continue
        items.append(_status_one(inst, home))
    if not items:
        say("no instances found under %s" % config.instances_dir(home))
    rows = []
    for it in items:
        rows.append([
            it["run_id"], it.get("role") or "primary", it["live_state"], it["db_port"], it["web_port"],
            it["pids"].get("mysqld") or "-", it["pids"].get("metabase") or "-",
            "ok" if (it.get("metabase") or {}).get("ok") else "-",
            (it.get("mysql") or {}).get("published", {}).get("snapshot_version") if (it.get("mysql") or {}).get("published") else "-",
        ])
    if rows:
        emit_text_table(rows, ["run_id", "role", "live_state", "db", "web", "mysqld_pid", "metabase_pid", "health", "published_ver"])
    return {"command": "status", "generated_at_utc": iso(), "home": str(home), "instances": items}

# --------------------------------------------------------------------------
# preflight (read-only checks; no service is started or modified)
# --------------------------------------------------------------------------
def memory_status() -> dict:
    try:
        import ctypes

        class MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong),
                ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]

        m = MEMORYSTATUSEX()
        m.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
        return {
            "total_mb": round(m.ullTotalPhys / 1048576, 1),
            "available_mb": round(m.ullAvailPhys / 1048576, 1),
            "load_pct": int(m.dwMemoryLoad),
            "total_pagefile_mb": round(m.ullTotalPageFile / 1048576, 1),
            "available_pagefile_mb": round(m.ullAvailPageFile / 1048576, 1),
        }
    except Exception as exc:  # noqa: BLE001
        return {"error": "%s: %s" % (type(exc).__name__, exc)}


def disk_status(path) -> dict:
    p = Path(path)
    try:
        while not p.exists() and p.parent != p:
            p = p.parent
        usage = shutil.disk_usage(str(p))
        return {"path": str(p), "total_gb": round(usage.total / 1073741824, 2), "free_gb": round(usage.free / 1073741824, 2), "used_pct": round(usage.used * 100.0 / usage.total, 1)}
    except Exception as exc:  # noqa: BLE001
        return {"path": str(path), "error": "%s: %s" % (type(exc).__name__, exc)}


def system_processes() -> list[dict]:
    cmd = (
        "[Console]::OutputEncoding=[Text.Encoding]::UTF8; "
        "Get-CimInstance Win32_Process -Filter \"Name='mysqld.exe' OR Name='java.exe'\" | "
        "ForEach-Object { '{0}|{1}|{2}' -f $_.ProcessId, $_.Name, $_.ExecutablePath }"
    )
    out = []
    for line in ps_exec(cmd, timeout=25).splitlines():
        parts = line.split("|")
        if len(parts) >= 2 and parts[0].strip().isdigit():
            out.append({"pid": int(parts[0].strip()), "name": parts[1].strip(), "exe": (parts[2].strip() if len(parts) > 2 else None) or None})
    return out


def _run_version(path: Path, args=("--version",)) -> dict:
    if not path.is_file():
        return {"exists": False, "path": str(path), "rc": None, "output": [], "text": ""}
    try:
        r = run_capture([str(path), *args], timeout=40)
        text = (r["stdout"] + "\n" + r["stderr"]).strip()
        return {"exists": True, "path": str(path), "rc": r["rc"], "text": text, "output": [ln.strip() for ln in text.splitlines() if ln.strip()][:6]}
    except Exception as exc:  # noqa: BLE001
        return {"exists": True, "path": str(path), "rc": None, "text": "", "output": [], "error": "%s: %s" % (type(exc).__name__, exc)}


def _repo_secret_scan(home: Path) -> dict:
    """Scan the repository for runtime artifacts and for literal runtime secret values."""
    result = {
        "forbidden_dirs": [],
        "forbidden_files": [],
        "secret_value_hits": [],
        "gitignore_missing": [],
        "files_scanned": 0,
        "tracked_forbidden": [],
    }
    for name in ("secrets", "backups", "instances", "logs"):
        p = REPO_ROOT / name
        if p.exists():
            result["forbidden_dirs"].append(str(p))
    forbidden_names = {"credentials.json", "credentials.backup.json", "metabase_admin.json", "metabase.jar", "credentials.backup.json"}
    text_exts = {".py", ".ps1", ".md", ".json", ".sql", ".txt", ".yml", ".yaml", ".toml", ".cfg", ".ini", ".sh", ".bat", ".cmd", ".html", ".js", ".ts"}
    secrets_to_find = []
    creds = config.read_json(config.credentials_path(home))
    if isinstance(creds, dict):
        for key, value in creds.items():
            if isinstance(value, str) and len(value) >= 8 and key not in ("note", "mysql_host", "created_at_utc"):
                secrets_to_find.append(("credentials." + key, value))
    admin = config.read_json(config.secrets_dir(home) / "metabase_admin.json")
    if isinstance(admin, dict):
        for key in ("email", "password"):
            value = admin.get(key)
            if isinstance(value, str) and len(value) >= 6 and key == "password":
                secrets_to_find.append(("metabase_admin." + key, value))
    for dirpath, dirnames, filenames in os.walk(REPO_ROOT):
        dirnames[:] = [d for d in dirnames if d not in (".git", "__pycache__", "node_modules", ".venv", "venv")]
        for fname in filenames:
            p = Path(dirpath) / fname
            rel = str(p.relative_to(REPO_ROOT)).replace("\\", "/")
            lower = fname.lower()
            if lower in forbidden_names or lower.endswith(".dump.sql") or lower.endswith(".sql.gz") or (lower.endswith(".zip") and "fixture" not in rel.lower()):
                result["forbidden_files"].append(rel)
            try:
                size = p.stat().st_size
            except OSError:
                continue
            if p.suffix.lower() not in text_exts or size > 3 * 1024 * 1024:
                continue
            result["files_scanned"] += 1
            try:
                text = p.read_text(encoding="utf-8", errors="ignore")
            except OSError as exc:
                debug("preflight: could not read repo file %s: %s" % (rel, exc))
                continue
            for key, value in secrets_to_find:
                if value and value in text:
                    hit = {"file": rel, "secret_key": key}
                    if hit not in result["secret_value_hits"]:
                        result["secret_value_hits"].append(hit)
    gi = REPO_ROOT / ".gitignore"
    if gi.is_file():
        try:
            gi_lines = [ln.strip() for ln in gi.read_text(encoding="utf-8", errors="replace").splitlines()]
        except OSError as exc:
            debug("preflight: could not read .gitignore: %s" % exc)
            gi_lines = []
        for pattern in ("secrets/", "backups/", "instances/"):
            if not any(ln.rstrip("/") == pattern.rstrip("/") for ln in gi_lines):
                result["gitignore_missing"].append(pattern)
    else:
        result["gitignore_missing"] = ["secrets/", "backups/", "instances/", ".gitignore missing"]
    git = shutil.which("git")
    if git:
        r = run_capture([git, "-C", str(REPO_ROOT), "ls-files"], timeout=20)
        for line in r["stdout"].splitlines():
            rel = line.strip()
            if rel and (rel.startswith("secrets/") or rel.startswith("backups/") or rel.startswith("instances/") or rel.endswith("credentials.json") or rel.endswith("metabase.jar")):
                result["tracked_forbidden"].append(rel)
        r2 = run_capture([git, "-C", str(REPO_ROOT), "status", "--porcelain"], timeout=20)
        result["git_dirty_count"] = len([ln for ln in r2["stdout"].splitlines() if ln.strip()])
    return result


def run_preflight(args) -> dict:
    home = HOME
    checks: list[dict] = []

    def add(category: str, status: str, message: str, detail=None):
        checks.append({"category": category, "status": status, "message": message, "detail": detail})

    # --- system info -------------------------------------------------------
    os_info = {
        "system": platform.system(),
        "release": platform.release(),
        "version": platform.version(),
        "machine": platform.machine(),
        "python": sys.version.split()[0],
        "python_executable": sys.executable,
    }
    if IS_WINDOWS:
        try:
            wv = sys.getwindowsversion()
            os_info["windows_build"] = "%s.%s.%s" % (wv.major, wv.minor, wv.build)
        except (AttributeError, OSError) as exc:
            debug("preflight: could not read Windows version: %s: %s" % (type(exc).__name__, exc))
    add("system", "PASS" if os_info["system"] == "Windows" else "FAIL", "OS: %s %s (%s), build=%s, python=%s" % (os_info["system"], os_info["release"], os_info["machine"], os_info.get("windows_build"), os_info["python"]), os_info)
    mem = memory_status()
    if "error" in mem:
        add("system", "FAIL", "could not read memory status: %s" % mem["error"], mem)
    else:
        status = "PASS"
        note = ""
        if mem["available_mb"] < 500:
            status, note = "FAIL", " (too low to start Metabase -Xmx1400m + MySQL)"
        elif mem["available_mb"] < 2000:
            status, note = "WARN", " (tight: Metabase needs -Xmx1400m plus MySQL; stop idle instances before starting another)"
        add("system", status, "memory available %.0f MB / %.0f MB (load %s%%)%s" % (mem["available_mb"], mem["total_mb"], mem.get("load_pct"), note), mem)
    disk_home = disk_status(home)
    disk_repo = disk_status(REPO_ROOT)
    for label, d in (("runtime home", disk_home), ("repo", disk_repo)):
        if "error" in d:
            add("system", "FAIL", "disk usage for %s failed: %s" % (label, d["error"]), d)
        else:
            status = "FAIL" if d["free_gb"] < 2 else ("WARN" if d["free_gb"] < 5 else "PASS")
            add("system", status, "disk free on %s (%s): %.2f GB free of %.2f GB" % (label, d["path"], d["free_gb"], d["total_gb"]), d)

    # --- tools -------------------------------------------------------------
    java = config.java_exe(home)
    jinfo = _run_version(java, ("-version",))
    jtext = jinfo.get("text", "")
    java_ok = bool(jinfo.get("exists")) and "25." in jtext and jinfo.get("rc") == 0
    add("tools", "PASS" if java_ok else "FAIL", "runtime Java 25: %s -> %s" % (java, (jinfo.get("output") or ["<missing>"])[0]), jinfo)
    if java_ok:
        add("tools", "PASS", "runtime Java is under runtime home (not system Java 17): %s" % (str(java.resolve()).lower().startswith(str(home.resolve()).lower())), {"path": str(java.resolve())})
    system_java = shutil.which("java")
    if system_java:
        sj = _run_version(Path(system_java), ("-version",))
        add("tools", "INFO", "system java on PATH (unused): %s -> %s" % (system_java, (sj.get("output") or ["?"])[0]), sj)
    else:
        add("tools", "INFO", "no java on PATH; only runtime Java 25 under %s is used" % home)
    if os.environ.get("JAVA_HOME"):
        add("tools", "INFO", "JAVA_HOME=%s (ignored: runtime launches the JDK 25 java.exe by absolute path)" % os.environ.get("JAVA_HOME"))

    db_tools = {}
    for name in ("mysqld.exe", "mysql.exe", "mysqladmin.exe", "mysqldump.exe"):
        path = config.mysql_bin(name, home)
        ver = _run_version(path)
        db_tools[name] = ver
        is_ok = bool(ver.get("exists")) and "8.4.7" in ver.get("text", "") and ver.get("rc") == 0
        add("tools", "PASS" if is_ok else "FAIL", "MySQL 8.4.7 tool %s: %s -> %s" % (name, path, (ver.get("output") or ["<missing>"])[0]), {k: ver.get(k) for k in ("path", "exists", "rc", "output")})
    mysqld_under_home = str(config.mysql_bin("mysqld.exe", home).resolve()).lower().startswith(str(home.resolve()).lower())

    jar = config.metabase_jar(home)
    if jar.is_file():
        mvinfo = read_metabase_version(jar)
        jar_info = {"path": str(jar), "size_bytes": jar.stat().st_size, "size_mb": round(jar.stat().st_size / 1048576, 1), "sha256": sha256_file(jar), "version": mvinfo}
        add("tools", "PASS" if mvinfo.get("tag") else "WARN", "metabase.jar: %s (%.1f MB, version=%s tag=%s hash=%s)" % (jar, jar_info["size_mb"], mvinfo.get("tag"), mvinfo.get("hash"), mvinfo.get("date")), jar_info)
    else:
        jar_info = {"path": str(jar), "exists": False}
        add("tools", "FAIL", "metabase.jar missing: %s" % jar, jar_info)

    pydeps_ok = True
    pydeps_info = {}
    try:
        config.ensure_pydeps_on_path(home)
        import pymysql as _pymysql  # type: ignore

        pydeps_info["pymysql"] = getattr(_pymysql, "__version__", "unknown")
    except Exception as exc:  # noqa: BLE001
        pydeps_ok = False
        pydeps_info["pymysql_error"] = "%s: %s" % (type(exc).__name__, exc)
    try:
        config.ensure_pydeps_on_path(home)
        import cryptography as _cryptography  # type: ignore

        pydeps_info["cryptography"] = getattr(_cryptography, "__version__", "unknown")
    except Exception as exc:  # noqa: BLE001
        pydeps_ok = False
        pydeps_info["cryptography_error"] = "%s: %s" % (type(exc).__name__, exc)
    add("tools", "PASS" if pydeps_ok else "FAIL", "pydeps importable: pymysql=%s cryptography=%s (root=%s)" % (pydeps_info.get("pymysql", "MISSING"), pydeps_info.get("cryptography", "MISSING"), config.ensure_pydeps_on_path(home)), pydeps_info)

    # --- runtime dirs ------------------------------------------------------
    dirs = {
        "home": home,
        "instances": config.instances_dir(home),
        "backups": config.backups_dir(home),
        "secrets": config.secrets_dir(home),
        "evidence": config.evidence_dir(home),
        "logs": home / "logs",
    }
    dir_results = {}
    dir_problems = []
    for label, d in dirs.items():
        try:
            d.mkdir(parents=True, exist_ok=True)
            probe = d / (".write_probe_%d" % os.getpid())
            probe.write_text("ok", encoding="utf-8")
            probe.unlink()
            dir_results[label] = {"path": str(d), "writable": True}
        except Exception as exc:  # noqa: BLE001
            dir_results[label] = {"path": str(d), "writable": False, "error": "%s: %s" % (type(exc).__name__, exc)}
            dir_problems.append("%s (%s): %s" % (label, d, exc))
    add("runtime", "PASS" if not dir_problems else "FAIL", "runtime dirs writable: %s" % ", ".join("%s=%s" % (k, v["path"]) for k, v in dir_results.items()) if not dir_problems else "not writable: " + "; ".join(dir_problems), dir_results)
    home_in_repo = str(home.resolve()).lower().startswith(str(REPO_ROOT.resolve()).lower()) or str(REPO_ROOT.resolve()).lower().startswith(str(home.resolve()).lower())
    add("runtime", "FAIL" if home_in_repo else "PASS", "runtime home (%s) and repo (%s) are separate" % (home, REPO_ROOT), {"home": str(home), "repo": str(REPO_ROOT)})

    # --- credentials -------------------------------------------------------
    cred_path = config.credentials_path(home)
    creds = config.read_json(cred_path)
    required_keys = ["mysql_root", "mysql_root_localhost", "ops_migrate", "ops_view_owner", "ops_loader", "bi_reader", "mb_runtime", "metabase_encryption_key"]
    if isinstance(creds, dict):
        missing = [k for k in required_keys if not creds.get(k)]
        weak = [k for k in required_keys if isinstance(creds.get(k), str) and len(creds[k]) < 16]
        cred_status = "PASS" if not missing else "FAIL"
        add("credentials", cred_status, "credentials file present: %s; required keys %s%s" % (cred_path, "all present" if not missing else "MISSING " + ", ".join(missing), ("; weak/short: " + ", ".join(weak)) if weak else ""), {"path": str(cred_path), "present": True, "missing": missing, "weak": weak, "key_count": len(creds)})
    else:
        add("credentials", "PASS", "credentials file not created yet (%s); start will generate it via src/db.ensure_credentials" % cred_path, {"path": str(cred_path), "present": False})
    admin_path = config.secrets_dir(home) / "metabase_admin.json"
    if admin_path.is_file():
        admin = config.read_json(admin_path)
        admin_ok = isinstance(admin, dict) and bool(admin.get("email")) and bool(admin.get("password"))
        add("credentials", "PASS" if admin_ok else "FAIL", "Metabase admin credentials present: %s (%s)" % (admin_path, "email/password keys ok" if admin_ok else "missing email/password"), {"path": str(admin_path), "present": True, "keys": sorted(admin.keys()) if isinstance(admin, dict) else None})
    else:
        add("credentials", "INFO", "Metabase admin credentials absent (%s); restore will skip API rebind until scripts/setup-metabase.ps1 runs" % admin_path, {"path": str(admin_path), "present": False})

    # --- ports -------------------------------------------------------------
    managed = {}
    for rid in list_instance_ids(home):
        inst = read_instance(rid, home)
        if not inst:
            continue
        disc = discover_processes(inst)
        managed[int(inst["db_port"])] = {"run_id": rid, "service": "mysqld", "pid": disc["mysqld"], "owned": bool(disc["mysqld"])}
        managed[int(inst["web_port"])] = {"run_id": rid, "service": "metabase", "pid": disc["metabase"], "owned": bool(disc["metabase"])}
    settings = db.settings(home)
    default_ports = [int(settings.get("default_db_port") or 13326), int(settings.get("default_web_port") or 13000), int(settings.get("restore_db_port") or 13327), int(settings.get("restore_web_port") or 13001)]
    port_list = list(default_ports)
    if args.run_id:
        inst = read_instance(args.run_id, home)
        if inst:
            port_list += [int(inst["db_port"]), int(inst["web_port"])]
    if args.db_port:
        port_list.append(int(args.db_port))
    if args.web_port:
        port_list.append(int(args.web_port))
    port_list = sorted(set(port_list))
    port_results = []
    for port in port_list:
        st = port_status(port)
        m = managed.get(port)
        if not st["listening"]:
            status, msg = "PASS", "port %d is free" % port
        elif m and m["owned"] and all(int(o["pid"]) == int(m["pid"]) for o in st["owners"]):
            status, msg = "PASS", "port %d is in use by managed instance %s (%s, pid %s)" % (port, m["run_id"], m["service"], m["pid"])
        else:
            owners = ", ".join("%s (pid %s)" % (o["process"], o["pid"]) for o in st["owners"])
            status, msg = "FAIL", "port %d is occupied by an unmanaged/unknown process: %s" % (port, owners)
        port_results.append({"port": port, "status": status, "message": msg, "owners": st["owners"], "managed": m})
        add("ports", status, msg, {"port": port, "owners": st["owners"], "managed": m})
    sys_procs = system_processes()
    mysqld_procs = [p for p in sys_procs if (p.get("name") or "").lower() == "mysqld.exe"]
    java_procs = [p for p in sys_procs if (p.get("name") or "").lower() == "java.exe"]
    if mysqld_procs:
        add("isolation", "INFO", "running mysqld.exe processes: " + "; ".join("pid %s exe=%s" % (p["pid"], p.get("exe")) for p in mysqld_procs) + " (only runtime-home instances are ever managed/stopped)", mysqld_procs)
    else:
        add("isolation", "INFO", "no mysqld.exe process currently running (system MySQL 8.0 not running or not visible)", [])
    if java_procs:
        add("isolation", "INFO", "running java.exe processes: " + "; ".join("pid %s exe=%s" % (p["pid"], p.get("exe")) for p in java_procs), java_procs)
    runtime_owned = [p for p in (mysqld_procs + java_procs) if p.get("exe") and str(p["exe"]).lower().startswith(str(home.resolve()).lower())]
    add("isolation", "PASS" if mysqld_under_home and str(config.java_exe(home).resolve()).lower().startswith(str(home.resolve()).lower()) else "FAIL", "runtime mysqld/java live under the runtime home (%s); system tools are never reused" % home, {"runtime_owned_processes": runtime_owned})

    # --- repo assets / hygiene --------------------------------------------
    assets = {
        "settings_json": config.repo_path("config", "settings.json").is_file(),
        "sql_migrations": sorted(p.name for p in (REPO_ROOT / "sql" / "migrations").glob("*.sql")) if (REPO_ROOT / "sql" / "migrations").is_dir() else [],
        "sql_views": sorted(p.name for p in (REPO_ROOT / "sql" / "views").glob("*.sql")) if (REPO_ROOT / "sql" / "views").is_dir() else [],
        "sql_quality": sorted(p.name for p in (REPO_ROOT / "sql" / "quality").glob("*.sql")) if (REPO_ROOT / "sql" / "quality").is_dir() else [],
        "src_load": config.repo_path("src", "load.py").is_file(),
        "src_snapshot": config.repo_path("src", "snapshot.py").is_file(),
        "src_verify_metabase": config.repo_path("src", "verify_metabase.py").is_file(),
        "src_rebind_datasource": config.repo_path("src", "rebind_datasource.py").is_file(),
        "src_setup_metabase": config.repo_path("src", "setup_metabase.py").is_file(),
        "fixtures_dir": config.repo_path("fixtures").is_dir(),
        "scripts_dir": (REPO_ROOT / "scripts").is_dir(),
    }
    missing_core = [k for k in ("settings_json",) if not assets[k]] + ([] if assets["sql_migrations"] else ["sql/migrations/*.sql"]) + ([] if assets["sql_views"] else ["sql/views/*.sql"])
    add("repo", "PASS" if not missing_core else "FAIL", "core assets: settings=%s, migrations=%s, views=%s, quality=%s" % (assets["settings_json"], assets["sql_migrations"], assets["sql_views"], assets["sql_quality"]), assets)
    pending = [k for k in ("src_load", "src_snapshot", "src_verify_metabase", "src_rebind_datasource", "src_setup_metabase", "fixtures_dir") if not assets[k]]
    add("repo", "PASS" if not pending else "WARN", "optional/companion assets: " + ("all present" if not pending else "not present yet: " + ", ".join(pending)), assets)
    scan = _repo_secret_scan(home)
    repo_ok = not any([scan["forbidden_dirs"], scan["forbidden_files"], scan["secret_value_hits"], scan["tracked_forbidden"]])
    add("repo", "PASS" if repo_ok else "FAIL", "repo hygiene: no runtime dirs/files in repo=%s; literal secret hits=%d; tracked forbidden=%d; files scanned=%d" % (not scan["forbidden_dirs"], len(scan["secret_value_hits"]), len(scan["tracked_forbidden"]), scan["files_scanned"]), scan)
    if scan["gitignore_missing"]:
        add("repo", "WARN", ".gitignore missing runtime patterns: " + ", ".join(scan["gitignore_missing"]), {"missing": scan["gitignore_missing"]})

    # --- existing instances info ------------------------------------------
    instances = []
    for rid in list_instance_ids(home):
        inst = read_instance(rid, home)
        if inst:
            one = _status_one(inst, home)
            instances.append({"run_id": rid, "role": one.get("role"), "live_state": one["live_state"], "db_port": one["db_port"], "web_port": one["web_port"], "pids": one["pids"], "health_ok": (one.get("metabase") or {}).get("ok")})
    add("instances", "INFO", "%d existing instance(s) under %s" % (len(instances), config.instances_dir(home)), instances)

    counts = {"PASS": 0, "FAIL": 0, "WARN": 0, "INFO": 0}
    for c in checks:
        counts[c["status"]] = counts.get(c["status"], 0) + 1
    ok = counts["FAIL"] == 0
    result = {
        "command": "preflight",
        "ok": ok,
        "generated_at_utc": iso(),
        "home": str(home),
        "repo_root": str(REPO_ROOT),
        "summary": counts,
        "checks": checks,
        "ports": port_results,
        "versions": {
            "java": {"path": str(java), "version": (jinfo.get("output") or [None])[0], "raw": jinfo.get("output")},
            "mysql_tools": {k: {"path": v.get("path"), "output": v.get("output")} for k, v in db_tools.items()},
            "metabase": jar_info.get("version"),
            "metabase_jar_sha256": jar_info.get("sha256"),
            "pydeps": pydeps_info,
        },
        "system": {"os": os_info, "memory": mem, "disk_home": disk_home, "disk_repo": disk_repo},
        "existing_instances": instances,
        "evidence": None,
    }
    # human table
    if not JSON_MODE:
        print("\n================ PREFLIGHT ================", flush=True)
        emit_text_table([[c["status"], c["category"], c["message"]] for c in checks], ["STATUS", "CATEGORY", "DETAIL"])
        print("Summary: %s" % json.dumps(counts, ensure_ascii=False), flush=True)
    if not args.no_evidence:
        try:
            ev_dir = config.evidence_dir(home)
            ev_dir.mkdir(parents=True, exist_ok=True)
            stamp = ts_compact()
            ev_path = ev_dir / ("preflight-%s.json" % stamp)
            config.write_json(ev_path, result)
            latest = ev_dir / "preflight.json"
            config.write_json(latest, result)
            txt_path = ev_dir / ("preflight-%s.txt" % stamp)
            lines = ["ServiceOpsBI preflight %s" % result["generated_at_utc"]]
            for c in checks:
                lines.append("[%s] %s: %s" % (c["status"], c["category"], c["message"]))
            lines.append("Summary: " + json.dumps(counts, ensure_ascii=False))
            write_text(txt_path, "\n".join(lines) + "\n")
            result["evidence"] = {"json": str(ev_path), "latest": str(latest), "text": str(txt_path)}
            latest_doc = dict(result)
            config.write_json(latest, latest_doc)
            say("evidence written: %s (latest: %s)" % (ev_path, latest))
        except Exception as exc:  # noqa: BLE001
            add("runtime", "WARN", "could not write preflight evidence: %s" % exc)
            result["evidence_error"] = "%s: %s" % (type(exc).__name__, exc)
    return result


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------
# --------------------------------------------------------------------------
# backup / restore / rollback helpers
# --------------------------------------------------------------------------
BT = chr(96)
SERVICE_ACCOUNTS = (
    "ops_migrate@127.0.0.1",
    "ops_view_owner@127.0.0.1",
    "ops_loader@127.0.0.1",
    "bi_reader@127.0.0.1",
    "mb_runtime@127.0.0.1",
)
_SERVICE_CRED_KEYS = ("ops_migrate", "ops_view_owner", "ops_loader", "bi_reader", "mb_runtime")
_SECRET_KEY_RE = re.compile(r"(password|passwd|pwd|secret|token|api[_-]?key|private[_-]?key|authorization)", re.IGNORECASE)
_SECRET_VAL_RE = re.compile(r"(?i)(password|passwd|pwd)=([^&\s;\"']+)")
_URL_CRED_RE = re.compile(r"://([^/:@\s]+):([^@\s]+)@")
_JAR_SHA_CACHE: dict = {}


def _qident(name) -> str:
    return BT + str(name).replace(BT, BT + BT) + BT


def _split_account(account: str) -> tuple[str, str]:
    user, _, host = str(account).partition("@")
    return user, (host or "127.0.0.1")


def _admin_conn(port, creds, home=None):
    return db.connect_user("root", creds["mysql_root"], port=int(port), home=home or HOME)


def _db_rows(conn, sql: str, params=None) -> list[dict]:
    cur = conn.cursor()
    try:
        cur.execute(sql, params or ())
        rows = cur.fetchall() if cur.description else []
        return [dict(r) for r in rows]
    finally:
        try:
            cur.close()
        except Exception as exc:  # noqa: BLE001 - best-effort cursor close
            debug("db_rows: cursor close failed: %s: %s" % (type(exc).__name__, exc))


def _db_scalar(conn, sql: str, params=None):
    rows = _db_rows(conn, sql, params)
    if not rows:
        return None
    return next(iter(rows[0].values()))


def _admin_rows(port, creds, home, sql: str, params=None) -> list[dict]:
    conn = _admin_conn(port, creds, home)
    try:
        return _db_rows(conn, sql, params)
    finally:
        try:
            conn.close()
        except Exception as exc:  # noqa: BLE001 - best-effort close
            debug("admin_rows: connection close failed: %s: %s" % (type(exc).__name__, exc))


def _admin_scalar(port, creds, home, sql: str, params=None):
    conn = _admin_conn(port, creds, home)
    try:
        return _db_scalar(conn, sql, params)
    finally:
        try:
            conn.close()
        except Exception as exc:  # noqa: BLE001 - best-effort close
            debug("admin_scalar: connection close failed: %s: %s" % (type(exc).__name__, exc))


def _admin_exec(port, creds, home, sql: str, params=None) -> None:
    conn = _admin_conn(port, creds, home)
    try:
        cur = conn.cursor()
        try:
            cur.execute(sql, params or ())
        finally:
            try:
                cur.close()
            except Exception as exc:  # noqa: BLE001 - best-effort cursor close
                debug("admin_exec: cursor close failed: %s: %s" % (type(exc).__name__, exc))
    finally:
        try:
            conn.close()
        except Exception as exc:  # noqa: BLE001 - best-effort close
            debug("admin_exec: connection close failed: %s: %s" % (type(exc).__name__, exc))


def _tool_version(path, args=("--version",)) -> dict:
    r = run_capture([str(path)] + list(args), timeout=30)
    raw = (r["stdout"] or r["stderr"]).strip()
    first = raw.splitlines()[0].strip() if raw else None
    return {"path": str(path), "rc": r["rc"], "version_line": first, "raw": raw[:1000]}


def _jar_sha256(home: Path | None = None) -> str | None:
    home = home or HOME
    jar = config.metabase_jar(home)
    if not jar.is_file():
        return None
    key = (str(jar.resolve()), jar.stat().st_size, jar.stat().st_mtime_ns)
    if key not in _JAR_SHA_CACHE:
        _JAR_SHA_CACHE[key] = sha256_file(jar)
    return _JAR_SHA_CACHE[key]


def _sanitize_report(value):
    """Deep-copy a report while dropping secret-looking keys and masking inline credentials."""
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            key = str(k)
            if _SECRET_KEY_RE.search(key):
                low = key.lower()
                keep = low.endswith(("_present", "_sha256", "_included", "_required", "_reset", "_fingerprint"))
                if keep:
                    out[key] = _sanitize_report(v)
                continue
            out[key] = _sanitize_report(v)
        return out
    if isinstance(value, list):
        return [_sanitize_report(v) for v in value]
    if isinstance(value, str):
        s = _SECRET_VAL_RE.sub(r"\1=***", value)
        s = _URL_CRED_RE.sub(r"://\1:***@", s)
        return s
    return value


def _mask_paths_in_text(text: str, home=None, repo_root=None) -> str:
    """Replace local absolute runtime/repo/user paths with stable placeholders."""
    home = home or HOME
    repo_root = repo_root or REPO_ROOT
    s = str(text or "")
    if not s:
        return s
    pairs = []
    for pth, token in ((home, "<SERVICE_OPS_HOME>"), (repo_root, "<REPO_ROOT>")):
        raw = str(pth)
        pairs.append((raw, token))
        pairs.append((raw.replace("\\", "/"), token))
        pairs.append((raw.replace("/", "\\"), token))
    try:
        user_home = str(Path.home())
    except (RuntimeError, OSError) as exc:
        debug("mask_paths: could not resolve Path.home(): %s: %s" % (type(exc).__name__, exc))
        user_home = ""
    if user_home:
        pairs.append((user_home, "<USER_HOME>"))
        pairs.append((user_home.replace("\\", "/"), "<USER_HOME>"))
        pairs.append((user_home.replace("/", "\\"), "<USER_HOME>"))
    seen = set()
    for old, new in sorted(pairs, key=lambda kv: -len(kv[0])):
        if old and old not in seen:
            seen.add(old)
            s = s.replace(old, new)
    return s


def _mask_paths(value, home=None, repo_root=None):
    """Recursively mask local absolute paths in a JSON-like value."""
    if isinstance(value, dict):
        return {k: _mask_paths(v, home, repo_root) for k, v in value.items()}
    if isinstance(value, list):
        return [_mask_paths(v, home, repo_root) for v in value]
    if isinstance(value, str):
        return _mask_paths_in_text(value, home, repo_root)
    return value


def _repo_evidence_copy(report: dict, home, to_run: str) -> dict:
    """Build the repo-safe copy of a restore report: no secrets, local absolute paths masked."""
    doc = _mask_paths(_sanitize_report(report), home, REPO_ROOT)
    doc["repo_evidence_note"] = (
        "Repository copy of the restore report: local absolute paths are masked as <SERVICE_OPS_HOME> / "
        "<REPO_ROOT> / <USER_HOME>; no passwords, API keys or connection strings are included. The full "
        "report with local paths stays under <SERVICE_OPS_HOME>/evidence/restore-%s.json in the runtime area."
        % to_run
    )
    doc["sanitized_for_repo"] = True
    return doc


def collect_db_inventory(port, creds, home=None) -> dict:
    """Row counts for every base table plus view metadata (definer/security_type) for the three databases."""
    conn = _admin_conn(port, creds, home)
    try:
        inv = {}
        for dbname in DB_NAMES:
            tables = _db_rows(
                conn,
                "SELECT table_name AS name, table_type AS type FROM information_schema.tables WHERE table_schema=%s ORDER BY table_name",
                (dbname,),
            )
            base = [t["name"] for t in tables if str(t["type"]).upper() == "BASE TABLE"]
            view_names = [t["name"] for t in tables if str(t["type"]).upper() == "VIEW"]
            rows = {}
            for t in base:
                rows[t] = int(_db_scalar(conn, "SELECT COUNT(*) FROM " + _qident(dbname) + "." + _qident(t)) or 0)
            views = {}
            if view_names:
                vrows = _db_rows(
                    conn,
                    "SELECT table_name AS name, definer, security_type FROM information_schema.views WHERE table_schema=%s ORDER BY table_name",
                    (dbname,),
                )
                for v in vrows:
                    views[v["name"]] = {"definer": v.get("definer"), "security_type": v.get("security_type")}
            inv[dbname] = {
                "tables": rows,
                "table_count": len(base),
                "views": views,
                "view_count": len(views),
                "total_rows": int(sum(rows.values())),
            }
        return inv
    finally:
        try:
            conn.close()
        except Exception as exc:  # noqa: BLE001 - best-effort close
            debug("collect_db_inventory: connection close failed: %s: %s" % (type(exc).__name__, exc))


def collect_grants(port, creds, home=None, accounts=PRIMARY_ACCOUNTS) -> dict:
    """SHOW GRANTS for each account.  SHOW GRANTS output never contains password hashes."""
    conn = _admin_conn(port, creds, home)
    try:
        out = {}
        for account in accounts:
            user, host = _split_account(account)
            rows = _db_rows(conn, "SHOW GRANTS FOR '%s'@'%s'" % (user.replace("'", "''"), host.replace("'", "''")))
            stmts = []
            for row in rows:
                val = next(iter(row.values()))
                if val:
                    stmts.append(_normalize_grant(str(val)))
            out[account] = stmts
        return out
    finally:
        try:
            conn.close()
        except Exception as exc:  # noqa: BLE001 - best-effort close
            debug("collect_grants: connection close failed: %s: %s" % (type(exc).__name__, exc))


def _normalize_grant(stmt: str) -> str:
    s = " ".join(str(stmt).split()).rstrip(";")
    # Defense in depth: SHOW GRANTS never returns password hashes, but if a server
    # or client variant ever appends an IDENTIFIED clause, strip the secret material
    # before anything is written to the backup package or compared.
    s = re.sub(r"\s+IDENTIFIED\s+BY\s+PASSWORD\s+'[^']*'", "", s, flags=re.IGNORECASE)
    s = re.sub(r"\s+IDENTIFIED\s+WITH\s+\S+\s+AS\s+'[^']*'", "", s, flags=re.IGNORECASE)
    s = re.sub(r"\s+IDENTIFIED\s+BY\s+'[^']*'", "", s, flags=re.IGNORECASE)
    return s


def _new_backup_id(root: Path) -> tuple[str, Path]:
    base = ts_compact()
    cand = base
    n = 1
    while (root / cand).exists():
        n += 1
        cand = "%s-%d" % (base, n)
    return cand, root / cand


def _run_mysqldump(creds, db_port: int, dbname: str, out_path: Path, home: Path, dump_tool: Path) -> dict:
    env = dict(os.environ)
    env["MYSQL_PWD"] = creds["mysql_root"]
    args = [
        str(dump_tool),
        "--protocol=TCP",
        "--host=127.0.0.1",
        "--port=%d" % int(db_port),
        "--user=root",
        "--result-file=%s" % Path(out_path).as_posix(),
        "--single-transaction",
        "--routines",
        "--triggers",
        "--events",
        "--hex-blob",
        "--set-gtid-purged=OFF",
        "--no-tablespaces",
        "--default-character-set=utf8mb4",
        "--databases",
        dbname,
    ]
    return run_capture(args, timeout=900, env=env, cwd=str(Path(out_path).parent))


def _compare_inventory(expected: dict, actual: dict) -> list[dict]:
    diffs = []
    for dbname in DB_NAMES:
        exp = (expected or {}).get(dbname) or {}
        act = (actual or {}).get(dbname) or {}
        et = exp.get("tables") or {}
        at = act.get("tables") or {}
        if set(et) != set(at):
            diffs.append({"db": dbname, "kind": "table_set", "missing": sorted(set(et) - set(at))[:30], "extra": sorted(set(at) - set(et))[:30]})
        for t in sorted(set(et) & set(at)):
            try:
                e_n, a_n = int(et[t]), int(at[t])
            except (TypeError, ValueError) as exc:
                debug("compare_inventory: non-integer row count for %s.%s (%s: %s); comparing raw values" % (dbname, t, type(exc).__name__, exc))
                e_n, a_n = et[t], at[t]
            if e_n != a_n:
                diffs.append({"db": dbname, "kind": "row_count", "table": t, "expected": e_n, "actual": a_n})
        ev = exp.get("views") or {}
        av = act.get("views") or {}
        if set(ev) != set(av):
            diffs.append({"db": dbname, "kind": "view_set", "missing": sorted(set(ev) - set(av))[:30], "extra": sorted(set(av) - set(ev))[:30]})
        for v in sorted(set(ev) & set(av)):
            e_meta, a_meta = ev[v] or {}, av[v] or {}
            if str(e_meta.get("definer")) != str(a_meta.get("definer")) or str(e_meta.get("security_type")) != str(a_meta.get("security_type")):
                diffs.append({"db": dbname, "kind": "view_meta", "view": v, "expected": e_meta, "actual": a_meta})
    return diffs


def _grants_equal(backup_grants: dict, current_grants: dict, accounts=SERVICE_ACCOUNTS) -> list[dict]:
    diffs = []
    for acct in accounts:
        b = sorted({_normalize_grant(s) for s in (backup_grants.get(acct) or []) if _normalize_grant(s)})
        c = sorted({_normalize_grant(s) for s in (current_grants.get(acct) or []) if _normalize_grant(s)})
        if b != c:
            diffs.append({"account": acct, "missing": [s for s in b if s not in c][:12], "extra": [s for s in c if s not in b][:12]})
    return diffs


def build_account_rebuild_md(run_id: str, backup_id: str, inventory: dict, grants: dict, recovery: dict) -> str:
    lines = []
    a = lines.append
    a("# Account rebuild instructions (ServiceOpsBI backup recovery pack)")
    a("")
    a("- run_id: " + str(run_id))
    a("- backup_id: " + str(backup_id))
    a("- generated_at_utc: " + iso())
    a("- databases: " + ", ".join("%s (%d tables / %d views)" % (db, (inventory.get(db) or {}).get("table_count", 0), (inventory.get(db) or {}).get("view_count", 0)) for db in DB_NAMES))
    a("")
    a("This file contains NO passwords and NO password hashes.  Service-account passwords and the Metabase")
    a("encryption key are stored in recovery/credentials.backup.json (runtime backups dir only, never in the repo).")
    a("MySQL root passwords are intentionally NOT stored in the backup pack: set them manually as shown below")
    a("or reuse the existing runtime-home secrets/credentials.json.")
    a("")
    a("## 1. Bootstrap a fresh MySQL 8.4 datadir")
    a("")
    a("    mysqld --defaults-file=<instance>\\mysql\\my.bootstrap.ini --initialize-insecure --console")
    a("    mysqld --defaults-file=<instance>\\mysql\\my.bootstrap.ini   (bootstrap profile: NO skip-name-resolve)")
    a("")
    a("## 2. Create databases, root and service accounts (connect as root@localhost with empty password)")
    a("")
    a("Passwords in angle brackets are placeholders.  Service account passwords are in recovery/credentials.backup.json.")
    a("The automated path (scripts/restore.ps1) performs these steps via src/db.py::ensure_databases_and_accounts")
    a("from the local <runtime home>/secrets/credentials.json, so restoring on the same runtime home needs no manual SQL.")
    a("")
    a("    CREATE DATABASE IF NOT EXISTS ops_dw CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;")
    a("    CREATE DATABASE IF NOT EXISTS ops_report CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;")
    a("    CREATE DATABASE IF NOT EXISTS mb_app CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;")
    a("")
    a("    CREATE USER IF NOT EXISTS 'root'@'127.0.0.1' IDENTIFIED BY '<ROOT_PASSWORD>';")
    a("    GRANT ALL PRIVILEGES ON *.* TO 'root'@'127.0.0.1' WITH GRANT OPTION;")
    a("    ALTER USER 'root'@'localhost' IDENTIFIED BY '<ROOT_LOCALHOST_PASSWORD>';")
    a("")
    a("    CREATE USER IF NOT EXISTS 'ops_migrate'@'127.0.0.1' IDENTIFIED BY '<OPS_MIGRATE_PASSWORD>';")
    a("    CREATE USER IF NOT EXISTS 'ops_view_owner'@'127.0.0.1' IDENTIFIED BY '<OPS_VIEW_OWNER_PASSWORD>';")
    a("    CREATE USER IF NOT EXISTS 'ops_loader'@'127.0.0.1' IDENTIFIED BY '<OPS_LOADER_PASSWORD>';")
    a("    CREATE USER IF NOT EXISTS 'bi_reader'@'127.0.0.1' IDENTIFIED BY '<BI_READER_PASSWORD>';")
    a("    CREATE USER IF NOT EXISTS 'mb_runtime'@'127.0.0.1' IDENTIFIED BY '<MB_RUNTIME_PASSWORD>';")
    a("")
    a("    GRANT ALL PRIVILEGES ON ops_dw.* TO 'ops_migrate'@'127.0.0.1' WITH GRANT OPTION;")
    a("    GRANT ALL PRIVILEGES ON ops_report.* TO 'ops_migrate'@'127.0.0.1' WITH GRANT OPTION;")
    a("    GRANT SET_ANY_DEFINER ON *.* TO 'ops_migrate'@'127.0.0.1';")
    a("    GRANT SELECT ON ops_dw.* TO 'ops_view_owner'@'127.0.0.1';")
    a("    GRANT SELECT, INSERT, UPDATE, DELETE ON ops_dw.* TO 'ops_loader'@'127.0.0.1';")
    a("    GRANT ALL PRIVILEGES ON mb_app.* TO 'mb_runtime'@'127.0.0.1';")
    a("    -- MySQL 8.4: importing views with DEFINER='ops_view_owner'@'127.0.0.1' / 'mb_runtime'@'127.0.0.1'")
    a("    -- requires SET_ANY_DEFINER for the importing account (root@127.0.0.1).  Run as root@localhost during bootstrap, or as root@127.0.0.1 if it already holds the privilege:")
    a("    GRANT SET_ANY_DEFINER ON *.* TO 'root'@'127.0.0.1';")
    a("")
    a("## 3. Captured grants (SHOW GRANTS output; no password hashes)")
    a("")
    a("    -- full copy: grants/grants.sql ; per-account: grants/<account>.txt")
    for account in SERVICE_ACCOUNTS:
        a("")
        a("    -- " + account)
        for stmt in grants.get(account) or []:
            a("    " + stmt + ";")
    a("")
    a("## 4. Import the three dumps (in this order; accounts/grants must exist first)")
    a("")
    a("    mysql --protocol=TCP -h 127.0.0.1 -P <db_port> -u root --default-character-set=utf8mb4 < dumps/ops_dw.sql")
    a("    mysql --protocol=TCP -h 127.0.0.1 -P <db_port> -u root --default-character-set=utf8mb4 < dumps/ops_report.sql")
    a("    mysql --protocol=TCP -h 127.0.0.1 -P <db_port> -u root --default-character-set=utf8mb4 < dumps/mb_app.sql")
    a("    -- then replay the service-account grants from grants/grants.sql (skip 'GRANT USAGE' and 'SET_ANY_DEFINER' lines;")
    a("    -- SET_ANY_DEFINER is already granted in section 2).  scripts/restore.ps1 does this automatically.")
    a("")
    a("## 5. Metabase")
    a("")
    a("- Same JAR: <runtime home>/metabase/metabase.jar (see manifest.json versions.metabase_jar_sha256).")
    a("- Same encryption key: recovery/credentials.backup.json metabase_encryption_key (must match secrets/credentials.json).")
    a("- admin credentials: recovery/metabase_admin.backup.json -> <runtime home>/secrets/metabase_admin.json (if present).")
    a("- App DB: mb_app on the restored MySQL port, user mb_runtime.")
    a("- After Metabase is healthy, re-bind the analytics datasource (ops_report, user bi_reader) to the restored MySQL port;")
    a("  scripts/restore.ps1 runs src/rebind_datasource.py and src/verify_metabase.py when the admin credentials exist.")
    a("")
    return "\n".join(lines) + "\n"


def run_backup(args) -> dict:
    home = HOME
    settings = db.settings(home)
    run_id = config.validate_run_id(args.run_id)
    paths = instance_paths(run_id, home)
    inst = read_instance(run_id, home)
    if inst is None:
        raise RuntimeError("no instance record for run_id %r under %s; run scripts/start.ps1 -RunId %s first" % (run_id, config.instances_dir(home), run_id))
    creds = db.load_credentials(home)
    if not creds:
        raise RuntimeError("runtime credentials not found at %s; run scripts/start.ps1 -RunId %s first" % (config.credentials_path(home), run_id))
    db_port, web_port = int(inst["db_port"]), int(inst["web_port"])
    disc = discover_processes(inst)
    if not disc["mysqld"]:
        raise RuntimeError("instance %s is not running (MySQL on 127.0.0.1:%d is not alive); run scripts/start.ps1 -RunId %s first" % (run_id, db_port, run_id))
    metabase_was_running = bool(disc["metabase"])
    if not metabase_was_running and not (inst.get("metabase_stopped_for_backup") or inst.get("status") == "mysql_only"):
        raise RuntimeError(
            "instance %s: Metabase is not running on 127.0.0.1:%d while the instance is not marked as backup-quiesced; "
            "run scripts/start.ps1 -RunId %s first (or scripts/status.ps1 -RunId %s to inspect)" % (run_id, web_port, run_id, run_id)
        )
    say("backup %s: MySQL pid %s on 127.0.0.1:%d; Metabase %s" % (
        run_id,
        disc["mysqld"],
        db_port,
        ("pid %s on 127.0.0.1:%d" % (disc["metabase"], web_port)) if metabase_was_running else "already stopped (previous backup; -RestartMetabase was not used)",
    ))
    # ---- pre-check 1: no import in progress --------------------------------
    try:
        active = _admin_rows(db_port, creds, home, "SELECT batch_id, fixture_name, actor, started_at_utc FROM ops_dw.import_batch WHERE status='started' ORDER BY batch_id")
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError("backup pre-check failed: cannot read ops_dw.import_batch (%s: %s); are migrations applied to this instance?" % (type(exc).__name__, exc)) from exc
    if active:
        raise RuntimeError(
            "backup refused: %d import batch(es) still in status='started': %s. Wait for the import to finish (or resolve the interrupted batch per M07), then retry."
            % (len(active), json.dumps(active, ensure_ascii=False, default=str)[:800])
        )
    say("pre-check ok: ops_dw.import_batch has 0 batches in status='started'")
    backup_root = config.backups_dir(home) / run_id
    backup_id, bdir = _new_backup_id(backup_root)
    bdir.mkdir(parents=True, exist_ok=False)
    for sub in ("dumps", "grants", "recovery"):
        (bdir / sub).mkdir(parents=True, exist_ok=True)
    t_all = time.monotonic()
    started_at = iso()
    steps: dict = {}
    warnings: list = []
    quiesce: dict = {}
    mb_stop: dict = {"already_stopped": not metabase_was_running, "pid": None, "method": "not_running"}
    read_only_set = False
    read_only_released = False
    try:
        # ---- stop Metabase (MySQL stays up) --------------------------------
        if metabase_was_running:
            say("stopping Metabase pid %s (graceful attempt, then force; MySQL stays running) ..." % disc["metabase"])
            t = time.monotonic()
            mb_stop = stop_metabase(inst, paths, home)
            steps["metabase_stop_seconds"] = round(time.monotonic() - t, 2)
            if mb_stop.get("alive_after") or not mb_stop.get("port_released"):
                raise RuntimeError("Metabase did not stop cleanly: " + json.dumps({k: mb_stop.get(k) for k in ("method", "alive_after", "port_released", "listeners_after")}, ensure_ascii=False, default=str))
            say("Metabase stopped (method=%s graceful_supported=%s web_port_released=%s) in %.1fs" % (mb_stop.get("method"), mb_stop.get("graceful_supported"), mb_stop.get("port_released"), steps["metabase_stop_seconds"]))
        inst["metabase_stopped_for_backup"] = True
        inst.setdefault("pids", {})["metabase"] = None
        inst["status"] = "mysql_only"
        write_instance(inst, home)
        # ---- pause writes ---------------------------------------------------
        t = time.monotonic()
        _admin_exec(db_port, creds, home, "SET GLOBAL read_only = ON")
        read_only_set = True
        ro = int(_admin_scalar(db_port, creds, home, "SELECT @@global.read_only AS v") or 0)
        if ro != 1:
            raise RuntimeError("could not enable read_only for quiesce (SELECT @@global.read_only returned %r)" % ro)
        active_after = _admin_rows(db_port, creds, home, "SELECT batch_id FROM ops_dw.import_batch WHERE status='started'")
        if active_after:
            raise RuntimeError("backup refused: import batch(es) became active after Metabase stop: %r" % active_after)
        quiesce = {
            "at_utc": iso(),
            "active_imports_before": 0,
            "metabase_stopped": True,
            "read_only_on": True,
            "read_only_verified": True,
            "active_imports_after_quiesce": 0,
            "read_only_released": False,
        }
        steps["quiesce_seconds"] = round(time.monotonic() - t, 2)
        say("writes paused: @@global.read_only=1 verified, active imports=0; dumping ops_dw, ops_report, mb_app ...")
        # ---- inventory + grants --------------------------------------------
        t = time.monotonic()
        inventory = collect_db_inventory(db_port, creds, home)
        grants = collect_grants(db_port, creds, home)
        steps["inventory_seconds"] = round(time.monotonic() - t, 2)
        # ---- dumps ----------------------------------------------------------
        dump_tool = config.mysql_bin("mysqldump.exe", home)
        if not dump_tool.is_file():
            raise RuntimeError("mysqldump not found: %s" % dump_tool)
        dump_version = _tool_version(dump_tool)
        dump_files = []
        for dbname in ("ops_dw", "ops_report", "mb_app"):
            out_path = bdir / "dumps" / (dbname + ".sql")
            t = time.monotonic()
            r = _run_mysqldump(creds, db_port, dbname, out_path, home, dump_tool)
            secs = round(time.monotonic() - t, 2)
            if r["rc"] != 0 or not out_path.is_file() or out_path.stat().st_size <= 0:
                raise RuntimeError("mysqldump failed for %s (rc=%s): %s" % (dbname, r["rc"], (r["stderr"] or r["stdout"]).strip()[-1500:]))
            entry = {
                "path": "dumps/%s.sql" % dbname,
                "role": "dump",
                "database": dbname,
                "bytes": out_path.stat().st_size,
                "sha256": sha256_file(out_path),
                "seconds": secs,
            }
            dump_files.append(entry)
            say("  dumped %-10s -> dumps/%s.sql (%.2f MB, sha256 %s..., %.1fs)" % (dbname, dbname, entry["bytes"] / 1048576.0, entry["sha256"][:12], secs))
        steps["dump_seconds"] = round(sum(f["seconds"] for f in dump_files), 2)
        # ---- release read_only (before slow recovery-pack/report writing) --
        t = time.monotonic()
        _admin_exec(db_port, creds, home, "SET GLOBAL read_only = OFF")
        ro2 = int(_admin_scalar(db_port, creds, home, "SELECT @@global.read_only AS v") or 0)
        if ro2 != 0:
            raise RuntimeError("could not release read_only after dump (SELECT @@global.read_only returned %r)" % ro2)
        read_only_released = True
        quiesce["read_only_released"] = True
        quiesce["read_only_released_at_utc"] = iso()
        steps["unquiesce_seconds"] = round(time.monotonic() - t, 2)
        say("writes resumed: @@global.read_only=0")
        # ---- grants export --------------------------------------------------
        grants_files = []
        grants_sql_lines = [
            "-- ServiceOpsBI grants snapshot (SHOW GRANTS output; password hashes are never included)",
            "-- run_id=%s backup_id=%s generated_at_utc=%s" % (run_id, backup_id, iso()),
            "",
        ]
        for account in PRIMARY_ACCOUNTS:
            stmts = grants.get(account) or []
            fname = account.replace("@", "_") + ".txt"
            fpath = bdir / "grants" / fname
            write_text(fpath, "\n".join(s + ";" for s in stmts) + "\n")
            grants_files.append({
                "path": "grants/" + fname,
                "role": "grants",
                "account": account,
                "statements": len(stmts),
                "bytes": fpath.stat().st_size,
                "sha256": sha256_file(fpath),
            })
            grants_sql_lines.append("-- account: %s" % account)
            grants_sql_lines += [s + ";" for s in stmts] + [""]
        grants_sql_path = bdir / "grants" / "grants.sql"
        write_text(grants_sql_path, "\n".join(grants_sql_lines))
        grants_files.append({
            "path": "grants/grants.sql",
            "role": "grants_index",
            "accounts": len(PRIMARY_ACCOUNTS),
            "bytes": grants_sql_path.stat().st_size,
            "sha256": sha256_file(grants_sql_path),
        })
        # ---- recovery pack --------------------------------------------------
        key = creds.get("metabase_encryption_key") or ""
        key_fp = hashlib.sha256(key.encode("utf-8")).hexdigest() if key else None
        rec_creds = {
            "schema": "service-ops-bi.recovery-credentials.v1",
            "generated_at_utc": iso(),
            "run_id": run_id,
            "backup_id": backup_id,
            "note": "Service account passwords and the Metabase encryption key needed to rebuild a working restored instance. "
                    "MySQL root passwords are intentionally NOT stored here; see recovery/account_rebuild.md.",
            "accounts": {k: creds.get(k) for k in _SERVICE_CRED_KEYS},
            "metabase_encryption_key": key,
            "metabase_encryption_key_sha256": key_fp,
            "mysql_root_password_included": False,
        }
        rec_cred_path = bdir / "recovery" / "credentials.backup.json"
        config.write_json(rec_cred_path, rec_creds)
        recovery = {
            "credentials_backup": "recovery/credentials.backup.json",
            "credentials_backup_sha256": sha256_file(rec_cred_path),
            "account_rebuild": "recovery/account_rebuild.md",
            "root_password_included": False,
            "metabase_encryption_key_present": bool(key),
            "metabase_encryption_key_sha256": key_fp,
            "metabase_admin_backup_present": False,
        }
        admin_src = config.secrets_dir(home) / "metabase_admin.json"
        if admin_src.is_file():
            admin_dst = bdir / "recovery" / "metabase_admin.backup.json"
            shutil.copyfile(admin_src, admin_dst)
            recovery["metabase_admin_backup"] = "recovery/metabase_admin.backup.json"
            recovery["metabase_admin_backup_present"] = True
            recovery["metabase_admin_backup_sha256"] = sha256_file(admin_dst)
        else:
            warnings.append("secrets/metabase_admin.json was not present at backup time; the recovery pack has no Metabase admin credentials")
        write_text(bdir / "recovery" / "account_rebuild.md", build_account_rebuild_md(run_id, backup_id, inventory, grants, recovery))
        recovery["account_rebuild_sha256"] = sha256_file(bdir / "recovery" / "account_rebuild.md")
        rec_files = []
        for rel, role in (
            ("recovery/credentials.backup.json", "recovery_credentials"),
            ("recovery/account_rebuild.md", "recovery_account_rebuild"),
        ):
            fp = bdir / rel
            rec_files.append({"path": rel, "role": role, "bytes": fp.stat().st_size, "sha256": sha256_file(fp)})
        if recovery.get("metabase_admin_backup_present"):
            fp = bdir / "recovery" / "metabase_admin.backup.json"
            rec_files.append({"path": "recovery/metabase_admin.backup.json", "role": "recovery_metabase_admin", "bytes": fp.stat().st_size, "sha256": sha256_file(fp)})
        # ---- manifest -------------------------------------------------------
        all_files = dump_files + grants_files + rec_files
        manifest = {
            "manifest_schema": "service-ops-bi.backup.v1",
            "ok": True,
            "run_id": run_id,
            "backup_id": backup_id,
            "created_at_utc": started_at,
            "completed_at_utc": iso(),
            "instance_uuid": inst.get("instance_uuid"),
            "mysql_server_uuid": inst.get("mysql_server_uuid"),
            "host": "127.0.0.1",
            "ports": {"db_port": db_port, "web_port": web_port},
            "versions": {
                "mysql": inst.get("mysql_version") or (inst.get("server_info") or {}).get("version"),
                "mysql_version_comment": inst.get("mysql_version_comment") or (inst.get("server_info") or {}).get("version_comment"),
                "mysqldump": dump_version,
                "java": inst.get("java_version"),
                "metabase": inst.get("metabase_version"),
                "metabase_jar": inst.get("metabase_jar"),
                "metabase_jar_sha256": inst.get("metabase_jar_sha256") or _jar_sha256(home),
            },
            "files": all_files,
            "databases": inventory,
            "row_counts": {dbname: {"tables": inventory[dbname]["tables"], "total_rows": inventory[dbname]["total_rows"]} for dbname in DB_NAMES},
            "grants": {"accounts": grants, "files": [f["path"] for f in grants_files]},
            "quiesce": quiesce,
            "metabase": {
                "stopped_for_backup": True,
                "restart_requested": bool(getattr(args, "restart_metabase", False)),
                "restarted": False,
                "stop": {k: mb_stop.get(k) for k in ("method", "already_stopped", "graceful_supported", "alive_after", "port_released", "pid")},
            },
            "recovery": recovery,
            "metabase_encryption_key_present": bool(key),
            "metabase_encryption_key_sha256": key_fp,
            "admin_note": "Backup taken while writes were quiesced (Metabase stopped, @@global.read_only=1 verified, 0 imports in status='started'); "
                          "Metabase is left stopped after the backup by default. MySQL stays running. Start it again with scripts/start.ps1 -RunId %s "
                          "(or re-run backup.ps1 with -RestartMetabase)." % run_id,
            "warnings": warnings,
        }
        manifest_path = bdir / "manifest.json"
        config.write_json(manifest_path, manifest)
        manifest_sha = sha256_file(manifest_path)
        steps["manifest_seconds"] = 0.0
    except Exception as exc:
        if read_only_set and not read_only_released:
            try:
                _admin_exec(db_port, creds, home, "SET GLOBAL read_only = OFF")
                read_only_released = int(_admin_scalar(db_port, creds, home, "SELECT @@global.read_only AS v") or 0) == 0
            except Exception as rexc:  # noqa: BLE001
                warnings.append("failed to release read_only after failure: %s: %s" % (type(rexc).__name__, rexc))
        fail_manifest = {
            "manifest_schema": "service-ops-bi.backup.v1",
            "ok": False,
            "run_id": run_id,
            "backup_id": backup_id,
            "created_at_utc": started_at,
            "failed_at_utc": iso(),
            "error": "%s: %s" % (type(exc).__name__, str(exc)[:1500]),
            "ports": {"db_port": db_port, "web_port": web_port},
            "steps_seconds": steps,
            "read_only_released": read_only_released,
            "metabase_stopped": metabase_was_running,
            "warnings": warnings,
        }
        try:
            config.write_json(bdir / "manifest.json", fail_manifest)
        except Exception as mexc:  # noqa: BLE001 - keep the original backup failure as the raised error
            msg = "could not write backup failure manifest %s: %s: %s" % (bdir / "manifest.json", type(mexc).__name__, mexc)
            warnings.append(msg)
            warn(msg)
        inst["last_backup_failure"] = {"backup_id": backup_id, "backup_dir": str(bdir), "at_utc": iso(), "error": str(exc)[:1000]}
        inst["metabase_stopped_for_backup"] = True
        inst["status"] = "mysql_only"
        write_instance(inst, home)
        instance_log(inst, "backup failed: " + json.dumps({"backup_id": backup_id, "error": str(exc)[:600], "read_only_released": read_only_released}, ensure_ascii=False))
        raise RuntimeError(
            "backup failed: %s (partial backup kept at %s; MySQL read_only released=%s; Metabase stopped=%s; run scripts/start.ps1 -RunId %s to restart Metabase)"
            % (exc, bdir, read_only_released, metabase_was_running, run_id)
        ) from exc
    # ---- success: evidence, instance record, optional Metabase restart ------
    evidence_path = config.evidence_dir(home) / ("backup-%s-%s.json" % (run_id, backup_id))
    evidence_doc = {
        "evidence_schema": "service-ops-bi.backup-evidence.v1",
        "ok": True,
        "run_id": run_id,
        "backup_id": backup_id,
        "backup_dir": str(bdir),
        "manifest": str(bdir / "manifest.json"),
        "manifest_sha256": manifest_sha,
        "created_at_utc": started_at,
        "completed_at_utc": manifest["completed_at_utc"],
        "total_seconds": round(time.monotonic() - t_all, 2),
        "steps_seconds": steps,
        "ports": manifest["ports"],
        "versions": manifest["versions"],
        "row_counts": {dbname: {"table_count": inventory[dbname]["table_count"], "view_count": inventory[dbname]["view_count"], "total_rows": inventory[dbname]["total_rows"]} for dbname in DB_NAMES},
        "files": [{"path": f["path"], "role": f.get("role"), "bytes": f["bytes"], "sha256": f["sha256"]} for f in all_files],
        "quiesce": quiesce,
        "metabase": manifest["metabase"],
        "recovery": {k: recovery.get(k) for k in ("credentials_backup", "credentials_backup_sha256", "account_rebuild", "root_password_included", "metabase_encryption_key_present", "metabase_encryption_key_sha256", "metabase_admin_backup_present")},
        "warnings": warnings,
    }
    config.write_json(evidence_path, _sanitize_report(evidence_doc))
    inst["last_backup"] = {
        "backup_id": backup_id,
        "backup_dir": str(bdir),
        "manifest": str(bdir / "manifest.json"),
        "manifest_sha256": manifest_sha,
        "created_at_utc": started_at,
        "completed_at_utc": manifest["completed_at_utc"],
        "row_counts": {dbname: inventory[dbname]["total_rows"] for dbname in DB_NAMES},
        "evidence": str(evidence_path),
    }
    restarted = False
    restart_error = None
    if getattr(args, "restart_metabase", False):
        say("backup complete; -RestartMetabase set -> starting Metabase again on 127.0.0.1:%d ..." % web_port)
        try:
            t = time.monotonic()
            health = start_metabase(inst, paths, creds, settings, home)
            steps["metabase_restart_seconds"] = round(time.monotonic() - t, 2)
            restarted = True
            manifest["metabase"]["restarted"] = True
            manifest["metabase"]["restart_seconds"] = health["startup_seconds"]
            config.write_json(bdir / "manifest.json", manifest)
            manifest_sha = sha256_file(bdir / "manifest.json")
            inst["last_backup"]["manifest_sha256"] = manifest_sha
            inst["metabase_stopped_for_backup"] = False
            inst["status"] = "running"
            inst["started_at_utc"] = iso()
            inst["stopped_at_utc"] = None
            inst["started_count"] = int(inst.get("started_count") or 0) + 1
            _fill_versions(inst, home)
            say("Metabase restarted and healthy (pid %s, %.1fs)" % (health["pid"], health["startup_seconds"]))
            # keep the evidence document in sync with the re-written manifest / restarted instance
            evidence_doc["manifest_sha256"] = manifest_sha
            evidence_doc["completed_at_utc"] = manifest["completed_at_utc"]
            evidence_doc["metabase"] = manifest["metabase"]
            evidence_doc["metabase_restarted"] = True
            evidence_doc["metabase_stopped_for_backup"] = False
            evidence_doc["total_seconds"] = round(time.monotonic() - t_all, 2)
            evidence_doc["steps_seconds"] = steps
            config.write_json(evidence_path, _sanitize_report(evidence_doc))
        except Exception as exc:  # noqa: BLE001
            restart_error = "%s: %s" % (type(exc).__name__, str(exc)[:800])
            inst["last_error"] = "backup ok but Metabase restart failed: " + restart_error
            inst["metabase_stopped_for_backup"] = True
            inst["status"] = "mysql_only"
            inst.setdefault("pids", {})["metabase"] = None
            write_instance(inst, home)
            evidence_doc["ok"] = False
            evidence_doc["error"] = "backup completed but Metabase restart failed: " + restart_error
            config.write_json(evidence_path, _sanitize_report(evidence_doc))
            raise RuntimeError("backup completed at %s but -RestartMetabase failed: %s; Metabase is stopped, run scripts/start.ps1 -RunId %s to start it" % (bdir, restart_error, run_id)) from exc
    else:
        inst["metabase_stopped_for_backup"] = True
        inst["status"] = "mysql_only"
        inst.setdefault("pids", {})["metabase"] = None
    write_instance(inst, home)
    instance_log(inst, "backup complete: " + json.dumps({"backup_id": backup_id, "dir": str(bdir), "manifest_sha256": manifest_sha, "restarted": restarted}, ensure_ascii=False))
    result = {
        "command": "backup",
        "ok": True,
        "run_id": run_id,
        "backup_id": backup_id,
        "backup_dir": str(bdir),
        "manifest": str(bdir / "manifest.json"),
        "manifest_sha256": manifest_sha,
        "created_at_utc": started_at,
        "completed_at_utc": manifest["completed_at_utc"],
        "total_seconds": round(time.monotonic() - t_all, 2),
        "steps_seconds": steps,
        "ports": manifest["ports"],
        "versions": manifest["versions"],
        "row_counts": {dbname: {"table_count": inventory[dbname]["table_count"], "view_count": inventory[dbname]["view_count"], "total_rows": inventory[dbname]["total_rows"]} for dbname in DB_NAMES},
        "dump_files": [{"database": f["database"], "path": f["path"], "bytes": f["bytes"], "sha256": f["sha256"]} for f in dump_files],
        "grants_file": "grants/grants.sql",
        "recovery": {k: recovery.get(k) for k in ("credentials_backup", "credentials_backup_sha256", "account_rebuild", "root_password_included", "metabase_encryption_key_present", "metabase_encryption_key_sha256", "metabase_admin_backup_present")},
        "quiesce": quiesce,
        "metabase": manifest["metabase"],
        "metabase_stopped_for_backup": not restarted,
        "metabase_restarted": restarted,
        "instance_json": str(paths["instance_json"]),
        "evidence": str(evidence_path),
        "warnings": warnings,
    }
    return result


def _load_backup_package(from_run: str, home: Path, backup_dir: str | None) -> dict:
    root = config.backups_dir(home) / from_run
    if backup_dir:
        bdir = Path(backup_dir)
        if not bdir.is_absolute():
            bdir = Path.cwd() / bdir
        if not bdir.is_dir():
            raise RuntimeError("backup directory not found: %s" % bdir)
    else:
        if not root.is_dir():
            raise RuntimeError("no backups found for run_id %r under %s; run scripts/backup.ps1 -RunId %s first" % (from_run, root.parent, from_run))
        cands = sorted([p for p in root.iterdir() if p.is_dir() and (p / "manifest.json").is_file()], key=lambda p: p.name)
        if not cands:
            raise RuntimeError("no backup package with manifest.json under %s; run scripts/backup.ps1 -RunId %s first" % (root, from_run))
        bdir = cands[-1]
    bdir = bdir.resolve()
    manifest_path = bdir / "manifest.json"
    if not manifest_path.is_file():
        raise RuntimeError("backup manifest not found: %s" % manifest_path)
    manifest = config.read_json(manifest_path)
    if not isinstance(manifest, dict):
        raise RuntimeError("backup manifest is not valid JSON: %s" % manifest_path)
    if not manifest.get("ok"):
        raise RuntimeError("backup package %s is marked failed (ok=%r): %s" % (bdir, manifest.get("ok"), str(manifest.get("error"))[:600]))
    if manifest.get("run_id") != from_run:
        raise RuntimeError("backup manifest run_id=%r does not match -From %r" % (manifest.get("run_id"), from_run))
    manifest_sha = sha256_file(manifest_path)
    files = manifest.get("files") or []
    problems = []
    listed = {}
    for f in files:
        rel = f.get("path")
        if not rel:
            continue
        listed[rel] = f
        p = bdir / rel
        if not p.is_file():
            problems.append("missing file: %s" % rel)
            continue
        actual = sha256_file(p)
        if f.get("sha256") and actual != f["sha256"]:
            problems.append("sha256 mismatch: %s (manifest %s..., actual %s...)" % (rel, str(f["sha256"])[:12], actual[:12]))
    for dbname in DB_NAMES:
        rel = "dumps/%s.sql" % dbname
        if rel not in listed:
            problems.append("manifest has no dump entry for %s" % dbname)
    if problems:
        raise RuntimeError("backup package integrity check failed: " + "; ".join(problems))
    rec = None
    rec_rel = (manifest.get("recovery") or {}).get("credentials_backup")
    if rec_rel and (bdir / rec_rel).is_file():
        rec = config.read_json(bdir / rec_rel)
    return {"dir": bdir, "manifest": manifest, "manifest_sha256": manifest_sha, "manifest_path": str(manifest_path), "recovery_credentials": rec}


def _import_one_dump(port: int, user: str, password: str, dump_path: Path, home: Path, timeout: float = 1200) -> dict:
    env = dict(os.environ)
    env["MYSQL_PWD"] = password
    env["PYTHONIOENCODING"] = "utf-8"
    mysql = config.mysql_bin("mysql.exe", home)
    args = [
        str(mysql),
        "--protocol=TCP",
        "--host=127.0.0.1",
        "--port=%d" % int(port),
        "--user=%s" % user,
        "--default-character-set=utf8mb4",
        "--max-allowed-packet=64M",
    ]
    t = time.monotonic()
    r = run_capture(args, timeout=timeout, env=env, stdin_file=Path(dump_path))
    return {
        "rc": r["rc"],
        "seconds": round(time.monotonic() - t, 2),
        "user": user,
        "file": Path(dump_path).name,
        "bytes": Path(dump_path).stat().st_size,
        "stdout_tail": (r["stdout"] or "")[-600:],
        "stderr_tail": (r["stderr"] or "")[-1500:],
    }


def _bootstrap_grant_root_definer(port: int, creds: dict, home: Path) -> dict:
    """Grant SET_ANY_DEFINER to root@127.0.0.1 so the dump (views with DEFINER=ops_view_owner) imports as root.

    Must run during the bootstrap phase (skip-name-resolve off), connecting as root@localhost.
    """
    attempts = []
    try:
        conn = db.connect_user("root", creds.get("mysql_root_localhost") or "", port=int(port), home=home, host="127.0.0.1")
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "attempts": attempts, "error": "%s: %s" % (type(exc).__name__, exc)}
    try:
        for stmt in (
            "GRANT SET_ANY_DEFINER ON *.* TO 'root'@'127.0.0.1' WITH GRANT OPTION",
            "GRANT SET_ANY_DEFINER ON *.* TO 'root'@'127.0.0.1'",
        ):
            try:
                cur = conn.cursor()
                try:
                    cur.execute(stmt)
                finally:
                    try:
                        cur.close()
                    except Exception as exc:  # noqa: BLE001 - best-effort cursor close
                        debug("bootstrap-root-definer: cursor close failed: %s: %s" % (type(exc).__name__, exc))
                attempts.append({"statement": stmt, "ok": True})
                return {"ok": True, "statement": stmt, "attempts": attempts}
            except Exception as exc:  # noqa: BLE001
                attempts.append({"statement": stmt, "ok": False, "error": "%s: %s" % (type(exc).__name__, str(exc)[:300])})
        return {"ok": False, "attempts": attempts}
    finally:
        try:
            conn.close()
        except Exception as exc:  # noqa: BLE001 - best-effort close
            debug("bootstrap-root-definer: connection close failed: %s: %s" % (type(exc).__name__, exc))


def _root_definer_probe(port: int, creds: dict, home: Path) -> dict:
    """Create+drop a throw-away view with DEFINER=ops_view_owner to see whether root@127.0.0.1 may set definers."""
    conn = _admin_conn(port, creds, home)
    probe_sql = (
        "CREATE OR REPLACE DEFINER='ops_view_owner'@'127.0.0.1' SQL SECURITY DEFINER VIEW "
        + _qident("ops_report") + "." + _qident("_restore_definer_probe") + " AS SELECT 1 AS " + _qident("ok")
    )
    ok = False
    err = None
    try:
        cur = conn.cursor()
        try:
            cur.execute(probe_sql)
            ok = True
        except Exception as exc:  # noqa: BLE001
            err = "%s: %s" % (type(exc).__name__, str(exc)[:300])
        finally:
            try:
                cur.execute("DROP VIEW IF EXISTS " + _qident("ops_report") + "." + _qident("_restore_definer_probe"))
            except Exception as exc:  # noqa: BLE001 - probe cleanup is best effort
                debug("restore: dropping definer probe view failed: %s: %s" % (type(exc).__name__, exc))
            try:
                cur.close()
            except Exception as exc:  # noqa: BLE001 - best-effort cursor close
                debug("restore: closing definer probe cursor failed: %s: %s" % (type(exc).__name__, exc))
        return {"ok": ok, "error": err}
    finally:
        try:
            conn.close()
        except Exception as exc:  # noqa: BLE001 - best-effort close
            debug("restore: closing definer probe connection failed: %s: %s" % (type(exc).__name__, exc))


def _pregrant_view_owner_for_restore(port: int, creds: dict, home: Path) -> dict:
    """Grant ops_view_owner SELECT on the ops_dw tables before importing the ops_report dump (DEF-07).

    After DEF-07 the report view definer account holds per-table SELECT grants on ops_dw
    (db.OPS_VIEW_OWNER_TABLES) instead of a schema-wide grant.  The ops_report dump recreates
    the views with DEFINER='ops_view_owner'@'127.0.0.1'; MySQL checks the definer's privileges
    on the underlying base tables while executing those CREATE VIEW statements, so the table
    grants must exist before ops_report is imported (ops_dw is imported first).  These grants
    are exactly the ones migrate.py issues and _replay_grants() re-applies from the backup
    manifest afterwards, so the final SHOW GRANTS comparison is unchanged.
    """
    tables = list(db.OPS_VIEW_OWNER_TABLES)
    granted: list = []
    failures: list = []
    t = time.monotonic()
    conn = _admin_conn(port, creds, home)
    try:
        for table in tables:
            stmt = "GRANT SELECT ON " + _qident("ops_dw") + "." + _qident(table) + " TO 'ops_view_owner'@'127.0.0.1'"
            try:
                cur = conn.cursor()
                try:
                    cur.execute(stmt)
                finally:
                    try:
                        cur.close()
                    except Exception as exc:  # noqa: BLE001 - best-effort cursor close
                        debug("restore-pregrant: cursor close failed: %s: %s" % (type(exc).__name__, exc))
                granted.append(table)
            except Exception as exc:  # noqa: BLE001
                failures.append({"table": table, "error": "%s: %s" % (type(exc).__name__, str(exc)[:300])})
        return {
            "ok": not failures and len(granted) == len(tables),
            "tables": tables,
            "granted": len(granted),
            "failures": failures,
            "seconds": round(time.monotonic() - t, 2),
        }
    finally:
        try:
            conn.close()
        except Exception as exc:  # noqa: BLE001 - best-effort close
            debug("restore-pregrant: connection close failed: %s: %s" % (type(exc).__name__, exc))


def _replay_grants(port: int, creds: dict, backup_grants: dict, home: Path) -> dict:
    """Replay captured SHOW GRANTS statements for the service accounts (static privileges only)."""
    replayed = {}
    failures = []
    conn = _admin_conn(port, creds, home)
    try:
        for account in SERVICE_ACCOUNTS:
            stmts = backup_grants.get(account) or []
            done = 0
            for raw in stmts:
                s = _normalize_grant(raw)
                if not s:
                    continue
                if s.startswith("GRANT USAGE ON *.*"):
                    continue
                if "SET_ANY_DEFINER" in s:
                    continue  # dynamic privilege already granted during bootstrap provisioning
                if not s.endswith(";"):
                    s = s + ";"
                try:
                    cur = conn.cursor()
                    try:
                        cur.execute(s)
                    finally:
                        try:
                            cur.close()
                        except Exception as exc:  # noqa: BLE001 - best-effort cursor close
                            debug("replay-grants: cursor close failed: %s: %s" % (type(exc).__name__, exc))
                    done += 1
                except Exception as exc:  # noqa: BLE001
                    failures.append({"account": account, "statement": s[:220], "error": "%s: %s" % (type(exc).__name__, str(exc)[:300])})
            replayed[account] = done
    finally:
        try:
            conn.close()
        except Exception as exc:  # noqa: BLE001 - best-effort close
            debug("replay-grants: connection close failed: %s: %s" % (type(exc).__name__, exc))
    return {"replayed": replayed, "failures": failures}


def _admin_login(admin: dict, web_port: int) -> dict:
    email = (admin or {}).get("email") or "admin@service-ops.local"
    password = (admin or {}).get("password")
    if not password:
        raise RuntimeError("secrets/metabase_admin.json has no password field")
    r = http_request("POST", "http://127.0.0.1:%d/api/session" % int(web_port), body={"username": email, "password": password}, timeout=30)
    body = r.get("body") if isinstance(r.get("body"), dict) else {}
    token = body.get("id")
    if not r.get("ok") or not token:
        raise RuntimeError("Metabase admin login failed (HTTP %s): %s" % (r.get("status"), str(r.get("text") or body)[:400]))
    return {"token": token, "email": email}


def _api_list(body):
    if isinstance(body, list):
        return body
    if isinstance(body, dict):
        for k in ("data", "items", "results"):
            if isinstance(body.get(k), list):
                return body[k]
    return []


def _api_datasource(web_port: int, token: str) -> dict:
    r = http_request("GET", "http://127.0.0.1:%d/api/database" % int(web_port), token=token, timeout=30)
    if not r.get("ok"):
        raise RuntimeError("GET /api/database failed (HTTP %s): %s" % (r.get("status"), str(r.get("text"))[:300]))
    items = [d for d in _api_list(r.get("body")) if isinstance(d, dict)]
    cands = []
    for d in items:
        details = d.get("details") if isinstance(d.get("details"), dict) else {}
        name = str(d.get("name") or "")
        if details.get("dbname") == "ops_report" or "ops_report" in name or "服务工单运营分析" in name:
            cands.append(d)
    if not cands:
        raise RuntimeError("no ops_report datasource found in Metabase (names: %r)" % [d.get("name") for d in items][:20])
    cands.sort(key=lambda d: (0 if "只读" in str(d.get("name")) or "服务工单运营分析" in str(d.get("name")) else 1, str(d.get("name"))))
    d = cands[0]
    details = d.get("details") if isinstance(d.get("details"), dict) else {}
    return {
        "id": d.get("id"),
        "name": d.get("name"),
        "engine": d.get("engine"),
        "details": {k: details.get(k) for k in ("host", "port", "dbname", "user")},
        "port": details.get("port"),
    }


def _builtin_rebind(run_id: str, db_port: int, web_port: int, creds: dict, admin: dict) -> dict:
    login = _admin_login(admin, web_port)
    token = login["token"]
    before = _api_datasource(web_port, token)
    ds_id = before["id"]
    r = http_request("GET", "http://127.0.0.1:%d/api/database/%s" % (web_port, ds_id), token=token, timeout=30)
    cur = r.get("body") if isinstance(r.get("body"), dict) else {}
    details = dict(cur.get("details") or {}) if isinstance(cur.get("details"), dict) else {}
    details.update({
        "host": "127.0.0.1",
        "port": int(db_port),
        "dbname": "ops_report",
        "user": "bi_reader",
        "password": creds["bi_reader"],
    })
    put = http_request("PUT", "http://127.0.0.1:%d/api/database/%s" % (web_port, ds_id), body={"details": details}, token=token, timeout=30)
    if not put.get("ok"):
        raise RuntimeError("PUT /api/database/%s failed (HTTP %s): %s" % (ds_id, put.get("status"), str(put.get("text"))[:400]))
    sync = http_request("POST", "http://127.0.0.1:%d/api/database/%s/sync_schema" % (web_port, ds_id), token=token, timeout=60)
    after = _api_datasource(web_port, token)
    ok = str(after.get("port")) == str(int(db_port))
    return {
        "ok": ok,
        "run_id": run_id,
        "mode": "builtin",
        "database_id": ds_id,
        "name": after.get("name"),
        "engine": after.get("engine"),
        "port_before": before.get("port"),
        "port_after": after.get("port"),
        "expected_port": int(db_port),
        "details": after.get("details"),
        "sync_schema_http": sync.get("status"),
        "password_reset_from_credentials": True,
    }


def _builtin_verify(run_id: str, db_port: int, web_port: int, admin: dict) -> dict:
    login = _admin_login(admin, web_port)
    token = login["token"]
    cur = http_request("GET", "http://127.0.0.1:%d/api/user/current" % web_port, token=token, timeout=20)
    user = cur.get("body") if isinstance(cur.get("body"), dict) else {}
    is_admin = bool(user.get("is_superuser"))
    role = "admin" if is_admin else "user"
    cards_r = http_request("GET", "http://127.0.0.1:%d/api/card" % web_port, token=token, timeout=30)
    cards = [c for c in _api_list(cards_r.get("body")) if isinstance(c, dict)]
    dash_r = http_request("GET", "http://127.0.0.1:%d/api/dashboard" % web_port, token=token, timeout=30)
    dashes = [d for d in _api_list(dash_r.get("body")) if isinstance(d, dict)]
    ds = _api_datasource(web_port, token)
    props = http_request("GET", "http://127.0.0.1:%d/api/session/properties" % web_port, token=token, timeout=15)
    pbody = props.get("body") if isinstance(props.get("body"), dict) else {}
    health = http_health(web_port, timeout=5)
    checks = [
        {"name": "admin_login", "ok": True, "detail": user.get("email")},
        {"name": "current_user_is_admin", "ok": is_admin, "detail": role},
        {"name": "datasource_port_matches_restored_mysql", "ok": str(ds.get("port")) == str(int(db_port)), "detail": {"database_id": ds.get("id"), "name": ds.get("name"), "details_port": ds.get("port"), "expected": int(db_port)}},
        {"name": "cards_listed", "ok": bool(cards_r.get("ok")), "detail": len(cards)},
        {"name": "dashboards_listed", "ok": bool(dash_r.get("ok")), "detail": len(dashes)},
        {"name": "health_ok", "ok": bool(health.get("health_ok")), "detail": health.get("status")},
    ]
    ok = all(c["ok"] for c in checks)
    return {
        "ok": ok,
        "mode": "builtin_minimal",
        "note": "src/verify_metabase.py was not present; this builtin fallback checks admin role, datasource port, card/dashboard counts and health only. Run verify_metabase.py for M02/M04 card-level assertions.",
        "run_id": run_id,
        "admin_role": role,
        "admin_email": user.get("email"),
        "admin_is_superuser": is_admin,
        "card_count": len(cards),
        "dashboard_count": len(dashes),
        "card_names": [c.get("name") for c in cards][:40],
        "dashboard_names": [d.get("name") for d in dashes][:20],
        "datasource": {"id": ds.get("id"), "name": ds.get("name"), "engine": ds.get("engine"), "details": ds.get("details")},
        "datasource_port": ds.get("port"),
        "version": (pbody.get("version") or {}).get("tag") if isinstance(pbody.get("version"), dict) else pbody.get("version"),
        "checks": checks,
    }


def _run_python_json(script: Path, args: list, *, timeout: float = 300) -> dict:
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    r = run_capture([sys.executable, str(script)] + [str(a) for a in args], timeout=timeout, env=env)
    text = (r["stdout"] or "").strip()
    payload = None
    if text:
        try:
            payload = json.loads(text)
        except (ValueError, TypeError):
            for line in reversed(text.splitlines()):
                line = line.strip()
                if line.startswith("{") and line.endswith("}"):
                    try:
                        payload = json.loads(line)
                        break
                    except (ValueError, TypeError):
                        continue
        if payload is None:
            debug("%s: could not parse stdout as JSON (rc=%s, tail=%r)" % (script.name, r["rc"], text[-160:]))
    return {"rc": r["rc"], "payload": payload, "stdout_tail": text[-2500:], "stderr_tail": (r["stderr"] or "")[-2500:]}


def _do_rebind(run_id: str, db_port: int, web_port: int, creds: dict, admin: dict, evidence_dir: Path) -> dict:
    script = REPO_ROOT / "src" / "rebind_datasource.py"
    report_path = Path(evidence_dir) / ("rebind-%s.json" % run_id)
    if script.is_file():
        args = ["--run-id", run_id, "--web-port", int(web_port), "--db-port", int(db_port), "--report", str(report_path)]
        r = _run_python_json(script, args, timeout=300)
        payload = r["payload"]
        if not payload and report_path.is_file():
            payload = config.read_json(report_path)
        if r["rc"] != 0 or not isinstance(payload, dict) or not payload.get("ok"):
            raise RuntimeError("Metabase datasource rebind failed (src/rebind_datasource.py rc=%s): %s | %s" % (r["rc"], (r["stderr_tail"] or r["stdout_tail"])[-1000:], json.dumps(payload, ensure_ascii=False, default=str)[:500] if payload else ""))
        return {"status": "ok", "mode": "src/rebind_datasource.py", "report": _sanitize_report(payload), "report_path": str(report_path)}
    payload = _builtin_rebind(run_id, db_port, web_port, creds, admin)
    config.write_json(report_path, _sanitize_report(payload))
    return {"status": "ok", "mode": "builtin", "report": _sanitize_report(payload), "report_path": str(report_path)}


def _do_verify(run_id: str, db_port: int, web_port: int, admin: dict, evidence_dir: Path, expect: str | None) -> dict:
    script = REPO_ROOT / "src" / "verify_metabase.py"
    report_path = Path(evidence_dir) / ("verify-metabase-%s.json" % run_id)
    if script.is_file():
        args = ["--db-port", int(db_port), "--web-port", int(web_port), "--run-id", run_id, "--report", str(report_path)]
        if expect:
            args += ["--expect", expect]
        r = _run_python_json(script, args, timeout=600)
        payload = r["payload"]
        if not payload and report_path.is_file():
            payload = config.read_json(report_path)
        if r["rc"] != 0 or (isinstance(payload, dict) and payload.get("ok") is False):
            raise RuntimeError("Metabase verification failed (src/verify_metabase.py rc=%s): %s | %s" % (r["rc"], (r["stderr_tail"] or r["stdout_tail"])[-1000:], json.dumps(payload, ensure_ascii=False, default=str)[:500] if payload else ""))
        return {"status": "ok", "mode": "src/verify_metabase.py", "report": _sanitize_report(payload), "report_path": str(report_path)}
    # fallback: lead's verify_metabase.py not present yet
    builtin = _builtin_verify(run_id, db_port, web_port, admin)
    val = _builtin_db_validation(run_id, db_port, evidence_dir, expect)
    ok = bool(builtin.get("ok")) and (val is None or bool(val.get("ok")))
    detail = {
        "builtin_metabase": _sanitize_report(builtin),
        "db_validation": _sanitize_report(val) if val else {"status": "skipped", "reason": "src/validate.py not found"},
    }
    config.write_json(report_path, _sanitize_report(detail))
    if not ok:
        raise RuntimeError("Metabase verification (builtin fallback) failed: " + json.dumps(detail, ensure_ascii=False, default=str)[:1400])
    return {
        "status": "ok",
        "mode": "builtin_fallback",
        "note": "src/verify_metabase.py was not present; used builtin minimal Metabase checks plus src/validate.py for DB-level M02/M04 numbers",
        "report": _sanitize_report(detail),
        "report_path": str(report_path),
    }


def _builtin_db_validation(run_id: str, db_port: int, evidence_dir: Path, expect: str | None = None) -> dict | None:
    script = REPO_ROOT / "src" / "validate.py"
    if not script.is_file():
        return None
    report_path = Path(evidence_dir) / ("validate-%s.json" % run_id)
    args = ["--run-id", run_id, "--port", int(db_port), "--report", str(report_path)]
    if expect:
        args += ["--fixture", expect]
    r = _run_python_json(script, args, timeout=600)
    payload = r["payload"]
    if not payload and report_path.is_file():
        payload = config.read_json(report_path)
    ok = r["rc"] == 0 and not (isinstance(payload, dict) and payload.get("ok") is False)
    return {"ok": ok, "rc": r["rc"], "report_path": str(report_path), "payload": payload, "stderr_tail": r["stderr_tail"][-800:], "stdout_tail": r["stdout_tail"][-800:]}


def _pick_count(payload, keys) -> int | None:
    if isinstance(payload, dict):
        for k in keys:
            v = payload.get(k)
            if isinstance(v, bool):
                continue
            if isinstance(v, (int, float)):
                return int(v)
            if isinstance(v, list):
                return len(v)
            if isinstance(v, dict):
                for kk in ("count", "total", "n"):
                    if isinstance(v.get(kk), (int, float)):
                        return int(v[kk])
    return None


def _pick_value(payload, keys):
    if isinstance(payload, dict):
        for k in keys:
            if k in payload and payload[k] is not None:
                return payload[k]
    return None


def run_restore(args) -> dict:
    home = HOME
    settings = db.settings(home)
    t_all = time.monotonic()
    started_at = iso()
    from_run = config.validate_run_id(args.from_run)
    to_run = config.validate_run_id(args.to_run)
    db_port, web_port = int(args.db_port), int(args.web_port)
    steps: dict = {}
    warnings: list = []
    t0 = time.monotonic()
    if from_run == to_run:
        raise RuntimeError("-From and -To must be different run ids (both %r)" % from_run)
    _validate_ports(db_port, web_port)
    src_inst = read_instance(from_run, home)
    if src_inst is not None:
        src_db = src_inst.get("db_port")
        src_web = src_inst.get("web_port")
        if int(src_db or -1) == db_port or int(src_web or -1) == web_port:
            raise RuntimeError("target ports must differ from source instance %s ports (db=%s, web=%s); got db=%s, web=%s" % (from_run, src_db, src_web, db_port, web_port))
    paths = instance_paths(to_run, home)
    if paths["instance_dir"].exists():
        existing = [p.name for p in paths["instance_dir"].iterdir()]
        if existing:
            raise RuntimeError("target instance dir %s is not empty (contains %s); restore requires a fresh run id. Choose another -To, or inspect and remove the old directory first." % (paths["instance_dir"], ", ".join(existing[:8])))
    _assert_ports_free([(db_port, "restore MySQL"), (web_port, "restore Metabase")])
    pkg = _load_backup_package(from_run, home, args.backup_dir)
    manifest, bdir = pkg["manifest"], pkg["dir"]
    creds = db.load_credentials(home)
    if not creds:
        raise RuntimeError("runtime credentials not found at %s; restore needs the runtime-home credentials (same Metabase encryption key as the backup). Run scripts/start.ps1 once or restore secrets/credentials.json." % config.credentials_path(home))
    rec = pkg["recovery_credentials"] or {}
    backup_key_fp = rec.get("metabase_encryption_key_sha256") or (manifest.get("recovery") or {}).get("metabase_encryption_key_sha256")
    if not backup_key_fp and rec.get("metabase_encryption_key"):
        backup_key_fp = hashlib.sha256(str(rec["metabase_encryption_key"]).encode("utf-8")).hexdigest()
    local_key = creds.get("metabase_encryption_key") or ""
    local_key_fp = hashlib.sha256(local_key.encode("utf-8")).hexdigest() if local_key else None
    if backup_key_fp and local_key_fp and backup_key_fp != local_key_fp:
        raise RuntimeError("Metabase encryption key in local credentials.json differs from the backup recovery key (backup %s..., local %s...); restored mb_app would not decrypt. Point SERVICE_OPS_HOME at the original runtime home or align the key first." % (backup_key_fp[:12], local_key_fp[:12]))
    if backup_key_fp and not local_key_fp:
        raise RuntimeError("local credentials.json has no metabase_encryption_key but the backup carries one; align credentials before restoring")
    backup_jar_sha = (manifest.get("versions") or {}).get("metabase_jar_sha256")
    local_jar_sha = _jar_sha256(home)
    if backup_jar_sha and local_jar_sha and backup_jar_sha != local_jar_sha:
        raise RuntimeError("runtime metabase.jar sha256 (%s...) differs from the backup's recorded JAR (%s...); restore requires the same Metabase JAR" % (local_jar_sha[:12], backup_jar_sha[:12]))
    admin_path = config.secrets_dir(home) / "metabase_admin.json"
    admin = config.read_json(admin_path) if admin_path.is_file() else None
    skip_rebind_flag = bool(args.skip_metabase_rebind)
    admin_available = bool(admin and admin.get("email") and admin.get("password"))
    if not admin_available and not skip_rebind_flag:
        warnings.append("secrets/metabase_admin.json not found: Metabase admin API rebind/verification will be skipped (skipped_no_admin). Complete setup-metabase.ps1, then re-run the rebind/verify steps (or restore again with admin credentials present).")
    steps["precheck_seconds"] = round(time.monotonic() - t0, 2)
    src_ports = {"db_port": (src_inst or {}).get("db_port"), "web_port": (src_inst or {}).get("web_port")}
    say("restore plan: -From %s -> -To %s; backup_id=%s; backup dir=%s; target ports db=%d web=%d" % (from_run, to_run, manifest.get("backup_id"), bdir, db_port, web_port))
    say("  backup verified: %d files sha256 ok; manifest %s...; source instance %s" % (len(manifest.get("files") or []), pkg["manifest_sha256"][:12], ("record present (ports checked only; DB/datadir NOT read)" if src_inst is not None else "not present in runtime home (backup package only)")))
    say("  source instance is NOT required to be online; only files under the backup package are read.")
    evidence_path = config.evidence_dir(home) / ("restore-%s.json" % to_run)
    inst = None
    for d in (home, config.instances_dir(home), config.evidence_dir(home)):
        d.mkdir(parents=True, exist_ok=True)
    try:
        for d in (paths["mysql_dir"], paths["metabase_dir"] / "logs", paths["instance_dir"] / "logs"):
            d.mkdir(parents=True, exist_ok=True)
        inst = _basic_instance(to_run, db_port, web_port, paths, settings)
        inst["role"] = "restore"
        inst["source_run_id"] = from_run
        inst["status"] = "restoring"
        inst["restore"] = {
            "started_at_utc": started_at,
            "from_run_id": from_run,
            "backup_id": manifest.get("backup_id"),
            "backup_dir": str(bdir),
            "manifest_sha256": pkg["manifest_sha256"],
            "source_instance_uuid": manifest.get("instance_uuid"),
            "source_mysql_server_uuid": manifest.get("mysql_server_uuid"),
            "source_ports": (manifest.get("ports") or {}),
            "source_instance_db_read": False,
            "source_instance_datadir_read": False,
            "backup_metabase_jar_sha256": backup_jar_sha,
        }
        _fill_versions(inst, home)
        write_instance(inst, home)
        instance_log(inst, "restore start: from=%s backup_id=%s ports db=%d web=%d" % (from_run, manifest.get("backup_id"), db_port, web_port))
        # ---- 1. init datadir -------------------------------------------------
        say("[restore 1/9] initializing fresh MySQL datadir for %s ..." % to_run)
        t = time.monotonic()
        init = initialize_mysql_datadir(paths, db_port, home)
        steps["initialize_datadir_seconds"] = round(time.monotonic() - t, 2)
        inst["mysql_init"] = {"seconds": init["seconds"], "at_utc": iso(), "log": init["log"]}
        write_instance(inst, home)
        say("  datadir initialized in %.1fs" % init["seconds"])
        # ---- 2. bootstrap accounts ------------------------------------------
        say("[restore 2/9] bootstrapping accounts (root@localhost empty password, temporary profile WITHOUT skip-name-resolve) ...")
        t = time.monotonic()
        boot, boot_launch = launch_mysqld(paths, paths["bootstrap_ini"], home)
        inst["bootstrap_launch"] = boot_launch
        inst["pids"]["mysqld"] = boot.pid
        inst["pids"]["mysqld_launcher"] = boot.pid
        write_instance(inst, home)
        ready = wait_mysql_ready(inst, paths, db_port, "root", "", timeout=90, launched_pid=boot.pid)
        inst["pids"]["mysqld"] = ready["pid"]
        inst["pids"]["mysqld_launcher"] = boot.pid
        write_instance(inst, home)
        steps["bootstrap_ready_seconds"] = round(time.monotonic() - t, 2)
        t = time.monotonic()
        stmts = db.ensure_databases_and_accounts(db_port, home)
        steps["provision_accounts_seconds"] = round(time.monotonic() - t, 2)
        definer_grant = _bootstrap_grant_root_definer(db_port, creds, home)
        inst["bootstrap"] = {
            "at_utc": iso(),
            "ready_seconds": ready["seconds"],
            "provision_statements": len(stmts) if isinstance(stmts, (list, tuple)) else None,
            "root_set_any_definer_grant": definer_grant,
        }
        write_instance(inst, home)
        say("  accounts provisioned (%s statements); root@127.0.0.1 SET_ANY_DEFINER grant: %s" % (len(stmts) if isinstance(stmts, (list, tuple)) else "?", "ok" if definer_grant.get("ok") else "not granted"))
        if not definer_grant.get("ok"):
            warnings.append("could not grant SET_ANY_DEFINER to root@127.0.0.1 during bootstrap; dump import will fall back to ops_migrate/mb_runtime accounts if root cannot set view DEFINERs")
        # ---- 3. stop bootstrap MySQL ----------------------------------------
        say("[restore 3/9] shutting down bootstrap MySQL cleanly ...")
        t = time.monotonic()
        sres = stop_mysqld(inst, paths, creds, home, timeout=90)
        steps["bootstrap_shutdown_seconds"] = round(time.monotonic() - t, 2)
        if sres.get("alive_after") or not sres.get("port_released"):
            raise RuntimeError("bootstrap MySQL did not shut down cleanly: " + json.dumps({k: sres.get(k) for k in ("method", "alive_after", "port_released")}, ensure_ascii=False))
        inst["pids"]["mysqld"] = None
        inst["pids"]["mysqld_launcher"] = None
        inst["bootstrap"]["shutdown_method"] = sres.get("method")
        write_instance(inst, home)
        # ---- 4. formal MySQL ------------------------------------------------
        say("[restore 4/9] writing formal my.ini (skip-name-resolve) and launching MySQL on 127.0.0.1:%d ..." % db_port)
        write_text(paths["my_ini"], render_my_ini(paths, db_port, home, bootstrap=False))
        t = time.monotonic()
        proc, launch_info = launch_mysqld(paths, paths["my_ini"], home)
        inst["mysql_launch"] = launch_info
        inst["pids"]["mysqld"] = proc.pid
        inst["pids"]["mysqld_launcher"] = proc.pid
        write_instance(inst, home)
        ready2 = wait_mysql_ready(inst, paths, db_port, "root", creds["mysql_root"], timeout=90, launched_pid=proc.pid)
        inst["pids"]["mysqld"] = ready2["pid"]
        inst["pids"]["mysqld_launcher"] = proc.pid
        write_instance(inst, home)
        info = collect_server_info(db_port, creds, home)
        problems = verify_server_info(info, inst, paths, db_port, ready2["pid"])
        if problems:
            raise RuntimeError("restored MySQL server read-back verification failed: " + "; ".join(problems))
        steps["mysql_start_seconds"] = round(time.monotonic() - t, 2)
        inst["server_info"] = info["raw"]
        inst["mysql_vars"] = info["vars"]
        inst["mysqlx_vars"] = info.get("mysqlx_vars")
        inst["mysql_server_uuid"] = info["raw"]["server_uuid"]
        inst["mysql_version"] = info["raw"]["version"]
        inst["mysql_version_comment"] = info["raw"]["version_comment"]
        inst["datadir"] = info["raw"]["datadir"]
        inst["my_ini"] = str(paths["my_ini"])
        inst.setdefault("versions", {})["mysql"] = info["raw"]["version"]
        write_instance(inst, home)
        if inst["mysql_server_uuid"] == manifest.get("mysql_server_uuid"):
            warnings.append("restored MySQL @@server_uuid equals the source instance; this should not happen with a fresh datadir")
        say("  MySQL ready in %.1fs (server pid %s): VERSION=%s, @@port=%s, @@server_uuid=%s, datadir=%s" % (steps["mysql_start_seconds"], ready2["pid"], info["raw"]["version"], info["raw"]["port"], info["raw"]["server_uuid"], info["raw"]["datadir"]))
        # ---- 5. import dumps ------------------------------------------------
        say("[restore 5/9] importing dumps into fresh instance (ops_dw, ops_report, mb_app) ...")
        t = time.monotonic()
        probe = _root_definer_probe(db_port, creds, home)
        fallback_accounts = {"ops_dw": "ops_migrate", "ops_report": "ops_migrate", "mb_app": "mb_runtime"}
        import_results: dict = {}
        import_strategy: dict = {}
        import_seconds: dict = {}
        pregrant: dict = {}
        for dbname in ("ops_dw", "ops_report", "mb_app"):
            dump_path = bdir / "dumps" / (dbname + ".sql")
            if dbname == "ops_report":
                # DEF-07: ops_view_owner holds per-table SELECT on ops_dw (not a schema-wide grant),
                # so grant those tables before the ops_report dump runs CREATE VIEW ... DEFINER=ops_view_owner.
                say("  pre-granting SELECT on ops_dw tables to ops_view_owner before the ops_report dump (DEF-07) ...")
                pregrant = _pregrant_view_owner_for_restore(db_port, creds, home)
                if not pregrant.get("ok"):
                    raise RuntimeError("pre-grant SELECT on ops_dw tables to ops_view_owner failed before importing ops_report (DEF-07): " + json.dumps(pregrant, ensure_ascii=False, default=str)[:700])
                say("  pre-granted SELECT on %d/%d ops_dw tables to ops_view_owner in %.2fs" % (pregrant["granted"], len(db.OPS_VIEW_OWNER_TABLES), pregrant["seconds"]))
            say("  importing %s (%d bytes) ..." % (dbname, dump_path.stat().st_size))
            res = _import_one_dump(db_port, "root", creds["mysql_root"], dump_path, home)
            account_used = "root"
            if res["rc"] != 0:
                first_err = (res.get("stderr_tail") or "").strip()
                fb_user = fallback_accounts[dbname]
                say("  root import of %s failed (rc=%s); retrying as %s ..." % (dbname, res["rc"], fb_user))
                res2 = _import_one_dump(db_port, fb_user, creds[fb_user], dump_path, home)
                if res2["rc"] != 0:
                    raise RuntimeError("import of %s failed as root (rc=%s: %s) and as %s (rc=%s: %s)" % (dbname, res["rc"], first_err[-500:], fb_user, res2["rc"], (res2.get("stderr_tail") or "").strip()[-500:]))
                warnings.append("root import of %s failed (rc=%s, view DEFINER privilege); imported as %s instead" % (dbname, res["rc"], fb_user))
                res = res2
                account_used = fb_user
            res["account"] = account_used
            res["root_definer_probe_ok"] = bool(probe.get("ok"))
            import_results[dbname] = res
            import_strategy[dbname] = account_used
            import_seconds[dbname] = res["seconds"]
            say("    %s imported in %.1fs as %s" % (dbname, res["seconds"], account_used))
        steps["import_seconds"] = round(time.monotonic() - t, 2)
        inst["restore"]["import_strategy"] = import_strategy
        inst["restore"]["pregrant_view_owner"] = pregrant
        write_instance(inst, home)
        # ---- 6. replay grants + verify data ---------------------------------
        say("[restore 6/9] replaying captured account grants and verifying rows/views/definers/grants against the backup manifest ...")
        t = time.monotonic()
        backup_grants = (manifest.get("grants") or {}).get("accounts") or {}
        replay = _replay_grants(db_port, creds, backup_grants, home)
        current_grants = collect_grants(db_port, creds, home)
        grant_diffs = _grants_equal(backup_grants, current_grants)
        actual_inv = collect_db_inventory(db_port, creds, home)
        inv_diffs = _compare_inventory(manifest.get("databases") or {}, actual_inv)
        steps["verify_database_seconds"] = round(time.monotonic() - t, 2)
        db_checks = [
            {"name": "dump_import_rc0", "ok": all(v["rc"] == 0 for v in import_results.values()), "detail": {k: {"rc": v["rc"], "seconds": v["seconds"], "account": v["account"]} for k, v in import_results.items()}},
            {"name": "view_owner_pregrant", "ok": bool(pregrant.get("ok")), "detail": pregrant},
            {"name": "table_row_counts_and_views_match_manifest", "ok": not inv_diffs, "detail": {"differences": inv_diffs[:40], "expected_totals": {d: (manifest.get("databases") or {}).get(d, {}).get("total_rows") for d in DB_NAMES}, "actual_totals": {d: actual_inv[d]["total_rows"] for d in DB_NAMES}}},
            {"name": "grant_replay", "ok": not replay["failures"], "detail": replay},
            {"name": "service_account_grants_match_backup", "ok": not grant_diffs, "detail": {"differences": grant_diffs}},
        ]
        for c in db_checks:
            say("  [%s] %s" % ("PASS" if c["ok"] else "FAIL", c["name"]))
        bad = [c for c in db_checks if not c["ok"]]
        if bad:
            raise RuntimeError("restored database verification failed: " + "; ".join("%s: %s" % (c["name"], json.dumps(c["detail"], ensure_ascii=False, default=str)[:700]) for c in bad))
        inst["restore"]["db_verification"] = {
            "inventory_match": True,
            "grants_match": True,
            "import_strategy": import_strategy,
            "pregrant_view_owner": pregrant,
            "row_counts_match": True,
            "views_match": True,
            "row_totals": {d: actual_inv[d]["total_rows"] for d in DB_NAMES},
            "table_counts": {d: actual_inv[d]["table_count"] for d in DB_NAMES},
            "view_counts": {d: actual_inv[d]["view_count"] for d in DB_NAMES},
        }
        write_instance(inst, home)
        # ---- 7. Metabase -----------------------------------------------------
        say("[restore 7/9] starting Metabase (same JAR, same MB_ENCRYPTION_SECRET_KEY, app DB mb_app on 127.0.0.1:%d, web 127.0.0.1:%d) ..." % (db_port, web_port))
        t = time.monotonic()
        health = start_metabase(inst, paths, creds, settings, home)
        steps["metabase_start_seconds"] = round(time.monotonic() - t, 2)
        v_api = health["health"].get("version_api")
        say("  Metabase healthy in %.1fs (pid %s, version %s)" % (health["startup_seconds"], health["pid"], (v_api or {}).get("tag") if isinstance(v_api, dict) else v_api))
        # ---- 8. rebind + verify via Metabase API ---------------------------
        say("[restore 8/9] re-binding Metabase analytics datasource to restored MySQL port %d ..." % db_port)
        t = time.monotonic()
        rebind: dict = {"status": "skipped", "mode": None, "reason": None}
        verify: dict = {"status": "skipped", "mode": None, "reason": None}
        ds_after = None
        if skip_rebind_flag:
            rebind = {"status": "skipped_flag", "mode": None, "reason": "-SkipMetabaseRebind / --skip-metabase-rebind was given"}
            verify = {"status": "skipped_flag", "mode": None, "reason": "-SkipMetabaseRebind / --skip-metabase-rebind was given"}
        elif not admin_available:
            rebind = {"status": "skipped_no_admin", "mode": None, "reason": "secrets/metabase_admin.json not found; run scripts/setup-metabase.ps1 first"}
            verify = {"status": "skipped_no_admin", "mode": None, "reason": "secrets/metabase_admin.json not found; run scripts/setup-metabase.ps1 first"}
        else:
            rebind = _do_rebind(to_run, db_port, web_port, creds, admin, config.evidence_dir(home))
            say("  rebind: %s (%s)" % (rebind.get("status"), rebind.get("mode")))
            steps["rebind_seconds"] = round(time.monotonic() - t, 2)
            t = time.monotonic()
            say("[restore 9/9] verifying Metabase state (admin role, datasource port, cards, dashboards, M02/M04 numbers) ...")
            verify = _do_verify(to_run, db_port, web_port, admin, config.evidence_dir(home), getattr(args, "verify_expect", None))
            say("  verify: %s (%s)" % (verify.get("status"), verify.get("mode")))
            steps["verify_metabase_seconds"] = round(time.monotonic() - t, 2)
            # independent re-read of the datasource port (do not rely only on helper output)
            try:
                login = _admin_login(admin, web_port)
                ds_after = _api_datasource(web_port, login["token"])
            except Exception as exc:  # noqa: BLE001
                raise RuntimeError("independent GET /api/database check failed after rebind: %s: %s" % (type(exc).__name__, exc)) from exc
            if str(ds_after.get("port")) != str(int(db_port)):
                raise RuntimeError("datasource still points to port %r after rebind (expected %d): %s" % (ds_after.get("port"), db_port, json.dumps(ds_after, ensure_ascii=False, default=str)))
        steps["rebind_verify_seconds"] = round(time.monotonic() - t, 2)
        # ---- listener / loopback checks -------------------------------------
        db_ls = listeners(db_port)
        web_ls = listeners(web_port)
        port_checks = {
            "db_port_listening": bool(db_ls),
            "db_port_loopback_only": bool(db_ls) and all(str(l["local_host"]).startswith("127.0.0.1") for l in db_ls),
            "db_port_owner_is_instance_mysqld": bool(db_ls) and any(int(l["pid"]) == int(inst["pids"].get("mysqld") or -1) for l in db_ls),
            "web_port_listening": bool(web_ls),
            "web_port_loopback_only": bool(web_ls) and all(str(l["local_host"]).startswith("127.0.0.1") for l in web_ls),
            "web_port_owner_is_instance_metabase": bool(web_ls) and any(int(l["pid"]) == int(inst["pids"].get("metabase") or -1) for l in web_ls),
        }
        if not all(port_checks.values()):
            raise RuntimeError("restored instance listener/loopback check failed: " + json.dumps(port_checks, ensure_ascii=False))
        # ---- finalize --------------------------------------------------------
        now = iso()
        inst["status"] = "running"
        inst["started_at_utc"] = now
        inst["first_started_at_utc"] = now
        inst["stopped_at_utc"] = None
        inst["metabase_stopped_for_backup"] = False
        inst["started_count"] = int(inst.get("started_count") or 0) + 1
        _fill_versions(inst, home)
        inst["versions"]["mysql"] = inst["mysql_version"]
        inst["metabase_url"] = "http://127.0.0.1:%d" % web_port
        inst["pids"]["mysqld"] = int(inst["pids"]["mysqld"]) if inst["pids"].get("mysqld") else inst["pids"].get("mysqld")
        total_seconds = round(time.monotonic() - t_all, 2)
        steps["total_seconds"] = total_seconds
        status = "restored_with_skips" if (rebind.get("status") or "").startswith("skipped") else "restored"
        inst["last_restore"] = {
            "ok": True,
            "status": status,
            "from_run_id": from_run,
            "backup_id": manifest.get("backup_id"),
            "backup_dir": str(bdir),
            "restored_at_utc": now,
            "restore_seconds": total_seconds,
            "steps_seconds": steps,
            "report": str(evidence_path),
            "metabase_rebind_status": rebind.get("status"),
            "metabase_verify_status": verify.get("status"),
            "warnings": warnings,
        }
        write_instance(inst, home)
        instance_log(inst, "restore complete: " + json.dumps({"status": status, "backup_id": manifest.get("backup_id"), "seconds": total_seconds, "rebind": rebind.get("status"), "verify": verify.get("status")}, ensure_ascii=False))
        verify_report = verify.get("report") if isinstance(verify.get("report"), dict) else {}
        verify_payload = verify_report.get("builtin_metabase") if verify.get("mode") == "builtin_fallback" else verify_report
        verify_inner = verify_payload if isinstance(verify_payload, dict) else {}
        # independent admin-API summary (role / card count / dashboard count / datasource)
        # so the restore report does not rely on a single helper's output shape.
        api_state = None
        if admin_available and not skip_rebind_flag:
            try:
                api_state = _builtin_verify(to_run, db_port, web_port, admin)
            except Exception as exc:  # noqa: BLE001
                warnings.append("independent Metabase admin API summary failed: %s: %s" % (type(exc).__name__, exc))
                api_state = None
        api_role = (api_state or {}).get("admin_role") or verify_inner.get("admin_role") or _pick_value(verify_report, ["admin_role", "role"])
        api_cards = _pick_count(api_state, ["card_count"]) if api_state else None
        if api_cards is None:
            api_cards = _pick_count(verify_report, ["card_count", "cards_count", "cards"]) if not isinstance(verify_report.get("cards"), (int, float)) else int(verify_report["cards"])
        api_dashboards = _pick_count(api_state, ["dashboard_count"]) if api_state else None
        if api_dashboards is None:
            api_dashboards = _pick_count(verify_report, ["dashboard_count", "dashboards_count", "dashboards"]) if not isinstance(verify_report.get("dashboards"), (int, float)) else int(verify_report["dashboards"])
        if api_state is not None and api_role != "admin":
            raise RuntimeError("independent admin API check reports role %r (expected admin) for %s" % (api_role, (api_state or {}).get("admin_email")))
        report = {
            "report_schema": "service-ops-bi.restore-report.v1",
            "ok": True,
            "status": status,
            "to_run_id": to_run,
            "from_run_id": from_run,
            "role": "restore",
            "source_run_id": from_run,
            "created_at_utc": started_at,
            "restored_at_utc": now,
            "restore_seconds": total_seconds,
            "steps_seconds": steps,
            "backup": {
                "backup_id": manifest.get("backup_id"),
                "backup_dir": str(bdir),
                "manifest": str(bdir / "manifest.json"),
                "manifest_sha256": pkg["manifest_sha256"],
                "created_at_utc": manifest.get("created_at_utc"),
            },
            "instance": {
                "run_id": to_run,
                "instance_uuid": inst["instance_uuid"],
                "mysql_server_uuid": inst["mysql_server_uuid"],
                "host": "127.0.0.1",
                "db_port": db_port,
                "web_port": web_port,
                "datadir": inst.get("datadir"),
                "instance_json": str(paths["instance_json"]),
                "metabase_url": inst["metabase_url"],
                "versions": inst.get("versions"),
                "mysql_version": inst.get("mysql_version"),
                "mysql_version_comment": inst.get("mysql_version_comment"),
                "metabase_version": inst.get("metabase_version"),
                "java_version": inst.get("java_version"),
                "metabase_jar_sha256": inst.get("metabase_jar_sha256"),
            },
            "source_instance": {
                "run_id": from_run,
                "instance_uuid": manifest.get("instance_uuid"),
                "mysql_server_uuid": manifest.get("mysql_server_uuid"),
                "ports": manifest.get("ports"),
                "record_present": src_inst is not None,
                "recorded_ports": src_ports,
                "source_instance_db_read": False,
                "source_instance_datadir_read": False,
                "source_only_from_backup_package": True,
                "note": "Restore read only the backup package under backups/%s/ (plus instance.json of the source for the port-conflict check when present). It never connected to the source MySQL/datadir and did not require the source instance to be online." % from_run,
            },
        "import": {
            "strategy": import_strategy,
            "root_definer_probe": probe,
            "pregrant_view_owner": pregrant,
            "databases": {dbname: {"file": "dumps/%s.sql" % dbname, "bytes": import_results[dbname]["bytes"], "rc": import_results[dbname]["rc"], "seconds": import_results[dbname]["seconds"], "account": import_results[dbname]["account"]} for dbname in DB_NAMES},
            "grants_replayed": replay,
            },
            "verification": {
                "db": {
                    "ok": True,
                    "table_row_counts_match_manifest": not inv_diffs,
                    "views_match_manifest": not inv_diffs,
                    "view_definers_match_manifest": not [d for d in inv_diffs if d.get("kind") == "view_meta"],
                    "service_account_grants_match_backup": not grant_diffs,
                    "row_totals": {d: actual_inv[d]["total_rows"] for d in DB_NAMES},
                    "table_counts": {d: actual_inv[d]["table_count"] for d in DB_NAMES},
                    "view_counts": {d: actual_inv[d]["view_count"] for d in DB_NAMES},
                    "views": {d: {name: meta for name, meta in (actual_inv[d]["views"] or {}).items()} for d in DB_NAMES},
                },
                "metabase": {
                    "admin_role": api_role,
                    "admin_email": (api_state or {}).get("admin_email") or verify_inner.get("admin_email"),
                    "card_count": api_cards,
                    "dashboard_count": api_dashboards,
                    "card_names": (api_state or {}).get("card_names") or [],
                    "dashboard_names": (api_state or {}).get("dashboard_names") or [],
                    "datasource": ds_after or (api_state or {}).get("datasource"),
                    "datasource_port_after_rebind": (ds_after or {}).get("port") or (api_state or {}).get("datasource_port"),
                    "verify_ok": verify_report.get("ok"),
                    "verify_mode": verify_report.get("mode") or verify.get("mode"),
                    "verify_total": verify_report.get("total"),
                    "verify_passed": verify_report.get("passed"),
                    "verify_failed": verify_report.get("failed"),
                    "verify_anchors": verify_report.get("anchors") or [],
                    "verify_failures": [c for c in (verify_report.get("checks") or []) if isinstance(c, dict) and not c.get("ok")][:20],
                    "verify_state": verify_report.get("state") or {},
                    "verify_report_path": verify_report.get("report_path") or verify.get("report_path"),
                    "independent_api_state": api_state,
                    "rebind": rebind,
                    "verify": verify,
                },
                "ports": {
                    "db_port": db_port,
                    "web_port": web_port,
                    "db_port_loopback_only": port_checks["db_port_loopback_only"],
                    "web_port_loopback_only": port_checks["web_port_loopback_only"],
                    "db_port_listener_pid": sorted({int(l["pid"]) for l in db_ls}),
                    "web_port_listener_pid": sorted({int(l["pid"]) for l in web_ls}),
                    "datasource_port_after_rebind": (ds_after or {}).get("port"),
                    "checks": port_checks,
                },
                "metabase_api": {
                    "health": inst.get("metabase_health"),
                    "startup_seconds": inst.get("metabase_health", {}).get("startup_seconds") if isinstance(inst.get("metabase_health"), dict) else health.get("startup_seconds"),
                },
            },
            "warnings": warnings,
            "sanitized": True,
            "admin_note": "Report contains no passwords, keys or connection strings. The backup recovery pack (service account passwords + Metabase encryption key + admin credentials when present) stays under the backup directory in the runtime backups area and is never copied into the repo. MySQL root passwords are not stored in the backup pack.",
        }
        report = _sanitize_report(report)
        repo_wanted = bool(getattr(args, "write_repo_evidence", False))
        repo_ev = REPO_ROOT / "evidence"
        repo_copy = (repo_ev / ("restore-%s.json" % to_run)) if repo_wanted else None
        if repo_copy is not None:
            try:
                repo_ev.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                warnings.append("could not create repo evidence/ dir: %s: %s" % (type(exc).__name__, exc))
                repo_copy = None
        if repo_copy is not None:
            repo_note = "Repository evidence copy written to <repo>/evidence/restore-%s.json (paths masked, no secrets)." % to_run
        else:
            repo_note = (
                "Repository evidence copy not written%s; pass --write-repo-evidence / -WriteRepoEvidence to also write "
                "<repo>/evidence/restore-%s.json. The full report stays under <SERVICE_OPS_HOME>/evidence/restore-%s.json."
                % (" (write failed)" if repo_wanted else " (default)", to_run, to_run)
            )
        report["warnings"] = warnings
        report["repo_evidence"] = {"requested": repo_wanted, "written": bool(repo_copy), "path": str(repo_copy) if repo_copy else None, "note": repo_note}
        if repo_copy is not None:
            try:
                config.write_json(repo_copy, _repo_evidence_copy(report, home, to_run))
            except Exception as exc:  # noqa: BLE001
                warnings.append("could not write sanitized repo copy into repo evidence/: %s: %s" % (type(exc).__name__, exc))
                repo_copy = None
                report["warnings"] = warnings
                report["repo_evidence"]["written"] = False
                report["repo_evidence"]["path"] = None
                report["repo_evidence"]["note"] = "Repository evidence copy write failed: %s: %s" % (type(exc).__name__, exc)
        config.write_json(evidence_path, _sanitize_report(report))
        say("restore complete: %s (%.1fs total; -From %s -> -To %s; db=%d web=%d)" % (status, total_seconds, from_run, to_run, db_port, web_port))
        say("  report: %s" % evidence_path)
        if repo_copy is not None:
            say("  sanitized repo copy: %s" % repo_copy)
        else:
            say("  repo evidence copy: not written (%s; pass --write-repo-evidence to also write <repo>/evidence/restore-%s.json)" % ("default" if not repo_wanted else "write failed", to_run))
        return {
            "command": "restore",
            "ok": True,
            "status": status,
            "from_run_id": from_run,
            "to_run_id": to_run,
            "role": "restore",
            "source_run_id": from_run,
            "backup_id": manifest.get("backup_id"),
            "backup_dir": str(bdir),
            "restore_seconds": total_seconds,
            "steps_seconds": steps,
            "db_port": db_port,
            "web_port": web_port,
            "host": "127.0.0.1",
            "instance_uuid": inst["instance_uuid"],
            "mysql_server_uuid": inst["mysql_server_uuid"],
            "source_mysql_server_uuid": manifest.get("mysql_server_uuid"),
            "versions": inst.get("versions"),
            "pids": inst.get("pids"),
            "launch": {
                "mysqld": inst.get("mysql_launch") or inst.get("bootstrap_launch"),
                "metabase": inst.get("metabase_launch"),
            },
            "metabase_url": inst["metabase_url"],
            "row_totals": {d: actual_inv[d]["total_rows"] for d in DB_NAMES},
            "table_counts": {d: actual_inv[d]["table_count"] for d in DB_NAMES},
            "view_counts": {d: actual_inv[d]["view_count"] for d in DB_NAMES},
            "metabase_admin_rebind": {"status": rebind.get("status"), "mode": rebind.get("mode")},
            "metabase_verify": {"status": verify.get("status"), "mode": verify.get("mode")},
            "metabase_admin_role": api_role,
            "cards": api_cards,
            "dashboards": api_dashboards,
            "metabase_verify_summary": {"ok": verify_report.get("ok"), "mode": verify_report.get("mode") or verify.get("mode"), "total": verify_report.get("total"), "passed": verify_report.get("passed"), "failed": verify_report.get("failed"), "anchors": verify_report.get("anchors") or [], "report_path": verify_report.get("report_path") or verify.get("report_path")},
            "datasource_port_after_rebind": (ds_after or {}).get("port"),
            "source_instance_db_read": False,
            "source_instance_datadir_read": False,
            "instance_json": str(paths["instance_json"]),
            "report": str(evidence_path),
            "report_copy": str(repo_copy) if repo_copy else None,
            "repo_evidence_requested": repo_wanted,
            "repo_evidence_written": bool(repo_copy),
            "warnings": warnings,
        }
    except Exception as exc:
        cleanup = {}
        if inst is not None:
            try:
                cleanup = cleanup_instance(inst, paths, creds, home)
            except Exception as cexc:  # noqa: BLE001
                cleanup = {"error": "%s: %s" % (type(cexc).__name__, cexc)}
            inst["status"] = "failed"
            inst["stopped_at_utc"] = iso()
            inst["last_error"] = "%s: %s" % (type(exc).__name__, str(exc)[:1500])
            inst["failure_cleanup"] = cleanup
            inst.setdefault("pids", {})["mysqld"] = None
            inst["pids"]["metabase"] = None
            try:
                write_instance(inst, home)
            except Exception as wexc:  # noqa: BLE001
                warn("restore failure: could not update instance.json: %s: %s" % (type(wexc).__name__, wexc))
        fail_report = {
            "report_schema": "service-ops-bi.restore-report.v1",
            "ok": False,
            "status": "failed",
            "to_run_id": to_run,
            "from_run_id": from_run,
            "role": "restore",
            "source_run_id": from_run,
            "created_at_utc": started_at,
            "failed_at_utc": iso(),
            "restore_seconds": round(time.monotonic() - t_all, 2),
            "steps_seconds": steps,
            "backup": {"backup_id": manifest.get("backup_id"), "backup_dir": str(bdir), "manifest_sha256": pkg["manifest_sha256"]},
            "error": "%s: %s" % (type(exc).__name__, str(exc)[:1800]),
            "cleanup": cleanup,
            "instance_dir_kept": str(paths["instance_dir"]),
            "source_instance_db_read": False,
            "source_instance_datadir_read": False,
            "warnings": warnings,
            "sanitized": True,
        }
        fail_repo_wanted = bool(getattr(args, "write_repo_evidence", False))
        fail_evidence_path = REPO_ROOT / "evidence" / ("restore-%s.json" % to_run)
        fail_repo_copy = fail_evidence_path if fail_repo_wanted else None
        if fail_repo_copy is not None:
            try:
                (REPO_ROOT / "evidence").mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                warnings.append("could not create repo evidence/ dir: %s: %s" % (type(exc).__name__, exc))
                fail_repo_copy = None
        fail_report["warnings"] = warnings
        fail_report["repo_evidence"] = {
            "requested": fail_repo_wanted,
            "written": bool(fail_repo_copy),
            "path": str(fail_repo_copy) if fail_repo_copy else None,
            "note": (
                "Repository evidence copy written to <repo>/evidence/restore-%s.json (paths masked, no secrets)." % to_run
                if fail_repo_copy
                else "Repository evidence copy not written%s; pass --write-repo-evidence / -WriteRepoEvidence to also write <repo>/evidence/restore-%s.json."
                % (" (write failed)" if fail_repo_wanted else " (default)", to_run)
            ),
        }
        try:
            config.write_json(evidence_path, _sanitize_report(fail_report))
        except Exception as exc:  # noqa: BLE001
            warn("restore failed and the failure evidence could not be written to %s: %s: %s" % (evidence_path, type(exc).__name__, exc))
        if fail_repo_copy is not None:
            try:
                config.write_json(fail_repo_copy, _repo_evidence_copy(fail_report, home, to_run))
            except Exception as exc:  # noqa: BLE001
                warn("restore failed and the sanitized repo copy could not be written to %s: %s: %s" % (fail_repo_copy, type(exc).__name__, exc))
        raise RuntimeError(
            "restore failed: %s (target instance dir kept for inspection: %s; cleanup: %s; evidence: %s)"
            % (exc, paths["instance_dir"], json.dumps({k: (v or {}).get("method") if isinstance(v, dict) else v for k, v in cleanup.items()}, ensure_ascii=False, default=str), evidence_path)
        ) from exc


def run_rollback(args) -> dict:
    home = HOME
    run_id = config.validate_run_id(args.run_id)
    inst = read_instance(run_id, home)
    port = args.db_port
    if port is None:
        port = (inst or {}).get("db_port")
    if port is None:
        # Do not silently fall back to the default port for an unknown run id: the
        # published pointer is global, so a typo must never touch another instance's DB.
        default_port = db.settings(home).get("default_db_port") or 13326
        raise RuntimeError(
            "no instance record for run_id %r under %s; rollback resolves the MySQL port from instances/<run_id>/instance.json. "
            "Start the instance first, or pass --db-port explicitly (the default port is %s)."
            % (run_id, config.instances_dir(home), default_port)
        )
    port = int(port)
    script = REPO_ROOT / "src" / "snapshot.py"
    if not script.is_file():
        raise RuntimeError("src/snapshot.py not found at %s" % script)
    actor = args.actor or "ops_loader"
    cmd = [sys.executable, str(script), "rollback", "--to-version", str(int(args.to_version)), "--run-id", run_id, "--port", str(port), "--actor", actor]
    if args.reason:
        cmd += ["--reason", str(args.reason)]
    report_path = None
    if args.report:
        report_path = Path(args.report)
        if not report_path.is_absolute():
            report_path = Path.cwd() / report_path
        report_path.parent.mkdir(parents=True, exist_ok=True)
        cmd += ["--report", str(report_path)]
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    say("rollback %s: to_version=%s actor=%s port=%d (via src/snapshot.py rollback)" % (run_id, args.to_version, actor, port))
    r = run_capture(cmd, timeout=300, env=env)
    if r["rc"] != 0:
        raise RuntimeError("snapshot rollback failed (rc=%s): %s" % (r["rc"], ((r["stderr"] or "") + " " + (r["stdout"] or "")).strip()[-1500:]))
    payload = None
    text = (r["stdout"] or "").strip()
    try:
        payload = json.loads(text)
    except (ValueError, TypeError) as exc:
        debug("rollback: snapshot.py stdout is not a JSON document (%s: %s); trying the report file" % (type(exc).__name__, exc))
        payload = None
    if payload is None and report_path is not None and report_path.is_file():
        payload = config.read_json(report_path)
    if inst is not None:
        inst["last_rollback"] = {"at_utc": iso(), "to_version": int(args.to_version), "actor": actor, "reason": args.reason or "", "db_port": port, "report": str(report_path) if report_path else None}
        try:
            write_instance(inst, home)
        except Exception as wexc:  # noqa: BLE001
            warn("rollback: could not update instance.json: %s: %s" % (type(wexc).__name__, wexc))
        instance_log(inst, "rollback: " + json.dumps({"to_version": int(args.to_version), "actor": actor, "reason": args.reason or ""}, ensure_ascii=False))
    say("rollback complete: " + json.dumps({"to_version": int(args.to_version), "actor": actor, "port": port}, ensure_ascii=False))
    return {
        "command": "rollback",
        "ok": True,
        "run_id": run_id,
        "db_port": port,
        "to_version": int(args.to_version),
        "actor": actor,
        "reason": args.reason or "",
        "snapshot": payload if payload is not None else {"stdout": text[-1500:]},
        "report": str(report_path) if report_path else None,
        "script": str(script),
        "instance_json": str(instance_paths(run_id, home)["instance_json"]) if inst is not None else None,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="runtime.py", description="ServiceOpsBI runtime lifecycle manager")
    sub = parser.add_subparsers(dest="command", required=True)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--json", action="store_true", help="emit JSON only (no human log lines)")

    p = sub.add_parser("preflight", parents=[common], help="read-only preflight checks")
    p.add_argument("--run-id", default=None, help="also check the ports of this run id")
    p.add_argument("--db-port", type=int, default=None)
    p.add_argument("--web-port", type=int, default=None)
    p.add_argument("--no-evidence", action="store_true", help="do not write evidence files")

    p = sub.add_parser("start", parents=[common], help="create or reuse one instance and start MySQL + Metabase")
    p.add_argument("--run-id", required=True)
    p.add_argument("--db-port", type=int, default=None)
    p.add_argument("--web-port", type=int, default=None)
    p.add_argument("--fresh", action="store_true", help="delete and rebuild the instance dir (requires confirmation)")
    p.add_argument("--confirm-name", default=None, help="run id confirmation for --fresh (non-interactive)")

    p = sub.add_parser("stop", parents=[common], help="stop Metabase then MySQL for a run id")
    p.add_argument("--run-id", required=True)

    p = sub.add_parser("status", parents=[common], help="live status of one or all instances")
    p.add_argument("--run-id", default=None)

    p = sub.add_parser("backup", parents=[common], help="quiesce, dump ops_dw/ops_report/mb_app, write manifest + recovery pack")
    p.add_argument("--run-id", required=True)
    p.add_argument("--restart-metabase", action="store_true", help="restart Metabase after the backup (default: leave it stopped)")

    p = sub.add_parser("restore", parents=[common], help="restore a backup into a fresh instance on new ports")
    p.add_argument("--from", dest="from_run", required=True)
    p.add_argument("--to", dest="to_run", required=True)
    p.add_argument("--db-port", type=int, required=True)
    p.add_argument("--web-port", type=int, required=True)
    p.add_argument("--backup-dir", default=None, help="explicit backup directory (default: latest under backups/<from>/")
    p.add_argument("--skip-metabase-rebind", action="store_true", help="skip Metabase admin API rebind/verification")
    p.add_argument("--write-repo-evidence", action="store_true", default=False, help="also write the masked report copy into <repo>/evidence/restore-<to>.json (default: only <home>/evidence/restore-<to>.json)")
    p.add_argument("--verify-expect", default=None, help="expected fixture name for src/verify_metabase.py (e.g. golden, late, big; default: auto-detect, else omitted)")

    p = sub.add_parser("rollback", parents=[common], help="rollback the published snapshot via src/snapshot.py rollback")
    p.add_argument("--run-id", required=True)
    p.add_argument("--to-version", type=int, required=True)
    p.add_argument("--actor", default=None)
    p.add_argument("--reason", default="")
    p.add_argument("--db-port", type=int, default=None)
    p.add_argument("--report", default=None)
    return parser


def main(argv=None) -> int:
    _configure_stdio()
    parser = build_parser()
    args = parser.parse_args(argv)
    global JSON_MODE
    JSON_MODE = bool(getattr(args, "json", False))
    try:
        if args.command == "preflight":
            result = run_preflight(args)
            code = 0 if result.get("ok") else 1
        elif args.command == "start":
            result = run_start(args)
            code = 0
        elif args.command == "stop":
            result = run_stop(args)
            code = 0 if result.get("ok") else 1
        elif args.command == "status":
            result = run_status(args)
            code = 0
        elif args.command == "backup":
            result = run_backup(args)
            code = 0 if result.get("ok") else 1
        elif args.command == "restore":
            result = run_restore(args)
            code = 0 if result.get("ok") else 1
        elif args.command == "rollback":
            result = run_rollback(args)
            code = 0 if result.get("ok") else 1
        else:  # pragma: no cover
            raise RuntimeError("unknown command: %s" % args.command)
    except Exception as exc:  # noqa: BLE001
        err = {"command": args.command, "ok": False, "error": "%s: %s" % (type(exc).__name__, exc)}
        print("ERROR: " + err["error"], file=sys.stderr, flush=True)
        emit(err)
        return 1
    emit(result)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
