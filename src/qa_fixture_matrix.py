"""QA matrix: exercise every fixture / scenario against a dedicated dev instance.

Resets ops_dw (root DROP/CREATE DATABASE), re-applies migrations/views through
ops_migrate, then runs load.py + validate.py for each fixture group and records
the outcome in evidence/qa/fixture-matrix.json.  Never run this on a review
instance whose data must be preserved; it is destructive by design.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import subprocess
import sys
from pathlib import Path

_SRC_DIR = Path(__file__).resolve().parent
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))
import config
import db

REPO = config.repo_path()

GROUPS = [
    {"name": "golden", "steps": [("load", "golden"), ("validate", "golden")]},
    {"name": "golden_late", "steps": [("load", "golden"), ("load", "late"), ("validate", "late")]},
    {"name": "duplicate_reimport", "steps": [("load", "golden"), ("load", "golden"), ("validate", "golden")]},
    {"name": "pending_only", "steps": [("load", "scenarios/pending_only"), ("validate", "pending_only")]},
    {"name": "boundary", "steps": [("load", "scenarios/boundary"), ("validate", "boundary")]},
    {"name": "custom_week", "steps": [("load", "scenarios/custom_week"), ("validate", "custom_week")]},
    {"name": "conflict_after_golden", "steps": [("load", "golden"), ("load", "scenarios/conflict"), ("validate", "conflict")]},
    {"name": "conflict_standalone", "steps": [("load", "scenarios/conflict"), ("assert_no_publish", "")]},
    {"name": "bad_mixed_empty", "steps": [("load", "scenarios/bad_mixed"), ("validate", "bad_mixed")]},
    {"name": "pending", "steps": [("load", "pending"), ("validate", "pending")]},
    {"name": "edge", "steps": [("load", "edge"), ("validate", "edge")]},
    {"name": "big_standalone", "steps": [("load", "big"), ("validate", "big")]},
    {"name": "golden_late_big", "steps": [("load", "golden"), ("load", "late"), ("load", "big"), ("validate", "big")]},
]


def reset_ops_dw(port: int) -> None:
    conn = db.connect("root", None, port=port, autocommit=True)
    try:
        with conn.cursor() as cur:
            cur.execute("DROP DATABASE IF EXISTS ops_dw")
            cur.execute("CREATE DATABASE ops_dw CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci")
    finally:
        conn.close()


def run_step(args: list[str]) -> tuple[int, str, str]:
    env = dict(os.environ)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    proc = subprocess.run([sys.executable, *args], cwd=str(REPO), capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=1800, env=env)
    return proc.returncode, proc.stdout, proc.stderr


def last_json(stdout: str):
    text = stdout.strip()
    starts = [i for i, ch in enumerate(text) if ch == "{"]
    marker_keys = ("outcome", "passed", "total", "ok", "groups_total")
    fallback = None
    decoder = json.JSONDecoder()
    for i in reversed(starts):
        try:
            val = decoder.raw_decode(text[i:])[0]
        except Exception:  # noqa: BLE001
            continue
        if fallback is None:
            fallback = val
        if isinstance(val, dict) and any(k in val for k in marker_keys):
            return val
    return fallback


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--run-id", required=True)
    ap.add_argument("--port", type=int, default=None)
    ap.add_argument("--only", default=None, help="comma separated group names")
    ap.add_argument("--out", default=str(REPO / "evidence" / "qa" / "fixture-matrix.json"))
    args = ap.parse_args(argv)
    run_id = config.validate_run_id(args.run_id)
    settings = db.settings(config.home_root())
    port = int(args.port or settings["default_db_port"])
    only = set(args.only.split(",")) if args.only else None
    results = []
    failed = 0
    for g in GROUPS:
        if only and g["name"] not in only:
            continue
        entry = {"group": g["name"], "ok": True, "steps": []}
        print(f"=== {g['name']} ===", flush=True)
        reset_ops_dw(port)
        rc, out, err = run_step(["-m", "src.migrate", "apply", "--port", str(port)])
        if rc != 0:
            entry["ok"] = False
            entry["steps"].append({"cmd": "migrate", "rc": rc, "stdout": out[-2000:], "stderr": err[-2000:]})
            results.append(entry)
            failed += 1
            print(err[-800:], flush=True)
            continue
        for cmd, target in g["steps"]:
            if cmd == "load":
                if target.startswith("scenarios/"):
                    file_arg = str(REPO / "fixtures" / target / "events.csv")
                    argv2 = ["-m", "src.load", "--run-id", run_id, "--file", file_arg, "--port", str(port)]
                else:
                    argv2 = ["-m", "src.load", "--run-id", run_id, "--fixture", target, "--port", str(port)]
                rc, out, err = run_step(argv2)
                rep = last_json(out) or {}
                ok = rc == 0 and rep.get("outcome") in ("committed", "duplicate", "rejected")
                step = {"cmd": "load", "fixture": target, "rc": rc, "outcome": rep.get("outcome"),
                        "status": rep.get("status"), "input_rows": rep.get("input_rows"),
                        "new_rows": rep.get("new_rows"), "duplicate_rows": rep.get("duplicate_rows"),
                        "rejected_rows": rep.get("rejected_rows"), "blocked_rows": rep.get("blocked_rows"),
                        "after_version": rep.get("after_version"), "elapsed_ms": rep.get("elapsed_ms"),
                        "ok": ok}
                if rep.get("reject_rows"):
                    step["reject_rows"] = rep["reject_rows"][:30]
                if not ok:
                    step["stderr"] = err[-1500:]
                    entry["ok"] = False
                entry["steps"].append(step)
                print(f"  load {target}: {rep.get('outcome')} new={rep.get('new_rows')} dup={rep.get('duplicate_rows')} "
                      f"rej={rep.get('rejected_rows')} blk={rep.get('blocked_rows')} v={rep.get('after_version')}", flush=True)
            elif cmd == "validate":
                rc, out, err = run_step(["-m", "src.validate", "--run-id", run_id, "--port", str(port), "--fixture", target])
                rep = last_json(out) or {}
                ok = rc == 0 and bool(rep.get("passed"))
                step = {"cmd": "validate", "fixture": target, "rc": rc, "total": rep.get("total"),
                        "failures": rep.get("failures"), "warnings": rep.get("warnings"), "ok": ok}
                if not ok:
                    lines = [ln.strip() for ln in out.splitlines() if ln.strip().startswith("[FAIL]") or ln.strip().startswith("[WARN]")]
                    step["failures_preview"] = lines[:25]
                    step["stderr"] = err[-1000:]
                    entry["ok"] = False
                entry["steps"].append(step)
                print(f"  validate {target}: total={rep.get('total')} failures={rep.get('failures')} warnings={rep.get('warnings')} passed={rep.get('passed')}", flush=True)
            elif cmd == "assert_no_publish":
                pymysql, _ = db._import_pymysql()
                conn = db.connect("root", None, port=port, autocommit=True)
                raw_cur = conn.cursor(pymysql.cursors.Cursor)
                try:
                    raw_cur.execute("SELECT COUNT(*) FROM ops_dw.snapshot_version")
                    vers = int(raw_cur.fetchone()[0])
                    raw_cur.execute("SELECT COUNT(*) FROM ops_dw.ticket_event")
                    evs = int(raw_cur.fetchone()[0])
                    raw_cur.execute("SELECT COUNT(*) FROM ops_report.v_published_status")
                    prow = int(raw_cur.fetchone()[0])
                finally:
                    raw_cur.close()
                    conn.close()
                ok = vers == 0 and evs == 0 and prow == 0
                entry["steps"].append({"cmd": cmd, "snapshot_versions": vers, "ticket_events": evs,
                                       "published_pointer_rows": prow, "ok": ok})
                if not ok:
                    entry["ok"] = False
                print(f"  assert_no_publish: versions={vers} events={evs} pointer={prow} ok={ok}", flush=True)
        results.append(entry)
        if not entry["ok"]:
            failed += 1
    report = {"run_id": run_id, "db_port": port, "checked_at_utc": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
              "groups_total": len(results), "groups_failed": failed, "passed": failed == 0, "results": results}
    outp = Path(args.out)
    outp.parent.mkdir(parents=True, exist_ok=True)
    outp.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"groups_total": len(results), "groups_failed": failed, "passed": failed == 0, "report": str(outp)}))
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
