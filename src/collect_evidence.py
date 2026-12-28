"""Collect sanitized runtime evidence into the repository evidence/ directory.

Runtime artifacts (preflight reports, validation reports, verification reports,
logs, backup manifests, M0x JSON reports) live under the runtime home outside the
repository.  This script copies the whitelisted, non-secret artifacts into
<repo>/evidence/ and redacts host paths and secret values so the report package
never contains credentials, backups, dumps or host-specific absolute paths.

Usage:
  python src/collect_evidence.py --run-id review01
  python src/collect_evidence.py --run-id review01 --restore-run restore01
  python src/collect_evidence.py --sanitize-only
  python src/collect_evidence.py --list
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sys
from pathlib import Path

from . import config

TEXT_SUFFIXES = {".json", ".md", ".txt", ".log", ".csv", ".ini", ".sql", ".yaml", ".yml"}
HOME_TOKEN = "<SERVICE_OPS_HOME>"
REPO_TOKEN = "<REPO_ROOT>"
USER_TOKEN = "<USERPROFILE>"

# (glob relative to runtime home, destination template relative to repo evidence/)
COPY_RULES = [
    ("evidence/preflight.json", "M01/preflight.json"),
    ("evidence/preflight-*.txt", "M01/preflight.txt"),
    ("instances/{run}/instance.json", "M01/instance-{run}.json"),
    ("instances/{run}/logs/runtime.log", "M01/runtime-log-{run}.txt"),
    ("instances/{run}/metabase/env.json", "M01/metabase-env-{run}.json"),
    ("instances/{run}/mysql/my.ini", "M01/my-{run}.ini"),
    ("logs/lead-start-{run}.log", "M01/start-{run}.log"),
    ("logs/lead-start-{run}b.log", "M01/restart-{run}.log"),
    ("logs/lead-restart-{run}-2.log", "M01/restart-{run}.log"),
    ("logs/setup-metabase-{run}.json", "M08/setup-metabase.json"),
    ("evidence/setup-metabase-{run}.log", "M08/setup-metabase.log"),
    ("logs/verify-permissions-{run}.json", "M08/verify-permissions.json"),
    ("evidence/verify-permissions-{run}.log", "M08/verify-permissions.txt"),
    ("logs/verify-metabase-access-{run}.json", "M08/verify-metabase-access.json"),
    ("logs/import-{run}-*.json", "M02/import-*.json"),
    ("evidence/validate-{run}-*.json", "M02/validate-*.json"),
    ("evidence/verify-metabase-{run}.json", "M02/verify-metabase-big.json"),
    ("evidence/qa/fixture-matrix.json", "qa/fixture-matrix.json"),
    ("evidence/m01-*.json", "M01/*"),
    ("evidence/m02-*.json", "M02/*"),
    ("evidence/m03-*.json", "M03/*"),
    ("evidence/m03-*.log", "M03/*"),
    ("evidence/m04-*.json", "M04/*"),
    ("evidence/m05-*.json", "M05/*"),
    ("evidence/m06-*.json", "M06/*"),
    ("evidence/m06-*.log", "M06/*"),
    ("evidence/m07-*.json", "M07/*"),
    ("evidence/m07-*.log", "M07/*"),
    ("evidence/m07-extra/*", "M07/*"),
    ("evidence/m10-*.json", "M10/*"),
    ("evidence/m10-*.log", "M10/*"),
    ("evidence/backup-{run}-*.json", "M10/backup-*.json"),
    ("evidence/restore-{restore}.json", "M10/restore-{restore}.json"),
    ("evidence/rebind-{restore}.json", "M10/restore-{restore}-rebind.json"),
    ("evidence/verify-metabase-{restore}.json", "M10/restore-{restore}-verify-metabase.json"),
    ("evidence/validate-{restore}-big.json", "M10/restore-{restore}-validate-big.json"),
    ("logs/verify-permissions-{restore}.json", "M10/restore-{restore}-verify-permissions.json"),
    ("logs/verify-metabase-access-{restore}.json", "M10/restore-{restore}-verify-metabase-access.json"),
    ("logs/lead-restore-{restore}.log", "M10/restore-{restore}-run.log"),
    ("backups/{run}/*/manifest.json", "M10/backup-manifest.json"),
    ("backups/{run}/*/grants/*.sql", "M10/backup-grants-*.sql"),
    ("backups/{run}/*/grants/*.txt", "M10/backup-grants-*.txt"),
]


def _json_variants(p: Path) -> list[str]:
    """Render a path in the escaping levels seen in copied artifacts: plain,
    POSIX, JSON-escaped (2 backslashes), JSON-in-JSON / double-escaped
    (4 backslashes) and POSIX-with-escaped-slashes (DEF-04)."""
    raw = str(p)
    posix = p.as_posix()
    out = [
        raw,
        posix,
        raw.replace("\\", "\\\\"),
        raw.replace("\\", "\\\\\\\\"),
        posix.replace("/", "\\\\"),
    ]
    return [x for x in dict.fromkeys(out) if x]


# Generic fallback for any Windows user-profile prefix (C:\Users\<name>, also
# JSON-escaped with 2 or 4 backslashes, or forward slashes).  The username is
# replaced by <USERPROFILE> even when the exact profile of the current host is
# not known (e.g. paths copied from another machine or nested JSON strings).
_SEP = r"(?:\\{1,4}|/)+"
_USER_PATH_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9])[A-Za-z]:" + _SEP + r"Users" + _SEP + r"[^\\/\s\"'<>|,;:]+"
)


def secret_values(home: Path) -> list[str]:
    """Collect actual secret values (passwords/keys) so they can be redacted."""
    vals: list[str] = []
    secrets = home / "secrets"
    cred = config.read_json(secrets / "credentials.json", {}) or {}
    for key in (
        "mysql_root_localhost",
        "mysql_root",
        "ops_migrate",
        "ops_view_owner",
        "ops_loader",
        "bi_reader",
        "mb_runtime",
        "metabase_encryption_key",
    ):
        v = cred.get(key)
        if isinstance(v, str) and len(v) >= 6:
            vals.append(v)
    admin = config.read_json(secrets / "metabase_admin.json", {}) or {}
    if isinstance(admin.get("password"), str):
        vals.append(admin["password"])
    users = config.read_json(secrets / "metabase_users.json", {}) or {}
    for u in (users.get("users") or users).values() if isinstance(users, dict) else []:
        if isinstance(u, dict) and isinstance(u.get("password"), str):
            vals.append(u["password"])
    return sorted({v for v in vals if len(v) >= 6}, key=len, reverse=True)


_SECRET_FIELD_RE = re.compile(
    r'("(?:password|passwd|secret|encryption_key|encryption_secret_key|token)"\s*:\s*)"(?:[^"\\]|\\.)*"',
    re.IGNORECASE,
)
_ENV_SECRET_RE = re.compile(
    r"((?:MB_DB_PASS|MB_ENCRYPTION_SECRET_KEY|MYSQL_PWD|password)\s*[=:]\s*)([^\s;,\"']+)",
    re.IGNORECASE,
)


def redact_text(text: str, home: Path, repo: Path, secrets: list[str]) -> tuple[str, dict]:
    stats = {"paths": 0, "secrets": 0, "fields": 0}
    out = text
    user_profile = home.parent
    for p, token in ((home, HOME_TOKEN), (repo, REPO_TOKEN), (user_profile, USER_TOKEN)):
        for v in _json_variants(p):
            if v and v in out:
                stats["paths"] += out.count(v)
                out = out.replace(v, token)
    def _userpath(m):
        stats["paths"] += 1
        return USER_TOKEN
    out = _USER_PATH_RE.sub(_userpath, out)
    for s in secrets:
        if s in out:
            stats["secrets"] += out.count(s)
            out = out.replace(s, "<REDACTED>")
    def _field(m):
        stats["fields"] += 1
        return m.group(1) + '"<REDACTED>"'
    out = _SECRET_FIELD_RE.sub(_field, out)
    def _env(m):
        stats["secrets"] += 1
        return m.group(1) + "<REDACTED>"
    out = _ENV_SECRET_RE.sub(_env, out)
    return out, stats


def sanitize_file(path: Path, home: Path, repo: Path, secrets: list[str]) -> dict:
    if path.suffix.lower() not in TEXT_SUFFIXES:
        return {"skipped": True}
    raw = path.read_bytes()
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        text = raw.decode("utf-8", errors="replace")
    cleaned, stats = redact_text(text, home, repo, secrets)
    if cleaned != text:
        path.write_bytes(cleaned.encode("utf-8"))
    return {"skipped": False, **stats}


def expand_sources(home: Path, run: str, restore_run: str | None) -> list[tuple[Path, str]]:
    jobs: list[tuple[Path, str]] = []
    for pattern, dest in COPY_RULES:
        pat = pattern.format(run=run, restore=restore_run or run)
        dpat = dest.format(run=run, restore=restore_run or run)
        files = sorted(home.glob(pat))
        if not files:
            continue
        if "*" in Path(dpat).name:
            # destination carries a wildcard placeholder: derive the file name from each source
            # (strip the "-<run>-" marker when present, e.g. import-review01-<ts>.json -> import-<ts>.json).
            marker = "-" + run + "-"
            prefix_dest, suffix_dest = dpat.split("*", 1)
            for f in files:
                tail = f.name.split(marker, 1)[1] if marker in f.name else f.name
                if suffix_dest and not tail.endswith(suffix_dest):
                    tail = tail + suffix_dest
                jobs.append((f, prefix_dest + tail))
        elif len(files) == 1:
            jobs.append((files[0], dpat))
        else:
            # fixed destination, several matches: keep the latest (e.g. import-{run}-*.json)
            jobs.append((files[-1], dpat))
    return jobs


def collect(args) -> int:
    home = config.home_root()
    repo = config.REPO_ROOT
    ev = config.repo_path("evidence")
    secrets = secret_values(home)
    jobs = expand_sources(home, args.run_id, args.restore_run)
    if args.list:
        for src, dest in jobs:
            print(f"{src} -> evidence/{dest}")
        return 0
    copied = []
    if not args.sanitize_only:
        for src, dest in jobs:
            target = ev / dest
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, target)
            copied.append((str(src), str(target), target.stat().st_size))
            print(f"[copy] {src} -> evidence/{dest} ({target.stat().st_size} bytes)")
    # sanitize everything under evidence/ (including browser/perf agent outputs)
    scanned = 0
    changed = 0
    totals = {"paths": 0, "secrets": 0, "fields": 0}
    files = []
    for path in sorted(ev.rglob("*")):
        if not path.is_file() or path.suffix.lower() not in TEXT_SUFFIXES:
            continue
        scanned += 1
        stats = sanitize_file(path, home, repo, secrets)
        if not stats.get("skipped"):
            for k in totals:
                totals[k] += stats.get(k, 0)
            if stats.get("paths") or stats.get("secrets") or stats.get("fields"):
                changed += 1
                print(f"[sanitize] evidence/{path.relative_to(ev).as_posix()}: {stats}")
        if path == ev / "INDEX.json":
            continue  # the index cannot hash itself; SHA256SUMS.txt covers INDEX.json
        files.append({
            "path": "evidence/" + path.relative_to(ev).as_posix(),
            "bytes": path.stat().st_size,
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        })
    index = {
        "generated_at_utc": __import__("datetime").datetime.now(__import__("datetime").timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "run_id": args.run_id,
        "restore_run": args.restore_run,
        "copied_this_run": [
            {"source": "<SERVICE_OPS_HOME>/" + Path(s).relative_to(home).as_posix(), "dest": "evidence/" + Path(t).relative_to(ev).as_posix(), "bytes": n}
            for s, t, n in copied
        ],
        "sanitized_files": scanned,
        "sanitized_changed": changed,
        "redactions": totals,
        "files": files,
    }
    config.write_json(ev / "INDEX.json", index)
    print(f"[done] copied={len(copied)} scanned={scanned} changed={changed} redactions={totals}")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Collect and sanitize runtime evidence into the repository")
    ap.add_argument("--run-id", default="review01")
    ap.add_argument("--restore-run", default=None)
    ap.add_argument("--sanitize-only", action="store_true")
    ap.add_argument("--list", action="store_true")
    args = ap.parse_args(argv)
    if args.list:
        args.sanitize_only = True
    return collect(args)


if __name__ == "__main__":
    sys.exit(main())
