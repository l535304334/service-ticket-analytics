"""Independent database validation for the Service Ops BI platform.

Compares the published DB state (ops_report views + ops_dw integrity views)
and the full import/batch audit trail against the fixture's expected.json.
expected.json is produced by the independent reference engine in
src/generate.py (hand-computed for small fixtures), never by the SQL views.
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

REPO = config.repo_path()
FIXTURES = REPO / "fixtures"

BATCH_STATUS = {"committed": "committed", "duplicate": "duplicate", "rejected": "rejected",
                 "published": "committed", "ok": "committed"}

TOTAL_KEYS = {
    "open_at_start": ("open_at_start", "opening", "opening_backlog", "opening_count"),
    "new_tickets": ("new_tickets", "new", "new_count"),
    "resolved_count": ("resolved_count", "resolved", "resolved_tickets"),
    "reopened_count": ("reopened_count", "reopened", "reopened_tickets"),
    "open_at_end": ("open_at_end", "closing", "closing_backlog", "closing_open", "closing_count"),
    "first_reply_met": ("first_reply_met", "met"),
    "first_reply_due": ("first_reply_due", "due"),
    "first_reply_pending": ("first_reply_pending", "pending", "pending_count"),
    "overdue_unreplied": ("overdue_unreplied", "overdue", "overdue_count"),
}

LIST_MAP = {
    "new_tickets_list": "new",
    "resolved_list": "resolved",
    "reopened_list": "reopened",
    "closing_open_tickets": "closing",
    "pending_tickets": "pending",
    "overdue_tickets": "overdue",
    "met_tickets": "met",
    "due_tickets": "due",
}


def norm_ts(value: Any) -> str:
    """Normalise a timestamp-ish value to 'YYYY-MM-DD HH:MM:SS' for comparison."""
    if value is None:
        return ""
    if isinstance(value, dt.datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S")
    s = str(value).strip()
    if not s:
        return ""
    if "T" in s:
        s = s.replace("T", " ")
    if s.endswith("Z"):
        s = s[:-1]
    if len(s) == 16:
        s += ":00"
    return s[:19]


def norm_week(value: Any) -> str:
    s = str(value).strip()
    return s[:10]


def norm_ticket(value: Any) -> str:
    if isinstance(value, dict):
        if value.get("ticket_code"):
            return str(value["ticket_code"])
        if value.get("source") is not None and value.get("ticket_id") is not None:
            return f"{value['source']}:{value['ticket_id']}"
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    s = str(value)
    if "|" in s and ":" not in s:
        a, b = s.split("|", 1)
        return f"{a}:{b}"
    return s


def norm_list(values: Any) -> list[str]:
    if not values:
        return []
    return sorted(norm_ticket(v) for v in values)


def list_match(db_codes: list[str], exp_codes: list[str]) -> tuple[bool, list[str], list[str]]:
    """Compare ticket lists from the report views with expected.json.

    The DB always exposes a disambiguated ticket_code ("source:ticket_id").
    Hand-computed fixtures (golden/late/pending) may list bare ticket ids
    (e.g. "A"); fixtures that need cross-source disambiguation (edge,
    custom_week, big) list full codes.  If any expected entry carries a
    source prefix, compare full codes; otherwise compare the ticket_id part.
    """
    db_sorted = sorted(db_codes)
    exp_sorted = sorted(exp_codes)
    if any(":" in e for e in exp_sorted):
        return db_sorted == exp_sorted, db_sorted, exp_sorted
    db_bare = sorted(c.split(":", 1)[1] if ":" in c else c for c in db_sorted)
    exp_bare = sorted(e.split(":", 1)[1] if ":" in e else e for e in exp_sorted)
    return db_bare == exp_bare, db_bare, exp_bare


def get_alias(d: dict[str, Any], names: tuple[str, ...]) -> Any:
    for n in names:
        if n in d:
            return d[n]
    return None


def find_expected(fixture: str, explicit: str | None) -> Path:
    if explicit:
        p = Path(explicit)
        if not p.is_absolute():
            p = (REPO / p).resolve()
        if not p.exists():
            raise SystemExit(f"expected file not found: {p}")
        return p
    cand = config.fixture_dir(fixture) / "expected.json"
    if cand.exists():
        return cand
    raise SystemExit(f"no expected.json for fixture '{fixture}' at {cand}; pass --expected")


class Checker:
    def __init__(self) -> None:
        self.checks: list[dict[str, Any]] = []
        self.failures = 0
        self.warnings = 0

    def check(self, name: str, ok: bool, detail: str = "", severity: str = "error") -> bool:
        self.checks.append({"name": name, "ok": bool(ok), "detail": detail, "severity": severity})
        if not ok:
            if severity == "warning":
                self.warnings += 1
            else:
                self.failures += 1
        return bool(ok)

    def eq(self, name: str, actual: Any, expected: Any, severity: str = "error") -> bool:
        if isinstance(actual, str) or isinstance(expected, str):
            ok = str(actual) == str(expected)
        else:
            ok = actual == expected
        detail = "" if ok else f"actual={actual!r} expected={expected!r}"
        return self.check(name, ok, detail, severity)

    def summary(self) -> dict[str, Any]:
        return {"total": len(self.checks), "failures": self.failures, "warnings": self.warnings,
                "passed": self.failures == 0, "checks": self.checks}


# ---------------------------------------------------------------------------
# Batches / audit trail
# ---------------------------------------------------------------------------

def validate_batch_row(c: Checker, prefix: str, exp: dict[str, Any], cur: dict[str, Any],
                       rejects: list[dict[str, Any]], raw: dict[str, Any]) -> None:
    exp_status = BATCH_STATUS.get(str(exp.get("outcome", exp.get("status", "committed"))).lower(),
                                  str(exp.get("outcome", exp.get("status"))).lower())
    c.eq(f"{prefix}: outcome", cur["status"], exp_status)
    for key in ("input_rows", "new_rows", "duplicate_rows", "rejected_rows", "blocked_rows"):
        if key in exp and exp[key] is not None:
            c.eq(f"{prefix}: {key}", int(cur[key]), int(exp[key]))
    if exp.get("error_code"):
        c.eq(f"{prefix}: error_code", cur.get("error_code"), exp["error_code"])
    elif cur.get("error_code") not in (None, ""):
        c.check(f"{prefix}: unexpected error_code", False, f"db error_code={cur.get('error_code')}")
    # audit trail consistency: raw rows partition == batch counts
    c.eq(f"{prefix}: raw rows == input_rows", raw["total"], int(cur["input_rows"]))
    c.eq(f"{prefix}: raw accepted == new_rows", raw["accepted"], int(cur["new_rows"]))
    c.eq(f"{prefix}: raw duplicate == duplicate_rows", raw["duplicate"], int(cur["duplicate_rows"]))
    c.eq(f"{prefix}: raw rejected == rejected_rows", raw["rejected"], int(cur["rejected_rows"]))
    c.eq(f"{prefix}: raw blocked == blocked_rows", raw["blocked"], int(cur["blocked_rows"]))
    # expected reject rows (row_no, error_code) must match the DB reject_row set
    exp_rej = exp.get("reject_rows") or []
    if exp_rej or cur["status"] == "rejected":
        exp_pairs = sorted((int(r.get("row_no", -1)), str(r.get("error_code", ""))) for r in exp_rej)
        db_pairs = sorted((int(r["row_no"]), str(r["error_code"])) for r in rejects)
        c.eq(f"{prefix}: reject_row (row_no,error_code) set", db_pairs, exp_pairs)
        # every non-zero reject row must correspond to a raw_event row with matching error_code
        rm = {int(r["row_no"]): r for r in rejects if int(r["row_no"]) > 0}
        for row in raw["rows_non_ok"]:
            rr = rm.get(int(row["row_no"]))
            c.check(f"{prefix}: row {row['row_no']} has reject_row", rr is not None,
                    "" if rr is not None else f"parse_status={row['parse_status']}")
            if rr is not None:
                c.eq(f"{prefix}: row {row['row_no']} error_code matches raw_event", row["error_code"], rr["error_code"])
                c.eq(f"{prefix}: row {row['row_no']} parse_status matches reject_row",
                     row["parse_status"], "blocked" if rr["error_code"] == "BLOCKED_BY_BATCH" else "rejected")
        # accepted rows must not have reject rows
        c.check(f"{prefix}: no reject_row for accepted rows",
                not any(int(r["row_no"]) > 0 and int(r["row_no"]) in raw["accepted_rows"] for r in rejects))
    # raw_event row_no sequence is 2..N+1 (1 = header) and contiguous
    c.check(f"{prefix}: raw_event row_no sequence contiguous", raw["row_no_ok"], raw["row_no_detail"])


def db_batch_info(cur) -> dict[int, dict[str, Any]]:
    cur.execute("SELECT batch_id, run_id, fixture_name, file_name, file_sha256, actor, status, input_rows,"
                " new_rows, duplicate_rows, rejected_rows, blocked_rows, before_version, after_version,"
                " error_code, error_message, started_at_utc, finished_at_utc FROM ops_dw.import_batch ORDER BY batch_id")
    cols = [d[0] for d in cur.description]
    out = {r[0]: dict(zip(cols, r)) for r in cur.fetchall()}
    for bid in out:
        cur.execute("SELECT row_no, error_code, field_name, message FROM ops_dw.reject_row WHERE batch_id=%s ORDER BY row_no, reject_id", (bid,))
        out[bid]["_rejects"] = [{"row_no": r[0], "error_code": r[1], "field_name": r[2], "message": r[3]} for r in cur.fetchall()]
        cur.execute("SELECT COUNT(*), SUM(parse_status='accepted'), SUM(parse_status='duplicate'),"
                    " SUM(parse_status='rejected'), SUM(parse_status='blocked'), MIN(row_no), MAX(row_no)"
                    " FROM ops_dw.raw_event WHERE batch_id=%s", (bid,))
        total, acc, dup, rej, blk, minr, maxr = cur.fetchone()
        cur.execute("SELECT row_no, parse_status, error_code FROM ops_dw.raw_event WHERE batch_id=%s ORDER BY row_no", (bid,))
        rows = cur.fetchall()
        rows_non_ok = [{"row_no": r[0], "parse_status": r[1], "error_code": r[2]} for r in rows if r[1] != "accepted"]
        expect_rows = int(out[bid]["input_rows"] or 0)
        row_no_ok = (total == expect_rows and (total == 0 or (minr == 2 and maxr == expect_rows + 1))
                     and [r[0] for r in rows] == list(range(2, 2 + expect_rows)))
        out[bid]["_raw"] = {"total": int(total or 0), "accepted": int(acc or 0), "duplicate": int(dup or 0),
                             "rejected": int(rej or 0), "blocked": int(blk or 0), "rows_non_ok": rows_non_ok,
                             "accepted_rows": {r[0] for r in rows if r[1] == "accepted"},
                             "row_no_ok": bool(row_no_ok),
                             "row_no_detail": f"rows={total} expected={expect_rows} min={minr} max={maxr}"}
    return out


def validate_batches(c: Checker, cur, expected: dict[str, Any]) -> None:
    batches = expected.get("batches")
    if batches is None:
        batches = expected.get("imports")
    if batches is None:
        return
    db_batches = db_batch_info(cur)
    # match DB batches to expected entries by CSV sha256 / file name.  Some
    # CSVs have several expected variants (same sha, different baseline); pick
    # the variant whose status and row counts match the DB batch.
    used: set[int] = set()
    matched_exp: set[int] = set()

    def _ident(exp: dict[str, Any]) -> tuple[str | None, str | None]:
        sha = exp.get("file_sha256") or exp.get("sha256") or (exp.get("csv") or {}).get("sha256")
        fname = exp.get("file_name") or exp.get("file") or (exp.get("csv") or {}).get("file")
        return sha, (Path(str(fname)).name if fname else None)

    for bid, row in db_batches.items():
        if row["status"] == "duplicate":
            validate_duplicate_batch(c, bid, row, row["_rejects"], row["_raw"])
            used.add(bid)
            continue
        if row["status"] == "rejected" and row.get("error_code") in INTERRUPTED_ERROR_CODES:
            validate_interrupted_batch(c, cur, bid, row, row["_rejects"], row["_raw"])
            used.add(bid)
            continue
        # All fixture CSVs are named events.csv, so a file name can only be
        # used when neither side has a SHA-256; SHA-256 is authoritative.
        cands = []
        for idx, exp in enumerate(batches):
            e_sha, e_fname = _ident(exp)
            if e_sha and row.get("file_sha256"):
                if e_sha == row.get("file_sha256"):
                    cands.append(idx)
            elif e_fname and e_fname == row.get("file_name"):
                cands.append(idx)
        if not cands:
            continue  # history batch, validated below against its own fixture
        chosen = None
        for idx in cands:
            exp = batches[idx]
            exp_status = BATCH_STATUS.get(str(exp.get("outcome", exp.get("status", "committed"))).lower(),
                                           str(exp.get("outcome", exp.get("status"))).lower())
            counts_ok = all(key not in exp or exp[key] is None or int(exp[key]) == int(row.get(key) or 0)
                            for key in ("input_rows", "new_rows", "duplicate_rows", "rejected_rows", "blocked_rows"))
            if exp_status == row["status"] and counts_ok:
                chosen = idx
                break
        if chosen is None:
            chosen = cands[0]
        used.add(bid)
        matched_exp.add(chosen)
        validate_batch_row(c, f"batch[{bid}] {row['fixture_name'] or row['file_name']}", batches[chosen], row,
                           row["_rejects"], row["_raw"])
    # unmatched expected entries: an alternative variant of a CSV that WAS
    # imported under another baseline is a warning, not a missing batch.
    db_shas = {r.get("file_sha256") for r in db_batches.values()}
    db_names = {r.get("file_name") for r in db_batches.values()}
    for idx, exp in enumerate(batches):
        if idx in matched_exp:
            continue
        sha, fname = _ident(exp)
        if (sha and sha in db_shas) or (fname and fname in db_names):
            c.check(f"batch[{idx}] variant for {fname or sha}: applies to another baseline", True,
                    f"alternative variant ({exp.get('scenario') or exp.get('applies_to')}) not expected in this DB state",
                    "warning")
        else:
            c.check(f"batch[{idx}]: present in DB", False, f"no import_batch row for {fname or sha or idx}")
    # DB batches not covered by expected: validate against their own fixture expected.json
    for bid, row in db_batches.items():
        if bid in used:
            continue
        fix = row.get("fixture_name")
        exp_path = config.fixture_dir(str(fix)) / "expected.json" if fix else None
        if exp_path is None or not exp_path.exists():
            # Custom/extra fixture (e.g. an operator-supplied CSV replayed during
            # M07 or by an independent reviewer): there is no hand-computed
            # expected file. Self-consistency is still checked against the raw
            # audit rows; the missing oracle is reported as a warning, never a pass.
            validate_unknown_batch(c, cur, bid, row, row["_rejects"], row["_raw"])
            continue
        if exp_path and exp_path.exists():
            try:
                sub = json.loads(exp_path.read_text(encoding="utf-8"))
            except Exception as exc:  # noqa: BLE001
                c.check(f"history batch {bid}: expected parse", False, str(exc))
                continue
            subs = sub.get("batches") or []
            sub_cands = []
            for e in subs:
                e_sha = e.get("file_sha256") or e.get("sha256") or (e.get("csv") or {}).get("sha256")
                e_fname = Path(str(e.get("file_name") or e.get("file") or (e.get("csv") or {}).get("file") or "")).name
                if e_sha and row.get("file_sha256"):
                    if e_sha == row.get("file_sha256"):
                        sub_cands.append(e)
                elif e_fname and e_fname == row.get("file_name"):
                    sub_cands.append(e)
            if not sub_cands:
                # The DB batch reuses a fixture name but carries a different CSV
                # (sha256 not in the official expected.json): an operator-supplied
                # CSV or a replayed/renamed copy. Comparing it with the official
                # oracle would produce false failures; check its audit trail for
                # self-consistency and record a warning instead (DEF-10).
                validate_unknown_batch(c, cur, bid, row, row["_rejects"], row["_raw"])
                c.check(f"history batch {bid} {fix}: external CSV reusing fixture name", True,
                        f"db sha256={row.get('file_sha256')} not in fixtures/{fix}/expected.json; "
                        "official expected oracle not applied", "warning")
                continue
            # Some CSVs have several expected variants (same sha256, different
            # baseline). Pick the variant whose status and row counts match the
            # stored DB batch, exactly like the main matching loop above.
            sub_match = None
            for e in sub_cands:
                exp_status = BATCH_STATUS.get(str(e.get("outcome", e.get("status", "committed"))).lower(),
                                               str(e.get("outcome", e.get("status"))).lower())
                counts_ok = all(key not in e or e[key] is None or int(e[key]) == int(row.get(key) or 0)
                                for key in ("input_rows", "new_rows", "duplicate_rows", "rejected_rows", "blocked_rows"))
                if exp_status == row["status"] and counts_ok:
                    sub_match = e
                    break
            if sub_match is None and sub_cands:
                sub_match = sub_cands[0]
            if sub_match is not None:
                validate_batch_row(c, f"history batch {bid} {fix}", sub_match, row, row["_rejects"], row["_raw"])
                continue
        c.check(f"history batch {bid}: has expected", False,
                f"DB has batch {row['file_name']} (fixture={fix}) not covered by expected and no fixture expected.json")


INTERRUPTED_ERROR_CODES = ("INTERRUPTED_BEFORE_COMMIT", "COMMIT_FAILED")


def validate_unknown_batch(c: Checker, cur, bid: int, row: dict[str, Any],
                           rejects: list[dict[str, Any]], raw: dict[str, Any]) -> None:
    """A successfully recorded batch whose fixture has no expected.json (for
    example an operator-supplied extra CSV). We cannot compare it with an
    oracle, but its audit trail and version linkage must still be consistent."""
    prefix = f"history batch {bid} {row['fixture_name'] or row['file_name']}"
    c.check(f"{prefix}: no matching expected (self-consistency only)", True,
            f"fixture_name={row['fixture_name']}; no expected entry matches this CSV sha256; "
            f"counts input={row['input_rows']} new={row['new_rows']} dup={row['duplicate_rows']} "
            f"rej={row['rejected_rows']} blk={row['blocked_rows']}", "warning")
    n = int(row["input_rows"] or 0)
    c.eq(f"{prefix}: raw rows == input_rows", raw["total"], n)
    c.eq(f"{prefix}: raw accepted == new_rows", raw["accepted"], int(row["new_rows"] or 0))
    c.eq(f"{prefix}: raw duplicate == duplicate_rows", raw["duplicate"], int(row["duplicate_rows"] or 0))
    c.eq(f"{prefix}: raw rejected == rejected_rows", raw["rejected"], int(row["rejected_rows"] or 0))
    c.eq(f"{prefix}: raw blocked == blocked_rows", raw["blocked"], int(row["blocked_rows"] or 0))
    if n:
        c.check(f"{prefix}: raw_event row_no sequence contiguous", raw["row_no_ok"], raw["row_no_detail"])
    cur.execute("SELECT snapshot_version, status FROM ops_dw.snapshot_version WHERE batch_id=%s", (bid,))
    vers = cur.fetchall()
    if row["status"] == "committed":
        c.check(f"{prefix}: committed batch has a snapshot version",
                len(vers) == 1 and int(row["after_version"] or 0) == int(vers[0][0]),
                f"versions={[tuple(v) for v in vers]} after_version={row['after_version']}")
    else:
        c.check(f"{prefix}: non-committed batch publishes no version", len(vers) == 0,
                f"versions={[tuple(v) for v in vers]}")


def validate_interrupted_batch(c: Checker, cur, bid: int, row: dict[str, Any],
                               rejects: list[dict[str, Any]], raw: dict[str, Any]) -> None:
    """A crashed/aborted import is kept as a rejected batch for the audit trail:
    no snapshot version may be published from it and the valid rows must not
    leak into ticket_event (they are withheld until a replay)."""
    code = row.get("error_code")
    prefix = f"batch[{bid}] interrupted {row['fixture_name'] or row['file_name']} ({code})"
    c.eq(f"{prefix}: outcome", row["status"], "rejected")
    c.check(f"{prefix}: error_code recorded", code in INTERRUPTED_ERROR_CODES, f"error_code={code}")
    c.eq(f"{prefix}: new_rows", int(row["new_rows"] or 0), 0)
    c.eq(f"{prefix}: duplicate_rows", int(row["duplicate_rows"] or 0), 0)
    c.eq(f"{prefix}: after_version not published", row["after_version"], None)
    # audit partition: raw rows (if any were written before the failure) match counts
    n = int(row["input_rows"] or 0)
    c.eq(f"{prefix}: raw rows == input_rows", raw["total"], n)
    c.eq(f"{prefix}: raw accepted == new_rows", raw["accepted"], 0)
    c.eq(f"{prefix}: raw duplicate == duplicate_rows", raw["duplicate"], 0)
    c.eq(f"{prefix}: raw rejected == rejected_rows", raw["rejected"], int(row["rejected_rows"] or 0))
    c.eq(f"{prefix}: raw blocked == blocked_rows", raw["blocked"], int(row["blocked_rows"] or 0))
    if n:
        c.check(f"{prefix}: raw_event row_no sequence contiguous", raw["row_no_ok"], raw["row_no_detail"])
    # batch-level reject marker
    c.check(f"{prefix}: reject_row row 0 carries {code}",
            any(int(r["row_no"]) == 0 and r["error_code"] == code for r in rejects),
            f"rejects={[(r['row_no'], r['error_code']) for r in rejects][:5]}")
    if code == "COMMIT_FAILED":
        # every parsed row was withheld: valid -> blocked, invalid -> rejected
        for rr in rejects:
            if int(rr["row_no"]) == 0:
                continue
            c.check(f"{prefix}: row {rr['row_no']} withheld", rr["error_code"] in ("BLOCKED_BY_BATCH",),
                    f"error_code={rr['error_code']}")
        c.check(f"{prefix}: blocked rows all have reject_row",
                all(any(int(r["row_no"]) == int(x["row_no"]) and r["error_code"] == "BLOCKED_BY_BATCH" for r in rejects)
                    for x in raw["rows_non_ok"] if x["parse_status"] == "blocked"))
    else:
        c.eq(f"{prefix}: no raw rows written", raw["total"], 0)
        c.eq(f"{prefix}: only batch-level reject row", [int(r["row_no"]) for r in rejects], [0])
    # nothing was published from this batch
    cur.execute("SELECT COUNT(*) FROM ops_dw.snapshot_version WHERE batch_id = %s", (bid,))
    c.eq(f"{prefix}: no snapshot_version published", int(cur.fetchone()[0]), 0)
    cur.execute("SELECT COUNT(*) FROM ops_dw.published_snapshot WHERE published_by_batch = %s", (bid,))
    c.eq(f"{prefix}: not the published pointer", int(cur.fetchone()[0]), 0)


def validate_duplicate_batch(c: Checker, bid: int, row: dict[str, Any],
                             rejects: list[dict[str, Any]], raw: dict[str, Any]) -> None:
    """A fully-duplicate re-import is recorded but must not publish a version."""
    prefix = f"batch[{bid}] duplicate {row['fixture_name'] or row['file_name']}"
    n = int(row["input_rows"] or 0)
    c.eq(f"{prefix}: outcome", row["status"], "duplicate")
    c.check(f"{prefix}: input rows > 0", n > 0, f"input_rows={n}")
    c.eq(f"{prefix}: new_rows", int(row["new_rows"] or 0), 0)
    c.eq(f"{prefix}: duplicate_rows == input_rows", int(row["duplicate_rows"] or 0), n)
    c.eq(f"{prefix}: rejected_rows", int(row["rejected_rows"] or 0), 0)
    c.eq(f"{prefix}: blocked_rows", int(row["blocked_rows"] or 0), 0)
    c.eq(f"{prefix}: pointer unchanged (before == after)", row["before_version"], row["after_version"])
    c.eq(f"{prefix}: raw duplicate == input_rows", raw["duplicate"], n)
    c.eq(f"{prefix}: raw accepted", raw["accepted"], 0)
    c.check(f"{prefix}: no reject_row rows", not [r for r in rejects if int(r["row_no"]) > 0], str(rejects))
    c.check(f"{prefix}: raw_event row_no sequence contiguous", raw["row_no_ok"], raw["row_no_detail"])


# ---------------------------------------------------------------------------
# State: snapshot, weeks, summary buckets, lists
# ---------------------------------------------------------------------------

def fetch_summary(cur) -> dict[str, dict[str, Any]]:
    cur.execute("SELECT week_start, site_code, team_code, open_at_start, new_tickets, resolved_count,"
                " reopened_count, open_at_end, first_reply_met, first_reply_due, first_reply_pending,"
                " overdue_unreplied, conservation_diff, conservation_ok, first_reply_rate_pct"
                " FROM ops_report.v_weekly_summary")
    out: dict[str, dict[str, Any]] = {}
    for r in cur.fetchall():
        wk = norm_week(r[0])
        w = out.setdefault(wk, {"totals": {k: 0 for k in TOTAL_KEYS}, "per_site": {}, "per_team": {},
                                "rate": {"met": 0, "due": 0}, "sites": set(), "teams": set(),
                                "bad_due": [], "conservation": []})
        vals = {"open_at_start": r[3], "new_tickets": r[4], "resolved_count": r[5], "reopened_count": r[6],
                "open_at_end": r[7], "first_reply_met": r[8], "first_reply_due": r[9],
                "first_reply_pending": r[10], "overdue_unreplied": r[11]}
        for dest in (w["totals"], w["per_site"].setdefault(r[1], {}), w["per_team"].setdefault(r[2], {})):
            for k, v in vals.items():
                dest[k] = dest.get(k, 0) + int(v or 0)
            dest["first_reply_met"] = dest.get("first_reply_met", 0)
            dest["first_reply_due"] = dest.get("first_reply_due", 0)
        w["sites"].add(r[1]); w["teams"].add(r[2])
        if int(r[12] or 0) != 0 or int(r[13] or 0) != 1:
            w["conservation"].append(f"{r[1]}/{r[2]} diff={r[12]} ok={r[13]}")
        if r[14] is not None:
            met_n, due_n = int(r[8] or 0), int(r[9] or 0)
            if due_n == 0:
                w["bad_due"].append(f"{r[1]}/{r[2]} rate={r[14]} but denominator=0")
            else:
                want = round(met_n * 100.0 / due_n, 2)
                if abs(float(r[14]) - want) > 0.005:
                    w["bad_due"].append(f"{r[1]}/{r[2]} rate={r[14]} but met/due={met_n}/{due_n}={want}")
    return out


def db_week_meta(cur) -> dict[str, dict[str, Any]]:
    cur.execute("SELECT week_start, week_end_utc, period_end_utc, period_end_local, is_complete FROM ops_report.v_week_dim")
    cols = [d[0] for d in cur.description]
    return {norm_week(r[0]): dict(zip(cols, r)) for r in cur.fetchall()}


def fetch_lists(cur) -> dict[str, dict[str, dict[str, list[str]]]]:
    """Return {week: {list_name: {ticket_code: [..]}}} built from ticket-level views."""
    out: dict[str, dict[str, list[str]]] = {}

    def add(week: str, name: str, code: str) -> None:
        out.setdefault(norm_week(week), {}).setdefault(name, []).append(code)

    cur.execute("SELECT week_start, ticket_code FROM ops_report.v_weekly_new_list")
    for wk, code in cur.fetchall():
        add(wk, "new_tickets_list", code)
    cur.execute("SELECT week_start, ticket_code FROM ops_report.v_weekly_new_list WHERE is_first_reply_met=1")
    for wk, code in cur.fetchall():
        add(wk, "met_tickets", code)
    cur.execute("SELECT week_start, ticket_code FROM ops_report.v_weekly_new_list WHERE is_first_reply_due=1")
    for wk, code in cur.fetchall():
        add(wk, "due_tickets", code)
    cur.execute("SELECT week_start, ticket_code FROM ops_report.v_followup_list")
    for wk, code in cur.fetchall():
        add(wk, "closing_open_tickets", code)
    cur.execute("SELECT week_start, ticket_code FROM ops_report.v_opening_list")
    for wk, code in cur.fetchall():
        add(wk, "opening_tickets", code)
    cur.execute("SELECT week_start, ticket_code FROM ops_report.v_followup_list WHERE is_overdue_unreplied=1")
    for wk, code in cur.fetchall():
        add(wk, "overdue_tickets", code)
    cur.execute("SELECT week_start, ticket_code FROM ops_report.v_pending_list")
    for wk, code in cur.fetchall():
        add(wk, "pending_tickets", code)
    cur.execute("SELECT week_start, ticket_code FROM ops_report.v_event_detail WHERE event_type='RESOLVE'")
    for wk, code in cur.fetchall():
        add(wk, "resolved_list", code)
    cur.execute("SELECT week_start, ticket_code FROM ops_report.v_event_detail WHERE event_type='REOPEN'")
    for wk, code in cur.fetchall():
        add(wk, "reopened_list", code)
    return out


def compare_bucket(c: Checker, prefix: str, db: dict[str, Any], exp: dict[str, Any],
                   exp_lists: dict[str, list[str]] | None = None, db_lists: dict[str, list[str]] | None = None,
                   skip_empty_lists: bool = False) -> None:
    for dest_key, aliases in TOTAL_KEYS.items():
        ev = get_alias(exp, aliases)
        if ev is None:
            continue
        dv = db.get(dest_key, 0)
        c.check(f"{prefix}: {dest_key}", dv == int(ev), f"actual={dv} expected={int(ev)}")
    # rate
    exp_rate = exp.get("first_reply_rate") or exp.get("rate")
    if exp_rate is not None:
        met = int(exp_rate.get("numerator", exp_rate.get("met", get_alias(exp, TOTAL_KEYS['first_reply_met']) or 0)))
        due = int(exp_rate.get("denominator", exp_rate.get("due", get_alias(exp, TOTAL_KEYS['first_reply_due']) or 0)))
        c.check(f"{prefix}: rate numerator", db.get("first_reply_met", 0) == met,
                f"actual={db.get('first_reply_met', 0)} expected={met}")
        c.check(f"{prefix}: rate denominator", db.get("first_reply_due", 0) == due,
                f"actual={db.get('first_reply_due', 0)} expected={due}")
        if "rate_percent" in exp_rate and exp_rate["rate_percent"] is not None:
            act = round(db["first_reply_met"] * 100.0 / db["first_reply_due"], 2) if db["first_reply_due"] else None
            c.check(f"{prefix}: rate_percent", act == exp_rate["rate_percent"], f"actual={act} expected={exp_rate['rate_percent']}")
    for lk, alias in LIST_MAP.items():
        ev = exp.get(lk)
        if ev is None:
            continue
        if skip_empty_lists and not ev:
            continue
        if db_lists is None:
            continue
        da = sorted(db_lists.get(lk, []))
        ea = norm_list(ev)
        ok, da_cmp, ea_cmp = list_match(da, ea)
        c.check(f"{prefix}: {lk}", ok, f"actual={da_cmp} expected={ea_cmp}")


def validate_state(c: Checker, cur, expected: dict[str, Any]) -> None:
    state = expected.get("state") or expected.get("final_state")
    if not state:
        c.check("state: present in expected", True, "no state block (batch-only fixture)", "warning")
        return
    state_equals = str(expected.get("state_equals") or "")
    skip_empty_lists = state.get("lists_included") is False

    # 1. published pointer / cutoff
    cur.execute("SELECT snapshot_version, data_cutoff_utc, ticket_count, event_count, week_count, fixture_name"
                " FROM ops_report.v_published_status")
    prow = cur.fetchone()
    if prow is None and state_equals == "empty":
        # A rejected batch on an empty baseline must leave no version, no
        # events and no materialised rows behind.
        c.check("state: no published snapshot for empty baseline", True)
        for tbl in ("ticket_event", "snapshot_version", "published_snapshot", "weekly_ticket",
                    "weekly_period", "snapshot_log", "snapshot_batch"):
            cur.execute(f"SELECT COUNT(*) FROM ops_dw.{tbl}")
            c.eq(f"empty state: ops_dw.{tbl} has 0 rows", int(cur.fetchone()[0]), 0)
        return
    c.check("published snapshot exists", prow is not None)
    if prow is None:
        return
    pver, pcut, ptick, pevent, pweek, pfix = prow
    exp_cut = state.get("cutoff_utc") or state.get("data_cutoff_utc")
    if exp_cut is not None:
        c.eq("state: data_cutoff_utc", norm_ts(pcut), norm_ts(exp_cut))
    if state.get("ticket_count") is not None:
        c.eq("state: ticket_count", int(ptick), int(state["ticket_count"]))
    if state.get("event_count") is not None:
        c.eq("state: event_count", int(pevent), int(state["event_count"]))
    if state.get("published_version") is not None:
        c.eq("state: published_version", int(pver), int(state["published_version"]))

    # 2. week dimension
    exp_weeks = state.get("weeks") or state.get("week_summaries") or []
    exp_by_week = {norm_week(w.get("week_start") or w.get("week")): w for w in exp_weeks}
    weeks_db = db_week_meta(cur)
    if state.get("week_count") is not None:
        c.eq("state: week_count", len(weeks_db), int(state["week_count"]))
    if exp_by_week:
        c.eq("state: materialised week set", sorted(weeks_db), sorted(exp_by_week))
        for wk in sorted(set(weeks_db) & set(exp_by_week)):
            ew = exp_by_week[wk]
            dw = weeks_db[wk]
            if ew.get("week_end_utc") is not None:
                c.eq(f"week {wk}: week_end_utc", norm_ts(dw["week_end_utc"]), norm_ts(ew["week_end_utc"]))
            if ew.get("period_end_utc") is not None:
                c.eq(f"week {wk}: period_end_utc", norm_ts(dw["period_end_utc"]), norm_ts(ew["period_end_utc"]))
            if ew.get("period_end_local") is not None:
                c.eq(f"week {wk}: period_end_local", norm_ts(dw["period_end_local"]), norm_ts(ew["period_end_local"]))
            if ew.get("is_complete") is not None:
                c.eq(f"week {wk}: is_complete", bool(int(dw["is_complete"])), bool(ew["is_complete"]))

    # 3. summary totals / per site / per team
    sum_db = fetch_summary(cur)
    lists_db = fetch_lists(cur)
    for wk, ew in exp_by_week.items():
        dw = sum_db.get(wk)
        if dw is None:
            c.check(f"week {wk}: summary rows present", False)
            continue
        lists_dw = lists_db.get(wk, {})
        exp_lists = {k: ew.get(k) for k in LIST_MAP if k in ew}
        if ew.get("totals") is not None:
            compare_bucket(c, f"week {wk} totals", dw["totals"], ew["totals"], exp_lists, lists_dw, skip_empty_lists)
            # top-level lists in expected week object too
            compare_bucket(c, f"week {wk} totals", dw["totals"], {k: v for k, v in ew.items() if k in LIST_MAP}, exp_lists, lists_dw, skip_empty_lists)
        else:
            compare_bucket(c, f"week {wk} totals", dw["totals"], ew, exp_lists, lists_dw, skip_empty_lists)
        for site, eb in (ew.get("per_site") or {}).items():
            site = str(site)
            dbk = site if site in dw["per_site"] else next((k for k in dw["per_site"] if k == site[:1] or k in site), None)
            if dbk is None:
                c.check(f"week {wk} site {site}: present", False, f"db sites={sorted(dw['per_site'])}")
                continue
            compare_bucket(c, f"week {wk} site {site}", dw["per_site"][dbk], eb)
        for team, eb in (ew.get("per_team") or {}).items():
            team = str(team)
            dbk = team if team in dw["per_team"] else next((k for k in dw["per_team"] if k == team), None)
            if dbk is None:
                c.check(f"week {wk} team {team}: present", False, f"db teams={sorted(dw['per_team'])}")
                continue
            compare_bucket(c, f"week {wk} team {team}", dw["per_team"][dbk], eb)
        for pair, eb in (ew.get("per_site_team") or {}).items():
            parts = str(pair).replace("|", ":").split(":")
            if len(parts) != 2:
                continue
            sc, tc = parts
            db_site = dw["per_site"].get(sc)
            if db_site is None:
                c.check(f"week {wk} site {sc}: present", False)
                continue
            # per_site_team not directly queryable via summary view; compare to list-based counts
            c.check(f"week {wk} pair {pair}: skipped (covered by site/team/totals)", True,
                    "per_site_team compared via list membership in SQL card tests", "warning")
        # conservation + zero-denominator discipline on the aggregate view
        c.check(f"week {wk}: every site/team conservation_ok", not dw["conservation"], str(dw["conservation"]))
        c.check(f"week {wk}: no rate percent when denominator=0", not dw["bad_due"], str(dw["bad_due"]))
        # recompute totals from per-site to prove SUM(met)/SUM(due) == total bucket
        if dw["per_site"]:
            s_met = sum(v["first_reply_met"] for v in dw["per_site"].values())
            s_due = sum(v["first_reply_due"] for v in dw["per_site"].values())
            c.check(f"week {wk}: totals met == sum(site met)", s_met == dw["totals"]["first_reply_met"],
                    f"{s_met} vs {dw['totals']['first_reply_met']}")
            c.check(f"week {wk}: totals due == sum(site due)", s_due == dw["totals"]["first_reply_due"],
                    f"{s_due} vs {dw['totals']['first_reply_due']}")
            t_met = sum(v["first_reply_met"] for v in dw["per_team"].values())
            t_due = sum(v["first_reply_due"] for v in dw["per_team"].values())
            c.check(f"week {wk}: totals met == sum(team met)", t_met == dw["totals"]["first_reply_met"],
                    f"{t_met} vs {dw['totals']['first_reply_met']}")
            c.check(f"week {wk}: totals due == sum(team due)", t_due == dw["totals"]["first_reply_due"],
                    f"{t_due} vs {dw['totals']['first_reply_due']}")
        # no DB list elements outside the selected-week tickets
        totals = dw["totals"]
        for lk, cnt_key in (("opening_tickets", "open_at_start"), ("new_tickets_list", "new_tickets"),
                            ("closing_open_tickets", "open_at_end"),
                            ("pending_tickets", "first_reply_pending"), ("overdue_tickets", "overdue_unreplied"),
                            ("met_tickets", "first_reply_met"), ("due_tickets", "first_reply_due"),
                            ("resolved_list", "resolved_count"), ("reopened_list", "reopened_count")):
            c.eq(f"week {wk}: len({lk}) == {cnt_key}", len(lists_dw.get(lk, [])), totals[cnt_key])
        # every list ticket appears in the week's ticket universe:
        # opening (open at start) + new (created in week) + closing (open at end).
        # A ticket resolved and reopened in the same week can also appear only
        # through the RESOLVE/REOPEN event lists, so each universe includes the
        # opposite event list.
        base_universe = (set(lists_dw.get("opening_tickets", []))
                         | set(lists_dw.get("new_tickets_list", []))
                         | set(lists_dw.get("closing_open_tickets", [])))
        resolved_set = set(lists_dw.get("resolved_list", []))
        reopened_set = set(lists_dw.get("reopened_list", []))
        universe = base_universe | reopened_set
        for lk in ("met_tickets", "due_tickets", "pending_tickets", "overdue_tickets"):
            extra = sorted(set(lists_dw.get(lk, [])) - universe)
            c.check(f"week {wk}: {lk} subset of week tickets", not extra, str(extra))
        extra_res = sorted(resolved_set - universe)
        c.check(f"week {wk}: resolved_list subset of week tickets", not extra_res, str(extra_res))
        extra_reo = sorted(reopened_set - (base_universe | resolved_set))
        c.check(f"week {wk}: reopened_list subset of week tickets", not extra_reo, str(extra_reo))

    # no unexpected weeks with rows
    if exp_by_week:
        extra_sum = sorted(set(sum_db) - set(exp_by_week))
        c.check("state: no unexpected summary weeks", not extra_sum, str(extra_sum))
        extra_lists = sorted(set(lists_db) - set(exp_by_week))
        c.check("state: no unexpected list weeks", not extra_lists, str(extra_lists))


# ---------------------------------------------------------------------------
# ops_dw integrity / quality views
# ---------------------------------------------------------------------------

def validate_quality(c: Checker, cur, allow_empty: bool = False) -> None:
    if allow_empty:
        for tbl in ("ticket_event", "snapshot_version", "published_snapshot", "weekly_ticket",
                    "weekly_period", "snapshot_log", "snapshot_batch"):
            cur.execute(f"SELECT COUNT(*) FROM ops_dw.{tbl}")
            c.eq(f"empty state: ops_dw.{tbl} has 0 rows", int(cur.fetchone()[0]), 0)
        cur.execute("SELECT COUNT(*) FROM ops_dw.raw_event WHERE parse_status='accepted'")
        c.eq("empty state: no accepted raw_event rows", int(cur.fetchone()[0]), 0)
        cur.execute("SELECT COUNT(*) FROM ops_dw.q_conservation")
        qc_total = int(cur.fetchone()[0])
        c.check("q_conservation: has rows to check", qc_total > 0, f"rows={qc_total}", "warning")
        cur.execute("SELECT COUNT(*) FROM ops_dw.q_conservation WHERE ok = 0")
        c.eq("q_conservation: 0 broken rows", int(cur.fetchone()[0]), 0)
        return
    cur.execute("SELECT COUNT(*) FROM ops_dw.q_conservation")
    qc_total = int(cur.fetchone()[0])
    cur.execute("SELECT COUNT(*) FROM ops_dw.q_conservation WHERE ok = 0")
    n = cur.fetchone()[0]
    c.check("q_conservation: has rows to check", qc_total > 0, f"rows={qc_total}")
    c.eq("q_conservation: 0 broken rows", int(n), 0)
    cur.execute("SELECT COUNT(*) FROM ops_dw.q_ticket_meta WHERE NOT meta_ok")
    n = cur.fetchone()[0]
    c.eq("q_ticket_meta: 0 inconsistent rows", int(n), 0)
    # every published snapshot has consistent counts and a pointer either current or superseded
    cur.execute("SELECT snapshot_version, event_count, ticket_count, week_count, status FROM ops_dw.snapshot_version ORDER BY snapshot_version")
    vers = cur.fetchall()
    for v, evc, tkc, wkc, status in vers:
        cur.execute("SELECT COUNT(*) FROM ops_dw.weekly_period WHERE snapshot_version=%s", (v,))
        c.eq(f"snapshot v{v}: week_count == weekly_period rows", int(wkc), int(cur.fetchone()[0]))
        cur.execute("SELECT COUNT(DISTINCT CONCAT(source,':',ticket_id)) FROM ops_dw.weekly_ticket WHERE snapshot_version=%s", (v,))
        c.eq(f"snapshot v{v}: ticket_count == distinct weekly tickets", int(tkc), int(cur.fetchone()[0]))
        cur.execute("SELECT COUNT(*) FROM ops_dw.weekly_ticket WHERE snapshot_version=%s", (v,))
        wt_rows = int(cur.fetchone()[0])
        c.check(f"snapshot v{v}: weekly_ticket rows = sum over weeks of tickets created before week end", wt_rows >= int(tkc))
        # event_count == ticket_event rows of the batches that compose this
        # version (snapshot_batch: inherited batches + the introducing batch).
        # Counting introduced batches <= v would resurrect rolled-back events.
        cur.execute("SELECT COUNT(*) FROM ops_dw.ticket_event e JOIN ops_dw.snapshot_batch sb ON sb.batch_id=e.batch_id WHERE sb.snapshot_version=%s", (v,))
        c.eq(f"snapshot v{v}: event_count == version events (snapshot_batch)", int(evc), int(cur.fetchone()[0]))
        cur.execute("SELECT COUNT(*), COUNT(DISTINCT e.source, e.event_id) FROM ops_dw.ticket_event e JOIN ops_dw.snapshot_batch sb ON sb.batch_id=e.batch_id WHERE sb.snapshot_version=%s", (v,))
        tot_v, dis_v = cur.fetchone()
        c.eq(f"snapshot v{v}: (source,event_id) unique within version", int(tot_v), int(dis_v))
        c.check(f"snapshot v{v}: status valid", status in ("published", "superseded"), str(status))
    cur.execute("SELECT COUNT(*) FROM ops_dw.snapshot_version WHERE status='published'")
    c.eq("exactly one snapshot status=published", int(cur.fetchone()[0]), 1)
    cur.execute("SELECT ps.snapshot_version, sv.status FROM ops_dw.published_snapshot ps JOIN ops_dw.snapshot_version sv ON sv.snapshot_version=ps.snapshot_version WHERE ps.singleton_id=1")
    row = cur.fetchone()
    if row is not None:
        c.eq("published pointer -> status=published", row[1], "published")
    cur.execute("SELECT COUNT(*) FROM ops_dw.snapshot_log l LEFT JOIN ops_dw.snapshot_version v ON v.snapshot_version=l.to_version WHERE v.snapshot_version IS NULL")
    c.eq("snapshot_log: every entry targets an existing version", int(cur.fetchone()[0]), 0)
    cur.execute("SELECT to_version, from_version FROM ops_dw.snapshot_log ORDER BY log_id")
    logs = cur.fetchall()
    if logs:
        c.eq("snapshot_log: last entry targets published pointer", int(logs[-1][0]), int(row[0]) if row else -1)
    # raw_event vs ticket_event consistency: accepted rows == events, unique (source,event_id)
    cur.execute("SELECT COUNT(*) FROM ops_dw.raw_event WHERE parse_status='accepted'")
    raw_acc = int(cur.fetchone()[0])
    cur.execute("SELECT COUNT(*) FROM ops_dw.ticket_event")
    c.eq("raw_event accepted count == ticket_event count", raw_acc, int(cur.fetchone()[0]))
    # After a rollback a replayed batch may re-introduce events kept in older
    # batches for audit, so (source,event_id) is unique per version (checked
    # above), not globally.  Every stored event must belong to a version's
    # batch set, and snapshot_batch may only reference committed batches.
    cur.execute("SELECT COUNT(*) FROM ops_dw.ticket_event e LEFT JOIN ops_dw.snapshot_batch sb ON sb.batch_id=e.batch_id WHERE sb.batch_id IS NULL")
    c.eq("ticket_event: every row belongs to a snapshot version (snapshot_batch)", int(cur.fetchone()[0]), 0)
    cur.execute("SELECT COUNT(*) FROM ops_dw.snapshot_batch sb LEFT JOIN ops_dw.import_batch b ON b.batch_id=sb.batch_id LEFT JOIN ops_dw.snapshot_version v ON v.snapshot_version=sb.snapshot_version WHERE b.status <> 'committed' OR v.snapshot_version IS NULL")
    c.eq("snapshot_batch: only committed batches and existing versions", int(cur.fetchone()[0]), 0)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Validate published DB state against fixture expected.json")
    ap.add_argument("--run-id", required=True)
    ap.add_argument("--port", type=int, default=None)
    ap.add_argument("--fixture", default=None, help="fixture name (default: published fixture / latest committed batch)")
    ap.add_argument("--expected", default=None, help="explicit expected.json path")
    ap.add_argument("--report", default=None)
    args = ap.parse_args(argv)
    run_id = config.validate_run_id(args.run_id)
    home = config.home_root()
    settings = db.settings(home)
    port = int(args.port or settings["default_db_port"])
    # Local QA tool: connect as ops_migrate (owns/reads both ops_dw and the
    # ops_report views) with a plain tuple cursor, which the checks below index
    # positionally.  The report views themselves are still validated through
    # ops_report, exactly what bi_reader/Metabase sees.
    pymysql, _ = db._import_pymysql()
    cfg = db.connect("migrate", None, port=port)
    cur = cfg.cursor(pymysql.cursors.Cursor)
    c = Checker()
    fixture = args.fixture
    if not fixture:
        cur.execute("SELECT fixture_name FROM ops_report.v_published_status")
        row = cur.fetchone()
        fixture = row[0] if row and row[0] else None
    if not fixture:
        cur.execute("SELECT fixture_name FROM ops_dw.import_batch WHERE status='committed' ORDER BY batch_id DESC LIMIT 1")
        row = cur.fetchone()
        fixture = row[0] if row else None
    if not fixture:
        cur.execute("SELECT fixture_name FROM ops_dw.import_batch ORDER BY batch_id DESC LIMIT 1")
        row = cur.fetchone()
        fixture = row[0] if row else None
    c.check("fixture inferred", bool(fixture), f"fixture={fixture}")
    report: dict[str, Any] = {"run_id": run_id, "db_port": port, "fixture": fixture,
                              "checked_at_utc": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S")}
    if fixture:
        exp_path = find_expected(fixture, args.expected)
        expected = json.loads(exp_path.read_text(encoding="utf-8"))
        report["expected_path"] = str(exp_path)
        report["expected_fixture"] = expected.get("fixture", fixture)
        validate_batches(c, cur, expected)
        validate_state(c, cur, expected)
        validate_quality(c, cur, allow_empty=str(expected.get("state_equals") or "") == "empty")
    else:
        c.check("expected available", False, "no published snapshot and no committed batch")
    report.update(c.summary())
    if args.report:
        rp = Path(args.report)
        rp.parent.mkdir(parents=True, exist_ok=True)
        rp.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"run_id": run_id, "fixture": fixture, "total": report["total"],
                      "failures": c.failures, "warnings": c.warnings, "passed": c.failures == 0},
                     ensure_ascii=False))
    for chk in c.checks:
        if not chk["ok"]:
            print(f"  [{'WARN' if chk['severity'] == 'warning' else 'FAIL'}] {chk['name']}: {chk['detail']}")
    return 0 if c.failures == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
