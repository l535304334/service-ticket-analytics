"""M03 / M06 live evidence on an existing instance: duplicate re-import, renamed copy,
conflict rejection and mixed bad batch rejection, all without moving the published pointer.

Usage: python -m src.qa_m03_m06 --run-id review01 [--port 13326] [--out <path>]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from . import config, db


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def run_load(args: list[str], report: Path) -> dict:
    cmd = [sys.executable, '-m', 'src.load'] + args + ['--report', str(report)]
    env = dict(os.environ)
    env.setdefault('PYTHONUTF8', '1')
    env.setdefault('PYTHONIOENCODING', 'utf-8')
    proc = subprocess.run(cmd, cwd=str(config.REPO_ROOT), env=env, capture_output=True, text=True, encoding='utf-8', errors='replace')
    data = None
    if report.exists():
        try:
            data = json.loads(report.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            data = None
    return {'returncode': proc.returncode, 'report': str(report), 'json': data, 'stderr_tail': (proc.stderr or '')[-400:]}


def db_state(port: int) -> dict:
    conn = db.connect('loader', 'ops_dw', port=port)
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT snapshot_version, data_cutoff_utc, event_count, ticket_count, week_count, status FROM snapshot_version ORDER BY snapshot_version")
            versions = [dict(r) for r in cur.fetchall()]
            cur.execute('SELECT snapshot_version FROM published_snapshot WHERE singleton_id = 1')
            row = cur.fetchone()
            pointer = int(row['snapshot_version']) if row else None
            cur.execute('SELECT batch_id, fixture_name, file_name, status, input_rows, new_rows, duplicate_rows, rejected_rows, blocked_rows, before_version, after_version, error_code FROM import_batch ORDER BY batch_id')
            batches = [dict(r) for r in cur.fetchall()]
            cur.execute('SELECT log_id, snapshot_version, action, from_version, to_version, actor, reason, batch_id FROM snapshot_log ORDER BY log_id')
            log = [dict(r) for r in cur.fetchall()]
            cur.execute('SELECT COUNT(*) AS n FROM ticket_event')
            events = int(cur.fetchone()['n'])
            cur.execute('SELECT COUNT(*) AS n FROM weekly_ticket')
            wt = int(cur.fetchone()['n'])
            cur.execute("SELECT COUNT(*) AS n FROM reject_row WHERE error_code <> 'BATCH_REJECTED'")
            reject_detail = int(cur.fetchone()['n'])
    finally:
        conn.close()
    return {'pointer': pointer, 'versions': versions, 'batches': batches, 'snapshot_log': log, 'ticket_event_rows': events, 'weekly_ticket_rows': wt, 'reject_detail_rows': reject_detail}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--run-id', required=True)
    ap.add_argument('--port', type=int, default=0)
    ap.add_argument('--out', default='')
    args = ap.parse_args()
    home = config.home_root()
    port = args.port
    if not port:
        inst = json.loads((config.instance_dir(args.run_id) / 'instance.json').read_text(encoding='utf-8'))
        port = int(inst.get('db_port') or 13326)
    ev_dir = home / 'evidence' / 'csv'
    ev_dir.mkdir(parents=True, exist_ok=True)
    out = Path(args.out) if args.out else home / 'evidence' / 'm03-m06.json'
    out.parent.mkdir(parents=True, exist_ok=True)

    steps = []
    baseline = db_state(port)
    steps.append({'step': 'baseline', 'state': baseline})

    # M03-1: exact duplicate of golden (already in history)
    r1 = run_load(['--run-id', args.run_id, '--fixture', 'golden', '--port', str(port), '--actor', 'qa_m03'], home / 'evidence' / 'm03-duplicate-golden.json')
    steps.append({'step': 'M03-1 duplicate golden', 'result': r1, 'state': db_state(port)})

    # M03-2: renamed copy of golden under a different file name / directory
    src_csv = config.fixture_dir('golden') / 'events.csv'
    renamed = ev_dir / 'golden-renamed-copy.csv'
    shutil.copyfile(src_csv, renamed)
    r2 = run_load(['--run-id', args.run_id, '--fixture', 'golden', '--file', str(renamed), '--port', str(port), '--actor', 'qa_m03'], home / 'evidence' / 'm03-renamed-golden.json')
    steps.append({'step': 'M03-2 renamed copy of golden', 'renamed_csv': str(renamed), 'renamed_sha256': hashlib.sha256(renamed.read_bytes()).hexdigest(), 'result': r2, 'state': db_state(port)})

    # M03-3: conflict scenario (same keys, different content + legal new ticket G)
    r3 = run_load(['--run-id', args.run_id, '--fixture', 'conflict', '--port', str(port), '--actor', 'qa_m03'], home / 'evidence' / 'm03-conflict-rejected.json')
    steps.append({'step': 'M03-3 conflict rejected', 'result': r3, 'state': db_state(port)})

    # M06: bad_mixed rejected as a whole
    r4 = run_load(['--run-id', args.run_id, '--fixture', 'bad_mixed', '--port', str(port), '--actor', 'qa_m06'], home / 'evidence' / 'm06-bad-mixed-rejected.json')
    steps.append({'step': 'M06 bad_mixed rejected', 'result': r4, 'state': db_state(port)})

    # reject rows detail for last two batches
    conn = db.connect('loader', 'ops_dw', port=port)
    rejects = {}
    try:
        with conn.cursor() as cur:
            for label, res in (('conflict', r3), ('bad_mixed', r4)):
                j = res.get('json') or {}
                bid = j.get('batch_id')
                if bid is None:
                    continue
                cur.execute('SELECT row_no, error_code, field_name, message FROM reject_row WHERE batch_id = %s ORDER BY row_no, reject_id', (bid,))
                rejects[label] = {'batch_id': bid, 'rows': [dict(r) for r in cur.fetchall()]}
                cur.execute('SELECT row_no, error_code, parse_status FROM raw_event WHERE batch_id = %s ORDER BY row_no', (bid,))
                rejects[label]['raw'] = [dict(r) for r in cur.fetchall()]
    finally:
        conn.close()

    final = db_state(port)
    summary = {
        'run_id': args.run_id,
        'db_port': port,
        'generated_at_utc': now_iso(),
        'baseline_pointer': baseline['pointer'],
        'final_pointer': final['pointer'],
        'pointer_unchanged': baseline['pointer'] == final['pointer'],
        'final_ticket_event_rows': final['ticket_event_rows'],
        'final_weekly_ticket_rows': final['weekly_ticket_rows'],
        'final_snapshot_log_count': len(final['snapshot_log']),
        'checks': {
            'duplicate_golden_outcome': (r1.get('json') or {}).get('outcome'),
            'duplicate_golden_rc': r1['returncode'],
            'renamed_outcome': (r2.get('json') or {}).get('outcome'),
            'renamed_rc': r2['returncode'],
            'conflict_outcome': (r3.get('json') or {}).get('outcome'),
            'conflict_rc': r3['returncode'],
            'bad_mixed_outcome': (r4.get('json') or {}).get('outcome'),
            'bad_mixed_rc': r4['returncode'],
        },
        'rejects': rejects,
        'steps': steps,
    }
    ok = (
        summary['pointer_unchanged']
        and summary['checks']['duplicate_golden_outcome'] == 'duplicate' and summary['checks']['duplicate_golden_rc'] == 0
        and summary['checks']['renamed_outcome'] == 'duplicate' and summary['checks']['renamed_rc'] == 0
        and summary['checks']['conflict_outcome'] == 'rejected' and summary['checks']['conflict_rc'] == 0
        and summary['checks']['bad_mixed_outcome'] == 'rejected' and summary['checks']['bad_mixed_rc'] == 0
    )
    summary['ok'] = ok
    out.write_text(json.dumps(summary, ensure_ascii=False, indent=2, default=str), encoding='utf-8')
    print(json.dumps({k: summary[k] for k in ('ok', 'run_id', 'db_port', 'baseline_pointer', 'final_pointer', 'pointer_unchanged', 'final_ticket_event_rows', 'final_weekly_ticket_rows', 'final_snapshot_log_count', 'checks')}, ensure_ascii=False, indent=2))
    return 0 if ok else 1


if __name__ == '__main__':
    raise SystemExit(main())
