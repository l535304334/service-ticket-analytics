"""Offline regression tests for the service-ops-bi fixtures and generator.

Run with the standard library only (no database, no network):

    python -m unittest tests.test_offline_generate -v

The tests build an independent aggregation oracle straight from the CSV text
(they never import src.rules, src.load, src.snapshot or src.timeutil), then check:

  * the CSV contract, the ticket state machine and the engineered boundary samples;
  * the hand-computed expected answers (golden, late, pending, edge, ...);
  * the machine-readable expected.json blocks and the manifest statistics;
  * byte-for-byte determinism of src/generate.py and of its CLI.
"""
from __future__ import annotations

import ast
import csv
import hashlib
import io
import json
import sys
import tempfile
import unittest
from collections import Counter, defaultdict
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from src import generate

FIXTURES = REPO / "fixtures"
DOCS_FIXTURES = REPO / "docs" / "fixtures.md"

HEADER = [
    "source", "event_id", "ticket_id", "site", "team",
    "priority", "event_type", "occurred_at", "ingested_at",
]
EVENT_TYPES = {"CREATE", "REPLY", "RESOLVE", "REOPEN"}
PRIORITIES = {"P1", "P2"}
SOURCES = {"helpdesk", "email", "portal"}
SITES = ("华东站点", "华南站点", "华北站点")
TEAMS = ("实施一组", "实施二组", "实施三组")
SITE_CODES = {"华东站点": "east", "华南站点": "south", "华北站点": "north"}
TEAM_CODES = {"实施一组": "team1", "实施二组": "team2", "实施三组": "team3"}
SLA_SECONDS = {"P1": 3600, "P2": 14400}
PRIORITY_RANK = {"P1": 0, "P2": 1}
BJ = timezone(timedelta(hours=8))
SEED = 20260601
GENERATED_AT = "2026-12-28T00:00:00+08:00"

RELS = {
    "golden": "golden",
    "late": "late",
    "big": "big",
    "pending": "pending",
    "edge": "edge",
    "pending_only": "scenarios/pending_only",
    "boundary": "scenarios/boundary",
    "custom_week": "scenarios/custom_week",
    "conflict": "scenarios/conflict",
    "bad_mixed": "scenarios/bad_mixed",
}
ALL = tuple(RELS)
CLEAN = ("golden", "big", "pending", "edge", "pending_only", "boundary", "custom_week")
LABEL_STYLE = {
    "golden": "ticket_id", "late": "ticket_id", "big": "source", "pending": "ticket_id",
    "edge": "source", "pending_only": "ticket_id", "boundary": "ticket_id",
    "custom_week": "source", "conflict": "ticket_id", "bad_mixed": "ticket_id",
}


# ---------------------------------------------------------------------------
# Time helpers (Beijing week = Monday 00:00 .. next Monday 00:00, left closed).
# ---------------------------------------------------------------------------

def parse_ts(text):
    """Parse an ISO-8601 timestamp that MUST carry an explicit offset."""
    t = text.strip()
    if t.endswith("Z"):
        t = t[:-1] + "+00:00"
    dt = datetime.fromisoformat(t)
    if dt.tzinfo is None:
        raise ValueError("timestamp has no explicit UTC offset: " + repr(text))
    return dt


def utc_z(dt):
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def iso_bj(dt):
    return dt.astimezone(BJ).isoformat()


def local_text(dt):
    return dt.astimezone(BJ).strftime("%Y-%m-%d %H:%M")


def week_start_dt(dt):
    bj = dt.astimezone(BJ)
    midnight = bj.replace(hour=0, minute=0, second=0, microsecond=0)
    return midnight - timedelta(days=midnight.weekday())


def week_start_of_key(key):
    return datetime.strptime(key, "%Y-%m-%d").replace(tzinfo=BJ)


def week_end_dt(key):
    return week_start_of_key(key) + timedelta(days=7)


def materialized_weeks(first_occurred, cutoff):
    """Weeks from the Monday of the earliest event through the Monday of cutoff."""
    weeks = []
    cur = week_start_dt(first_occurred)
    last = week_start_dt(cutoff)
    while cur <= last:
        weeks.append(cur)
        cur = cur + timedelta(days=7)
    return weeks


def beijing_week_key(dt):
    return week_start_dt(dt).date().isoformat()


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _eq(got, want, where):
    if got != want:
        raise AssertionError("%s: expected %r, got %r" % (where, want, got))


# ---------------------------------------------------------------------------
# CSV loading (independent of src/generate.py parsing code)
# ---------------------------------------------------------------------------

class Dataset:
    """All physical rows of one events.csv plus the contract-parseable subset."""

    def __init__(self, name):
        self.name = name
        self.rel = RELS[name]
        self.path = FIXTURES / self.rel / "events.csv"
        self.raw = self.path.read_bytes()
        self.text = self.raw.decode("utf-8")
        rows = list(csv.reader(io.StringIO(self.text, newline="")))
        self.header = rows[0]
        self.data_rows = rows[1:]
        self.records = []
        self.malformed = []
        for idx, cols in enumerate(self.data_rows, start=1):
            if len(cols) != 9:
                self.malformed.append((idx, "columns=%d" % len(cols)))
                continue
            rec = dict(zip(HEADER, cols))
            rec["_data_row"] = idx
            rec["_row_no"] = idx + 1
            try:
                rec["_occurred"] = parse_ts(rec["occurred_at"])
                rec["_ingested"] = parse_ts(rec["ingested_at"])
            except ValueError as exc:
                self.malformed.append((idx, str(exc)))
                continue
            rec["_occurred_bj"] = rec["_occurred"].astimezone(BJ)
            self.records.append(rec)

    @property
    def parsed(self):
        """Rows that satisfy the row-level contract (9 columns + offset timestamps)."""
        return self.records

    def valid_records(self):
        """Rows with no row-level or ticket-level contract problem."""
        if self.name == "bad_mixed":
            return [r for r in self.records if r["_data_row"] in (1, 2, 3)]
        if self.name == "conflict":
            return []
        return list(self.records)


_DATASETS = {}


def dataset(name):
    if name not in _DATASETS:
        _DATASETS[name] = Dataset(name)
    return _DATASETS[name]


def fixture_path(name, *parts):
    return FIXTURES / RELS[name] / Path(*parts)


# ---------------------------------------------------------------------------
# Independent aggregation oracle
# ---------------------------------------------------------------------------

def ticket_groups(records, label_style):
    groups = {}
    for rec in records:
        key = (rec["source"], rec["ticket_id"])
        g = groups.get(key)
        if g is None:
            label = rec["ticket_id"] if label_style == "ticket_id" else rec["source"] + ":" + rec["ticket_id"]
            g = {
                "key": key,
                "source": rec["source"],
                "ticket_id": rec["ticket_id"],
                "label": label,
                "rows": [],
            }
            groups[key] = g
        g["rows"].append(rec)
    for g in groups.values():
        g["rows"].sort(key=lambda r: (r["_occurred"], r["source"], r["event_id"]))
    return groups


def clean_problems(records):
    """Ticket-level state-machine / attribute problems (empty list == clean)."""
    problems = []
    groups = ticket_groups(records, "ticket_id")
    for key in sorted(groups):
        rows = groups[key]["rows"]
        first = rows[0]
        if first["event_type"] != "CREATE":
            problems.append((key, "first event is " + first["event_type"], first["_data_row"]))
        state = "NONE"
        prev_ts = None
        for i, r in enumerate(rows):
            et = r["event_type"]
            for attr in ("site", "team", "priority"):
                if r[attr] != first[attr]:
                    problems.append((key, attr + " differs from CREATE", r["_data_row"]))
            if prev_ts is not None and r["_occurred"] == prev_ts:
                problems.append((key, "same occurred_at as previous event", r["_data_row"]))
            prev_ts = r["_occurred"]
            if et == "CREATE":
                if i > 0:
                    problems.append((key, "CREATE is not the first event", r["_data_row"]))
                state = "OPEN"
            elif et == "REPLY":
                if state != "OPEN":
                    problems.append((key, "REPLY while " + state, r["_data_row"]))
            elif et == "RESOLVE":
                if state != "OPEN":
                    problems.append((key, "RESOLVE while " + state, r["_data_row"]))
                state = "RESOLVED"
            elif et == "REOPEN":
                if state != "RESOLVED":
                    problems.append((key, "REOPEN while " + state, r["_data_row"]))
                state = "OPEN"
            else:
                problems.append((key, "unknown event_type " + et, r["_data_row"]))
    return problems


def replay_state(rows, before_utc):
    """State of one ticket considering only events strictly before before_utc."""
    state = "NONE"
    for r in rows:
        if r["_occurred"] >= before_utc:
            break
        et = r["event_type"]
        if et == "CREATE":
            state = "OPEN"
        elif et == "RESOLVE":
            state = "RESOLVED"
        elif et == "REOPEN":
            state = "OPEN"
    return state


def ticket_meta(group):
    rows = group["rows"]
    first = rows[0]
    if first["event_type"] != "CREATE":
        raise AssertionError("ticket %r does not start with CREATE" % (group["key"],))
    return {
        "label": group["label"],
        "source": group["source"],
        "ticket_id": group["ticket_id"],
        "rows": rows,
        "site": first["site"],
        "team": first["team"],
        "priority": first["priority"],
        "created": first["_occurred"],
        "due": first["_occurred"] + timedelta(seconds=SLA_SECONDS[first["priority"]]),
    }


def week_facts(meta, ws, we, pe):
    """Per-ticket facts for one week [ws, we) with effective period_end pe."""
    rows = meta["rows"]
    created = meta["created"]
    due = meta["due"]
    open_start = replay_state(rows, ws) == "OPEN"
    open_end = replay_state(rows, we) == "OPEN"
    is_new = ws <= created < we
    due_by_end = due <= pe
    replies = [r["_occurred"] for r in rows if r["event_type"] == "REPLY" and r["_occurred"] < we]
    responded = bool(replies)
    first_reply = min(replies) if replies else None
    hit = responded and first_reply <= due
    pending_flag = is_new and (not responded) and (not due_by_end)
    in_den = is_new and (responded or due_by_end)
    in_num = is_new and hit
    overdue_flag = open_end and (not responded) and due_by_end
    resolved = 0
    reopened = 0
    for r in rows:
        if ws <= r["_occurred"] < we:
            if r["event_type"] == "RESOLVE":
                resolved += 1
            elif r["event_type"] == "REOPEN":
                reopened += 1
    return {
        "open_start": open_start,
        "open_end": open_end,
        "is_new": is_new,
        "resolved": resolved,
        "reopened": reopened,
        "hit": hit,
        "in_num": in_num,
        "in_den": in_den,
        "pending_flag": pending_flag,
        "overdue_flag": overdue_flag,
    }


def new_acc():
    return {
        "opening": [], "new": [], "resolved": [], "reopened": [], "closing": [],
        "met": [], "due": [], "pending": [], "overdue": [],
    }


def overdue_detail(meta, pe):
    hours = round((pe - meta["due"]).total_seconds() / 3600.0, 2)
    return {
        "ticket": meta["label"],
        "source": meta["source"],
        "ticket_id": meta["ticket_id"],
        "priority": meta["priority"],
        "site": meta["site"],
        "team": meta["team"],
        "created": local_text(meta["created"]),
        "due": local_text(meta["due"]),
        "overdue_hours": hours,
        "overdue_length": ("%g" % hours) + "h",
    }


def bump(acc, meta, facts, pe):
    label = meta["label"]
    if facts["open_start"]:
        acc["opening"].append(label)
    if facts["is_new"]:
        acc["new"].append(label)
    for _ in range(facts["resolved"]):
        acc["resolved"].append(label)
    for _ in range(facts["reopened"]):
        acc["reopened"].append(label)
    if facts["open_end"]:
        acc["closing"].append(label)
    if facts["in_num"]:
        acc["met"].append(label)
    if facts["in_den"]:
        acc["due"].append(label)
    if facts["pending_flag"]:
        acc["pending"].append(label)
    if facts["overdue_flag"]:
        acc["overdue"].append(overdue_detail(meta, pe))


def finish_acc(acc, ws, we, pe, cutoff):
    closing = sorted(acc["closing"])
    pending = sorted(acc["pending"])
    num_list = sorted(acc["met"])
    den_list = sorted(acc["due"])
    overdue = sorted(acc["overdue"], key=lambda d: (PRIORITY_RANK.get(d["priority"], 9), -d["overdue_hours"], d["ticket"]))
    num = len(num_list)
    den = len(den_list)
    if den == 0:
        rate = None
        display = "暂无到期样本"
    else:
        rate = round(num * 100.0 / den, 2)
        display = "%d/%d = %.2f%%" % (num, den, rate)
    opening = len(acc["opening"])
    new = len(acc["new"])
    resolved = len(acc["resolved"])
    reopened = len(acc["reopened"])
    return {
        "week_start": ws.date().isoformat(),
        "week_end": we.date().isoformat(),
        "period_end": iso_bj(pe),
        "period_end_local": local_text(pe),
        "is_complete": we <= cutoff,
        "opening_open": opening,
        "new_tickets": new,
        "resolved": resolved,
        "reopened": reopened,
        "closing_open": len(closing),
        "closing_list": closing,
        "new_list": sorted(acc["new"]),
        "resolved_list": sorted(acc["resolved"]),
        "reopened_list": sorted(acc["reopened"]),
        "conservation": {
            "balanced": opening + new - resolved + reopened == len(closing),
            "expression": "%d + %d - %d + %d = %d" % (opening, new, resolved, reopened, len(closing)),
        },
        "num": num,
        "den": den,
        "rate": rate,
        "display": display,
        "num_list": num_list,
        "den_list": den_list,
        "pending_list": pending,
        "overdue_count": len(overdue),
        "overdue_tickets": [d["ticket"] for d in overdue],
        "overdue_details": overdue,
    }


def aggregate_records(records, label_style):
    if not records:
        return {
            "cutoff": None,
            "weeks": [],
            "by_week": {},
            "by_site": {s: {} for s in SITES},
            "by_team": {t: {} for t in TEAMS},
            "ticket_count": 0,
            "distinct_ticket_ids": 0,
            "event_count": 0,
        }
    groups = ticket_groups(records, label_style)
    metas = [ticket_meta(g) for g in sorted(groups.values(), key=lambda g: g["label"])]
    cutoff = max(r["_occurred"] for r in records)
    first = min(r["_occurred"] for r in records)
    weeks = materialized_weeks(first, cutoff)
    by_week = {}
    by_site = {s: {} for s in SITES}
    by_team = {t: {} for t in TEAMS}
    for ws in weeks:
        we = ws + timedelta(days=7)
        pe = min(we, cutoff)
        acc_all = new_acc()
        acc_site = {s: new_acc() for s in SITES}
        acc_team = {t: new_acc() for t in TEAMS}
        for meta in metas:
            facts = week_facts(meta, ws, we, pe)
            bump(acc_all, meta, facts, pe)
            bump(acc_site[meta["site"]], meta, facts, pe)
            bump(acc_team[meta["team"]], meta, facts, pe)
        key = ws.date().isoformat()
        by_week[key] = finish_acc(acc_all, ws, we, pe, cutoff)
        for s in SITES:
            by_site[s][key] = finish_acc(acc_site[s], ws, we, pe, cutoff)
        for t in TEAMS:
            by_team[t][key] = finish_acc(acc_team[t], ws, we, pe, cutoff)
    return {
        "cutoff": cutoff,
        "weeks": [by_week[w.date().isoformat()] for w in weeks],
        "by_week": by_week,
        "by_site": by_site,
        "by_team": by_team,
        "ticket_count": len(groups),
        "distinct_ticket_ids": len({g["ticket_id"] for g in groups.values()}),
        "event_count": len(records),
    }


_AGG = {}


def aggregate_for(name):
    """Aggregate a fixture the way the weekly mart should (late = golden+late)."""
    if name in _AGG:
        return _AGG[name]
    if name == "late":
        records = sorted(
            dataset("golden").records + dataset("late").records,
            key=lambda r: (r["_occurred"], r["source"], r["event_id"]),
        )
    elif name == "conflict":
        records = list(dataset("golden").records)
    elif name == "bad_mixed":
        records = []
    else:
        records = list(dataset(name).records)
    agg = aggregate_records(records, LABEL_STYLE[name])
    _AGG[name] = agg
    return agg


# ---------------------------------------------------------------------------
# expected.json comparison helpers
# ---------------------------------------------------------------------------

def check_bucket_lists(exp, entry, where, compact):
    if compact:
        _eq("closing_open_tickets" in exp, False, where + ".closing_open_tickets.absent")
        _eq("numerator_tickets" in exp["first_response"], False, where + ".first_response.numerator_tickets.absent")
        _eq("denominator_tickets" in exp["first_response"], False, where + ".first_response.denominator_tickets.absent")
        _eq("details" in exp["overdue_unanswered"], False, where + ".overdue_unanswered.details.absent")
        return
    if "closing_open_tickets" in exp:
        _eq(exp["closing_open_tickets"], entry["closing_list"], where + ".closing_open_tickets")
    _eq(exp["first_response"]["numerator_tickets"], entry["num_list"], where + ".first_response.numerator_tickets")
    _eq(exp["first_response"]["denominator_tickets"], entry["den_list"], where + ".first_response.denominator_tickets")
    details = exp["overdue_unanswered"]["details"]
    _eq(len(details), entry["overdue_count"], where + ".overdue_unanswered.details.len")
    for i in range(len(details)):
        for field in ("ticket", "source", "ticket_id", "priority", "site", "team", "created", "due", "overdue_hours", "overdue_length"):
            _eq(details[i][field], entry["overdue_details"][i][field], "%s.overdue_details[%d].%s" % (where, i, field))


def check_numbers(exp, entry, where):
    pairs = [
        ("opening_open", entry["opening_open"]),
        ("new_tickets", entry["new_tickets"]),
        ("resolved", entry["resolved"]),
        ("reopened", entry["reopened"]),
        ("closing_open", entry["closing_open"]),
    ]
    for field, want in pairs:
        _eq(exp[field], want, where + "." + field)
    cons = exp["conservation"]
    for field in ("opening_open", "new_tickets", "resolved", "reopened", "closing_open"):
        _eq(cons[field], entry[field], where + ".conservation." + field)
    _eq(cons["balanced"], True, where + ".conservation.balanced")
    _eq(cons["expression"], entry["conservation"]["expression"], where + ".conservation.expression")
    fr = exp["first_response"]
    _eq(fr["numerator"], entry["num"], where + ".first_response.numerator")
    _eq(fr["denominator"], entry["den"], where + ".first_response.denominator")
    _eq(fr["rate_percent"], entry["rate"], where + ".first_response.rate_percent")
    _eq(fr["display"], entry["display"], where + ".first_response.display")
    _eq(fr["pending"], len(entry["pending_list"]), where + ".first_response.pending")
    _eq(fr["pending_tickets"], entry["pending_list"], where + ".first_response.pending_tickets")
    _eq(exp["pending"], len(entry["pending_list"]), where + ".pending")
    _eq(exp["pending_tickets"], entry["pending_list"], where + ".pending_tickets")
    ov = exp["overdue_unanswered"]
    _eq(ov["count"], entry["overdue_count"], where + ".overdue_unanswered.count")
    _eq(ov["tickets"], entry["overdue_tickets"], where + ".overdue_unanswered.tickets")


def check_site_bucket(exp, entry, where, compact):
    check_numbers(exp, entry, where)
    check_bucket_lists(exp, entry, where, compact)


def check_week_entry(exp, entry, agg, where, compact):
    for field in ("week_start", "week_end", "period_end", "period_end_local", "is_complete"):
        _eq(exp[field], entry[field], where + "." + field)
    check_numbers(exp, entry, where)
    check_bucket_lists(exp, entry, where, compact)
    _eq(list(exp["per_site"].keys()), list(SITES), where + ".per_site.keys")
    for site in SITES:
        check_site_bucket(exp["per_site"][site], agg["by_site"][site][entry["week_start"]], where + "." + site, compact)


def check_expected_weeks(expected, agg, where, compact=False):
    weeks = expected["weeks"]
    _eq(list(weeks.keys()), [e["week_start"] for e in agg["weeks"]], where + ".weeks.keys")
    for entry in agg["weeks"]:
        wk = entry["week_start"]
        check_week_entry(weeks[wk], entry, agg, where + "." + wk, compact)


def check_key_answers(expected, agg, where, full):
    answers = expected["key_answers"]
    _eq(list(answers.keys()), [e["week_start"] for e in agg["weeks"]], where + ".key_answers.keys")
    for entry in agg["weeks"]:
        wk = entry["week_start"]
        ka = answers[wk]
        w = where + ".key_answers." + wk
        pairs = [
            ("is_complete", entry["is_complete"]),
            ("period_end", entry["period_end"]),
            ("opening_open", entry["opening_open"]),
            ("new_tickets", entry["new_tickets"]),
            ("resolved", entry["resolved"]),
            ("reopened", entry["reopened"]),
            ("closing_open", entry["closing_open"]),
            ("conservation", entry["conservation"]["expression"]),
            ("first_response", entry["display"]),
            ("first_response_numerator", entry["num"]),
            ("first_response_denominator", entry["den"]),
            ("first_response_rate_percent", entry["rate"]),
            ("pending", len(entry["pending_list"])),
            ("pending_tickets", entry["pending_list"]),
            ("overdue_unanswered_count", entry["overdue_count"]),
            ("overdue_unanswered_tickets", entry["overdue_tickets"]),
        ]
        for field, want in pairs:
            _eq(ka[field], want, w + "." + field)
        _eq(ka["closing_open_tickets"], entry["closing_list"] if full else [], w + ".closing_open_tickets")


def check_state_bucket(got, entry, lists_included, where, name_key):
    pairs = [
        ("open_at_start", entry["opening_open"]),
        ("new_tickets", entry["new_tickets"]),
        ("resolved_count", entry["resolved"]),
        ("reopened_count", entry["reopened"]),
        ("open_at_end", entry["closing_open"]),
        ("first_reply_met", entry["num"]),
        ("first_reply_due", entry["den"]),
        ("first_reply_pending", len(entry["pending_list"])),
        ("overdue_unreplied", entry["overdue_count"]),
    ]
    for field, want in pairs:
        _eq(got[field], want, where + "." + field)
    _eq(got["conservation_ok"], True, where + ".conservation_ok")
    rate = got["first_reply_rate"]
    _eq(rate["numerator"], entry["num"], where + ".first_reply_rate.numerator")
    _eq(rate["denominator"], entry["den"], where + ".first_reply_rate.denominator")
    _eq(rate["rate_percent"], entry["rate"], where + ".first_reply_rate.rate_percent")
    _eq(rate["display"], entry["display"], where + ".first_reply_rate.display")
    list_fields = (
        ("new_tickets_list", entry["new_list"]),
        ("resolved_list", entry["resolved_list"]),
        ("reopened_list", entry["reopened_list"]),
        ("closing_open_tickets", entry["closing_list"]),
        ("met_tickets", entry["num_list"]),
        ("due_tickets", entry["den_list"]),
    )
    if lists_included:
        for field, want in list_fields:
            _eq(got[field], want, where + "." + field)
    else:
        for field, _want in list_fields:
            _eq(got[field], [], where + "." + field)
    _eq(got["pending_tickets"], entry["pending_list"], where + ".pending_tickets")
    _eq(got["overdue_tickets"], entry["overdue_tickets"], where + ".overdue_tickets")


def check_state(state, agg, lists_included, where):
    if agg["cutoff"] is None:
        for field in ("cutoff_utc", "cutoff_local"):
            _eq(state[field], None, where + "." + field)
        for field in ("ticket_count", "distinct_ticket_ids", "event_count"):
            _eq(state[field], 0, where + "." + field)
        _eq(state["materialized_weeks"], [], where + ".materialized_weeks")
        _eq(state["weeks"], [], where + ".weeks")
        _eq(state["lists_included"], lists_included, where + ".lists_included")
        return
    _eq(parse_ts(state["cutoff_utc"]), agg["cutoff"], where + ".cutoff_utc")
    _eq(state["cutoff_local"], local_text(agg["cutoff"]), where + ".cutoff_local")
    _eq(state["ticket_count"], agg["ticket_count"], where + ".ticket_count")
    _eq(state["distinct_ticket_ids"], agg["distinct_ticket_ids"], where + ".distinct_ticket_ids")
    _eq(state["event_count"], agg["event_count"], where + ".event_count")
    _eq(state["materialized_weeks"], [e["week_start"] for e in agg["weeks"]], where + ".materialized_weeks")
    _eq(state["lists_included"], lists_included, where + ".lists_included")
    _eq(len(state["weeks"]), len(agg["weeks"]), where + ".weeks.len")
    for sw, entry in zip(state["weeks"], agg["weeks"]):
        wk = entry["week_start"]
        w = where + "." + wk
        _eq(sw["week_start"], wk, w + ".week_start")
        _eq(sw["week_end"], entry["week_end"], w + ".week_end")
        _eq(parse_ts(sw["week_end_utc"]), week_end_dt(wk), w + ".week_end_utc")
        _eq(parse_ts(sw["period_end_utc"]), parse_ts(entry["period_end"]), w + ".period_end_utc")
        _eq(sw["period_end_local"], entry["period_end_local"], w + ".period_end_local")
        _eq(sw["is_complete"], entry["is_complete"], w + ".is_complete")
        check_state_bucket(sw["totals"], entry, lists_included, w + ".totals", None)
        _eq(set(sw["per_site"].keys()), set(SITE_CODES.values()), w + ".per_site.keys")
        for site in SITES:
            code = SITE_CODES[site]
            bucket = sw["per_site"][code]
            _eq(bucket["site_name"], site, w + ".per_site." + code + ".site_name")
            check_state_bucket(bucket, agg["by_site"][site][wk], lists_included, w + ".per_site." + code, None)
        _eq(set(sw["per_team"].keys()), set(TEAM_CODES.values()), w + ".per_team.keys")
        for team in TEAMS:
            code = TEAM_CODES[team]
            bucket = sw["per_team"][code]
            _eq(bucket["team_name"], team, w + ".per_team." + code + ".team_name")
            check_state_bucket(bucket, agg["by_team"][team][wk], lists_included, w + ".per_team." + code, None)


# ---------------------------------------------------------------------------
# Hand-computed anchors (derived by hand from the fixture specs, not from code)
# ---------------------------------------------------------------------------

def a(opening, new, resolved, reopened, closing, num, den, display, pending=None, overdue=None, closing_list=None):
    out = {
        "opening_open": opening, "new_tickets": new, "resolved": resolved,
        "reopened": reopened, "closing_open": closing, "num": num, "den": den,
        "display": display,
    }
    if pending is not None:
        out["pending_list"] = list(pending)
    if overdue is not None:
        out["overdue_tickets"] = list(overdue)
    if closing_list is not None:
        out["closing_list"] = list(closing_list)
    return out


ZERO = a(0, 0, 0, 0, 0, 0, 0, "暂无到期样本", [], [], [])

ANCHORS = {
    "golden": {
        "weeks": {
            "2026-05-25": a(0, 1, 0, 0, 1, 0, 1, "0/1 = 0.00%", [], ["A"], ["A"]),
            "2026-06-01": a(1, 4, 2, 1, 4, 1, 3, "1/3 = 33.33%", ["E"], ["A", "D"], ["A", "C", "D", "E"]),
            "2026-06-08": a(4, 1, 0, 0, 5, 0, 0, "暂无到期样本", ["F"], ["A", "D"], ["A", "C", "D", "E", "F"]),
        },
        "per_site": {
            "2026-05-25": {"华东站点": a(0, 1, 0, 0, 1, 0, 1, "0/1 = 0.00%", [], ["A"], ["A"])},
            "2026-06-01": {
                "华东站点": a(1, 2, 1, 0, 2, 1, 1, "1/1 = 100.00%", ["E"], ["A"], ["A", "E"]),
                "华南站点": a(0, 1, 0, 0, 1, 0, 1, "0/1 = 0.00%", [], ["D"], ["D"]),
                "华北站点": a(0, 1, 1, 1, 1, 0, 1, "0/1 = 0.00%", [], [], ["C"]),
            },
            "2026-06-08": {
                "华东站点": a(2, 0, 0, 0, 2, 0, 0, "暂无到期样本", [], ["A"], ["A", "E"]),
                "华南站点": a(1, 1, 0, 0, 2, 0, 0, "暂无到期样本", ["F"], ["D"], ["D", "F"]),
                "华北站点": a(1, 0, 0, 0, 1, 0, 0, "暂无到期样本", [], [], ["C"]),
            },
        },
    },
    "late": {
        "weeks": {
            "2026-05-25": a(0, 1, 0, 0, 1, 0, 1, "0/1 = 0.00%", [], ["A"], ["A"]),
            "2026-06-01": a(1, 4, 2, 1, 4, 2, 3, "2/3 = 66.67%", ["E"], ["A"], ["A", "C", "D", "E"]),
            "2026-06-08": a(4, 1, 0, 0, 5, 0, 0, "暂无到期样本", ["F"], ["A"], ["A", "C", "D", "E", "F"]),
        },
        "per_site": {
            "2026-05-25": {"华东站点": a(0, 1, 0, 0, 1, 0, 1, "0/1 = 0.00%", [], ["A"], ["A"])},
            "2026-06-01": {
                "华东站点": a(1, 2, 1, 0, 2, 1, 1, "1/1 = 100.00%", ["E"], ["A"], ["A", "E"]),
                "华南站点": a(0, 1, 0, 0, 1, 1, 1, "1/1 = 100.00%", [], [], ["D"]),
                "华北站点": a(0, 1, 1, 1, 1, 0, 1, "0/1 = 0.00%", [], [], ["C"]),
            },
            "2026-06-08": {
                "华东站点": a(2, 0, 0, 0, 2, 0, 0, "暂无到期样本", [], ["A"], ["A", "E"]),
                "华南站点": a(1, 1, 0, 0, 2, 0, 0, "暂无到期样本", ["F"], [], ["D", "F"]),
                "华北站点": a(1, 0, 0, 0, 1, 0, 0, "暂无到期样本", [], [], ["C"]),
            },
        },
    },
    "pending": {
        "weeks": {
            "2025-12-01": a(0, 2, 0, 0, 2, 0, 0, "暂无到期样本", ["PEND-01", "PEND-02"], [], ["PEND-01", "PEND-02"]),
        },
        "per_site": {
            "2025-12-01": {
                "华东站点": a(0, 2, 0, 0, 2, 0, 0, "暂无到期样本", ["PEND-01", "PEND-02"], [], ["PEND-01", "PEND-02"]),
            },
        },
    },
    "pending_only": {
        "weeks": {
            "2026-06-01": a(0, 1, 0, 0, 1, 0, 0, "暂无到期样本", ["T-7001"], [], ["T-7001"]),
        },
        "per_site": {
            "2026-06-01": {"华东站点": a(0, 1, 0, 0, 1, 0, 0, "暂无到期样本", ["T-7001"], [], ["T-7001"])},
        },
    },
    "boundary": {
        "weeks": {
            "2026-06-01": a(0, 1, 0, 0, 1, 0, 0, "暂无到期样本", ["T-9101"], [], ["T-9101"]),
            "2026-06-08": a(1, 1, 0, 0, 2, 0, 0, "暂无到期样本", ["T-9102"], [], ["T-9101", "T-9102"]),
        },
        "per_site": {
            "2026-06-01": {"华东站点": a(0, 1, 0, 0, 1, 0, 0, "暂无到期样本", ["T-9101"], [], ["T-9101"])},
            "2026-06-08": {
                "华东站点": a(1, 0, 0, 0, 1, 0, 0, "暂无到期样本", [], [], ["T-9101"]),
                "华南站点": a(0, 1, 0, 0, 1, 0, 0, "暂无到期样本", ["T-9102"], [], ["T-9102"]),
            },
        },
    },
    "edge": {
        "weeks": {
            "2026-09-07": a(0, 6, 4, 0, 2, 3, 5, "3/5 = 60.00%", ["helpdesk:T-1005"], ["portal:T-1001"], ["helpdesk:T-1005", "portal:T-1001"]),
            "2026-09-14": a(2, 0, 0, 1, 3, 0, 0, "暂无到期样本", [], ["portal:T-1001"], ["helpdesk:T-1002", "helpdesk:T-1005", "portal:T-1001"]),
        },
        "per_site": {
            "2026-09-07": {
                "华东站点": a(0, 3, 3, 0, 0, 2, 3, "2/3 = 66.67%", [], [], []),
                "华南站点": a(0, 2, 0, 0, 2, 0, 1, "0/1 = 0.00%", ["helpdesk:T-1005"], ["portal:T-1001"], ["helpdesk:T-1005", "portal:T-1001"]),
                "华北站点": a(0, 1, 1, 0, 0, 1, 1, "1/1 = 100.00%", [], [], []),
            },
            "2026-09-14": {
                "华东站点": a(0, 0, 0, 0, 0, 0, 0, "暂无到期样本", [], [], []),
                "华南站点": a(2, 0, 0, 0, 2, 0, 0, "暂无到期样本", [], ["portal:T-1001"], ["helpdesk:T-1005", "portal:T-1001"]),
                "华北站点": a(0, 0, 0, 1, 1, 0, 0, "暂无到期样本", [], [], ["helpdesk:T-1002"]),
            },
        },
    },
    "custom_week": {
        "weeks": {
            "2026-09-07": a(0, 5, 4, 1, 2, 3, 4, "3/4 = 75.00%", ["helpdesk:T-9004"], [], ["helpdesk:T-9001", "helpdesk:T-9004"]),
            "2026-09-14": a(2, 0, 0, 1, 3, 0, 0, "暂无到期样本", [], ["helpdesk:T-9004"], ["email:T-9001", "helpdesk:T-9001", "helpdesk:T-9004"]),
        },
        "per_site": {
            "2026-09-07": {
                "华东站点": a(0, 2, 2, 1, 1, 2, 2, "2/2 = 100.00%", [], [], ["helpdesk:T-9001"]),
                "华南站点": a(0, 2, 2, 0, 0, 1, 2, "1/2 = 50.00%", [], [], []),
                "华北站点": a(0, 1, 0, 0, 1, 0, 0, "暂无到期样本", ["helpdesk:T-9004"], [], ["helpdesk:T-9004"]),
            },
            "2026-09-14": {
                "华东站点": a(1, 0, 0, 1, 2, 0, 0, "暂无到期样本", [], [], ["email:T-9001", "helpdesk:T-9001"]),
                "华北站点": a(1, 0, 0, 0, 1, 0, 0, "暂无到期样本", [], ["helpdesk:T-9004"], ["helpdesk:T-9004"]),
            },
        },
    },
    "big": {
        "weeks": {
            "2026-05-25": a(0, 1, 0, 0, 1, 0, 1, "0/1 = 0.00%", [], ["helpdesk:A"], ["helpdesk:A"]),
            "2026-06-01": a(1, 4, 2, 1, 4, 2, 3, "2/3 = 66.67%", ["helpdesk:E"], ["helpdesk:A"], ["helpdesk:A", "helpdesk:C", "helpdesk:D", "helpdesk:E"]),
            "2026-07-13": {"closing_open": 4180},
            "2026-07-20": {
                "opening_open": 4180, "new_tickets": 1, "resolved": 0, "reopened": 0,
                "closing_open": 4181, "num": 0, "den": 0, "display": "暂无到期样本",
                "pending_list": ["helpdesk:BIG-BND-01"],
            },
        },
        "per_site": {
            "2026-05-25": {"华东站点": a(0, 1, 0, 0, 1, 0, 1, "0/1 = 0.00%", [], ["helpdesk:A"], ["helpdesk:A"])},
            "2026-06-01": {
                "华东站点": a(1, 2, 1, 0, 2, 1, 1, "1/1 = 100.00%", ["helpdesk:E"], ["helpdesk:A"], ["helpdesk:A", "helpdesk:E"]),
                "华南站点": a(0, 1, 0, 0, 1, 1, 1, "1/1 = 100.00%", [], [], ["helpdesk:D"]),
                "华北站点": a(0, 1, 1, 1, 1, 0, 1, "0/1 = 0.00%", [], [], ["helpdesk:C"]),
            },
        },
    },
}


def check_anchor_entry(entry, want, where):
    for field, expected in want.items():
        _eq(entry[field], expected, where + "." + field)


def check_anchors(agg, spec, where):
    for wk, want in spec.get("weeks", {}).items():
        check_anchor_entry(agg["by_week"][wk], want, where + ".weeks." + wk)
    for wk, sites in spec.get("per_site", {}).items():
        for site in SITES:
            entry = agg["by_site"][site][wk]
            check_anchor_entry(entry, sites.get(site, ZERO), where + ".per_site." + wk + "." + site)


# ---------------------------------------------------------------------------
# 1. Generator module + CSV contract
# ---------------------------------------------------------------------------

class TestGeneratorSource(unittest.TestCase):
    def test_public_api(self):
        self.assertTrue(callable(generate.generate_profile))
        self.assertTrue(callable(generate.generate_all))
        self.assertTrue(callable(generate.build_expected))
        self.assertTrue(callable(generate.main))
        self.assertEqual(set(generate.ALL_FIXTURES), set(ALL))
        self.assertEqual(len(generate.ALL_FIXTURES), 10)
        self.assertEqual(generate.DEFAULT_SEED, SEED)
        self.assertEqual(generate.GENERATED_AT, GENERATED_AT)

    def test_generator_uses_standard_library_only(self):
        source = (REPO / "src" / "generate.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        third_party = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    root = alias.name.split(".")[0]
                    if root not in sys.stdlib_module_names:
                        third_party.add(root)
            elif isinstance(node, ast.ImportFrom):
                if node.level:
                    third_party.add("." * node.level + (node.module or ""))
                else:
                    root = (node.module or "").split(".")[0]
                    if root not in sys.stdlib_module_names:
                        third_party.add(root)
        self.assertEqual(sorted(third_party), [], "src/generate.py must use the standard library only")
        self.assertNotIn("src.load", source)
        self.assertNotIn("src.rules", source)
        self.assertNotIn("src.timeutil", source)


class TestCsvContract(unittest.TestCase):
    def test_fixture_directories_and_files_exist(self):
        self.assertTrue(FIXTURES.is_dir())
        for name in ALL:
            with self.subTest(fixture=name):
                d = fixture_path(name)
                for fname in ("events.csv", "manifest.json", "expected.json", "EXPECTED.md"):
                    self.assertTrue((d / fname).is_file(), "%s/%s missing" % (d, fname))
        self.assertTrue((FIXTURES / "README.md").is_file())
        self.assertTrue((FIXTURES / "MANIFEST.json").is_file())
        self.assertTrue(DOCS_FIXTURES.is_file())

    def test_header_and_nine_columns(self):
        for name in ALL:
            with self.subTest(fixture=name):
                ds = dataset(name)
                self.assertEqual(ds.header, HEADER)
                for idx, cols in enumerate(ds.data_rows, start=1):
                    if name == "bad_mixed" and idx in (4,):
                        self.assertEqual(len(cols), 8, "J row must be malformed")
                        continue
                    self.assertEqual(len(cols), 9, "row %d of %s must have 9 columns" % (idx, name))
                if name != "bad_mixed":
                    self.assertEqual(len(ds.records), len(ds.data_rows))
                    self.assertEqual(ds.malformed, [])

    def test_utf8_no_bom_and_lf_line_endings(self):
        for name in ALL:
            with self.subTest(fixture=name):
                raw = dataset(name).raw
                self.assertFalse(raw.startswith(b"\xef\xbb\xbf"), "BOM found")
                self.assertNotIn(b"\r", raw, "CR found (must be LF only)")
                text = raw.decode("utf-8")
                self.assertTrue(text.endswith("\n"), "file must end with LF")
                self.assertNotIn("\n\n", text, "blank lines are not allowed")

    def test_timestamps_carry_explicit_offset(self):
        for name in ALL:
            with self.subTest(fixture=name):
                for rec in dataset(name).records:
                    for field in ("occurred_at", "ingested_at"):
                        raw = rec[field]
                        self.assertTrue(raw.endswith("Z") or raw[-6] in ("+", "-"),
                                        "%s row %d %s lacks explicit offset: %r" % (name, rec["_data_row"], field, raw))
                        parsed = parse_ts(raw)
                        self.assertIsNotNone(parsed.tzinfo)

    def test_enumerations_and_dimension_values(self):
        for name in ALL:
            with self.subTest(fixture=name):
                for rec in dataset(name).records:
                    self.assertIn(rec["source"], SOURCES)
                    self.assertIn(rec["event_type"], EVENT_TYPES)
                    if name != "bad_mixed":
                        self.assertIn(rec["priority"], PRIORITIES)
                    if name != "bad_mixed":
                        self.assertIn(rec["site"], SITES)
                        self.assertIn(rec["team"], TEAMS)
                        self.assertTrue(rec["ticket_id"])
                        self.assertTrue(rec["event_id"])

    def test_event_id_unique_per_fixture(self):
        for name in ALL:
            with self.subTest(fixture=name):
                records = dataset(name).records
                keys = [(r["source"], r["event_id"]) for r in records]
                self.assertEqual(len(keys), len(set(keys)), "duplicate event_id in " + name)

    def test_event_id_chain(self):
        golden_ids = [r["event_id"] for r in dataset("golden").records]
        late_ids = [r["event_id"] for r in dataset("late").records]
        self.assertEqual(len(set(golden_ids) | set(late_ids)), 12)
        self.assertEqual(set(golden_ids) & set(late_ids), set())
        all_ids = Counter()
        for name in ALL:
            for rec in dataset(name).records:
                all_ids[(rec["source"], rec["event_id"])] += 1
        dup_keys = {k for k, n in all_ids.items() if n > 1}
        expected_dups = {(r["source"], r["event_id"]) for r in dataset("golden").records}
        expected_dups |= {(r["source"], r["event_id"]) for r in dataset("late").records}
        self.assertEqual(dup_keys, expected_dups, "only golden/late events (embedded in big, re-used by conflict) may repeat")

    def test_rows_sorted_by_occurred_source_event_id(self):
        for name in ALL:
            if name == "bad_mixed":
                continue
            with self.subTest(fixture=name):
                records = dataset(name).records
                self.assertEqual(len(records), len(dataset(name).data_rows))
                sort_keys = [(r["_occurred"], r["source"], r["event_id"]) for r in records]
                self.assertEqual(sort_keys, sorted(sort_keys), "rows must be sorted by occurred_at, source, event_id")

    def test_ingested_at_not_before_occurred_at(self):
        for name in ALL:
            with self.subTest(fixture=name):
                for rec in dataset(name).records:
                    self.assertGreaterEqual(rec["_ingested"], rec["_occurred"],
                                            "%s row %d: ingested before occurred" % (name, rec["_data_row"]))

    def test_state_machine_and_attributes_for_clean_fixtures(self):
        for name in CLEAN + ("late",):
            records = list(dataset(name).records)
            if name == "late":
                records = sorted(
                    dataset("golden").records + dataset("late").records,
                    key=lambda r: (r["_occurred"], r["source"], r["event_id"]),
                )
            with self.subTest(fixture=name):
                self.assertEqual(clean_problems(records), [], "state machine / attribute violation")
        # conflict alone starts with a REPLY, and golden+conflict repeats event keys.
        self.assertNotEqual(clean_problems(dataset("conflict").records), [])
        merged = sorted(
            dataset("golden").records + dataset("conflict").records,
            key=lambda r: (r["_occurred"], r["source"], r["event_id"]),
        )
        self.assertNotEqual(clean_problems(merged), [])
        # bad_mixed: only H-01, H-02, I-01 are contract-valid rows.
        valid = dataset("bad_mixed").valid_records()
        self.assertEqual([(r["ticket_id"], r["event_type"]) for r in valid],
                         [("H", "CREATE"), ("H", "REPLY"), ("I", "CREATE")])
        self.assertEqual(clean_problems(valid), [])

    def test_golden_exact_rows(self):
        ds = dataset("golden")
        self.assertEqual(len(ds.records), 11)
        expected = [
            ("A", "CREATE", "2026-05-31T22:00:00+08:00"),
            ("B", "CREATE", "2026-06-01T00:00:00+08:00"),
            ("B", "REPLY", "2026-06-01T01:00:00+08:00"),
            ("B", "RESOLVE", "2026-06-01T02:00:00+08:00"),
            ("C", "CREATE", "2026-06-02T10:00:00+08:00"),
            ("C", "REPLY", "2026-06-02T11:01:00+08:00"),
            ("C", "RESOLVE", "2026-06-02T12:00:00+08:00"),
            ("C", "REOPEN", "2026-06-03T09:00:00+08:00"),
            ("D", "CREATE", "2026-06-04T09:00:00+08:00"),
            ("E", "CREATE", "2026-06-07T23:30:00+08:00"),
            ("F", "CREATE", "2026-06-08T00:00:00+08:00"),
        ]
        got = [(r["ticket_id"], r["event_type"], r["occurred_at"]) for r in ds.records]
        self.assertEqual(got, expected)
        attrs = {
            "A": ("华东站点", "实施一组", "P1"),
            "B": ("华东站点", "实施一组", "P1"),
            "C": ("华北站点", "实施二组", "P1"),
            "D": ("华南站点", "实施三组", "P1"),
            "E": ("华东站点", "实施一组", "P2"),
            "F": ("华南站点", "实施三组", "P1"),
        }
        for rec in ds.records:
            self.assertEqual(rec["source"], "helpdesk")
            self.assertEqual((rec["site"], rec["team"], rec["priority"]), attrs[rec["ticket_id"]])
            delta = (rec["_ingested"] - rec["_occurred"]).total_seconds()
            self.assertTrue(0 < delta <= 60, "golden ingested_at must be within 60s after occurred_at")

    def test_late_exact_row(self):
        ds = dataset("late")
        self.assertEqual(len(ds.records), 1)
        rec = ds.records[0]
        self.assertEqual(rec["source"], "helpdesk")
        self.assertEqual(rec["ticket_id"], "D")
        self.assertEqual(rec["event_type"], "REPLY")
        self.assertEqual(rec["priority"], "P1")
        self.assertEqual((rec["site"], rec["team"]), ("华南站点", "实施三组"))
        self.assertEqual(rec["occurred_at"], "2026-06-04T09:30:00+08:00")
        self.assertEqual(rec["ingested_at"], "2026-06-12T10:00:00+08:00")
        self.assertNotIn(rec["event_id"], {r["event_id"] for r in dataset("golden").records})
        # Attribution is by occurred_at (week 2026-06-01), not by ingested_at (week 2026-06-08).
        self.assertEqual(beijing_week_key(rec["_occurred"]), "2026-06-01")
        self.assertEqual(beijing_week_key(rec["_ingested"]), "2026-06-08")

    def test_pending_exact_rows(self):
        ds = dataset("pending")
        self.assertEqual(len(ds.records), 2)
        got = [(r["ticket_id"], r["occurred_at"], r["priority"], r["site"], r["team"], r["source"], r["event_type"]) for r in ds.records]
        self.assertEqual(got, [
            ("PEND-01", "2025-12-07T23:00:00+08:00", "P2", "华东站点", "实施一组", "helpdesk", "CREATE"),
            ("PEND-02", "2025-12-07T23:30:00+08:00", "P2", "华东站点", "实施一组", "helpdesk", "CREATE"),
        ])
        self.assertEqual({beijing_week_key(r["_occurred"]) for r in ds.records}, {"2025-12-01"})

    def test_pending_only_exact_row(self):
        ds = dataset("pending_only")
        self.assertEqual(len(ds.records), 1)
        rec = ds.records[0]
        self.assertEqual((rec["ticket_id"], rec["event_type"], rec["priority"], rec["site"], rec["team"]),
                         ("T-7001", "CREATE", "P2", "华东站点", "实施一组"))
        self.assertEqual(rec["occurred_at"], "2026-06-07T23:30:00+08:00")
        self.assertEqual(beijing_week_key(rec["_occurred"]), "2026-06-01")

    def test_boundary_rows(self):
        ds = dataset("boundary")
        self.assertEqual(len(ds.records), 2)
        t1, t2 = ds.records
        self.assertEqual((t1["ticket_id"], t1["occurred_at"]), ("T-9101", "2026-06-07T23:59:59+08:00"))
        self.assertEqual(beijing_week_key(t1["_occurred"]), "2026-06-01")
        self.assertEqual(t1["ingested_at"], "2026-06-08T00:00:04+08:00")
        self.assertEqual(beijing_week_key(t1["_ingested"]), "2026-06-08", "ingested_at crossing the week boundary must not move attribution")
        self.assertEqual((t2["ticket_id"], t2["occurred_at"]), ("T-9102", "2026-06-08T00:00:00+08:00"))
        self.assertEqual(beijing_week_key(t2["_occurred"]), "2026-06-08")


class TestEdgeAndCustomCsv(unittest.TestCase):
    def test_edge_rows_and_features(self):
        ds = dataset("edge")
        self.assertEqual(len(ds.records), 15)
        weeks = {beijing_week_key(r["_occurred"]) for r in ds.records}
        self.assertEqual(weeks, {"2026-09-07", "2026-09-14"})
        for rec in ds.records:
            self.assertGreaterEqual(rec["_occurred_bj"], datetime(2026, 9, 7, 0, 0, tzinfo=BJ))
            self.assertLess(rec["_occurred_bj"], datetime(2026, 9, 21, 0, 0, tzinfo=BJ))
        offsets = {offset_of(r["occurred_at"]) for r in ds.records} | {offset_of(r["ingested_at"]) for r in ds.records}
        self.assertTrue({"+08:00", "+00:00", "Z", "-05:00"} <= offsets, "edge must mix offsets: %r" % (offsets,))
        groups = ticket_groups(ds.records, "source")
        self.assertEqual(clean_problems(ds.records), [])
        # (a) same ticket_id T-1001 from two sources stays two independent tickets.
        self.assertIn(("email", "T-1001"), groups)
        self.assertIn(("portal", "T-1001"), groups)
        self.assertEqual(groups[("email", "T-1001")]["rows"][0]["priority"], "P1")
        self.assertEqual(groups[("portal", "T-1001")]["rows"][0]["priority"], "P1")
        self.assertEqual(clean_problems(ds.records), [])
        # (b) cross-week reopen: helpdesk T-1002 created in 09-07, reopened in 09-14.
        reopen = [r for r in groups[("helpdesk", "T-1002")]["rows"] if r["event_type"] == "REOPEN"]
        self.assertEqual(len(reopen), 1)
        self.assertEqual(beijing_week_key(reopen[0]["_occurred"]), "2026-09-14")
        self.assertEqual(reopen[0]["occurred_at"], "2026-09-13T16:00:00Z")
        self.assertEqual(groups[("helpdesk", "T-1002")]["rows"][0]["occurred_at"], "2026-09-06T16:30:00Z")
        self.assertEqual(beijing_week_key(parse_ts("2026-09-06T16:30:00Z")), "2026-09-07")
        # (c) P2 exactly 4h vs 1s over.
        for tid, delay in (("T-1003", 14400), ("T-1004", 14401)):
            rows = groups[("helpdesk", tid)]["rows"]
            self.assertEqual(rows[0]["priority"], "P2")
            first = rows[0]["_occurred"]
            reply = [r for r in rows if r["event_type"] == "REPLY"][0]["_occurred"]
            self.assertEqual((reply - first).total_seconds(), delay)
        # -05:00 local wall clock maps to Beijing 09-08 09:00 / 13:00:01 / 09-13 23:59:59.
        t1004 = groups[("helpdesk", "T-1004")]["rows"]
        self.assertEqual(t1004[0]["occurred_at"], "2026-09-07T20:00:00-05:00")
        self.assertEqual(local_text(t1004[0]["_occurred"]), "2026-09-08 09:00")
        reply4 = [r for r in t1004 if r["event_type"] == "REPLY"][0]
        self.assertEqual(reply4["occurred_at"], "2026-09-08T00:00:01-05:00")
        self.assertEqual(local_text(reply4["_occurred"]), "2026-09-08 13:00")
        resolve4 = [r for r in t1004 if r["event_type"] == "RESOLVE"][0]
        self.assertEqual(beijing_week_key(resolve4["_occurred"]), "2026-09-07")
        # (d) P2 created Sunday 23:30 with no reply -> pending, not overdue.
        t1005 = groups[("helpdesk", "T-1005")]["rows"]
        self.assertEqual([r["event_type"] for r in t1005], ["CREATE"])
        self.assertEqual(t1005[0]["priority"], "P2")
        self.assertEqual(local_text(t1005[0]["_occurred"]), "2026-09-13 23:30")
        self.assertEqual(beijing_week_key(t1005[0]["_occurred"]), "2026-09-07")

    def test_custom_week_rows(self):
        ds = dataset("custom_week")
        self.assertEqual(len(ds.records), 15)
        self.assertEqual(clean_problems(ds.records), [])
        groups = ticket_groups(ds.records, "source")
        self.assertEqual(set(groups), {
            ("helpdesk", "T-9001"), ("email", "T-9001"), ("helpdesk", "T-9002"),
            ("helpdesk", "T-9003"), ("helpdesk", "T-9004"),
        })
        self.assertEqual(beijing_week_key(parse_ts("2026-09-14T09:00:00+08:00")), "2026-09-14")
        self.assertEqual(groups[("email", "T-9001")]["rows"][-1]["event_type"], "REOPEN")
        # P2 exactly 4h hits, 1s over misses; T-9004 Sunday 23:30 pending.
        for tid, delay in (("T-9002", 14400), ("T-9003", 14401)):
            rows = groups[("helpdesk", tid)]["rows"]
            reply = [r for r in rows if r["event_type"] == "REPLY"][0]["_occurred"]
            self.assertEqual((reply - rows[0]["_occurred"]).total_seconds(), delay)
        self.assertEqual(local_text(groups[("helpdesk", "T-9004")]["rows"][0]["_occurred"]), "2026-09-13 23:30")

    def test_conflict_and_bad_mixed_raw_rows(self):
        conflict = dataset("conflict")
        self.assertEqual(len(conflict.records), 3)
        self.assertEqual([r["event_id"] for r in conflict.records],
                         ["EVT-HELPDESK-B-02", "EVT-HELPDESK-G-01", "EVT-HELPDESK-E-01"])
        bad = dataset("bad_mixed")
        self.assertEqual(len(bad.data_rows), 18)
        self.assertEqual(len(bad.records), 16)
        self.assertEqual([d for d, _reason in bad.malformed], [4, 5])
        by_ticket = defaultdict(list)
        for rec in bad.records:
            by_ticket[rec["ticket_id"]].append(rec)
        self.assertIn("P3", {r["priority"] for r in bad.records})
        self.assertEqual([r["event_type"] for r in by_ticket["M"]], ["RESOLVE"])
        self.assertEqual([r["event_type"] for r in by_ticket["N"]], ["CREATE", "RESOLVE", "REOPEN"])
        self.assertEqual(by_ticket["N"][1]["_occurred"], by_ticket["N"][2]["_occurred"])
        self.assertEqual([r["event_type"] for r in by_ticket["O"]], ["CREATE", "REPLY", "RESOLVE", "REPLY"])
        self.assertEqual([r["event_type"] for r in by_ticket["P"]], ["CREATE", "REOPEN"])
        q = by_ticket["Q"]
        self.assertEqual([r["event_type"] for r in q], ["CREATE", "REPLY"])
        self.assertNotEqual(q[0]["site"], q[1]["site"])


def offset_of(ts):
    if ts.endswith("Z"):
        return "Z"
    return ts[-6:]


# ---------------------------------------------------------------------------
# 2. Big dataset (M10: 8 complete weeks, >= 10,000 distinct tickets, 3 sites)
# ---------------------------------------------------------------------------

BIG_WEEK_KEYS = (
    "2026-05-25", "2026-06-01", "2026-06-08", "2026-06-15",
    "2026-06-22", "2026-06-29", "2026-07-06", "2026-07-13", "2026-07-20",
)
BIG_HORIZON = datetime(2026, 7, 20, 0, 0, tzinfo=BJ)
BIG_LATEST_INGESTED = datetime(2026, 7, 20, 0, 5, tzinfo=BJ)

_EXPECTED = {}
_MANIFEST = {}


def expected_of(name):
    if name not in _EXPECTED:
        _EXPECTED[name] = read_json(fixture_path(name, "expected.json"))
    return _EXPECTED[name]


def manifest_of(name):
    if name not in _MANIFEST:
        _MANIFEST[name] = read_json(fixture_path(name, "manifest.json"))
    return _MANIFEST[name]


def row_tuple(rec):
    return tuple(rec[h] for h in HEADER)


class TestBigDataset(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ds = dataset("big")
        cls.records = cls.ds.records
        cls.groups = ticket_groups(cls.records, "source")
        cls.by_week_rows = Counter(beijing_week_key(r["_occurred"]) for r in cls.records)
        cls.create_rows = [r for r in cls.records if r["event_type"] == "CREATE"]
        cls.by_week_create = Counter(beijing_week_key(r["_occurred"]) for r in cls.create_rows)

    def test_scale(self):
        self.assertEqual(len(self.records), 29826)
        self.assertEqual(len(self.groups), 10507)
        self.assertEqual(len({r["ticket_id"] for r in self.records}), 10447)
        t_ids = {r["ticket_id"] for r in self.records if r["ticket_id"].startswith("T-")}
        self.assertEqual(len(t_ids), 10440)
        self.assertEqual(len(self.create_rows), 10507)
        self.assertEqual(sum(1 for r in self.records if r["event_type"] == "REOPEN"), 151)

    def test_week_windows(self):
        self.assertEqual(sorted(self.by_week_rows), list(BIG_WEEK_KEYS))
        self.assertEqual(self.by_week_rows["2026-05-25"], 1)
        self.assertEqual(self.by_week_rows["2026-06-01"], 10)
        self.assertEqual(self.by_week_rows["2026-07-20"], 1)
        self.assertEqual(self.by_week_create["2026-05-25"], 1)
        self.assertEqual(self.by_week_create["2026-06-01"], 4)
        self.assertEqual(self.by_week_create["2026-07-20"], 1)
        self.assertEqual(sum(self.by_week_create[w] for w in BIG_WEEK_KEYS[2:8]), 10501)
        self.assertEqual(sum(self.by_week_create.values()), 10507)
        # Random tickets (T-*) are only created in the six random weeks 06-08..07-13.
        random_weeks = {beijing_week_key(r["_occurred"]) for r in self.create_rows if r["ticket_id"].startswith("T-")}
        self.assertTrue(random_weeks <= set(BIG_WEEK_KEYS[2:8]), random_weeks)

    def test_hand_made_rows(self):
        golden_tuples = [row_tuple(r) for r in dataset("golden").records]
        late_tuples = [row_tuple(r) for r in dataset("late").records]
        af_rows = [r for r in self.records if r["ticket_id"] in {"A", "B", "C", "D", "E", "F"}]
        self.assertEqual(len(af_rows), 12)
        self.assertTrue(all(r["source"] == "helpdesk" for r in af_rows))
        self.assertEqual(sorted(row_tuple(r) for r in af_rows), sorted(golden_tuples + late_tuples))
        # 05-25 week contains only A CREATE; 06-01 week contains exactly B/C/D/E + late D REPLY.
        w0525 = [r for r in self.records if beijing_week_key(r["_occurred"]) == "2026-05-25"]
        self.assertEqual([row_tuple(r) for r in w0525], [row_tuple(r) for r in dataset("golden").records if r["ticket_id"] == "A"])
        w0601 = [r for r in self.records if beijing_week_key(r["_occurred"]) == "2026-06-01"]
        self.assertEqual(sorted({r["ticket_id"] for r in w0601}), ["B", "C", "D", "E"])
        self.assertTrue(all(r["source"] == "helpdesk" for r in w0601))
        bnd = [r for r in self.records if r["ticket_id"] == "BIG-BND-01"]
        self.assertEqual(len(bnd), 1)
        b = bnd[0]
        self.assertEqual((b["source"], b["event_id"], b["event_type"], b["priority"], b["site"], b["team"]),
                         ("helpdesk", "EVT-HELPDESK-BIG-BND-01-01", "CREATE", "P1", "华东站点", "实施一组"))
        self.assertEqual(b["occurred_at"], "2026-07-20T00:00:00+08:00")
        self.assertEqual(b["ingested_at"], "2026-07-20T00:00:30+08:00")

    def test_horizon_and_occurred_window(self):
        occ = [r["_occurred_bj"] for r in self.records]
        self.assertEqual(min(occ), datetime(2026, 5, 31, 22, 0, tzinfo=BJ))
        self.assertEqual(max(occ), BIG_HORIZON)
        self.assertTrue(all(o >= datetime(2026, 5, 25, 0, 0, tzinfo=BJ) for o in occ))
        at_horizon = [r for r in self.records if r["_occurred_bj"] >= BIG_HORIZON]
        self.assertEqual([r["ticket_id"] for r in at_horizon], ["BIG-BND-01"])
        others = [r for r in self.records if r["ticket_id"] != "BIG-BND-01"]
        self.assertTrue(all(r["_occurred_bj"] < BIG_HORIZON for r in others))
        self.assertTrue(all(r["_occurred_bj"] < datetime(2026, 7, 20, 0, 0, tzinfo=BJ) or r["ticket_id"] == "BIG-BND-01" for r in self.records))

    def test_ingested_window(self):
        for r in self.records:
            self.assertGreaterEqual(r["_ingested"], r["_occurred"], "row %d ingested before occurred" % r["_data_row"])
            self.assertLessEqual(r["_ingested"].astimezone(BJ), BIG_LATEST_INGESTED)
            if r["event_id"] == "EVT-HELPDESK-D-02":
                # Late fixture row kept verbatim (occurred/ingested identical to fixtures/late): ingested 8 days later.
                self.assertEqual((r["_ingested"] - r["_occurred"]).total_seconds(), 693000)
            else:
                self.assertLessEqual((r["_ingested"] - r["_occurred"]).total_seconds(), 600)
        self.assertEqual(min(r["_ingested"].astimezone(BJ) for r in self.records), datetime(2026, 5, 31, 22, 0, 20, tzinfo=BJ))
        self.assertEqual(max(r["_ingested"].astimezone(BJ) for r in self.records), BIG_LATEST_INGESTED)

    def test_dimensions_and_priority_mix(self):
        self.assertEqual({r["site"] for r in self.records}, set(SITES))
        self.assertEqual({r["team"] for r in self.records}, set(TEAMS))
        self.assertEqual({r["source"] for r in self.records}, SOURCES)
        self.assertEqual({r["event_type"] for r in self.records}, EVENT_TYPES)
        self.assertEqual({r["priority"] for r in self.records}, PRIORITIES)
        p1 = sum(1 for r in self.create_rows if r["priority"] == "P1")
        p2 = sum(1 for r in self.create_rows if r["priority"] == "P2")
        self.assertEqual(p1 + p2, len(self.create_rows))
        share = p1 / len(self.create_rows)
        self.assertTrue(0.55 <= share <= 0.65, "P1 share %.3f out of 55..65%%" % share)
        # All three sources create tickets; helpdesk keeps the historical majority.
        by_source = Counter(r["source"] for r in self.create_rows)
        self.assertTrue(all(by_source[s] > 500 for s in SOURCES), by_source)

    def test_cross_source_same_ticket_id(self):
        srcs = defaultdict(set)
        for r in self.records:
            srcs[r["ticket_id"]].add(r["source"])
        multi = sorted(t for t, s in srcs.items() if len(s) > 1)
        self.assertEqual(multi, ["T-%05d" % i for i in range(1, 61)])
        allowed = {frozenset(p) for p in (("email", "helpdesk"), ("email", "portal"), ("helpdesk", "portal"))}
        pair_kinds = Counter()
        for t in multi:
            self.assertEqual(len(srcs[t]), 2)
            pair = frozenset(srcs[t])
            self.assertIn(pair, allowed)
            pair_kinds[pair] += 1
            for src in srcs[t]:
                rows = self.groups[(src, t)]["rows"]
                self.assertEqual(rows[0]["event_type"], "CREATE")
                self.assertEqual(clean_problems(rows), [])
        self.assertEqual(set(pair_kinds.values()), {15, 30})

    def test_cross_week_reopen(self):
        reopens = [r for r in self.records if r["event_type"] == "REOPEN"]
        self.assertEqual(len(reopens), 151)
        cross = []
        for r in reopens:
            rows = self.groups[(r["source"], r["ticket_id"])]["rows"]
            cw = beijing_week_key(rows[0]["_occurred"])
            rw = beijing_week_key(r["_occurred"])
            if cw != rw:
                cross.append((r["ticket_id"], cw, rw))
                self.assertLess(cw, rw)
        self.assertEqual(len(cross), 150)
        same_week = sorted(r["ticket_id"] for r in reopens if beijing_week_key(r["_occurred"]) == beijing_week_key(self.groups[(r["source"], r["ticket_id"])]["rows"][0]["_occurred"]))
        self.assertEqual(same_week, ["C"])
        # Every cross-week reopen ticket stays one ticket (no duplicated CREATE for the same key).
        for tid, _cw, _rw in cross:
            creates = [r for r in self.records if r["ticket_id"] == tid and r["event_type"] == "CREATE"]
            self.assertTrue(1 <= len(creates) <= 2, "%s has %d CREATE rows" % (tid, len(creates)))

    def test_p2_boundary_first_reply(self):
        exact, over = [], []
        for key, g in self.groups.items():
            rows = g["rows"]
            if rows[0]["priority"] != "P2":
                continue
            replies = [r for r in rows if r["event_type"] == "REPLY"]
            if not replies:
                continue
            delta = (replies[0]["_occurred"] - rows[0]["_occurred"]).total_seconds()
            if delta == 14400:
                exact.append(key)
            elif delta == 14401:
                over.append(key)
        self.assertEqual(sorted(k[1] for k in exact), ["T-%05d" % i for i in range(211, 235)])
        self.assertEqual(sorted(k[1] for k in over), ["T-%05d" % i for i in range(235, 259)])
        self.assertTrue(all(k[0] in ("helpdesk", "email", "portal") for k in exact + over))

    def test_p2_sunday_pending_samples(self):
        sunday = []
        for key, g in self.groups.items():
            rows = g["rows"]
            if rows[0]["priority"] != "P2":
                continue
            if any(r["event_type"] == "REPLY" for r in rows):
                continue
            cb = rows[0]["_occurred_bj"]
            if cb.weekday() == 6 and cb.hour >= 21 and (cb.hour, cb.minute) <= (23, 30):
                sunday.append(key)
        self.assertEqual(len(sunday), 25)
        self.assertIn(("helpdesk", "E"), sunday)
        engineered = [k for k in sunday if k[1].startswith("T-") and 259 <= int(k[1][2:]) <= 282]
        self.assertEqual(len(engineered), 24)
        for key in sunday:
            rows = self.groups[key]["rows"]
            self.assertEqual([r["event_type"] for r in rows], ["CREATE"])
            self.assertIn(beijing_week_key(rows[0]["_occurred"]), ("2026-06-01",) + BIG_WEEK_KEYS[2:8])
            self.assertEqual(rows[0]["_occurred_bj"].weekday(), 6)

    def test_materialized_weeks_and_07_20_closure(self):
        agg = aggregate_for("big")
        weeks = agg["weeks"]
        self.assertEqual([e["week_start"] for e in weeks], list(BIG_WEEK_KEYS))
        self.assertEqual([e["is_complete"] for e in weeks], [True] * 8 + [False])
        self.assertEqual(len([e for e in weeks if e["is_complete"]]), 8)
        w13, w20 = weeks[7], weeks[8]
        self.assertEqual(w13["week_start"], "2026-07-13")
        self.assertTrue(w13["is_complete"])
        self.assertEqual(w20["week_start"], "2026-07-20")
        self.assertFalse(w20["is_complete"])
        self.assertEqual(w20["period_end"], "2026-07-20T00:00:00+08:00")
        self.assertEqual(w20["period_end_local"], "2026-07-20 00:00")
        self.assertEqual(w13["closing_open"], 4180)
        self.assertEqual(w20["opening_open"], 4180)
        self.assertEqual(w20["new_tickets"], 1)
        self.assertEqual(w20["resolved"], 0)
        self.assertEqual(w20["reopened"], 0)
        self.assertEqual(w20["closing_open"], 4181)
        self.assertEqual((w20["num"], w20["den"]), (0, 0))
        self.assertEqual(w20["display"], "暂无到期样本")
        self.assertEqual(w20["pending_list"], ["helpdesk:BIG-BND-01"])
        self.assertEqual(w20["overdue_count"], 1473)
        self.assertEqual(w20["overdue_tickets"], w13["overdue_tickets"])
        self.assertTrue(w20["conservation"]["balanced"])
        self.assertTrue(all(e["conservation"]["balanced"] for e in weeks))
        self.assertTrue(all(v["conservation"]["balanced"] for v in agg["by_site"]["华东站点"].values()))
        self.assertTrue(all(v["conservation"]["balanced"] for v in agg["by_site"]["华南站点"].values()))
        self.assertTrue(all(v["conservation"]["balanced"] for v in agg["by_site"]["华北站点"].values()))

    def test_engineered_sample_self_check(self):
        es = expected_of("big")["big_profile"]["engineered_samples"]
        self.assertTrue(es.get("all_ok", es.get("ok")))
        self.assertEqual(es["problems"], [])
        ranges = es["ticket_id_ranges"]
        self.assertEqual(ranges["cross_source_pairs"]["ids"], 60)
        self.assertEqual(ranges["cross_source_pairs"]["keys"], 120)
        self.assertEqual(ranges["cross_week_reopen"]["ids"], 150)
        self.assertEqual(ranges["p2_exactly_4h_first_reply"]["ids"], 24)
        self.assertEqual(ranges["p2_over_by_1s_first_reply"]["ids"], 24)
        self.assertEqual(ranges["p2_sunday_night_unanswered_pending"]["ids"], 24)
        self.assertEqual(ranges["horizon_boundary"]["ids"], 2)
        self.assertEqual(ranges["normal_random"]["ids"], 10156)
        self.assertTrue(all(v["ok"] for v in ranges.values()))


# ---------------------------------------------------------------------------
# 3. expected.json answers vs. the independent hand/oracle computation
# ---------------------------------------------------------------------------

class TestExpectedOracle(unittest.TestCase):
    def test_clean_fixtures(self):
        for name in CLEAN:
            with self.subTest(fixture=name):
                exp = expected_of(name)
                agg = aggregate_for(name)
                compact = name == "big"
                self.assertEqual(exp["fixture"], name)
                self.assertEqual(exp["kind"], "clean")
                self.assertEqual(exp["expected_result"], "committed")
                self.assertEqual(exp["label_style"], LABEL_STYLE[name])
                self.assertEqual(exp["materialized_weeks"], [e["week_start"] for e in agg["weeks"]])
                self.assertEqual(exp["week_count"], len(agg["weeks"]))
                self.assertEqual(exp["data_cutoff"], iso_bj(agg["cutoff"]))
                self.assertEqual(exp["data_cutoff_local"], local_text(agg["cutoff"]))
                self.assertEqual(exp["complete_weeks"], [e["week_start"] for e in agg["weeks"] if e["is_complete"]])
                self.assertEqual(exp["partial_weeks"], [e["week_start"] for e in agg["weeks"] if not e["is_complete"]])
                check_expected_weeks(exp, agg, name, compact=compact)
                check_key_answers(exp, agg, name, full=not compact)
                check_state(exp["state"], agg, lists_included=not compact, where=name + ".state")
                self.assertEqual(exp["seed"], SEED if name == "big" else None)

    def test_hand_anchors(self):
        for name, spec in ANCHORS.items():
            with self.subTest(fixture=name):
                check_anchors(aggregate_for(name), spec, name)
        # golden week 2026-06-01 matches the plan §5 answer exactly.
        g = aggregate_for("golden")["by_week"]["2026-06-01"]
        self.assertEqual((g["new_tickets"], g["opening_open"], g["resolved"], g["reopened"], g["closing_open"]), (4, 1, 2, 1, 4))
        self.assertEqual(g["closing_list"], ["A", "C", "D", "E"])
        self.assertEqual((g["num"], g["den"], g["rate"], g["display"]), (1, 3, 33.33, "1/3 = 33.33%"))
        self.assertEqual(g["pending_list"], ["E"])
        self.assertEqual(g["overdue_tickets"], ["A", "D"])
        # late brings D into the numerator and out of the overdue list; closing stays 4.
        lt = aggregate_for("late")["by_week"]["2026-06-01"]
        self.assertEqual((lt["new_tickets"], lt["opening_open"], lt["resolved"], lt["reopened"], lt["closing_open"]), (4, 1, 2, 1, 4))
        self.assertEqual(lt["closing_list"], ["A", "C", "D", "E"])
        self.assertEqual((lt["num"], lt["den"], lt["rate"], lt["display"]), (2, 3, 66.67, "2/3 = 66.67%"))
        self.assertEqual(lt["overdue_tickets"], ["A"])
        self.assertEqual(lt["pending_list"], ["E"])

    def test_late_fixture(self):
        exp = expected_of("late")
        agg = aggregate_for("late")
        self.assertEqual(exp["kind"], "clean")
        self.assertEqual(exp["expected_result"], "committed")
        self.assertEqual(exp["import_order"], ["golden", "late"])
        self.assertEqual(exp["materialized_weeks"], [e["week_start"] for e in agg["weeks"]])
        self.assertEqual(exp["data_cutoff"], iso_bj(agg["cutoff"]))
        check_expected_weeks(exp, agg, "late")
        check_key_answers(exp, agg, "late", full=True)
        check_state(exp["state"], agg, lists_included=True, where="late.state")
        # intermediate_state is the golden-only state after the first batch.
        g_agg = aggregate_for("golden")
        check_state(exp["intermediate_state"], g_agg, lists_included=True, where="late.intermediate_state")
        self.assertEqual(parse_ts(exp["intermediate_state"]["cutoff_utc"]), g_agg["cutoff"])
        delta = exp["delta_vs_golden"]
        self.assertEqual(set(delta), {"added_event", "week_2026_06_01", "week_2026_06_08", "site_2026_06_01_华南站点"})
        self.assertEqual(delta["added_event"]["event_id"], "EVT-HELPDESK-D-02")
        self.assertEqual(delta["week_2026_06_01"]["first_response"], "1/3=33.33% -> 2/3=66.67%")
        self.assertEqual(delta["week_2026_06_01"]["overdue_unanswered"], "[A,D] -> [A]")
        self.assertEqual(delta["week_2026_06_01"]["closing_open"], "4 (unchanged)")
        self.assertEqual(delta["week_2026_06_08"]["overdue_unanswered"], "[A,D] -> [A]")
        self.assertEqual(delta["site_2026_06_01_华南站点"]["first_response"], "0/1=0.00% -> 1/1=100%")
        self.assertEqual(delta["site_2026_06_01_华南站点"]["overdue_unanswered"], "[D] -> []")

    def test_conflict_and_bad_mixed_states(self):
        conf = expected_of("conflict")
        self.assertEqual(conf["kind"], "rejected_batch")
        self.assertEqual(conf["expected_result"], "rejected")
        self.assertEqual(conf["published_rows"], 0)
        self.assertEqual(conf["state_equals"], "golden")
        g_agg = aggregate_for("golden")
        check_state(conf["state"], g_agg, lists_included=True, where="conflict.state")
        bad = expected_of("bad_mixed")
        self.assertEqual(bad["kind"], "rejected_batch")
        self.assertEqual(bad["expected_result"], "blocked")
        self.assertEqual(bad["published_rows"], 0)
        self.assertEqual(bad["state_equals"], "empty")
        check_state(bad["state"], aggregate_for("bad_mixed"), lists_included=True, where="bad_mixed.state")
        self.assertEqual(bad["state"]["weeks"], [])

    def test_expected_schema_clean(self):
        required = {
            "fixture", "profile", "kind", "title", "source_file", "applies_to",
            "data_cutoff", "data_cutoff_local", "materialized_weeks", "week_count",
            "complete_weeks", "partial_weeks", "label_style", "computed_by", "rules",
            "key_answers", "weeks", "notes", "seed", "seed_note", "csv", "batches",
            "batch_views", "state", "expected_result",
        }
        for name in CLEAN:
            with self.subTest(fixture=name):
                exp = expected_of(name)
                self.assertTrue(required <= set(exp), sorted(required - set(exp)))
                self.assertEqual(exp["applies_to"], [name])
                self.assertEqual(exp["fixture"], name)
                self.assertTrue(exp["title"])
                self.assertTrue(exp["computed_by"])
                self.assertEqual(set(exp["rules"]), {
                    "week_window", "data_cutoff", "period_end", "ticket_key", "opening_open",
                    "new_tickets", "resolved", "reopened", "closing_open", "first_response",
                    "pending", "overdue_unanswered", "week_attribution", "first_reopen",
                })
                ds = dataset(name)
                csv_info = exp["csv"]
                self.assertEqual(csv_info["header"], HEADER)
                self.assertEqual(csv_info["file"], "events.csv")
                self.assertEqual(csv_info["path"], "fixtures/" + RELS[name] + "/events.csv")
                self.assertEqual(csv_info["data_rows"], len(ds.data_rows))
                self.assertEqual(csv_info["parsed_rows"], len(ds.records))
                self.assertEqual(csv_info["sha256"], sha256_bytes(ds.raw))
                self.assertEqual(csv_info["bytes"], len(ds.raw))
                self.assertEqual(csv_info["encoding"], "UTF-8 (no BOM)")
                self.assertEqual(csv_info["line_endings"], "LF")
                for week in exp["weeks"].values():
                    for field in ("week_start", "week_end", "period_end", "period_end_local", "is_complete",
                                  "opening_open", "new_tickets", "resolved", "reopened", "closing_open",
                                  "conservation", "first_response", "pending", "pending_tickets", "overdue_unanswered", "per_site"):
                        self.assertIn(field, week)
                    self.assertEqual(set(week["per_site"]), set(SITES))
                self.assertTrue(exp["batches"])
                self.assertEqual(exp["batches"][0]["file"], "fixtures/" + RELS[name] + "/events.csv")
                self.assertIn("standalone", exp["batch_views"])

    def test_scenario_structures(self):
        # golden: per-ticket conclusions for A-F and weekly notes.
        g = expected_of("golden")
        self.assertEqual(sorted(g["ticket_conclusions"]), ["A", "B", "C", "D", "E", "F"])
        self.assertEqual(sorted(g["weekly_notes"]), ["2026-05-25", "2026-06-01", "2026-06-08"])
        # pending: empty week note + no rate claim.
        p = expected_of("pending")
        ew = p["empty_week"]
        self.assertEqual(ew["week"], "2025-12-08")
        self.assertFalse(ew["has_events"])
        self.assertFalse(ew["materialized"])
        self.assertEqual(ew["expected_display_if_rendered_as_empty_week"]["first_response"], "暂无到期样本")
        self.assertEqual(ew["expected_display_if_rendered_as_empty_week"]["overdue_unanswered_count"], 0)
        # edge: the five required scenario checks.
        e = expected_of("edge")
        sc = e["scenario_checks"]
        self.assertEqual(set(sc), {
            "a_cross_source_same_id", "b_cross_week_reopen", "c_p2_boundary",
            "d_pending_not_due", "e_timezone_week_boundary",
        })
        a = sc["a_cross_source_same_id"]
        self.assertEqual(a["ticket_id"], "T-1001")
        self.assertEqual(a["ticket_keys"], ["email:T-1001", "portal:T-1001"])
        self.assertTrue(a["independent"])
        b = sc["b_cross_week_reopen"]
        self.assertEqual(b["ticket"], "helpdesk:T-1002")
        self.assertEqual((b["create_week"], b["reopen_week"]), ("2026-09-07", "2026-09-14"))
        self.assertEqual(b["single_ticket_conservation_2026_09_14"], "期初 0 + 新增 0 - 解决 0 + 重开 1 = 期末 1")
        self.assertEqual(b["full_dataset_conservation_2026_09_14"], "期初 2 + 新增 0 - 解决 0 + 重开 1 = 期末 3")
        self.assertIn("2026-09-07 01:00", b["first_response_not_reset"])
        c = sc["c_p2_boundary"]
        self.assertEqual(c["exact_4h_hit"]["latency_seconds"], 14400)
        self.assertEqual(c["over_by_1s_miss"]["latency_seconds"], 14401)
        d = sc["d_pending_not_due"]
        self.assertEqual((d["ticket"], d["priority"]), ("helpdesk:T-1005", "P2"))
        self.assertIn("待定", d["verdict"])
        rows = sc["e_timezone_week_boundary"]["rows"]
        by_occ = {row["occurred_at"]: row for row in rows}
        self.assertEqual(by_occ["2026-09-06T16:30:00Z"]["week"], "2026-09-07")
        self.assertEqual(by_occ["2026-09-13T16:00:00Z"]["week"], "2026-09-14")
        self.assertEqual(by_occ["2026-09-13T23:59:59+08:00"]["week"], "2026-09-07")
        self.assertEqual(by_occ["2026-09-07T20:00:00-05:00"]["beijing"], "2026-09-08 09:00:00 +08:00")
        # custom_week: same-id pair + per-ticket conclusions.
        cw = expected_of("custom_week")
        self.assertEqual(cw["cross_source_pair"]["ticket_id"], "T-9001")
        self.assertEqual(cw["cross_source_pair"]["keys"], ["helpdesk:T-9001", "email:T-9001"])
        self.assertEqual(sorted(cw["ticket_conclusions"]),
                         ["email:T-9001", "helpdesk:T-9001", "helpdesk:T-9002", "helpdesk:T-9003", "helpdesk:T-9004"])
        # boundary: prose notes for the Sunday/Monday cut.
        bd = expected_of("boundary")
        self.assertEqual(set(bd["boundary_notes"]), {"sunday_last_second", "monday_first_second", "cutoff_equals_monday"})

    def test_expected_md_and_readme_content(self):
        common = ["暂无到期样本", "待定", "不重置", "跨来源", "自检", "20260601", "src/generate.py"]
        for name in ALL:
            with self.subTest(fixture=name):
                text = fixture_path(name, "EXPECTED.md").read_text(encoding="utf-8")
                self.assertGreater(len(text), 2000)
                self.assertIn(name.split("/")[-1], text)
                for kw in common:
                    self.assertIn(kw, text, "%s EXPECTED.md missing %r" % (name, kw))
                if name not in ("conflict", "bad_mixed"):
                    for kw in ("人工", "src/load.py"):
                        self.assertIn(kw, text, "%s EXPECTED.md missing %r" % (name, kw))
                else:
                    self.assertIn("load.py", text, "%s EXPECTED.md missing load.py" % name)
        conf_md = fixture_path("conflict", "EXPECTED.md").read_text(encoding="utf-8")
        self.assertIn("CONFLICT_KEY_CONTENT", conf_md)
        self.assertIn("BATCH_REJECTED", conf_md)
        bad_md = fixture_path("bad_mixed", "EXPECTED.md").read_text(encoding="utf-8")
        self.assertIn("MALFORMED_ROW", bad_md)
        self.assertIn("BATCH_REJECTED", bad_md)
        for doc in (FIXTURES / "README.md", DOCS_FIXTURES):
            text = doc.read_text(encoding="utf-8")
            self.assertGreater(len(text), 3000)
            for name in ("golden", "late", "big", "pending", "edge", "pending_only", "boundary", "custom_week", "conflict", "bad_mixed"):
                self.assertIn(name, text, "%s missing fixture %s" % (doc.name, name))
            for kw in ("20260601", "src/generate.py", "src/load.py", "migrate", "暂无到期样本", "待定", "不重置", "8 个完整周"):
                self.assertIn(kw, text, "%s missing %r" % (doc.name, kw))
        self.assertIn("10,500", (FIXTURES / "README.md").read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# 4. Batch fixtures (conflict / bad_mixed) and their rejection semantics
# ---------------------------------------------------------------------------

BATCH_NAMES = ("conflict", "bad_mixed")
REJECT_ROW_FIELDS = {"row_no", "data_row", "error_code", "field_name", "message"}

CONFLICT_AFTER_GOLDEN = [
    (0, None, "BATCH_REJECTED"),
    (2, 1, "CONFLICT_KEY_CONTENT"),
    (3, 2, "BLOCKED_BY_BATCH"),
    (4, 3, "CONFLICT_KEY_CONTENT"),
]
CONFLICT_STANDALONE = [
    (0, None, "BATCH_REJECTED"),
    (2, 1, "MISSING_CREATE"),
    (3, 2, "BLOCKED_BY_BATCH"),
    (4, 3, "BLOCKED_BY_BATCH"),
]
BAD_MIXED_ROWS = [
    (0, None, "BATCH_REJECTED"),
    (2, 1, "BLOCKED_BY_BATCH"),
    (3, 2, "BLOCKED_BY_BATCH"),
    (4, 3, "BLOCKED_BY_BATCH"),
    (5, 4, "MALFORMED_ROW"),
    (6, 5, "INVALID_OCCURRED_AT"),
    (7, 6, "INVALID_PRIORITY"),
    (8, 7, "MISSING_CREATE"),
    (9, 8, "BLOCKED_BY_BATCH"),
    (10, 9, "AMBIGUOUS_ORDER"),
    (11, 10, "AMBIGUOUS_ORDER"),
    (12, 11, "BLOCKED_BY_BATCH"),
    (13, 12, "BLOCKED_BY_BATCH"),
    (14, 13, "BLOCKED_BY_BATCH"),
    (15, 14, "INVALID_TRANSITION"),
    (16, 15, "BLOCKED_BY_BATCH"),
    (17, 16, "INVALID_TRANSITION"),
    (18, 17, "BLOCKED_BY_BATCH"),
    (19, 18, "ATTRIBUTE_CHANGE"),
]


def reject_codes(view):
    return [(r["row_no"], r["data_row"], r["error_code"]) for r in view["reject_rows"]]


class TestBatches(unittest.TestCase):
    def assert_reject_rows(self, rows):
        for row in rows:
            self.assertEqual(set(row), REJECT_ROW_FIELDS)
            self.assertTrue(row["message"])
            if row["data_row"] is not None:
                self.assertEqual(row["row_no"], row["data_row"] + 1, "row_no must be the physical CSV line (header=1)")
            else:
                self.assertEqual(row["row_no"], 0)
                self.assertEqual(row["error_code"], "BATCH_REJECTED")

    def test_conflict_batches(self):
        exp = expected_of("conflict")
        views = exp["batch_views"]
        self.assertEqual(set(views), {"after_golden", "standalone"})
        ds = dataset("conflict")
        ag = views["after_golden"]
        self.assertEqual(reject_codes(ag), CONFLICT_AFTER_GOLDEN)
        self.assertEqual((ag["input_rows"], ag["new_rows"], ag["duplicate_rows"], ag["rejected_rows"], ag["blocked_rows"]), (3, 0, 0, 2, 1))
        self.assertEqual(ag["outcome"], "rejected")
        self.assertEqual(ag["error_code"], "BATCH_REJECTED")
        self.assertEqual(ag["file"], "fixtures/scenarios/conflict/events.csv")
        self.assertEqual(ag["sha256"], sha256_bytes(ds.raw))
        self.assert_reject_rows(ag["reject_rows"])
        st = views["standalone"]
        self.assertEqual(reject_codes(st), CONFLICT_STANDALONE)
        self.assertEqual((st["input_rows"], st["new_rows"], st["rejected_rows"], st["blocked_rows"]), (3, 0, 1, 2))
        self.assertEqual(st["outcome"], "rejected")
        self.assertEqual(st["file"], ag["file"])
        self.assert_reject_rows(st["reject_rows"])
        self.assertEqual(len(st["reject_rows"]), 4)
        self.assertEqual(exp["standalone"]["parsed_rows"], 3)
        self.assertEqual(len(exp["standalone"]["validate_errors"]), 1)
        merged = exp["merged_with_golden"]
        self.assertEqual((merged["golden_rows"], merged["incoming_rows"], merged["merged_rows"]), (11, 3, 14))
        self.assertEqual(merged["golden_alone_errors"], [])
        self.assertEqual(merged["merged_parse_errors"], [])
        self.assertEqual(merged["merged_error_count"], 6)
        self.assertEqual(len(merged["merged_validate_errors"]), 6)
        self.assertEqual(merged["duplicate_event_keys"], [["helpdesk", "EVT-HELPDESK-B-02"], ["helpdesk", "EVT-HELPDESK-E-01"]])
        self.assertEqual((merged["result"], merged["published_rows"]), ("rejected", 0))
        # Independent check: golden alone is clean; golden + conflict collides on B-02 and E-01.
        golden = dataset("golden").records
        conflict = ds.records
        self.assertEqual(clean_problems(golden), [])
        self.assertNotEqual(clean_problems(conflict), [])
        merged_records = sorted(golden + conflict, key=lambda r: (r["_occurred"], r["source"], r["event_id"]))
        self.assertEqual(len(merged_records), 14)
        key_counts = Counter((r["source"], r["event_id"]) for r in merged_records)
        dups = sorted(k for k, v in key_counts.items() if v > 1)
        self.assertEqual(dups, [("helpdesk", "EVT-HELPDESK-B-02"), ("helpdesk", "EVT-HELPDESK-E-01")])
        self.assertNotEqual(clean_problems(merged_records), [])
        e_rows = [r for r in merged_records if r["ticket_id"] == "E"]
        self.assertEqual({r["priority"] for r in e_rows}, {"P1", "P2"})

    def test_bad_mixed_batch(self):
        exp = expected_of("bad_mixed")
        views = exp["batch_views"]
        self.assertEqual(set(views), {"standalone"})
        ds = dataset("bad_mixed")
        st = views["standalone"]
        self.assertEqual(reject_codes(st), BAD_MIXED_ROWS)
        self.assertEqual((st["input_rows"], st["new_rows"], st["duplicate_rows"], st["rejected_rows"], st["blocked_rows"]), (18, 0, 0, 9, 9))
        self.assertEqual(st["outcome"], "rejected")
        self.assertEqual(st["error_code"], "BATCH_REJECTED")
        self.assertEqual(st["file"], "fixtures/scenarios/bad_mixed/events.csv")
        self.assertEqual(st["sha256"], sha256_bytes(ds.raw))
        self.assertEqual(len(st["reject_rows"]), 19)
        self.assert_reject_rows(st["reject_rows"])
        standalone = exp["standalone"]
        self.assertEqual(standalone["data_rows"], 18)
        self.assertEqual(standalone["parsed_rows"], 16)
        self.assertEqual(standalone["parse_error_rows"], [4, 5])
        self.assertEqual(standalone["valid_rows_parsed"], [1, 2, 3, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18])
        self.assertEqual(len(standalone["parse_errors"]), 2)
        self.assertEqual(len(standalone["validate_errors"]), 6)
        errs = " | ".join(standalone["validate_errors"])
        for needle in ("bad priority 'P3'", "first event is RESOLVE", "share occurred_at", "REPLY while state=RESOLVED", "REOPEN while state=OPEN", "attribute differs from CREATE"):
            self.assertIn(needle, errs)
        self.assertIn("expected 9 columns, got 8", " | ".join(standalone["parse_errors"]))
        self.assertIn("missing explicit UTC offset", " | ".join(standalone["parse_errors"]))
        # Independent row check: rows 4 and 5 are the only malformed rows; 16 satisfy the row-level contract.
        self.assertEqual([row for row, _reason in ds.malformed], [4, 5])
        self.assertEqual(len(ds.records), 16)
        self.assertEqual([x["row"] for x in exp["valid_rows_that_must_not_publish"]], [1, 2, 3])


# ---------------------------------------------------------------------------
# 5. Manifest statistics and documentation
# ---------------------------------------------------------------------------

class TestManifestDocs(unittest.TestCase):
    def test_manifest_stats_match_csv(self):
        for name in ALL:
            with self.subTest(fixture=name):
                m = manifest_of(name)
                ds = dataset(name)
                records = ds.records
                self.assertEqual(m["fixture"], name)
                self.assertEqual(m["generated_at"], GENERATED_AT)
                self.assertEqual(m["default_seed"], SEED)
                self.assertEqual(m["seed"], SEED)
                self.assertEqual(m["seed_in_use"], name == "big")
                self.assertEqual(m["event_rows"], len(ds.data_rows))
                self.assertEqual(m["parsed_rows"], len(records))
                self.assertEqual(m["distinct_ticket_keys"], len({(r["source"], r["ticket_id"]) for r in records}))
                self.assertEqual(m["distinct_tickets"], len({r["ticket_id"] for r in records}))
                counts = Counter(r["event_type"] for r in records)
                self.assertEqual(set(m["event_type_counts"]), EVENT_TYPES)
                for etype in EVENT_TYPES:
                    self.assertEqual(m["event_type_counts"][etype], counts.get(etype, 0), etype)
                pw_rows = Counter(beijing_week_key(r["_occurred"]) for r in records)
                creates = Counter(beijing_week_key(r["_occurred"]) for r in records if r["event_type"] == "CREATE")
                self.assertEqual(m["per_week_rows"], dict(pw_rows))
                self.assertEqual(m["per_week_new_tickets"], {wk: creates.get(wk, 0) for wk in pw_rows})
                observed = lambda seq, order: [x for x in order if x in seq]
                self.assertEqual(m["sites"], observed({r["site"] for r in records}, SITES))
                self.assertEqual(m["teams"], observed({r["team"] for r in records}, TEAMS))
                self.assertEqual(m["sources"], observed({r["source"] for r in records}, ("helpdesk", "email", "portal")))
                self.assertEqual(m["priorities"], observed({r["priority"] for r in records}, ("P1", "P2")))
                self.assertEqual(set(m["site_list"]), set(SITES))
                self.assertEqual(set(m["team_list"]), set(TEAMS))
                self.assertEqual(set(m["source_list"]), set(SOURCES))
                self.assertEqual(set(m["priority_list"]), PRIORITIES)
                self.assertEqual(m["occurred_range"], {"min": iso_bj(min(r["_occurred_bj"] for r in records)), "max": iso_bj(max(r["_occurred_bj"] for r in records))})
                self.assertEqual(m["ingested_range"], {"min": iso_bj(min(r["_ingested"].astimezone(BJ) for r in records)), "max": iso_bj(max(r["_ingested"].astimezone(BJ) for r in records))})
                if name in BATCH_NAMES:
                    self.assertEqual(m["materialized_weeks"], [])
                    self.assertEqual(m["complete_weeks"], [])
                    self.assertEqual(m["partial_weeks"], [])
                    self.assertEqual(m["weeks"], [])
                    self.assertEqual(m["full_weeks"], [])
                    self.assertIsNone(m["period_start"])
                    expected_cutoff = "2026-06-08T00:00:00+08:00" if name == "conflict" else None
                    self.assertEqual(m["data_cutoff"], expected_cutoff)
                else:
                    # late is applied on top of golden: its materialized weeks/cutoff follow golden+late.
                    week_records = (dataset("golden").records + records) if name == "late" else records
                    first = min(r["_occurred_bj"] for r in week_records)
                    cutoff = max(r["_occurred_bj"] for r in week_records)
                    mat = [w.date().isoformat() for w in materialized_weeks(first, cutoff)]
                    self.assertEqual(m["materialized_weeks"], mat)
                    self.assertEqual(m["data_cutoff"], iso_bj(cutoff))
                    self.assertEqual(m["period_start"], mat[0])
                    comp = [w for w in mat if week_end_dt(w) <= cutoff]
                    self.assertEqual(m["complete_weeks"], comp)
                    self.assertEqual(m["full_weeks"], comp)
                    self.assertEqual(m["partial_weeks"], [w for w in mat if w not in comp])
                    self.assertEqual(m["week_count"], len(mat))
                    if name == "big":
                        self.assertEqual(m["weeks"], comp)
                        self.assertEqual(len(m["weeks"]), 8)
                        self.assertEqual(len(m["materialized_weeks"]), 9)
                        self.assertEqual(m["full_week_count"], 8)
                        self.assertEqual(m["required_full_weeks"], 8)
                        self.assertEqual(m["partial_weeks"], ["2026-07-20"])
                    else:
                        self.assertEqual(m["weeks"], mat)
                        self.assertEqual(m["full_week_count"], len(comp))
                expected_result = {"conflict": "rejected", "bad_mixed": "blocked"}.get(name, "committed")
                self.assertEqual(m["expected_result"], expected_result)
                self.assertEqual(m["label_style"], LABEL_STYLE[name])
                files = m["files"]
                for fname in ("events.csv", "expected.json", "EXPECTED.md"):
                    path = fixture_path(name, fname)
                    self.assertIn(fname, files)
                    self.assertEqual(files[fname]["sha256"], sha256_bytes(path.read_bytes()), "%s/%s sha256" % (name, fname))
                    self.assertEqual(files[fname]["bytes"], path.stat().st_size, "%s/%s bytes" % (name, fname))
                self.assertEqual(m["csv"]["sha256"], files["events.csv"]["sha256"])
                self.assertEqual(m["csv"]["bytes"], files["events.csv"]["bytes"])
                sc = m["self_check"]
                self.assertTrue(sc["passed"])
                self.assertEqual(sc["failed_count"], 0)
                self.assertEqual(sc["failures"], [])
                self.assertEqual(sc["check_count"], len(sc["checks"]))
                self.assertEqual(sc["check_count"], sc["generator_check_count"] + sc["manifest_check_count"])
                self.assertGreater(sc["check_count"], 50)

    def test_big_boundary_counts_in_manifest(self):
        m = manifest_of("big")
        self.assertEqual(m["boundary_sample_counts"], {
            "cross_source_same_ticket_id": {"ticket_id_count": 60, "ticket_key_count": 120},
            "cross_week_reopen": {"count": 150},
            "p2_exactly_4h_first_reply": {"count": 24},
            "p2_over_by_1s_first_reply": {"count": 24},
            "p2_sunday_night_unanswered_pending": {"count": 25},
            "ticket_ids_included": False,
        })
        samples = m["boundary_samples"]
        self.assertEqual(samples["cross_source_same_ticket_id"]["ticket_ids"], ["T-%05d" % i for i in range(1, 61)])
        self.assertEqual(len(samples["cross_week_reopen"]["ticket_ids"]), 150)
        self.assertEqual(samples["p2_sunday_night_unanswered_pending"]["ticket_ids"], ["E"] + ["T-%05d" % i for i in range(259, 283)])
        gl = m["golden_late"]
        self.assertTrue(gl["golden_rows_present_identical"])
        self.assertTrue(gl["late_rows_present_identical"])
        self.assertEqual((gl["golden_rows"], gl["late_rows"]), (11, 1))
        self.assertEqual(len(gl["golden_event_ids"]), 11)
        self.assertEqual(gl["late_event_ids"], ["EVT-HELPDESK-D-02"])
        g = manifest_of("golden")
        self.assertEqual(g["golden_late"]["golden_event_ids"], gl["golden_event_ids"])

    def test_root_manifest_and_docs(self):
        root = read_json(FIXTURES / "MANIFEST.json")
        self.assertEqual(root["artifact"], "fixtures-root-manifest")
        self.assertEqual(root["fixture_count"], 10)
        self.assertEqual(root["fixture_order"], ["golden", "late", "big", "pending", "edge", "pending_only", "boundary", "custom_week", "conflict", "bad_mixed"])
        self.assertEqual(set(root["fixture_order"]), set(generate.ALL_FIXTURES))
        self.assertEqual(set(root["fixture_order"]), set(ALL))
        self.assertEqual(set(root["fixtures"]), set(ALL))
        self.assertEqual(root["generated_at"], GENERATED_AT)
        self.assertEqual(root["default_seed"], SEED)
        self.assertEqual(root["weekly_fixtures"], ["golden", "late", "big", "pending", "edge"])
        self.assertEqual(root["batch_fixtures"], ["conflict", "bad_mixed"])
        self.assertEqual(root["scenario_fixtures"], ["pending_only", "boundary", "custom_week", "conflict", "bad_mixed"])
        self.assertEqual(root["import_order"], ["golden", "late", "big", "pending", "edge", "pending_only", "conflict", "bad_mixed", "custom_week", "boundary"])
        self.assertEqual(root["totals"]["fixture_count"], 10)
        self.assertEqual(root["totals"]["event_rows"], sum(manifest_of(n)["event_rows"] for n in ALL))
        self.assertEqual(root["totals"]["parsed_rows"], sum(manifest_of(n)["parsed_rows"] for n in ALL))
        self.assertEqual(root["totals"]["event_rows"], 29894)
        self.assertEqual(root["totals"]["parsed_rows"], 29892)
        self.assertEqual(root["totals"]["big"]["event_rows"], 29826)
        self.assertEqual(root["totals"]["big"]["distinct_ticket_keys"], 10507)
        self.assertEqual(root["totals"]["big"]["distinct_tickets"], 10447)
        self.assertEqual(root["fixtures"]["big"]["files"]["events.csv"]["sha256"], manifest_of("big")["files"]["events.csv"]["sha256"])
        sc = root["self_check"]
        self.assertTrue(sc["all_passed"])
        self.assertEqual(sc["fixture_count"], 10)
        self.assertEqual(sc["failed_fixtures"], [])
        self.assertEqual(sc["failed_count"], 0)
        self.assertEqual(sc["check_count"], sum(manifest_of(n)["self_check"]["check_count"] for n in ALL))
        self.assertEqual(sc["check_count"], 1240)
        self.assertEqual(sorted(sc["passed_fixtures"]), sorted(ALL))
        for name in ALL:
            entry = root["fixtures"][name]
            m = manifest_of(name)
            self.assertEqual(entry["event_rows"], m["event_rows"])
            self.assertEqual(entry["parsed_rows"], m["parsed_rows"])
            self.assertEqual(entry["distinct_ticket_keys"], m["distinct_ticket_keys"])
            self.assertEqual(entry["csv_path"], "fixtures/" + RELS[name] + "/events.csv")
            self.assertEqual(entry["files"]["events.csv"]["sha256"], m["files"]["events.csv"]["sha256"])
            self.assertEqual(entry["files"]["events.csv"]["sha256"], sha256_bytes(dataset(name).raw))
            self.assertEqual(entry["expected_result"], m["expected_result"])
        readme = FIXTURES / "README.md"
        self.assertEqual(root["files"]["README.md"]["sha256"], sha256_bytes(readme.read_bytes()))
        self.assertEqual(root["files"]["README.md"]["bytes"], readme.stat().st_size)
        self.assertTrue(root["files"]["MANIFEST.json"]["self"])


# ---------------------------------------------------------------------------
# 6. Determinism, generation API and CLI
# ---------------------------------------------------------------------------

class TestDeterminism(unittest.TestCase):
    def test_generate_all_is_byte_identical(self):
        before_docs = DOCS_FIXTURES.read_bytes()
        before_readme = (FIXTURES / "README.md").read_bytes()
        with tempfile.TemporaryDirectory(prefix="sobi_gen_") as td:
            out = Path(td)
            generate.generate_all(out, seed=SEED)
            generated = sorted(p.relative_to(out) for p in out.rglob("*") if p.is_file())
            on_disk = sorted(p.relative_to(FIXTURES) for p in FIXTURES.rglob("*") if p.is_file())
            self.assertEqual(len(on_disk), 42)
            self.assertEqual(generated, on_disk)
            for rel in on_disk:
                self.assertEqual((out / rel).read_bytes(), (FIXTURES / rel).read_bytes(), "tmp differs at %s" % rel)
        self.assertEqual(DOCS_FIXTURES.read_bytes(), before_docs, "docs/fixtures.md must not change when --out is a temp dir")
        self.assertEqual((FIXTURES / "README.md").read_bytes(), before_readme)

    def test_generate_profile_placement_and_repeatability(self):
        with tempfile.TemporaryDirectory(prefix="sobi_prof_") as td:
            root = Path(td)
            a = root / "run_a" / "golden"
            b = root / "run_b" / "golden"
            r1 = generate.generate_profile("golden", out_dir=a, seed=SEED)
            r2 = generate.generate_profile("golden", out_dir=b, seed=SEED)
            self.assertEqual(r1["fixture"], "golden")
            for fname in ("events.csv", "manifest.json", "expected.json", "EXPECTED.md"):
                self.assertEqual((a / fname).read_bytes(), (b / fname).read_bytes(), fname)
                self.assertEqual((a / fname).read_bytes(), (FIXTURES / "golden" / fname).read_bytes(), fname)
            # out_dir == root: scenario fixture lands under <root>/scenarios/<name>
            c = root / "root_c"
            generate.generate_profile("pending_only", out_dir=c, seed=SEED)
            for fname in ("events.csv", "manifest.json", "expected.json", "EXPECTED.md"):
                self.assertEqual((c / "scenarios" / "pending_only" / fname).read_bytes(), (FIXTURES / "scenarios" / "pending_only" / fname).read_bytes(), fname)
                self.assertFalse((c / fname).exists())
            # out_dir named exactly like the fixture: written directly into it
            d = root / "pending_only"
            generate.generate_profile("pending_only", out_dir=d, seed=SEED)
            for fname in ("events.csv", "manifest.json", "expected.json", "EXPECTED.md"):
                self.assertEqual((d / fname).read_bytes(), (FIXTURES / "scenarios" / "pending_only" / fname).read_bytes(), fname)

    def test_cli(self):
        parser = generate.build_arg_parser()
        with tempfile.TemporaryDirectory(prefix="sobi_cli_bad_") as bad:
            with redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as cm:
                    generate.main(["--fixture", "nope", "--out", bad])
            self.assertEqual(cm.exception.code, 2)
        ns = parser.parse_args(["--fixture", "all", "--out", "x", "--seed", "7"])
        self.assertEqual(ns.out, "x")
        self.assertEqual(ns.seed, 7)
        ns = parser.parse_args(["--all"])
        self.assertTrue(ns.all)
        ns = parser.parse_args(["--profile", "golden", "--profile", "edge"])
        self.assertEqual(ns.fixtures, ["golden", "edge"])
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = generate.main(["--list"])
        self.assertEqual(rc, 0)
        listing = buf.getvalue()
        for name in ("golden", "late", "big", "pending", "edge", "pending_only", "boundary", "custom_week", "conflict", "bad_mixed"):
            self.assertIn(name, listing)
        with tempfile.TemporaryDirectory(prefix="sobi_cli_") as td:
            out = Path(td)
            rc = generate.main(["--fixture", "golden", "--fixture", "pending_only", "--out", str(out), "--quiet"])
            self.assertEqual(rc, 0)
            for rel in ("golden", "scenarios/pending_only"):
                for fname in ("events.csv", "manifest.json", "expected.json", "EXPECTED.md"):
                    self.assertEqual((out / rel / fname).read_bytes(), (FIXTURES / rel / fname).read_bytes(), "%s/%s" % (rel, fname))
            self.assertFalse((out / "README.md").exists())


if __name__ == "__main__":
    unittest.main()
