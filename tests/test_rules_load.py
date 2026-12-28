"""Offline integration tests for the formal implementation path.

Covers the real production code that the load/verify pipeline uses:

* src/rules.py    - plan_batch -> materialize -> verify_materialization -> aggregate
* src/timeutil.py - offset parsing, Beijing week boundaries, due_at
* src/validate.py - pure comparison helpers (list_match, compare_bucket, ...)
* src/load.py     - dimension-map loading (fake cursor, no MySQL)

The 10 delivered fixtures (fixtures/<name>/events.csv) are fed through the real
path above and compared against the hand-computed fixtures/<name>/expected.json.
Everything here runs offline: no MySQL, no network, no runtime home directory;
temporary state is not written at all (or only under tempfile).

These tests never import src/generate.py: the generator is an independent
oracle, so agreement here is a genuine cross-check, not a tautology.
"""

from __future__ import annotations

import hashlib
import json
import re
import sys
import unittest
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
from itertools import chain
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SRC = REPO / "src"
for _p in (str(SRC), str(REPO)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import load  # noqa: E402  (offline import: only config/db/rules/snapshot at module level)
import rules  # noqa: E402
import timeutil  # noqa: E402  (top-level module used by rules.py)
import validate  # noqa: E402
from src import timeutil as src_timeutil  # noqa: E402


# ---------------------------------------------------------------------------
# Fixture locations and shared constants
# ---------------------------------------------------------------------------

FIXTURES = REPO / "fixtures"
MIGRATION_SQL = REPO / "sql" / "migrations" / "001_schema.sql"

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
SEED = 20260601  # generator default seed recorded in every manifest/expected


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()

# Clean fixtures: a single batch commits and materializes a weekly state.
CLEAN = ("golden", "late", "big", "pending", "edge", "pending_only", "boundary", "custom_week")
# label style used by expected.json for ticket lists.
LABEL_STYLE = {
    "golden": "ticket_id",
    "late": "ticket_id",
    "big": "source",
    "pending": "ticket_id",
    "edge": "source",
    "pending_only": "ticket_id",
    "boundary": "ticket_id",
    "custom_week": "source",
}

# Dimension maps seeded by sql/migrations/001_schema.sql (name -> code).
SITE_MAP = {"华东站点": "east", "华南站点": "south", "华北站点": "north"}
TEAM_MAP = {"实施一组": "team1", "实施二组": "team2", "实施三组": "team3"}
SITE_BY_CODE = {v: k for k, v in SITE_MAP.items()}
TEAM_BY_CODE = {v: k for k, v in TEAM_MAP.items()}
SITE_CODES = ("east", "south", "north")
TEAM_CODES = ("team1", "team2", "team3")
SITE_NAMES = ("华东站点", "华南站点", "华北站点")
TEAM_NAMES = ("实施一组", "实施二组", "实施三组")
SOURCES = ("helpdesk", "email", "portal")
TARGET_MINUTES = {"P1": 60, "P2": 240}
PRIORITY_RANK = {"P1": 0, "P2": 1}

# rules.aggregate() bucket naming (see src/rules.py aggregate())
NUMBER_KEYS = (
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
LIST_KEYS = (
    "new_tickets_list",
    "resolved_list",
    "reopened_list",
    "closing_open_tickets",
    "pending_tickets",
    "overdue_tickets",
    "met_tickets",
    "due_tickets",
)
LIST_COUNT_KEYS = {
    "new_tickets_list": "new_tickets",
    "resolved_list": "resolved_count",
    "reopened_list": "reopened_count",
    "closing_open_tickets": "open_at_end",
    "pending_tickets": "first_reply_pending",
    "overdue_tickets": "overdue_unreplied",
    "met_tickets": "first_reply_met",
    "due_tickets": "first_reply_due",
}
# Lists that expected.json leaves empty when lists_included is false (big).
OMITTED_WHEN_COMPACT = (
    "new_tickets_list",
    "resolved_list",
    "reopened_list",
    "closing_open_tickets",
    "met_tickets",
    "due_tickets",
)
OVERDUE_DETAIL_KEYS = {
    "ticket",
    "source",
    "ticket_id",
    "priority",
    "site",
    "team",
    "created",
    "due",
    "overdue_hours",
    "overdue_length",
}

HEADER_LINE = "source,event_id,ticket_id,site,team,priority,event_type,occurred_at,ingested_at"

# Which batch scenario(s) in expected.json correspond to a plan_batch call, and
# what existing history must be supplied to reproduce it.
#   None                  -> standalone (existing = [])
#   "golden"              -> existing = committed golden events
#   ("golden", "late")    -> existing = committed golden + late events
BATCH_SCENARIOS = {
    "golden": {"standalone": None},
    "late": {"after_golden": "golden"},
    "big": {"standalone": None, "after_golden_late": ("golden", "late")},
    "pending": {"standalone": None},
    "edge": {"standalone": None},
    "pending_only": {"standalone": None},
    "boundary": {"standalone": None},
    "custom_week": {"standalone": None},
    "conflict": {"after_golden": "golden", "standalone": None},
    "bad_mixed": {"standalone": None},
}


# ---------------------------------------------------------------------------
# Loading fixtures and running the real rules path
# ---------------------------------------------------------------------------

def fixture_dir(name: str) -> Path:
    return FIXTURES / RELS[name]


def fixture_csv_bytes(name: str) -> bytes:
    return (fixture_dir(name) / "events.csv").read_bytes()


def parse_fixture_rows(name: str) -> list:
    """Data rows that satisfy the CSV contract (9 columns + offset timestamps).

    Independent of src/rules.py: used to check expected["csv"]["parsed_rows"]
    against the raw file for both clean and batch fixtures.
    """
    lines = fixture_csv_bytes(name).decode("utf-8").splitlines()
    header = lines[0].split(",")
    out = []
    for line in lines[1:]:
        parts = line.split(",")
        if len(parts) != len(header):
            continue
        rec = dict(zip(header, parts))
        try:
            timeutil.parse_offset_datetime(rec["occurred_at"])
            timeutil.parse_offset_datetime(rec["ingested_at"])
        except Exception:
            continue
        out.append(rec)
    return out


@lru_cache(maxsize=None)
def expected_of(name: str) -> dict:
    return json.loads((fixture_dir(name) / "expected.json").read_text(encoding="utf-8"))


def plan_fixture(name: str, existing: list | None = None):
    """Run the real batch planner on a fixture CSV (UTF-8 bytes, as load.py does)."""
    return rules.plan_batch(fixture_csv_bytes(name), list(existing or []), SITE_MAP, TEAM_MAP)


@lru_cache(maxsize=None)
def clean_flow(name: str):
    """plan -> materialize -> verify -> aggregate for a committed clean fixture."""
    plan = plan_fixture(name)
    if plan.outcome != rules.OUTCOME_COMMIT:
        raise AssertionError(f"{name}: expected committed, got {plan.outcome}")
    mat = rules.materialize(plan.events)
    verify_errors = rules.verify_materialization(mat)
    agg = rules.aggregate(mat, SITE_MAP, TEAM_MAP)
    return plan, mat, agg, verify_errors


@lru_cache(maxsize=None)
def golden_events() -> tuple:
    return tuple(plan_fixture("golden").events)


@lru_cache(maxsize=None)
def golden_late_events() -> tuple:
    base = plan_fixture("golden")
    combined = plan_fixture("late", list(base.events))
    if combined.outcome != rules.OUTCOME_COMMIT:
        raise AssertionError(f"golden+late should commit, got {combined.outcome}")
    return tuple(combined.events)


def existing_for(spec) -> list:
    if spec is None:
        return []
    if spec == "golden":
        return list(golden_events())
    if spec == ("golden", "late"):
        return list(golden_late_events())
    raise AssertionError(f"unknown existing spec {spec!r}")


def project_reject_rows(rej: list[dict]) -> list[dict]:
    """Reorder/normalise BatchPlan.reject_rows to the expected.json shape.

    rules.BatchPlan.reject_rows emits row_no/error_code/field_name/message (what
    load.py writes to reject_row); expected.json additionally carries the 1-based
    data_row.  Physical CSV row_no 0 is the synthetic batch-level record.
    """
    out = []
    for r in rej:
        row_no = int(r["row_no"])
        out.append({
            "row_no": row_no,
            "data_row": None if row_no == 0 else row_no - 1,
            "error_code": r["error_code"],
            "field_name": r["field_name"],
            "message": r["message"],
        })
    return out


# ---------------------------------------------------------------------------
# Comparison helpers: rules.aggregate() <-> expected.json
# ---------------------------------------------------------------------------

def label_of(code: str, label_style: str) -> str:
    """Map an aggregate ticket code ("source:ticket_id") to expected's label style."""
    if label_style == "source":
        return code
    return code.split(":", 1)[1]


def sorted_labels(codes: list[str], label_style: str) -> list[str]:
    return sorted(label_of(c, label_style) for c in codes)


def iso_z(value: datetime | None) -> str | None:
    if value is None:
        return None
    return value.strftime("%Y-%m-%dT%H:%M:%SZ")


def iso_bj_from_utc(utc_dt: datetime) -> str:
    """Format a naive-UTC datetime as an ISO-8601 +08:00 timestamp (test-local)."""
    return (utc_dt + timedelta(hours=8)).strftime("%Y-%m-%dT%H:%M:%S") + "+08:00"


def zero_bucket() -> dict:
    """An aggregate-shaped bucket for a site/team that has no rows in a week."""
    bucket = {k: 0 for k in NUMBER_KEYS}
    bucket.update({k: [] for k in LIST_KEYS})
    bucket["first_reply_rate"] = {
        "numerator": 0,
        "denominator": 0,
        "rate_percent": None,
        "display": "暂无到期样本",
    }
    bucket["conservation_diff"] = 0
    return bucket


def check_bucket(test: unittest.TestCase, agg_bucket: dict, exp_bucket: dict, where: str,
                 label_style: str, lists_included: bool = True,
                 name_key: str | None = None, exp_name: str | None = None) -> None:
    """Compare one rules.aggregate() bucket with one expected state bucket."""
    # 1. numeric counters
    for key in NUMBER_KEYS:
        test.assertEqual(agg_bucket.get(key, 0), exp_bucket[key], f"{where}: {key}")
    # 2. conservation: aggregate reports conservation_diff; expected reports conservation_ok
    test.assertEqual(agg_bucket["conservation_diff"], 0, f"{where}: conservation_diff")
    test.assertIs(exp_bucket["conservation_ok"], True, f"{where}: expected conservation_ok")
    test.assertEqual(
        exp_bucket["open_at_start"] + exp_bucket["new_tickets"] - exp_bucket["resolved_count"]
        + exp_bucket["reopened_count"],
        exp_bucket["open_at_end"],
        f"{where}: conservation identity",
    )
    # 3. first-reply rate / display
    agg_rate = agg_bucket["first_reply_rate"]
    exp_rate = exp_bucket["first_reply_rate"]
    num, den = exp_bucket["first_reply_met"], exp_bucket["first_reply_due"]
    test.assertEqual(agg_rate["numerator"], num, f"{where}: rate numerator")
    test.assertEqual(agg_rate["denominator"], den, f"{where}: rate denominator")
    test.assertEqual(exp_rate["numerator"], num, f"{where}: expected rate numerator")
    test.assertEqual(exp_rate["denominator"], den, f"{where}: expected rate denominator")
    test.assertEqual(agg_rate["numerator"], agg_bucket["first_reply_met"], f"{where}: agg rate num")
    test.assertEqual(agg_rate["denominator"], agg_bucket["first_reply_due"], f"{where}: agg rate den")
    test.assertLessEqual(num, den, f"{where}: met <= due")
    if den == 0:
        test.assertIsNone(agg_rate["rate_percent"], f"{where}: agg rate_percent")
        test.assertIsNone(exp_rate["rate_percent"], f"{where}: exp rate_percent")
        test.assertEqual(agg_rate["display"], "暂无到期样本", f"{where}: agg display")
        test.assertEqual(exp_rate["display"], "暂无到期样本", f"{where}: exp display")
    else:
        want_rate = round(num * 100.0 / den, 2)
        test.assertEqual(agg_rate["rate_percent"], want_rate, f"{where}: agg rate_percent")
        test.assertEqual(exp_rate["rate_percent"], want_rate, f"{where}: exp rate_percent")
        test.assertEqual(agg_rate["display"], f"{want_rate:.2f}%", f"{where}: agg display")
        test.assertEqual(exp_rate["display"], f"{num}/{den} = {want_rate:.2f}%", f"{where}: exp display")
    # 4. ticket lists
    for key in LIST_KEYS:
        agg_codes = agg_bucket.get(key, [])
        exp_list = exp_bucket.get(key, [])
        count_key = LIST_COUNT_KEYS[key]
        test.assertEqual(len(agg_codes), agg_bucket[count_key], f"{where}: len({key}) vs {count_key}")
        if not lists_included and key in OMITTED_WHEN_COMPACT:
            # big expected.json keeps counts but omits bulky lists
            test.assertEqual(exp_list, [], f"{where}: compact {key} should be omitted")
        else:
            test.assertEqual(
                sorted_labels(agg_codes, label_style), sorted(exp_list),
                f"{where}: {key} (aggregate codes vs expected labels)",
            )
    # 5. optional display name for per_site / per_team buckets
    if name_key is not None:
        if name_key in exp_bucket:
            test.assertEqual(exp_bucket[name_key], exp_name, f"{where}: expected {name_key}")
        if name_key in agg_bucket:
            test.assertEqual(agg_bucket[name_key], exp_name, f"{where}: aggregate {name_key}")


def check_state(test: unittest.TestCase, agg: dict, state: dict, where: str,
                label_style: str, lists_included: bool = True,
                events: list | None = None) -> None:
    """Compare rules.aggregate() full output with expected.json["state"]."""
    test.assertEqual(state["cutoff_utc"], iso_z(agg["cutoff_utc"]), f"{where}: cutoff_utc")
    test.assertEqual(state["cutoff_local"], agg["cutoff_local"], f"{where}: cutoff_local")
    test.assertEqual(state["ticket_count"], agg["ticket_count"], f"{where}: ticket_count")
    test.assertEqual(state["lists_included"], lists_included, f"{where}: lists_included")
    test.assertEqual(
        state["materialized_weeks"], [w["week_start"] for w in agg["weeks"]],
        f"{where}: materialized_weeks",
    )
    if events is not None:
        test.assertEqual(state["event_count"], len(events), f"{where}: event_count")
        test.assertEqual(
            state["distinct_ticket_ids"], len({e["ticket_id"] for e in events}),
            f"{where}: distinct_ticket_ids",
        )
    test.assertEqual(len(state["weeks"]), len(agg["weeks"]), f"{where}: week count")
    for exp_w, agg_w in zip(state["weeks"], agg["weeks"]):
        wk = agg_w["week_start"]
        w = f"{where}.{wk}"
        test.assertEqual(exp_w["week_start"], wk, f"{w}: week_start")
        wk_date = date.fromisoformat(wk)
        test.assertEqual(exp_w["week_end"], (wk_date + timedelta(days=7)).isoformat(), f"{w}: week_end")
        test.assertEqual(exp_w["week_end_utc"], iso_z(agg_w["week_end_utc"]), f"{w}: week_end_utc")
        test.assertEqual(exp_w["period_end_utc"], iso_z(agg_w["period_end_utc"]), f"{w}: period_end_utc")
        test.assertEqual(exp_w["period_end_local"], agg_w["period_end_local"], f"{w}: period_end_local")
        test.assertEqual(exp_w["is_complete"], agg_w["is_complete"], f"{w}: is_complete")
        check_bucket(test, agg_w["totals"], exp_w["totals"], f"{w}.totals", label_style, lists_included)
        # per_site: expected always carries all 3 site codes; aggregate only observed ones.
        test.assertEqual(set(exp_w["per_site"]), set(SITE_CODES), f"{w}: expected per_site keys")
        for code in SITE_CODES:
            agg_b = agg_w["per_site"].get(code, zero_bucket())
            check_bucket(test, agg_b, exp_w["per_site"][code], f"{w}.site[{code}]",
                         label_style, lists_included, name_key="site_name", exp_name=SITE_BY_CODE[code])
        test.assertEqual(set(exp_w["per_team"]), set(TEAM_CODES), f"{w}: expected per_team keys")
        for code in TEAM_CODES:
            agg_b = agg_w["per_team"].get(code, zero_bucket())
            check_bucket(test, agg_b, exp_w["per_team"][code], f"{w}.team[{code}]",
                         label_style, lists_included, name_key="team_name", exp_name=TEAM_BY_CODE[code])


def check_overdue_details(test: unittest.TestCase, details: list[dict], period_end_local: str,
                          label_style: str, where: str) -> None:
    """Independently verify every overdue detail row: due formula, hours, ordering."""
    period_end = datetime.strptime(period_end_local, "%Y-%m-%d %H:%M")
    for d in details:
        test.assertEqual(set(d), OVERDUE_DETAIL_KEYS, f"{where}: detail keys")
        expected_ticket = f"{d['source']}:{d['ticket_id']}" if label_style == "source" else d["ticket_id"]
        test.assertEqual(d["ticket"], expected_ticket, f"{where}: detail ticket label")
        created = datetime.strptime(d["created"], "%Y-%m-%d %H:%M")
        due = datetime.strptime(d["due"], "%Y-%m-%d %H:%M")
        test.assertIn(d["priority"], TARGET_MINUTES, f"{where}: detail priority")
        test.assertEqual(due - created, timedelta(minutes=TARGET_MINUTES[d["priority"]]),
                         f"{where}: detail due == created + SLA")
        test.assertLessEqual(due, period_end, f"{where}: overdue ticket must be due by period_end")
        want_hours = round((period_end - due).total_seconds() / 3600.0, 1)
        test.assertEqual(d["overdue_hours"], want_hours, f"{where}: overdue_hours formula")
        test.assertEqual(d["overdue_length"], f"{want_hours:g}h", f"{where}: overdue_length")
    order_keys = [(PRIORITY_RANK[d["priority"]], -d["overdue_hours"], d["ticket"]) for d in details]
    test.assertEqual(order_keys, sorted(order_keys), f"{where}: overdue ordering (P1 first, longest first)")


def check_ew_bucket(test: unittest.TestCase, ew: dict, agg_bucket: dict, where: str,
                    label_style: str, compact: bool, period_end_local: str) -> None:
    """Compare one human-readable expected["weeks"][wk] bucket with aggregate."""
    pairs = (
        ("opening_open", "open_at_start"),
        ("new_tickets", "new_tickets"),
        ("resolved", "resolved_count"),
        ("reopened", "reopened_count"),
        ("closing_open", "open_at_end"),
        ("pending", "first_reply_pending"),
    )
    for exp_key, agg_key in pairs:
        test.assertEqual(ew[exp_key], agg_bucket[agg_key], f"{where}: {exp_key}")
    cons = ew["conservation"]
    test.assertIs(cons["balanced"], True, f"{where}: conservation.balanced")
    test.assertEqual(
        cons["expression"],
        f"{ew['opening_open']} + {ew['new_tickets']} - {ew['resolved']} + {ew['reopened']} = {ew['closing_open']}",
        f"{where}: conservation.expression",
    )
    test.assertEqual(ew["opening_open"] + ew["new_tickets"] - ew["resolved"] + ew["reopened"],
                     ew["closing_open"], f"{where}: conservation identity")
    # first response block
    fr = ew["first_response"]
    agg_rate = agg_bucket["first_reply_rate"]
    test.assertEqual(fr["numerator"], agg_bucket["first_reply_met"], f"{where}: fr numerator")
    test.assertEqual(fr["denominator"], agg_bucket["first_reply_due"], f"{where}: fr denominator")
    test.assertEqual(fr["numerator"], agg_rate["numerator"], f"{where}: fr/agg rate num")
    test.assertEqual(fr["denominator"], agg_rate["denominator"], f"{where}: fr/agg rate den")
    test.assertEqual(fr["rate_percent"], agg_rate["rate_percent"], f"{where}: fr rate_percent")
    test.assertEqual(fr["pending"], agg_bucket["first_reply_pending"], f"{where}: fr pending")
    if fr["denominator"] == 0:
        test.assertEqual(fr["display"], "暂无到期样本", f"{where}: fr display")
    else:
        want_rate = round(fr["numerator"] * 100.0 / fr["denominator"], 2)
        test.assertEqual(fr["rate_percent"], want_rate, f"{where}: fr rate formula")
        test.assertEqual(fr["display"], f"{fr['numerator']}/{fr['denominator']} = {want_rate:.2f}%",
                         f"{where}: fr display")
    test.assertEqual(
        sorted(fr["pending_tickets"]),
        sorted_labels(agg_bucket["pending_tickets"], label_style),
        f"{where}: fr pending_tickets",
    )
    if compact:
        for omitted in ("numerator_tickets", "denominator_tickets"):
            test.assertNotIn(omitted, fr, f"{where}: compact omits first_response.{omitted}")
    else:
        test.assertEqual(
            sorted(fr["numerator_tickets"]),
            sorted_labels(agg_bucket["met_tickets"], label_style),
            f"{where}: fr numerator_tickets",
        )
        test.assertEqual(
            sorted(fr["denominator_tickets"]),
            sorted_labels(agg_bucket["due_tickets"], label_style),
            f"{where}: fr denominator_tickets",
        )
    test.assertEqual(
        sorted(ew["pending_tickets"]),
        sorted_labels(agg_bucket["pending_tickets"], label_style),
        f"{where}: pending_tickets",
    )
    # overdue block
    ou = ew["overdue_unanswered"]
    test.assertEqual(ou["count"], agg_bucket["overdue_unreplied"], f"{where}: overdue count")
    test.assertEqual(
        sorted(ou["tickets"]),
        sorted_labels(agg_bucket["overdue_tickets"], label_style),
        f"{where}: overdue tickets",
    )
    if compact:
        test.assertNotIn("details", ou, f"{where}: compact omits overdue details")
    else:
        details = ou["details"]
        test.assertEqual(len(details), ou["count"], f"{where}: overdue details length")
        test.assertEqual(sorted(d["ticket"] for d in details), sorted(ou["tickets"]),
                         f"{where}: overdue detail tickets == overdue tickets")
        check_overdue_details(test, details, period_end_local, label_style, f"{where}.overdue")
    # closing_open_tickets only in non-compact output
    if compact:
        test.assertNotIn("closing_open_tickets", ew, f"{where}: compact omits closing_open_tickets")
    else:
        test.assertEqual(
            sorted(ew["closing_open_tickets"]),
            sorted_labels(agg_bucket["closing_open_tickets"], label_style),
            f"{where}: closing_open_tickets",
        )


def check_ew_week(test: unittest.TestCase, ew: dict, agg_week: dict, where: str,
                  label_style: str, compact: bool) -> None:
    """Compare expected["weeks"][wk] (totals + per_site) with one aggregate week."""
    totals = agg_week["totals"]
    period_end_local = ew["period_end_local"]
    test.assertEqual(ew["week_start"], agg_week["week_start"], f"{where}: week_start")
    test.assertEqual(ew["period_end_local"], agg_week["period_end_local"], f"{where}: period_end_local")
    test.assertEqual(ew["is_complete"], agg_week["is_complete"], f"{where}: is_complete")
    test.assertEqual(ew["period_end"], iso_bj_from_utc(agg_week["period_end_utc"]), f"{where}: period_end")
    check_ew_bucket(test, ew, totals, f"{where}.totals", label_style, compact, period_end_local)
    # per-site breakdown: all 3 Chinese site names are present
    test.assertEqual(set(ew["per_site"]), set(SITE_NAMES), f"{where}: expected per_site names")
    for site_name in SITE_NAMES:
        code = SITE_MAP[site_name]
        agg_b = agg_week["per_site"].get(code, zero_bucket())
        check_ew_bucket(test, ew["per_site"][site_name], agg_b,
                        f"{where}.per_site[{site_name}]", label_style, compact, period_end_local)
    # totals must equal the sum over the three sites
    for exp_key in ("opening_open", "new_tickets", "resolved", "reopened", "closing_open", "pending"):
        test.assertEqual(
            sum(ew["per_site"][s][exp_key] for s in SITE_NAMES), ew[exp_key],
            f"{where}: totals {exp_key} == sum(per_site)",
        )
    test.assertEqual(
        sum(ew["per_site"][s]["first_response"]["numerator"] for s in SITE_NAMES),
        ew["first_response"]["numerator"], f"{where}: fr numerator == sum(per_site)",
    )
    test.assertEqual(
        sum(ew["per_site"][s]["first_response"]["denominator"] for s in SITE_NAMES),
        ew["first_response"]["denominator"], f"{where}: fr denominator == sum(per_site)",
    )
    test.assertEqual(
        sum(ew["per_site"][s]["overdue_unanswered"]["count"] for s in SITE_NAMES),
        ew["overdue_unanswered"]["count"], f"{where}: overdue count == sum(per_site)",
    )
    test.assertEqual(
        sorted(chain.from_iterable(ew["per_site"][s]["overdue_unanswered"]["tickets"] for s in SITE_NAMES)),
        sorted(ew["overdue_unanswered"]["tickets"]), f"{where}: overdue tickets partition per_site",
    )
    test.assertEqual(
        sorted(chain.from_iterable(ew["per_site"][s]["pending_tickets"] for s in SITE_NAMES)),
        sorted(ew["pending_tickets"]), f"{where}: pending tickets partition per_site",
    )
    if not compact:
        test.assertEqual(
            sorted(chain.from_iterable(ew["per_site"][s]["closing_open_tickets"] for s in SITE_NAMES)),
            sorted(ew["closing_open_tickets"]), f"{where}: closing_open_tickets partition per_site",
        )
        for key in ("numerator_tickets", "denominator_tickets"):
            test.assertEqual(
                sorted(chain.from_iterable(ew["per_site"][s]["first_response"][key] for s in SITE_NAMES)),
                sorted(ew["first_response"][key]), f"{where}: fr {key} partition per_site",
            )


def check_expected_weeks(test: unittest.TestCase, expected: dict, agg: dict, where: str,
                         label_style: str, compact: bool) -> None:
    """Compare expected["weeks"] and expected["key_answers"] with aggregate."""
    weeks = expected["weeks"]
    test.assertEqual(list(weeks), [w["week_start"] for w in agg["weeks"]], f"{where}: week keys")
    test.assertEqual(list(expected["key_answers"]), list(weeks), f"{where}: key_answers keys")
    for agg_week in agg["weeks"]:
        wk = agg_week["week_start"]
        check_ew_week(test, weeks[wk], agg_week, f"{where}.{wk}", label_style, compact)
        ka = expected["key_answers"][wk]
        ew = weeks[wk]
        test.assertEqual(ka["opening_open"], ew["opening_open"], f"{where}.{wk}.ka opening")
        test.assertEqual(ka["new_tickets"], ew["new_tickets"], f"{where}.{wk}.ka new")
        test.assertEqual(ka["resolved"], ew["resolved"], f"{where}.{wk}.ka resolved")
        test.assertEqual(ka["reopened"], ew["reopened"], f"{where}.{wk}.ka reopened")
        test.assertEqual(ka["closing_open"], ew["closing_open"], f"{where}.{wk}.ka closing")
        test.assertEqual(ka["first_response"], ew["first_response"]["display"], f"{where}.{wk}.ka display")
        test.assertEqual(ka["first_response_numerator"], ew["first_response"]["numerator"], f"{where}.{wk}.ka num")
        test.assertEqual(ka["first_response_denominator"], ew["first_response"]["denominator"], f"{where}.{wk}.ka den")
        test.assertEqual(ka["first_response_rate_percent"], ew["first_response"]["rate_percent"], f"{where}.{wk}.ka rate")
        test.assertEqual(ka["pending"], ew["pending"], f"{where}.{wk}.ka pending")
        test.assertEqual(ka["pending_tickets"], ew["pending_tickets"], f"{where}.{wk}.ka pending tickets")
        test.assertEqual(ka["overdue_unanswered_count"], ew["overdue_unanswered"]["count"], f"{where}.{wk}.ka overdue count")
        test.assertEqual(ka["overdue_unanswered_tickets"], ew["overdue_unanswered"]["tickets"], f"{where}.{wk}.ka overdue tickets")


# ---------------------------------------------------------------------------
# src/timeutil.py
# ---------------------------------------------------------------------------

class TimeUtilTests(unittest.TestCase):
    """Offset parsing, Beijing week attribution and SLA deadlines."""

    def test_parse_offset_datetime_offsets(self):
        cases = [
            ("2026-09-08T09:00:00+08:00", datetime(2026, 9, 8, 1, 0, 0), "2026-09-08 09:00:00", date(2026, 9, 7)),
            ("2026-09-06T16:30:00Z", datetime(2026, 9, 6, 16, 30, 0), "2026-09-07 00:30:00", date(2026, 9, 7)),
            ("2026-09-13T16:00:00Z", datetime(2026, 9, 13, 16, 0, 0), "2026-09-14 00:00:00", date(2026, 9, 14)),
            ("2026-09-07T20:00:00-05:00", datetime(2026, 9, 8, 1, 0, 0), "2026-09-08 09:00:00", date(2026, 9, 7)),
            ("2026-09-08T01:00:00+00:00", datetime(2026, 9, 8, 1, 0, 0), "2026-09-08 09:00:00", date(2026, 9, 7)),
            ("2026-09-13T23:59:59+08:00", datetime(2026, 9, 13, 15, 59, 59), "2026-09-13 23:59:59", date(2026, 9, 7)),
            ("2026-09-14T00:00:00+08:00", datetime(2026, 9, 13, 16, 0, 0), "2026-09-14 00:00:00", date(2026, 9, 14)),
        ]
        for text, utc_dt, bj_text, week in cases:
            with self.subTest(text=text):
                parsed = timeutil.parse_offset_datetime(text)
                self.assertEqual(parsed, utc_dt)
                self.assertIsNone(parsed.tzinfo, "parse_offset_datetime returns naive UTC")
                self.assertEqual(timeutil.to_beijing(parsed), utc_dt + timedelta(hours=8))
                self.assertEqual(timeutil.format_beijing(parsed), bj_text)
                self.assertEqual(timeutil.beijing_week_start(parsed), week)

    def test_parse_offset_datetime_errors(self):
        for bad in ("", "   ", None, 123):
            with self.subTest(bad=bad):
                with self.assertRaises(timeutil.TimeParseError) as ctx:
                    timeutil.parse_offset_datetime(bad)
                self.assertIn("empty timestamp", str(ctx.exception))
        with self.assertRaises(timeutil.TimeParseError) as ctx:
            timeutil.parse_offset_datetime("2026-09-08T09:00:00")
        self.assertIn("missing explicit UTC offset", str(ctx.exception))
        with self.assertRaises(timeutil.TimeParseError) as ctx:
            timeutil.parse_offset_datetime("notatime")
        self.assertIn("invalid ISO-8601 timestamp", str(ctx.exception))
        self.assertTrue(issubclass(timeutil.TimeParseError, ValueError))

    def test_week_bounds_week_end_and_label(self):
        start_utc, end_utc = timeutil.week_bounds_utc(date(2026, 9, 7))
        self.assertEqual(start_utc, datetime(2026, 9, 6, 16, 0, 0))
        self.assertEqual(end_utc, datetime(2026, 9, 13, 16, 0, 0))
        self.assertEqual(timeutil.week_end_for(date(2026, 9, 7)), date(2026, 9, 14))
        self.assertEqual(timeutil.week_label(date(2026, 5, 25)), "2026-05-25~2026-05-31")
        self.assertEqual(timeutil.week_label(date(2026, 7, 13)), "2026-07-13~2026-07-19")
        with self.assertRaises(ValueError) as ctx:
            timeutil.week_bounds_utc(date(2026, 9, 8))
        self.assertIn("Monday", str(ctx.exception))

    def test_beijing_week_boundary_attribution(self):
        # Sunday 23:59:59 Beijing belongs to the old week; Monday 00:00:00 to the new one.
        sunday_last = timeutil.parse_offset_datetime("2026-09-13T23:59:59+08:00")
        monday_first = timeutil.parse_offset_datetime("2026-09-14T00:00:00+08:00")
        self.assertEqual(timeutil.beijing_week_start(sunday_last), date(2026, 9, 7))
        self.assertEqual(timeutil.beijing_week_start(monday_first), date(2026, 9, 14))
        # The same instants written in UTC must land on the same Beijing week.
        self.assertEqual(timeutil.beijing_week_start(timeutil.parse_offset_datetime("2026-09-13T15:59:59Z")), date(2026, 9, 7))
        self.assertEqual(timeutil.beijing_week_start(timeutil.parse_offset_datetime("2026-09-13T16:00:00Z")), date(2026, 9, 14))
        # A Sunday-evening US-Eastern timestamp is already Monday in Beijing.
        self.assertEqual(
            timeutil.beijing_week_start(timeutil.parse_offset_datetime("2026-09-06T16:30:00Z")),
            date(2026, 9, 7),
        )

    def test_due_at(self):
        created = datetime(2026, 9, 8, 1, 0, 0)
        self.assertEqual(timeutil.due_at(created, "P1"), datetime(2026, 9, 8, 2, 0, 0))
        self.assertEqual(timeutil.due_at(created, "P2"), datetime(2026, 9, 8, 5, 0, 0))
        self.assertEqual(timeutil.TARGET_MINUTES, {"P1": 60, "P2": 240})
        with self.assertRaises(KeyError):
            timeutil.due_at(created, "P3")

    def test_formatting_helpers(self):
        utc_dt = datetime(2026, 9, 8, 1, 0, 0)
        self.assertEqual(timeutil.format_beijing(utc_dt), "2026-09-08 09:00:00")
        self.assertEqual(timeutil.format_beijing(utc_dt, "%Y-%m-%d"), "2026-09-08")
        self.assertIsNone(timeutil.format_beijing(None))
        self.assertEqual(timeutil.local_text(utc_dt), "2026-09-08 09:00")
        self.assertEqual(timeutil.local_text(utc_dt, "%H:%M"), "09:00")
        self.assertIsNone(timeutil.local_text(None))

    def test_src_timeutil_parity(self):
        # rules.py imports the top-level timeutil module; the rest of the app
        # imports src.timeutil. They must behave identically.
        self.assertEqual(timeutil.TARGET_MINUTES, src_timeutil.TARGET_MINUTES)
        samples = (
            "2026-09-08T09:00:00+08:00",
            "2026-09-06T16:30:00Z",
            "2026-09-07T20:00:00-05:00",
            "2026-09-13T23:59:59+08:00",
        )
        for text in samples:
            a = timeutil.parse_offset_datetime(text)
            b = src_timeutil.parse_offset_datetime(text)
            self.assertEqual(a, b, text)
            self.assertEqual(timeutil.beijing_week_start(a), src_timeutil.beijing_week_start(b), text)
            self.assertEqual(timeutil.week_bounds_utc(timeutil.beijing_week_start(a)),
                             src_timeutil.week_bounds_utc(src_timeutil.beijing_week_start(b)), text)
        for prio in ("P1", "P2"):
            self.assertEqual(timeutil.due_at(samples[0] and timeutil.parse_offset_datetime(samples[0]), prio),
                             src_timeutil.due_at(src_timeutil.parse_offset_datetime(samples[0]), prio))
        for bad in ("", "2026-09-08T09:00:00"):
            with self.assertRaises(timeutil.TimeParseError):
                timeutil.parse_offset_datetime(bad)
            with self.assertRaises(src_timeutil.TimeParseError):
                src_timeutil.parse_offset_datetime(bad)


# ---------------------------------------------------------------------------
# src/load.py (offline parts: dimension maps, timestamp formatting)
# ---------------------------------------------------------------------------

def dim_seed_rows(table: str) -> list[tuple[str, str]]:
    """Parse (code, name) seed rows for dim_site / dim_team from the migration SQL."""
    text = MIGRATION_SQL.read_text(encoding="utf-8")
    m = re.search(r"INSERT INTO " + table + r"\b[^;]*;", text, flags=re.S)
    if not m:
        raise AssertionError(f"INSERT block for {table} not found in {MIGRATION_SQL}")
    rows = re.findall(r"\('([a-z0-9]+)', '([^']+)', (\d+)\)", m.group(0))
    return [(code, name) for code, name, _order in rows]


class _FakeCursor:
    def __init__(self, conn):
        self._conn = conn

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params=None):
        self._conn.executed.append(sql)

    def fetchall(self):
        sql = self._conn.executed[-1]
        if "dim_site" in sql:
            return [{"site_code": c, "site_name": n} for c, n in dim_seed_rows("dim_site")]
        if "dim_team" in sql:
            return [{"team_code": c, "team_name": n} for c, n in dim_seed_rows("dim_team")]
        return []


class _FakeConn:
    def __init__(self):
        self.executed = []

    def cursor(self):
        return _FakeCursor(self)


class LoadOfflineTests(unittest.TestCase):
    """Dimension seeds and load._load_maps without a MySQL connection."""

    def test_dimension_seed_matches_expected_maps(self):
        sites = dim_seed_rows("dim_site")
        teams = dim_seed_rows("dim_team")
        self.assertEqual(sites, [("east", "华东站点"), ("south", "华南站点"), ("north", "华北站点")])
        self.assertEqual(teams, [("team1", "实施一组"), ("team2", "实施二组"), ("team3", "实施三组")])
        self.assertEqual({name: code for code, name in sites}, SITE_MAP)
        self.assertEqual({name: code for code, name in teams}, TEAM_MAP)

    def test_load_maps_with_fake_cursor(self):
        conn = _FakeConn()
        site_map, team_map, site_rev, team_rev = load._load_maps(conn)
        self.assertEqual(site_map, SITE_MAP)
        self.assertEqual(team_map, TEAM_MAP)
        self.assertEqual(site_rev, SITE_BY_CODE)
        self.assertEqual(team_rev, TEAM_BY_CODE)
        self.assertEqual(len(conn.executed), 2)
        self.assertIn("dim_site", conn.executed[0])
        self.assertIn("dim_team", conn.executed[1])
        # The maps built from SQL seeds are the exact ones used by the flow tests.
        self.assertEqual(plan_fixture("golden").outcome, rules.OUTCOME_COMMIT)

    def test_fmt_timestamp(self):
        self.assertIsNone(load.fmt(None))
        self.assertEqual(load.fmt(datetime(2026, 9, 8, 1, 0, 0)), "2026-09-08T01:00:00Z")
        self.assertEqual(load.fmt(datetime(2026, 5, 31, 14, 0, 0)), "2026-05-31T14:00:00Z")


# ---------------------------------------------------------------------------
# Synthetic batches: the batch planner contract of src/rules.py
# ---------------------------------------------------------------------------

def csv_bytes(data_lines: list[str]) -> bytes:
    return (HEADER_LINE + "\n" + "\n".join(data_lines) + "\n").encode("utf-8")


def make_row(source, event_id, ticket_id, site, team, priority, event_type, occurred, ingested):
    return ",".join([source, event_id, ticket_id, site, team, priority, event_type, occurred, ingested])


VALID_A = make_row("helpdesk", "EVT-A-01", "A", "华东站点", "实施一组", "P1", "CREATE",
                   "2026-06-01T00:00:00+08:00", "2026-06-01T00:00:30+08:00")


def run_plan(data_lines: list[str], existing: list | None = None):
    return rules.plan_batch(csv_bytes(data_lines), list(existing or []), SITE_MAP, TEAM_MAP)


class PlanBatchContractTests(unittest.TestCase):
    """Batch-level and row-level planning rules, exercised through real plan_batch()."""

    def test_empty_file(self):
        plan = rules.plan_batch(b"", [], SITE_MAP, TEAM_MAP)
        self.assertEqual(plan.outcome, rules.OUTCOME_REJECTED)
        self.assertEqual(plan.error_code, rules.ERR_EMPTY)
        self.assertEqual(plan.input_rows, 0)
        self.assertEqual(plan.new_rows, 0)
        self.assertEqual(plan.events, [])
        self.assertEqual(plan.error_message, "file is empty")
        rej = project_reject_rows(plan.reject_rows)
        self.assertEqual(len(rej), 1)
        self.assertEqual(rej[0]["row_no"], 0)
        self.assertIsNone(rej[0]["data_row"])
        self.assertEqual(rej[0]["error_code"], rules.ERR_EMPTY)
        self.assertEqual(rej[0]["field_name"], "file")

    def test_header_only(self):
        plan = rules.plan_batch((HEADER_LINE + "\n").encode("utf-8"), [], SITE_MAP, TEAM_MAP)
        self.assertEqual(plan.outcome, rules.OUTCOME_REJECTED)
        self.assertEqual(plan.error_code, rules.ERR_EMPTY)
        self.assertEqual(plan.input_rows, 0)
        self.assertEqual(plan.error_message, "file has a header but no data rows")
        rej = project_reject_rows(plan.reject_rows)
        self.assertEqual(len(rej), 1)
        self.assertEqual(rej[0]["row_no"], 0)
        self.assertEqual(rej[0]["message"], "no data rows")

    def test_bad_header(self):
        plan = rules.plan_batch(b"a,b,c\n1,2,3\n", [], SITE_MAP, TEAM_MAP)
        self.assertEqual(plan.outcome, rules.OUTCOME_REJECTED)
        self.assertEqual(plan.error_code, rules.ERR_HEADER)
        self.assertTrue(plan.error_message.startswith("BAD_HEADER: expected header"), plan.error_message)
        rej = project_reject_rows(plan.reject_rows)
        self.assertEqual(len(rej), 1)
        self.assertEqual(rej[0]["row_no"], 0)
        self.assertEqual(rej[0]["field_name"], "header")
        self.assertEqual(plan.events, [])

    def test_bad_encoding(self):
        plan = rules.plan_batch(b"\xff\xfe\x00\x01not-utf8", [], SITE_MAP, TEAM_MAP)
        self.assertEqual(plan.outcome, rules.OUTCOME_REJECTED)
        self.assertEqual(plan.error_code, rules.ERR_ENCODING)
        rej = project_reject_rows(plan.reject_rows)
        self.assertEqual(len(rej), 1)
        self.assertEqual(rej[0]["row_no"], 0)
        self.assertEqual(rej[0]["field_name"], "file")
        self.assertTrue(plan.error_message)

    def test_missing_required_field(self):
        row = make_row("helpdesk", "", "A", "华东站点", "实施一组", "P1", "CREATE",
                       "2026-06-01T00:00:00+08:00", "2026-06-01T00:00:30+08:00")
        plan = run_plan([row])
        self.assertEqual(plan.outcome, rules.OUTCOME_REJECTED)
        self.assertEqual(plan.error_code, rules.ERR_BATCH)
        rej = project_reject_rows(plan.reject_rows)
        data_rej = [r for r in rej if r["row_no"] != 0]
        self.assertEqual(len(data_rej), 1)
        self.assertEqual(data_rej[0]["row_no"], 2)
        self.assertEqual(data_rej[0]["error_code"], rules.ERR_MISSING)
        self.assertEqual(data_rej[0]["field_name"], "event_id")
        self.assertEqual(data_rej[0]["message"], "empty required field: event_id")
        self.assertEqual(plan.events, [])

    def test_row_level_parse_errors(self):
        rows = [
            make_row("helpdesk", "EVT-R1", "A1", "华东站点", "实施一组", "P1", "CREATE",
                     "2026-06-01T00:00:00", "2026-06-01T00:00:30+08:00"),
            make_row("helpdesk", "EVT-R2", "A2", "华东站点", "实施一组", "P1", "CREATE",
                     "2026-06-01T00:00:00+08:00", "notatime"),
            make_row("helpdesk", "EVT-R3", "A3", "华东站点", "实施一组", "P1", "CREATE",
                     "2026-06-01T00:00:00+08:00", "2026-05-31T23:59:59+08:00"),
            make_row("helpdesk", "EVT-R4", "A4", "西部站点", "实施一组", "P1", "CREATE",
                     "2026-06-01T00:00:00+08:00", "2026-06-01T00:00:30+08:00"),
            make_row("helpdesk", "EVT-R5", "A5", "华东站点", "实施九组", "P1", "CREATE",
                     "2026-06-01T00:00:00+08:00", "2026-06-01T00:00:30+08:00"),
            make_row("helpdesk", "EVT-R6", "A6", "华东站点", "实施一组", "P3", "CREATE",
                     "2026-06-01T00:00:00+08:00", "2026-06-01T00:00:30+08:00"),
            make_row("helpdesk", "EVT-R7", "A7", "华东站点", "实施一组", "P1", "CLOSE",
                     "2026-06-01T00:00:00+08:00", "2026-06-01T00:00:30+08:00"),
        ]
        plan = run_plan(rows)
        self.assertEqual(plan.outcome, rules.OUTCOME_REJECTED)
        self.assertEqual(plan.error_code, rules.ERR_BATCH)
        self.assertEqual(plan.input_rows, 7)
        self.assertEqual(plan.new_rows, 0)
        self.assertEqual(plan.events, [])
        rej = {r["row_no"]: r for r in project_reject_rows(plan.reject_rows)}
        expected = {
            2: (rules.ERR_OCCURRED, "occurred_at"),
            3: (rules.ERR_INGESTED, "ingested_at"),
            4: (rules.ERR_ORDER_TIME, "ingested_at"),
            5: (rules.ERR_SITE, "site"),
            6: (rules.ERR_TEAM, "team"),
            7: (rules.ERR_PRIORITY, "priority"),
            8: (rules.ERR_EVENT_TYPE, "event_type"),
        }
        for row_no, (code, field) in expected.items():
            self.assertIn(row_no, rej, f"missing reject row {row_no}")
            self.assertEqual(rej[row_no]["error_code"], code, f"row {row_no}")
            self.assertEqual(rej[row_no]["field_name"], field, f"row {row_no}")
            self.assertEqual(rej[row_no]["data_row"], row_no - 1)
        self.assertIn("西部站点", rej[5]["message"])
        self.assertEqual(set(rej), {0} | set(expected))
        # each parse row carries the same diagnosis
        by_row_no = {row.row_no: row for row in plan.rows}
        self.assertEqual(len(by_row_no), 7)
        for row_no, (code, field) in expected.items():
            self.assertEqual(by_row_no[row_no].parse_status, rules.STATUS_REJECTED)
            self.assertEqual(by_row_no[row_no].error_code, code)
            self.assertEqual(by_row_no[row_no].error_field, field)

    def test_within_batch_identical_duplicate_is_skipped(self):
        row = make_row("helpdesk", "EVT-DUP-01", "T-DUP", "华东站点", "实施一组", "P1", "CREATE",
                       "2026-06-01T00:00:00+08:00", "2026-06-01T00:00:30+08:00")
        plan = run_plan([row, row])
        self.assertEqual(plan.outcome, rules.OUTCOME_COMMIT)
        self.assertEqual(plan.input_rows, 2)
        self.assertEqual(plan.new_rows, 1)
        self.assertEqual(plan.duplicate_rows, 1)
        self.assertEqual(plan.rejected_rows, 0)
        self.assertEqual(plan.blocked_rows, 0)
        self.assertEqual(plan.reject_rows, [])
        self.assertEqual(len(plan.events), 1)
        self.assertEqual(plan.events[0]["ticket_id"], "T-DUP")
        self.assertEqual([r.parse_status for r in plan.rows], [rules.STATUS_ACCEPTED, rules.STATUS_DUPLICATE])

    def test_within_batch_conflicting_key_is_rejected(self):
        row1 = make_row("helpdesk", "EVT-X-01", "T-X1", "华东站点", "实施一组", "P1", "CREATE",
                        "2026-06-01T00:00:00+08:00", "2026-06-01T00:00:30+08:00")
        row2 = make_row("helpdesk", "EVT-X-01", "T-X2", "华东站点", "实施一组", "P2", "CREATE",
                        "2026-06-01T00:00:00+08:00", "2026-06-01T00:00:30+08:00")
        plan = run_plan([row1, row2])
        self.assertEqual(plan.outcome, rules.OUTCOME_REJECTED)
        self.assertEqual(plan.error_code, rules.ERR_BATCH)
        self.assertEqual(plan.input_rows, 2)
        self.assertEqual(plan.new_rows, 0)
        self.assertEqual(plan.rejected_rows, 1)
        self.assertEqual(plan.blocked_rows, 1)
        self.assertEqual(plan.events, [])
        rej = project_reject_rows(plan.reject_rows)
        self.assertEqual(
            [(r["row_no"], r["data_row"], r["error_code"]) for r in rej],
            [(0, None, rules.ERR_BATCH), (2, 1, rules.ERR_BLOCKED), (3, 2, rules.ERR_CONFLICT)],
        )
        self.assertIn("appears twice in this batch (CSV lines 2 and 3)", rej[2]["message"])
        self.assertEqual([r.parse_status for r in plan.rows], [rules.STATUS_BLOCKED, rules.STATUS_REJECTED])

    def test_golden_plan_rows_metadata(self):
        plan = plan_fixture("golden")
        self.assertEqual(plan.outcome, rules.OUTCOME_COMMIT)
        self.assertEqual((plan.input_rows, plan.new_rows, plan.duplicate_rows, plan.rejected_rows, plan.blocked_rows),
                         (11, 11, 0, 0, 0))
        self.assertEqual(plan.reject_rows, [])
        self.assertEqual(len(plan.events), 11)
        self.assertEqual(len(plan.rows), 11)
        self.assertEqual([r.row_no for r in plan.rows], list(range(2, 13)))
        self.assertEqual([r.parse_status for r in plan.rows], [rules.STATUS_ACCEPTED] * 11)
        for row in plan.rows:
            self.assertEqual(list(row.raw.keys()), HEADER_LINE.split(","))
            self.assertIsNone(row.error_code)
            self.assertIsNone(row.error_field)
            self.assertIsNone(row.error_message)
        types = [e["event_type"] for e in plan.events]
        self.assertEqual(types.count("CREATE"), 6)
        self.assertEqual(types.count("REPLY"), 2)
        self.assertEqual(types.count("RESOLVE"), 2)
        self.assertEqual(types.count("REOPEN"), 1)
        for ev in plan.events:
            self.assertRegex(ev["payload_sha256"], r"^[0-9a-f]{64}$")
            self.assertIsInstance(ev["occurred_at_utc"], datetime)
            self.assertIsInstance(ev["ingested_at_utc"], datetime)
            self.assertRegex(ev["occurred_at_raw"],
                             r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(Z|[+-]\d{2}:\d{2})$")
            self.assertRegex(ev["ingested_at_raw"],
                             r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(Z|[+-]\d{2}:\d{2})$")
            self.assertIn(ev["site_code"], SITE_CODES)
            self.assertIn(ev["team_code"], TEAM_CODES)
        # events returned by a committed plan are ordered by occurred_at_utc
        occurred = [e["occurred_at_utc"] for e in plan.events]
        self.assertEqual(occurred, sorted(occurred))
        self.assertEqual(plan.events[0]["event_id"], "EVT-HELPDESK-A-01")
        self.assertEqual(plan.events[0]["occurred_at_utc"], datetime(2026, 5, 31, 14, 0, 0))
        self.assertEqual(plan.events[0]["ingested_at_utc"], datetime(2026, 5, 31, 14, 0, 20))

    def test_reimport_of_golden_is_all_duplicate(self):
        existing = list(golden_events())
        plan = plan_fixture("golden", existing)
        self.assertEqual(plan.outcome, rules.OUTCOME_DUPLICATE)
        self.assertEqual((plan.input_rows, plan.new_rows, plan.duplicate_rows, plan.rejected_rows, plan.blocked_rows),
                         (11, 0, 11, 0, 0))
        self.assertEqual(plan.events, [])
        self.assertEqual(plan.reject_rows, [])
        self.assertEqual([r.parse_status for r in plan.rows], [rules.STATUS_DUPLICATE] * 11)
        self.assertEqual(plan.error_message,
                         "all rows are duplicates of committed events; no new version published")

    def test_existing_key_with_different_payload_is_conflict(self):
        existing = [dict(e) for e in golden_events()]
        for ev in existing:
            if ev["event_id"] == "EVT-HELPDESK-B-02":
                ev["payload_sha256"] = "0" * 64
        plan = plan_fixture("golden", existing)
        self.assertEqual(plan.outcome, rules.OUTCOME_REJECTED)
        self.assertEqual(plan.error_code, rules.ERR_BATCH)
        self.assertEqual(plan.events, [])
        self.assertEqual(plan.new_rows, 0)
        self.assertEqual(plan.rejected_rows, 1)
        rej = project_reject_rows(plan.reject_rows)
        conflict = [r for r in rej if r["error_code"] == rules.ERR_CONFLICT]
        self.assertEqual(len(conflict), 1)
        self.assertEqual(conflict[0]["row_no"], 4)  # EVT-HELPDESK-B-02 is data row 3 (CSV line 4)
        self.assertEqual(conflict[0]["data_row"], 3)
        self.assertIn("EVT-HELPDESK-B-02", conflict[0]["message"])


# ---------------------------------------------------------------------------
# Golden fixture and the plan section 5 hand-computed answers
# ---------------------------------------------------------------------------

def row_by_key(mat: dict, week: str, source: str, ticket_id: str) -> dict:
    matches = [
        r for r in mat["rows"]
        if r["week_start"].isoformat() == week and r["source"] == source and r["ticket_id"] == ticket_id
    ]
    if len(matches) != 1:
        raise AssertionError(f"expected exactly one materialized row for {week} {source}:{ticket_id}, got {len(matches)}")
    return matches[0]


def agg_week(agg: dict, week: str) -> dict:
    for w in agg["weeks"]:
        if w["week_start"] == week:
            return w
    raise AssertionError(f"week {week} not materialized; have {[w['week_start'] for w in agg['weeks']]}")


class GoldenFlowTests(unittest.TestCase):
    """golden: plan -> materialize -> aggregate must reproduce the hand answers."""

    @classmethod
    def setUpClass(cls):
        cls.plan, cls.mat, cls.agg, cls.verify_errors = clean_flow("golden")

    def test_plan_materialize_and_verify(self):
        self.assertEqual(self.verify_errors, [])
        self.assertEqual((self.plan.input_rows, self.plan.new_rows), (11, 11))
        self.assertEqual(self.mat["cutoff_utc"], datetime(2026, 6, 7, 16, 0, 0))
        self.assertEqual(len(self.mat["rows"]), 12)
        weeks = self.mat["weeks"]
        self.assertEqual([w["week_start"] for w in weeks], [date(2026, 5, 25), date(2026, 6, 1), date(2026, 6, 8)])
        self.assertEqual([w["is_complete"] for w in weeks], [True, True, False])
        self.assertEqual([w["week_start_utc"] for w in weeks],
                         [datetime(2026, 5, 24, 16, 0), datetime(2026, 5, 31, 16, 0), datetime(2026, 6, 7, 16, 0)])
        self.assertEqual([w["week_end_utc"] for w in weeks],
                         [datetime(2026, 5, 31, 16, 0), datetime(2026, 6, 7, 16, 0), datetime(2026, 6, 14, 16, 0)])
        self.assertEqual([w["period_end_utc"] for w in weeks],
                         [datetime(2026, 5, 31, 16, 0), datetime(2026, 6, 7, 16, 0), datetime(2026, 6, 7, 16, 0)])

    def test_materialized_rows_golden_facts(self):
        mat = self.mat
        # A: created Sunday 22:00; open across the whole snapshot window.
        a0 = row_by_key(mat, "2026-05-25", "helpdesk", "A")
        self.assertEqual(a0["created_at_utc"], datetime(2026, 5, 31, 14, 0))
        self.assertEqual(a0["due_at_utc"], datetime(2026, 5, 31, 15, 0))
        self.assertIsNone(a0["first_reply_at_utc"])
        self.assertEqual(int(a0["is_new"]), 1)
        self.assertEqual(int(a0["open_at_start"]), 0)
        self.assertEqual(int(a0["open_at_end"]), 1)
        self.assertEqual(int(a0["is_first_reply_due"]), 1)
        self.assertEqual(int(a0["is_first_reply_met"]), 0)
        self.assertEqual(int(a0["is_first_reply_pending"]), 0)
        self.assertEqual(int(a0["is_overdue_unreplied"]), 1)
        self.assertEqual(a0["backlog_age_minutes"], 120)
        self.assertEqual(a0["last_status_at_end"], "open")
        self.assertEqual(int(a0["resolve_count_in_week"]), 0)
        self.assertEqual(int(a0["reopen_count_in_week"]), 0)
        for wk in ("2026-06-01", "2026-06-08"):
            row = row_by_key(mat, wk, "helpdesk", "A")
            self.assertEqual(int(row["is_new"]), 0)
            self.assertEqual(int(row["open_at_start"]), 1)
            self.assertEqual(int(row["open_at_end"]), 1)
            self.assertEqual(int(row["is_overdue_unreplied"]), 1)
            self.assertEqual(int(row["is_first_reply_due"]), 0)
            self.assertEqual(row["backlog_age_minutes"], 10200)
        # B: created Monday 00:00, replied at 01:00, resolved at 02:00 -> met, then closed.
        b = row_by_key(mat, "2026-06-01", "helpdesk", "B")
        self.assertEqual(b["created_at_utc"], datetime(2026, 5, 31, 16, 0))
        self.assertEqual(b["due_at_utc"], datetime(2026, 5, 31, 17, 0))
        self.assertEqual(b["first_reply_at_utc"], datetime(2026, 5, 31, 17, 0))
        self.assertEqual(int(b["is_first_reply_due"]), 1)
        self.assertEqual(int(b["is_first_reply_met"]), 1)
        self.assertEqual(int(b["is_overdue_unreplied"]), 0)
        self.assertEqual(int(b["open_at_start"]), 0)
        self.assertEqual(int(b["open_at_end"]), 0)
        self.assertEqual(int(b["resolve_count_in_week"]), 1)
        self.assertEqual(int(b["reopen_count_in_week"]), 0)
        self.assertEqual(b["last_status_at_end"], "resolved")
        self.assertIsNone(b["backlog_age_minutes"])
        b2 = row_by_key(mat, "2026-06-08", "helpdesk", "B")
        self.assertEqual(int(b2["open_at_start"]), 0)
        self.assertEqual(int(b2["open_at_end"]), 0)
        self.assertEqual(int(b2["is_overdue_unreplied"]), 0)
        # C: reply one minute late -> due but not met; reopened 06-03 -> open at week end.
        c = row_by_key(mat, "2026-06-01", "helpdesk", "C")
        self.assertEqual(c["created_at_utc"], datetime(2026, 6, 2, 2, 0))
        self.assertEqual(c["first_reply_at_utc"], datetime(2026, 6, 2, 3, 1))
        self.assertEqual(c["due_at_utc"], datetime(2026, 6, 2, 3, 0))
        self.assertEqual(int(c["is_first_reply_due"]), 1)
        self.assertEqual(int(c["is_first_reply_met"]), 0)
        self.assertEqual(int(c["is_overdue_unreplied"]), 0)  # replied -> never in overdue list
        self.assertEqual(int(c["open_at_start"]), 0)
        self.assertEqual(int(c["open_at_end"]), 1)
        self.assertEqual(int(c["resolve_count_in_week"]), 1)
        self.assertEqual(int(c["reopen_count_in_week"]), 1)
        self.assertEqual(c["last_status_at_end"], "open")
        self.assertEqual(c["backlog_age_minutes"], 8040)
        c2 = row_by_key(mat, "2026-06-01", "helpdesk", "C") if False else row_by_key(mat, "2026-06-08", "helpdesk", "C")
        self.assertEqual(int(c2["open_at_start"]), 1)
        self.assertEqual(int(c2["open_at_end"]), 1)
        self.assertEqual(int(c2["reopen_count_in_week"]), 0)
        self.assertEqual(int(c2["resolve_count_in_week"]), 0)
        self.assertEqual(int(c2["is_new"]), 0)
        # D: created Thursday 09:00, no reply -> overdue.
        d = row_by_key(mat, "2026-06-01", "helpdesk", "D")
        self.assertEqual(d["created_at_utc"], datetime(2026, 6, 4, 1, 0))
        self.assertEqual(d["due_at_utc"], datetime(2026, 6, 4, 2, 0))
        self.assertIsNone(d["first_reply_at_utc"])
        self.assertEqual(int(d["is_new"]), 1)
        self.assertEqual(int(d["is_overdue_unreplied"]), 1)
        self.assertEqual(d["backlog_age_minutes"], 5220)
        d2 = row_by_key(mat, "2026-06-08", "helpdesk", "D")
        self.assertEqual(int(d2["open_at_start"]), 1)
        self.assertEqual(int(d2["open_at_end"]), 1)
        self.assertEqual(int(d2["is_overdue_unreplied"]), 1)
        # E: P2 created Sunday 23:30 -> not due at week end -> pending in 06-01, overdue only later.
        e = row_by_key(mat, "2026-06-01", "helpdesk", "E")
        self.assertEqual(e["created_at_utc"], datetime(2026, 6, 7, 15, 30))
        self.assertEqual(e["due_at_utc"], datetime(2026, 6, 7, 19, 30))
        self.assertEqual(int(e["is_new"]), 1)
        self.assertEqual(int(e["is_first_reply_due"]), 0)
        self.assertEqual(int(e["is_first_reply_pending"]), 1)
        self.assertEqual(int(e["is_overdue_unreplied"]), 0)
        self.assertEqual(e["backlog_age_minutes"], 30)
        e2 = row_by_key(mat, "2026-06-08", "helpdesk", "E")
        self.assertEqual(int(e2["open_at_start"]), 1)
        self.assertEqual(int(e2["open_at_end"]), 1)
        self.assertEqual(int(e2["is_first_reply_due"]), 0)
        self.assertEqual(int(e2["is_first_reply_pending"]), 0)
        self.assertEqual(int(e2["is_overdue_unreplied"]), 0)  # due 03:30 > period_end 00:00
        # F: created exactly at the cutoff instant -> belongs to the partial 06-08 week.
        f = row_by_key(mat, "2026-06-08", "helpdesk", "F")
        self.assertEqual(f["created_at_utc"], datetime(2026, 6, 7, 16, 0))
        self.assertEqual(f["due_at_utc"], datetime(2026, 6, 7, 17, 0))
        self.assertEqual(int(f["is_new"]), 1)
        self.assertEqual(int(f["open_at_start"]), 0)
        self.assertEqual(int(f["open_at_end"]), 1)
        self.assertEqual(int(f["is_first_reply_pending"]), 1)
        self.assertEqual(f["backlog_age_minutes"], 0)

    def test_state_and_weeks_match_expected(self):
        expected = expected_of("golden")
        check_state(self, self.agg, expected["state"], "golden", "ticket_id", lists_included=True,
                    events=self.plan.events)
        check_expected_weeks(self, expected, self.agg, "golden", "ticket_id", compact=False)

    def test_plan_section5_anchors(self):
        # 2026-05-25: only A is new (opening 0, new 1, closing 1); A already overdue at week end.
        w0 = agg_week(self.agg, "2026-05-25")["totals"]
        self.assertEqual((w0["open_at_start"], w0["new_tickets"], w0["resolved_count"], w0["reopened_count"],
                          w0["open_at_end"], w0["first_reply_met"], w0["first_reply_due"], w0["first_reply_pending"],
                          w0["overdue_unreplied"]), (0, 1, 0, 0, 1, 0, 1, 0, 1))
        self.assertEqual(w0["overdue_tickets"], ["helpdesk:A"])
        # 2026-06-01: opening 1, new 4, resolved 2, reopened 1, closing 4 [A,C,D,E], met 1/3=33.33%.
        w1 = agg_week(self.agg, "2026-06-01")["totals"]
        self.assertEqual((w1["open_at_start"], w1["new_tickets"], w1["resolved_count"], w1["reopened_count"],
                          w1["open_at_end"]), (1, 4, 2, 1, 4))
        self.assertEqual(w1["new_tickets_list"], ["helpdesk:B", "helpdesk:C", "helpdesk:D", "helpdesk:E"])
        self.assertEqual(w1["resolved_list"], ["helpdesk:B", "helpdesk:C"])
        self.assertEqual(w1["reopened_list"], ["helpdesk:C"])
        self.assertEqual(w1["closing_open_tickets"], ["helpdesk:A", "helpdesk:C", "helpdesk:D", "helpdesk:E"])
        self.assertEqual((w1["first_reply_met"], w1["first_reply_due"], w1["first_reply_pending"]), (1, 3, 1))
        self.assertEqual(w1["first_reply_rate"],
                         {"numerator": 1, "denominator": 3, "rate_percent": 33.33, "display": "33.33%"})
        self.assertEqual(w1["pending_tickets"], ["helpdesk:E"])
        self.assertEqual(w1["overdue_tickets"], ["helpdesk:A", "helpdesk:D"])
        # 2026-06-08 (partial, period_end == cutoff): only F is new; nothing is due yet.
        w2 = agg_week(self.agg, "2026-06-08")["totals"]
        self.assertEqual((w2["open_at_start"], w2["new_tickets"], w2["resolved_count"], w2["reopened_count"],
                          w2["open_at_end"]), (4, 1, 0, 0, 5))
        self.assertEqual(w2["closing_open_tickets"], ["helpdesk:A", "helpdesk:C", "helpdesk:D", "helpdesk:E", "helpdesk:F"])
        self.assertEqual((w2["first_reply_due"], w2["first_reply_pending"]), (0, 1))
        self.assertIsNone(w2["first_reply_rate"]["rate_percent"])
        self.assertEqual(w2["first_reply_rate"]["display"], "暂无到期样本")
        self.assertEqual(w2["pending_tickets"], ["helpdesk:F"])
        self.assertEqual(w2["overdue_tickets"], ["helpdesk:A", "helpdesk:D"])
        # per-site split of 06-01: 华东 1/1=100% (B), 华北 0/1 (C), 华南 0/1 (D), pending E in 华东.
        w1_sites = agg_week(self.agg, "2026-06-01")["per_site"]
        self.assertEqual((w1_sites["east"]["open_at_start"], w1_sites["east"]["new_tickets"],
                          w1_sites["east"]["resolved_count"], w1_sites["east"]["reopened_count"],
                          w1_sites["east"]["open_at_end"]), (1, 2, 1, 0, 2))
        self.assertEqual(w1_sites["east"]["new_tickets_list"], ["helpdesk:B", "helpdesk:E"])
        self.assertEqual(w1_sites["east"]["pending_tickets"], ["helpdesk:E"])
        self.assertEqual(w1_sites["east"]["overdue_tickets"], ["helpdesk:A"])
        self.assertEqual(w1_sites["east"]["first_reply_rate"]["display"], "100.00%")
        self.assertEqual(w1_sites["north"]["first_reply_rate"]["display"], "0.00%")
        self.assertEqual(w1_sites["north"]["overdue_tickets"], [])
        self.assertEqual(w1_sites["south"]["overdue_tickets"], ["helpdesk:D"])

    def test_late_combined_matches_expected(self):
        base = plan_fixture("golden")
        combined = plan_fixture("late", list(base.events))
        self.assertEqual(combined.outcome, rules.OUTCOME_COMMIT)
        self.assertEqual((combined.input_rows, combined.new_rows, combined.duplicate_rows), (1, 1, 0))
        self.assertEqual(len(combined.events), 12)
        mat = rules.materialize(combined.events)
        self.assertEqual(rules.verify_materialization(mat), [])
        self.assertEqual(len(mat["rows"]), 12)
        agg = rules.aggregate(mat, SITE_MAP, TEAM_MAP)
        expected = expected_of("late")
        check_state(self, agg, expected["state"], "late", "ticket_id", lists_included=True, events=combined.events)
        check_expected_weeks(self, expected, agg, "late", "ticket_id", compact=False)
        # D's late reply lands in 06-01, was on time (09:30 < due 10:00), and clears the overdue flag.
        d = row_by_key(mat, "2026-06-01", "helpdesk", "D")
        self.assertEqual(d["first_reply_at_utc"], datetime(2026, 6, 4, 1, 30))
        self.assertEqual(int(d["is_first_reply_due"]), 1)
        self.assertEqual(int(d["is_first_reply_met"]), 1)
        self.assertEqual(int(d["is_overdue_unreplied"]), 0)
        d2 = row_by_key(mat, "2026-06-08", "helpdesk", "D")
        self.assertEqual(int(d2["is_overdue_unreplied"]), 0)
        self.assertEqual(int(d2["open_at_end"]), 1)
        # 06-01 totals after the late row: met 2/3 = 66.67%, overdue [A] only, closing still 4.
        w1 = agg_week(agg, "2026-06-01")["totals"]
        self.assertEqual((w1["first_reply_met"], w1["first_reply_due"]), (2, 3))
        self.assertEqual(w1["first_reply_rate"]["rate_percent"], 66.67)
        self.assertEqual(w1["first_reply_rate"]["display"], "66.67%")
        self.assertEqual(w1["overdue_tickets"], ["helpdesk:A"])
        self.assertEqual(w1["closing_open_tickets"], ["helpdesk:A", "helpdesk:C", "helpdesk:D", "helpdesk:E"])
        self.assertEqual(w1["met_tickets"], ["helpdesk:B", "helpdesk:D"])
        w1_south = agg_week(agg, "2026-06-01")["per_site"]["south"]
        self.assertEqual(w1_south["first_reply_rate"]["display"], "100.00%")
        self.assertEqual(w1_south["overdue_tickets"], [])
        # 06-08: with D's reply recorded, only A is still overdue; D stays open.
        w2 = agg_week(agg, "2026-06-08")["totals"]
        self.assertEqual(w2["open_at_start"], 4)
        self.assertEqual(w2["new_tickets"], 1)
        self.assertEqual(w2["overdue_tickets"], ["helpdesk:A"])
        self.assertEqual(w2["first_reply_pending"], 1)
        self.assertIsNone(w2["first_reply_rate"]["rate_percent"])
        # The golden-only state is the intermediate state recorded in late/expected.json.
        self.assertEqual(rules.aggregate(rules.materialize(base.events), SITE_MAP, TEAM_MAP)["weeks"][1]
                         ["totals"]["first_reply_met"], 1)

    def test_late_standalone_is_rejected(self):
        plan = plan_fixture("late")
        self.assertEqual(plan.outcome, rules.OUTCOME_REJECTED)
        self.assertEqual(plan.error_code, rules.ERR_BATCH)
        self.assertEqual((plan.input_rows, plan.new_rows, plan.rejected_rows, plan.blocked_rows), (1, 0, 1, 0))
        self.assertEqual(plan.events, [])
        rej = project_reject_rows(plan.reject_rows)
        self.assertEqual([(r["row_no"], r["data_row"], r["error_code"]) for r in rej],
                         [(0, None, rules.ERR_BATCH), (2, 1, rules.ERR_MISSING_CREATE)])
        self.assertTrue(plan.error_message.startswith("whole batch rejected: 1 invalid/conflicting row(s)"))
        self.assertEqual([r.parse_status for r in plan.rows], [rules.STATUS_REJECTED])



@lru_cache(maxsize=None)
def batch_plan(name: str, scenario: str):
    return plan_fixture(name, existing_for(BATCH_SCENARIOS[name][scenario]))


class CombinedAndFixtureFlowTests(unittest.TestCase):
    """pending / edge / custom_week / boundary / big: full plan -> materialize -> aggregate."""

    # ---- pending: only not-yet-due tickets, no first-reply denominator ----

    def test_pending_fixture(self):
        plan, mat, agg, verify_errors = clean_flow("pending")
        self.assertEqual(verify_errors, [])
        self.assertEqual((plan.input_rows, plan.new_rows), (2, 2))
        cutoff = datetime(2025, 12, 7, 15, 30)  # 2025-12-07 23:30 Beijing
        self.assertEqual(mat["cutoff_utc"], cutoff)
        self.assertEqual([w["week_start"] for w in mat["weeks"]], [date(2025, 12, 1)])
        self.assertEqual([w["is_complete"] for w in mat["weeks"]], [False])
        self.assertEqual([w["period_end_utc"] for w in mat["weeks"]], [cutoff])
        rows = {(r["source"], r["ticket_id"]): r for r in mat["rows"]}
        self.assertEqual(set(rows), {("helpdesk", "PEND-01"), ("helpdesk", "PEND-02")})
        r1 = rows[("helpdesk", "PEND-01")]
        self.assertEqual(r1["created_at_utc"], datetime(2025, 12, 7, 15, 0))
        self.assertEqual(r1["due_at_utc"], datetime(2025, 12, 7, 19, 0))  # P2 + 4h
        self.assertIsNone(r1["first_reply_at_utc"])
        self.assertEqual((int(r1["is_new"]), int(r1["is_first_reply_due"]), int(r1["is_first_reply_pending"]),
                          int(r1["is_overdue_unreplied"]), int(r1["open_at_end"])), (1, 0, 1, 0, 1))
        self.assertEqual(r1["backlog_age_minutes"], 30)
        r2 = rows[("helpdesk", "PEND-02")]
        self.assertEqual(r2["created_at_utc"], cutoff)
        self.assertEqual(r2["due_at_utc"], datetime(2025, 12, 7, 19, 30))
        self.assertEqual((int(r2["is_new"]), int(r2["is_first_reply_due"]), int(r2["is_first_reply_pending"]),
                          int(r2["is_overdue_unreplied"])), (1, 0, 1, 0))
        self.assertEqual(r2["backlog_age_minutes"], 0)
        w = agg_week(agg, "2025-12-01")["totals"]
        self.assertEqual((w["open_at_start"], w["new_tickets"], w["resolved_count"], w["reopened_count"],
                          w["open_at_end"], w["first_reply_met"], w["first_reply_due"],
                          w["first_reply_pending"], w["overdue_unreplied"]), (0, 2, 0, 0, 2, 0, 0, 2, 0))
        self.assertIsNone(w["first_reply_rate"]["rate_percent"])
        self.assertEqual(w["first_reply_rate"]["display"], "暂无到期样本")
        self.assertEqual(sorted(w["pending_tickets"]), ["helpdesk:PEND-01", "helpdesk:PEND-02"])
        self.assertEqual(w["overdue_tickets"], [])
        expected = expected_of("pending")
        self.assertEqual(expected["materialized_weeks"], ["2025-12-01"])
        self.assertEqual(expected["complete_weeks"], [])
        self.assertEqual(expected["partial_weeks"], ["2025-12-01"])
        check_state(self, agg, expected["state"], "pending", "ticket_id", lists_included=True,
                    events=plan.events)
        check_expected_weeks(self, expected, agg, "pending", "ticket_id", compact=False)
        # 2025-12-08 is an empty week: no events, not materialized.
        self.assertEqual(len(agg["weeks"]), 1)
        empty = expected["empty_week"]
        self.assertEqual(empty["week"], "2025-12-08")
        self.assertIs(empty["has_events"], False)
        self.assertIs(empty["materialized"], False)
        self.assertEqual(empty["expected_display_if_rendered_as_empty_week"]["first_response"], "暂无到期样本")
        for k in ("opening_open", "new_tickets", "resolved", "reopened", "closing_open", "pending",
                  "overdue_unanswered_count"):
            self.assertEqual(empty["expected_display_if_rendered_as_empty_week"][k], 0, f"empty_week: {k}")

    # ---- pending_only: single ticket created 30 minutes before the cutoff ----

    def test_pending_only_fixture(self):
        plan, mat, agg, verify_errors = clean_flow("pending_only")
        self.assertEqual(verify_errors, [])
        self.assertEqual((plan.input_rows, plan.new_rows), (1, 1))
        cutoff = datetime(2026, 6, 7, 15, 30)
        self.assertEqual(mat["cutoff_utc"], cutoff)
        self.assertEqual([w["week_start"] for w in mat["weeks"]], [date(2026, 6, 1)])
        self.assertEqual([w["is_complete"] for w in mat["weeks"]], [False])
        self.assertEqual([w["period_end_utc"] for w in mat["weeks"]], [cutoff])
        self.assertEqual(len(mat["rows"]), 1)
        row = row_by_key(mat, "2026-06-01", "helpdesk", "T-7001")
        self.assertEqual(row["created_at_utc"], cutoff)
        self.assertEqual(row["due_at_utc"], datetime(2026, 6, 7, 19, 30))
        self.assertEqual((int(row["is_new"]), int(row["is_first_reply_due"]), int(row["is_first_reply_pending"]),
                          int(row["is_overdue_unreplied"]), int(row["open_at_end"]),
                          row["backlog_age_minutes"]), (1, 0, 1, 0, 1, 0))
        w = agg_week(agg, "2026-06-01")["totals"]
        self.assertEqual((w["open_at_start"], w["new_tickets"], w["resolved_count"], w["reopened_count"],
                          w["open_at_end"], w["first_reply_met"], w["first_reply_due"],
                          w["first_reply_pending"], w["overdue_unreplied"]), (0, 1, 0, 0, 1, 0, 0, 1, 0))
        self.assertEqual(w["first_reply_rate"]["display"], "暂无到期样本")
        self.assertEqual(w["pending_tickets"], ["helpdesk:T-7001"])
        self.assertEqual(w["overdue_tickets"], [])
        expected = expected_of("pending_only")
        self.assertEqual(expected["materialized_weeks"], ["2026-06-01"])
        check_state(self, agg, expected["state"], "pending_only", "ticket_id", lists_included=True,
                    events=plan.events)
        check_expected_weeks(self, expected, agg, "pending_only", "ticket_id", compact=False)

    # ---- boundary: Sunday 23:59:59 vs Monday 00:00:00 across the week boundary ----

    def test_boundary_fixture(self):
        plan, mat, agg, verify_errors = clean_flow("boundary")
        self.assertEqual(verify_errors, [])
        self.assertEqual((plan.input_rows, plan.new_rows), (2, 2))
        cutoff = datetime(2026, 6, 7, 16, 0)  # 2026-06-08 00:00 Beijing
        self.assertEqual(mat["cutoff_utc"], cutoff)
        self.assertEqual([w["week_start"] for w in mat["weeks"]], [date(2026, 6, 1), date(2026, 6, 8)])
        self.assertEqual([w["is_complete"] for w in mat["weeks"]], [True, False])
        self.assertEqual([w["period_end_utc"] for w in mat["weeks"]], [cutoff, cutoff])
        self.assertEqual(len(mat["rows"]), 3)
        # T-9101 created one second before the boundary -> 06-01, still pending at 06-01 period end.
        a1 = row_by_key(mat, "2026-06-01", "helpdesk", "T-9101")
        self.assertEqual(a1["created_at_utc"], datetime(2026, 6, 7, 15, 59, 59))
        self.assertEqual(a1["due_at_utc"], datetime(2026, 6, 7, 16, 59, 59))
        self.assertEqual((int(a1["is_new"]), int(a1["is_first_reply_due"]), int(a1["is_first_reply_pending"]),
                          int(a1["is_overdue_unreplied"]), int(a1["open_at_start"]),
                          int(a1["open_at_end"]), a1["backlog_age_minutes"]), (1, 0, 1, 0, 0, 1, 0))
        a1b = row_by_key(mat, "2026-06-08", "helpdesk", "T-9101")
        self.assertEqual((int(a1b["is_new"]), int(a1b["open_at_start"]), int(a1b["open_at_end"]),
                          int(a1b["is_first_reply_due"]), int(a1b["is_first_reply_pending"]),
                          int(a1b["is_overdue_unreplied"]), a1b["backlog_age_minutes"]), (0, 1, 1, 0, 0, 0, 0))
        # T-9102 created exactly at 2026-06-08 00:00 Beijing -> 06-08, not 06-01.
        b = row_by_key(mat, "2026-06-08", "helpdesk", "T-9102")
        self.assertEqual(b["created_at_utc"], cutoff)
        self.assertEqual(b["due_at_utc"], datetime(2026, 6, 7, 17, 0))
        self.assertEqual((int(b["is_new"]), int(b["open_at_start"]), int(b["open_at_end"]),
                          int(b["is_first_reply_due"]), int(b["is_first_reply_pending"]),
                          int(b["is_overdue_unreplied"]), b["backlog_age_minutes"]), (1, 0, 1, 0, 1, 0, 0))
        w0 = agg_week(agg, "2026-06-01")["totals"]
        self.assertEqual((w0["open_at_start"], w0["new_tickets"], w0["resolved_count"], w0["reopened_count"],
                          w0["open_at_end"], w0["first_reply_met"], w0["first_reply_due"],
                          w0["first_reply_pending"], w0["overdue_unreplied"]), (0, 1, 0, 0, 1, 0, 0, 1, 0))
        self.assertEqual(w0["new_tickets_list"], ["helpdesk:T-9101"])
        self.assertEqual(w0["pending_tickets"], ["helpdesk:T-9101"])
        self.assertEqual(w0["overdue_tickets"], [])
        w1 = agg_week(agg, "2026-06-08")["totals"]
        self.assertEqual((w1["open_at_start"], w1["new_tickets"], w1["resolved_count"], w1["reopened_count"],
                          w1["open_at_end"], w1["first_reply_met"], w1["first_reply_due"],
                          w1["first_reply_pending"], w1["overdue_unreplied"]), (1, 1, 0, 0, 2, 0, 0, 1, 0))
        self.assertEqual(w1["new_tickets_list"], ["helpdesk:T-9102"])
        self.assertEqual(w1["pending_tickets"], ["helpdesk:T-9102"])
        self.assertEqual(w1["closing_open_tickets"], ["helpdesk:T-9101", "helpdesk:T-9102"])
        expected = expected_of("boundary")
        self.assertEqual(expected["materialized_weeks"], ["2026-06-01", "2026-06-08"])
        self.assertEqual(expected["complete_weeks"], ["2026-06-01"])
        self.assertEqual(expected["partial_weeks"], ["2026-06-08"])
        check_state(self, agg, expected["state"], "boundary", "ticket_id", lists_included=True,
                    events=plan.events)
        check_expected_weeks(self, expected, agg, "boundary", "ticket_id", compact=False)

    # ---- edge: cross-source same id, cross-week reopen, P2 boundary, pending, timezones ----

    def test_edge_fixture(self):
        plan, mat, agg, verify_errors = clean_flow("edge")
        self.assertEqual(verify_errors, [])
        self.assertEqual((plan.input_rows, plan.new_rows), (15, 15))
        cutoff = datetime(2026, 9, 13, 16, 0)  # 2026-09-14 00:00 Beijing
        self.assertEqual(mat["cutoff_utc"], cutoff)
        self.assertEqual([w["week_start"] for w in mat["weeks"]], [date(2026, 9, 7), date(2026, 9, 14)])
        self.assertEqual([w["is_complete"] for w in mat["weeks"]], [True, False])
        self.assertEqual([w["period_end_utc"] for w in mat["weeks"]], [cutoff, cutoff])
        self.assertEqual(len(mat["rows"]), 12)
        self.assertEqual(agg["ticket_count"], 6)
        self.assertEqual(len({e["ticket_id"] for e in plan.events}), 5)  # T-1001 twice (email + portal)

        # (a) cross-source same ticket_id: two independent tickets with different sites.
        e1 = row_by_key(mat, "2026-09-07", "email", "T-1001")
        self.assertEqual(e1["created_at_utc"], datetime(2026, 9, 8, 1, 0))
        self.assertEqual(e1["due_at_utc"], datetime(2026, 9,8, 2, 0))
        self.assertEqual(e1["first_reply_at_utc"], datetime(2026, 9, 8, 1, 20))
        self.assertEqual((int(e1["is_new"]), int(e1["is_first_reply_due"]), int(e1["is_first_reply_met"]),
                          int(e1["is_overdue_unreplied"]), int(e1["open_at_end"]),
                          int(e1["resolve_count_in_week"]), int(e1["reopen_count_in_week"])),
                         (1, 1, 1, 0, 0, 1, 0))
        p1 = row_by_key(mat, "2026-09-07", "portal", "T-1001")
        self.assertEqual(p1["created_at_utc"], datetime(2026, 9, 8, 2, 0))
        self.assertEqual(p1["due_at_utc"], datetime(2026, 9, 8, 3, 0))
        self.assertIsNone(p1["first_reply_at_utc"])
        self.assertEqual((int(p1["is_new"]), int(p1["is_first_reply_due"]), int(p1["is_first_reply_met"]),
                          int(p1["is_first_reply_pending"]), int(p1["is_overdue_unreplied"]),
                          int(p1["open_at_end"]), p1["backlog_age_minutes"]), (1, 1, 0, 0, 1, 1, 8040))
        p1b = row_by_key(mat, "2026-09-14", "portal", "T-1001")
        self.assertEqual((int(p1b["is_new"]), int(p1b["open_at_start"]), int(p1b["open_at_end"]),
                          int(p1b["is_first_reply_due"]), int(p1b["is_first_reply_pending"]),
                          int(p1b["is_overdue_unreplied"]), p1b["backlog_age_minutes"]), (0, 1, 1, 0, 0, 1, 8040))
        e1b = row_by_key(mat, "2026-09-14", "email", "T-1001")
        self.assertEqual((int(e1b["is_new"]), int(e1b["open_at_start"]), int(e1b["open_at_end"]),
                          int(e1b["is_first_reply_due"]), int(e1b["is_overdue_unreplied"])), (0, 0, 0, 0, 0))

        # (b) cross-week reopen: T-1002 created 09-06T16:30Z (Beijing 09-07 00:30), REOPEN at 09-13T16:00Z.
        t2 = row_by_key(mat, "2026-09-07", "helpdesk", "T-1002")
        self.assertEqual(t2["created_at_utc"], datetime(2026, 9, 6, 16, 30))
        self.assertEqual(t2["due_at_utc"], datetime(2026, 9, 6, 17, 30))
        self.assertEqual(t2["first_reply_at_utc"], datetime(2026, 9, 6, 17, 0))
        self.assertEqual((int(t2["is_new"]), int(t2["is_first_reply_due"]), int(t2["is_first_reply_met"]),
                          int(t2["open_at_start"]), int(t2["open_at_end"]), int(t2["resolve_count_in_week"]),
                          int(t2["reopen_count_in_week"]), t2["last_status_at_end"]), (1, 1, 1, 0, 0, 1, 0, "resolved"))
        t2b = row_by_key(mat, "2026-09-14", "helpdesk", "T-1002")
        self.assertEqual(t2b["created_at_utc"], datetime(2026, 9, 6, 16, 30))
        self.assertEqual(t2b["first_reply_at_utc"], datetime(2026, 9, 6, 17, 0))
        self.assertEqual((int(t2b["is_new"]), int(t2b["open_at_start"]), int(t2b["open_at_end"]),
                          int(t2b["resolve_count_in_week"]), int(t2b["reopen_count_in_week"]),
                          int(t2b["is_first_reply_due"]), int(t2b["is_first_reply_met"]),
                          int(t2b["is_first_reply_pending"]), int(t2b["is_overdue_unreplied"]),
                          t2b["last_status_at_end"]), (0, 0, 1, 0, 1, 0, 0, 0, 0, "open"))
        # Reopen does not reset the first reply: it stays 17:00Z in the 09-07 week.
        self.assertEqual(t2b["first_reply_at_utc"], t2["first_reply_at_utc"])

        # (c) P2 exactly 4h (hit) vs 1s late (miss).
        t3 = row_by_key(mat, "2026-09-07", "helpdesk", "T-1003")
        self.assertEqual((t3["created_at_utc"], t3["due_at_utc"], t3["first_reply_at_utc"]),
                         (datetime(2026, 9, 8, 1, 0), datetime(2026, 9, 8, 5, 0), datetime(2026, 9, 8, 5, 0)))
        self.assertEqual((int(t3["is_first_reply_due"]), int(t3["is_first_reply_met"]),
                          int(t3["open_at_end"])), (1, 1, 0))
        t4 = row_by_key(mat, "2026-09-07", "helpdesk", "T-1004")
        self.assertEqual((t4["created_at_utc"], t4["due_at_utc"], t4["first_reply_at_utc"]),
                         (datetime(2026, 9, 8, 1, 0), datetime(2026, 9, 8, 5, 0), datetime(2026, 9, 8, 5, 0, 1)))
        self.assertEqual((int(t4["is_first_reply_due"]), int(t4["is_first_reply_met"]),
                          int(t4["is_overdue_unreplied"]), int(t4["open_at_end"])), (1, 0, 0, 0))

        # (d) P2 created Sunday 23:30 -> not due at 09-14 00:00 -> pending in 09-07 only.
        t5 = row_by_key(mat, "2026-09-07", "helpdesk", "T-1005")
        self.assertEqual((t5["created_at_utc"], t5["due_at_utc"]), (datetime(2026, 9, 13, 15, 30),
                                                                     datetime(2026, 9, 13, 19, 30)))
        self.assertEqual((int(t5["is_new"]), int(t5["is_first_reply_due"]), int(t5["is_first_reply_pending"]),
                          int(t5["is_overdue_unreplied"]), int(t5["open_at_end"]),
                          t5["backlog_age_minutes"]), (1, 0, 1, 0, 1, 30))
        t5b = row_by_key(mat, "2026-09-14", "helpdesk", "T-1005")
        self.assertEqual((int(t5b["is_new"]), int(t5b["open_at_start"]), int(t5b["open_at_end"]),
                          int(t5b["is_first_reply_due"]), int(t5b["is_first_reply_pending"]),
                          int(t5b["is_overdue_unreplied"]), t5b["backlog_age_minutes"]), (0, 1, 1, 0, 0, 0, 30))

        # 09-07 totals: opening 0, new 6, resolved 4, reopened 0, closing 2; met 3/5 = 60.00%.
        w0 = agg_week(agg, "2026-09-07")["totals"]
        self.assertEqual((w0["open_at_start"], w0["new_tickets"], w0["resolved_count"], w0["reopened_count"],
                          w0["open_at_end"]), (0, 6, 4, 0, 2))
        self.assertEqual((w0["first_reply_met"], w0["first_reply_due"], w0["first_reply_pending"],
                          w0["overdue_unreplied"]), (3, 5, 1, 1))
        self.assertEqual(w0["first_reply_rate"],
                         {"numerator": 3, "denominator": 5, "rate_percent": 60.0, "display": "60.00%"})
        self.assertEqual(sorted(w0["new_tickets_list"]),
                         ["email:T-1001", "helpdesk:T-1002", "helpdesk:T-1003", "helpdesk:T-1004",
                          "helpdesk:T-1005", "portal:T-1001"])
        self.assertEqual(sorted(w0["resolved_list"]), ["email:T-1001", "helpdesk:T-1002", "helpdesk:T-1003",
                                                       "helpdesk:T-1004"])
        self.assertEqual(sorted(w0["closing_open_tickets"]), ["helpdesk:T-1005", "portal:T-1001"])
        self.assertEqual(sorted(w0["met_tickets"]), ["email:T-1001", "helpdesk:T-1002", "helpdesk:T-1003"])
        self.assertEqual(sorted(w0["due_tickets"]), ["email:T-1001", "helpdesk:T-1002", "helpdesk:T-1003",
                                                     "helpdesk:T-1004", "portal:T-1001"])
        self.assertEqual(w0["pending_tickets"], ["helpdesk:T-1005"])
        self.assertEqual(w0["overdue_tickets"], ["portal:T-1001"])
        # 09-14 totals: opening 2, new 0, resolved 0, reopened 1, closing 3; no new first-reply samples.
        w1 = agg_week(agg, "2026-09-14")["totals"]
        self.assertEqual((w1["open_at_start"], w1["new_tickets"], w1["resolved_count"], w1["reopened_count"],
                          w1["open_at_end"]), (2, 0, 0, 1, 3))
        self.assertEqual((w1["first_reply_met"], w1["first_reply_due"], w1["first_reply_pending"],
                          w1["overdue_unreplied"]), (0, 0, 0, 1))
        self.assertEqual(w1["first_reply_rate"]["display"], "暂无到期样本")
        self.assertEqual(w1["reopened_list"], ["helpdesk:T-1002"])
        self.assertEqual(sorted(w1["closing_open_tickets"]),
                         ["helpdesk:T-1002", "helpdesk:T-1005", "portal:T-1001"])
        self.assertEqual(w1["pending_tickets"], [])
        self.assertEqual(w1["overdue_tickets"], ["portal:T-1001"])
        # Per-site 09-07: east 3 new/3 resolved/2 met of 3; south 2 new/0 resolved/pending 1/overdue 1; north 1/1.
        s0 = agg_week(agg, "2026-09-07")["per_site"]
        self.assertEqual((s0["east"]["open_at_start"], s0["east"]["new_tickets"], s0["east"]["resolved_count"],
                          s0["east"]["open_at_end"], s0["east"]["first_reply_met"], s0["east"]["first_reply_due"],
                          s0["east"]["first_reply_pending"], s0["east"]["overdue_unreplied"]), (0, 3, 3, 0, 2, 3, 0, 0))
        self.assertEqual(s0["east"]["first_reply_rate"]["display"], "66.67%")
        self.assertEqual((s0["south"]["new_tickets"], s0["south"]["resolved_count"], s0["south"]["open_at_end"],
                          s0["south"]["first_reply_met"], s0["south"]["first_reply_due"],
                          s0["south"]["first_reply_pending"], s0["south"]["overdue_unreplied"]), (2, 0, 2, 0, 1, 1, 1))
        self.assertEqual(s0["south"]["pending_tickets"], ["helpdesk:T-1005"])
        self.assertEqual(s0["south"]["overdue_tickets"], ["portal:T-1001"])
        self.assertEqual((s0["north"]["new_tickets"], s0["north"]["resolved_count"], s0["north"]["open_at_end"],
                          s0["north"]["first_reply_met"], s0["north"]["first_reply_due"]), (1, 1, 0, 1, 1))
        self.assertEqual(s0["north"]["first_reply_rate"]["display"], "100.00%")
        s1 = agg_week(agg, "2026-09-14")["per_site"]
        self.assertEqual((s1["east"]["open_at_start"], s1["east"]["new_tickets"], s1["east"]["resolved_count"],
                          s1["east"]["reopened_count"], s1["east"]["open_at_end"]), (0, 0, 0, 0, 0))
        self.assertEqual((s1["south"]["open_at_start"], s1["south"]["new_tickets"], s1["south"]["open_at_end"],
                          s1["south"]["overdue_unreplied"]), (2, 0, 2, 1))
        self.assertEqual((s1["north"]["open_at_start"], s1["north"]["reopened_count"], s1["north"]["open_at_end"]),
                         (0, 1, 1))
        expected = expected_of("edge")
        self.assertEqual(expected["materialized_weeks"], ["2026-09-07", "2026-09-14"])
        self.assertEqual(expected["complete_weeks"], ["2026-09-07"])
        self.assertEqual(expected["partial_weeks"], ["2026-09-14"])
        check_state(self, agg, expected["state"], "edge", "source", lists_included=True, events=plan.events)
        check_expected_weeks(self, expected, agg, "edge", "source", compact=False)

    # ---- custom_week: two-origin reopen, P2 boundaries, pending, partial cutoff at 09-14 09:00 ----

    def test_custom_week_fixture(self):
        plan, mat, agg, verify_errors = clean_flow("custom_week")
        self.assertEqual(verify_errors, [])
        self.assertEqual((plan.input_rows, plan.new_rows), (15, 15))
        cutoff = datetime(2026, 9, 14, 1, 0)  # 2026-09-14 09:00 Beijing
        self.assertEqual(mat["cutoff_utc"], cutoff)
        self.assertEqual([w["week_start"] for w in mat["weeks"]], [date(2026, 9, 7), date(2026, 9, 14)])
        self.assertEqual([w["is_complete"] for w in mat["weeks"]], [True, False])
        self.assertEqual([w["period_end_utc"] for w in mat["weeks"]],
                         [datetime(2026, 9, 13, 16, 0), cutoff])
        self.assertEqual(len(mat["rows"]), 10)
        # 5 (source, ticket_id) keys but only 4 distinct ticket_ids (T-9001 under helpdesk and email).
        self.assertEqual(agg["ticket_count"], 5)
        self.assertEqual(len({e["ticket_id"] for e in plan.events}), 4)  # T-9001 twice

        # Same-week reopen: helpdesk:T-9001 reopened 09-09, still closing OPEN in the 09-07 week.
        h9 = row_by_key(mat, "2026-09-07", "helpdesk", "T-9001")
        self.assertEqual((h9["created_at_utc"], h9["due_at_utc"], h9["first_reply_at_utc"]),
                         (datetime(2026, 9, 8, 1, 0), datetime(2026, 9, 8, 2, 0), datetime(2026, 9, 8, 1, 30)))
        self.assertEqual((int(h9["is_new"]), int(h9["is_first_reply_due"]), int(h9["is_first_reply_met"]),
                          int(h9["resolve_count_in_week"]), int(h9["reopen_count_in_week"]),
                          int(h9["open_at_start"]), int(h9["open_at_end"]), h9["last_status_at_end"],
                          h9["backlog_age_minutes"]), (1, 1, 1, 1, 1, 0, 1, "open", 8100))
        h9b = row_by_key(mat, "2026-09-14", "helpdesk", "T-9001")
        self.assertEqual((int(h9b["is_new"]), int(h9b["open_at_start"]), int(h9b["open_at_end"]),
                          int(h9b["resolve_count_in_week"]), int(h9b["reopen_count_in_week"]),
                          int(h9b["is_first_reply_due"]), int(h9b["is_overdue_unreplied"])), (0, 1, 1, 0, 0, 0, 0))
        # Cross-week reopen: email:T-9001 reopened 09-14 09:00 (== cutoff), opening 0 -> closing 1.
        e9 = row_by_key(mat, "2026-09-07", "email", "T-9001")
        self.assertEqual((e9["created_at_utc"], e9["due_at_utc"], e9["first_reply_at_utc"]),
                         (datetime(2026, 9, 8, 1, 10), datetime(2026, 9, 8, 2, 10), datetime(2026, 9, 8, 1, 40)))
        self.assertEqual((int(e9["is_new"]), int(e9["is_first_reply_due"]), int(e9["is_first_reply_met"]),
                          int(e9["resolve_count_in_week"]), int(e9["reopen_count_in_week"]),
                          int(e9["open_at_start"]), int(e9["open_at_end"]), e9["last_status_at_end"]),
                         (1, 1, 1, 1, 0, 0, 0, "resolved"))
        e9b = row_by_key(mat, "2026-09-14", "email", "T-9001")
        self.assertEqual((int(e9b["is_new"]), int(e9b["open_at_start"]), int(e9b["open_at_end"]),
                          int(e9b["resolve_count_in_week"]), int(e9b["reopen_count_in_week"]),
                          int(e9b["is_first_reply_due"]), int(e9b["is_first_reply_met"]),
                          int(e9b["is_first_reply_pending"]), int(e9b["is_overdue_unreplied"]),
                          e9b["last_status_at_end"], e9b["backlog_age_minutes"]),
                         (0, 0, 1, 0, 1, 0, 0, 0, 0, "open", 8630))
        # P2 4h hit vs 1s miss.
        h2 = row_by_key(mat, "2026-09-07", "helpdesk", "T-9002")
        self.assertEqual((h2["due_at_utc"], h2["first_reply_at_utc"]), (datetime(2026, 9, 8, 5, 0),
                                                                         datetime(2026, 9, 8, 5, 0)))
        self.assertEqual((int(h2["is_first_reply_due"]), int(h2["is_first_reply_met"]),
                          int(h2["open_at_end"])), (1, 1, 0))
        h3 = row_by_key(mat, "2026-09-07", "helpdesk", "T-9003")
        self.assertEqual((h3["due_at_utc"], h3["first_reply_at_utc"]), (datetime(2026, 9, 8, 5, 0),
                                                                         datetime(2026, 9, 8, 5, 0, 1)))
        self.assertEqual((int(h3["is_first_reply_due"]), int(h3["is_first_reply_met"]),
                          int(h3["open_at_end"])), (1, 0, 0))
        # T-9004: pending in 09-07; overdue 5.5h in the 09-14 partial week (period_end 09-14 09:00).
        h4 = row_by_key(mat, "2026-09-07", "helpdesk", "T-9004")
        self.assertEqual((h4["created_at_utc"], h4["due_at_utc"]), (datetime(2026, 9, 13, 15, 30),
                                                                     datetime(2026, 9, 13, 19, 30)))
        self.assertEqual((int(h4["is_first_reply_pending"]), int(h4["is_overdue_unreplied"]),
                          h4["backlog_age_minutes"]), (1, 0, 30))
        h4b = row_by_key(mat, "2026-09-14", "helpdesk", "T-9004")
        self.assertEqual((int(h4b["is_new"]), int(h4b["open_at_start"]), int(h4b["open_at_end"]),
                          int(h4b["is_first_reply_pending"]), int(h4b["is_overdue_unreplied"]),
                          h4b["backlog_age_minutes"]), (0, 1, 1, 0, 1, 570))
        w0 = agg_week(agg, "2026-09-07")["totals"]
        self.assertEqual((w0["open_at_start"], w0["new_tickets"], w0["resolved_count"], w0["reopened_count"],
                          w0["open_at_end"], w0["first_reply_met"], w0["first_reply_due"],
                          w0["first_reply_pending"], w0["overdue_unreplied"]), (0, 5, 4, 1, 2, 3, 4, 1, 0))
        self.assertEqual(w0["first_reply_rate"],
                         {"numerator": 3, "denominator": 4, "rate_percent": 75.0, "display": "75.00%"})
        self.assertEqual(w0["reopened_list"], ["helpdesk:T-9001"])
        self.assertEqual(sorted(w0["closing_open_tickets"]), ["helpdesk:T-9001", "helpdesk:T-9004"])
        self.assertEqual(w0["pending_tickets"], ["helpdesk:T-9004"])
        w1 = agg_week(agg, "2026-09-14")["totals"]
        self.assertEqual((w1["open_at_start"], w1["new_tickets"], w1["resolved_count"], w1["reopened_count"],
                          w1["open_at_end"], w1["first_reply_met"], w1["first_reply_due"],
                          w1["first_reply_pending"], w1["overdue_unreplied"]), (2, 0, 0, 1, 3, 0, 0, 0, 1))
        self.assertEqual(w1["first_reply_rate"]["display"], "暂无到期样本")
        self.assertEqual(w1["reopened_list"], ["email:T-9001"])
        self.assertEqual(sorted(w1["closing_open_tickets"]),
                         ["email:T-9001", "helpdesk:T-9001", "helpdesk:T-9004"])
        self.assertEqual(w1["overdue_tickets"], ["helpdesk:T-9004"])
        s0 = agg_week(agg, "2026-09-07")["per_site"]
        self.assertEqual((s0["east"]["new_tickets"], s0["east"]["resolved_count"], s0["east"]["reopened_count"],
                          s0["east"]["open_at_end"], s0["east"]["first_reply_met"], s0["east"]["first_reply_due"]),
                         (2, 2, 1, 1, 2, 2))
        self.assertEqual((s0["south"]["new_tickets"], s0["south"]["resolved_count"], s0["south"]["open_at_end"],
                          s0["south"]["first_reply_met"], s0["south"]["first_reply_due"]), (2, 2, 0, 1, 2))
        self.assertEqual(s0["south"]["first_reply_rate"]["display"], "50.00%")
        self.assertEqual((s0["north"]["new_tickets"], s0["north"]["resolved_count"], s0["north"]["open_at_end"],
                          s0["north"]["first_reply_pending"], s0["north"]["first_reply_due"]), (1, 0, 1, 1, 0))
        self.assertEqual(s0["north"]["first_reply_rate"]["display"], "暂无到期样本")
        s1 = agg_week(agg, "2026-09-14")["per_site"]
        self.assertEqual((s1["east"]["open_at_start"], s1["east"]["reopened_count"], s1["east"]["open_at_end"]), (1, 1, 2))
        self.assertEqual((s1["north"]["open_at_start"], s1["north"]["open_at_end"],
                          s1["north"]["overdue_unreplied"]), (1, 1, 1))
        self.assertEqual((s1["south"]["open_at_start"], s1["south"]["open_at_end"]), (0, 0))
        expected = expected_of("custom_week")
        self.assertEqual(expected["materialized_weeks"], ["2026-09-07", "2026-09-14"])
        check_state(self, agg, expected["state"], "custom_week", "source", lists_included=True,
                    events=plan.events)
        check_expected_weeks(self, expected, agg, "custom_week", "source", compact=False)

    # ---- big: 29826 events, 10507 ticket keys, 9 materialized weeks (8 complete + 07-20 partial) ----

    def test_big_fixture(self):
        plan, mat, agg, verify_errors = clean_flow("big")
        self.assertEqual(verify_errors, [])
        self.assertEqual(len(plan.events), 29826)
        cutoff = datetime(2026, 7, 19, 16, 0)  # 2026-07-20 00:00 Beijing
        self.assertEqual(mat["cutoff_utc"], cutoff)
        self.assertEqual(agg["ticket_count"], 10507)
        self.assertEqual(len({e["ticket_id"] for e in plan.events}), 10447)
        weeks = agg["weeks"]
        self.assertEqual([w["week_start"] for w in weeks],
                         ["2026-05-25", "2026-06-01", "2026-06-08", "2026-06-15", "2026-06-22",
                          "2026-06-29", "2026-07-06", "2026-07-13", "2026-07-20"])
        self.assertEqual([w["is_complete"] for w in weeks], [True] * 8 + [False])
        self.assertEqual(weeks[-1]["period_end_utc"], cutoff)
        self.assertEqual(agg["cutoff_local"], "2026-07-20 00:00")

        # 05-25: only golden A; 0/1 = 0.00%.
        w0 = weeks[0]["totals"]
        self.assertEqual((w0["open_at_start"], w0["new_tickets"], w0["resolved_count"], w0["reopened_count"],
                          w0["open_at_end"], w0["first_reply_met"], w0["first_reply_due"],
                          w0["first_reply_pending"], w0["overdue_unreplied"]), (0, 1, 0, 0, 1, 0, 1, 0, 1))
        self.assertEqual(w0["new_tickets_list"], ["helpdesk:A"])
        self.assertEqual(w0["overdue_tickets"], ["helpdesk:A"])
        self.assertEqual(w0["first_reply_rate"]["display"], "0.00%")
        # 06-01: golden A-F + late D reply; 2/3 = 66.67%, overdue [A], pending [E].
        w1 = weeks[1]["totals"]
        self.assertEqual((w1["open_at_start"], w1["new_tickets"], w1["resolved_count"], w1["reopened_count"],
                          w1["open_at_end"], w1["first_reply_met"], w1["first_reply_due"],
                          w1["first_reply_pending"], w1["overdue_unreplied"]), (1, 4, 2, 1, 4, 2, 3, 1, 1))
        self.assertEqual(w1["first_reply_rate"],
                         {"numerator": 2, "denominator": 3, "rate_percent": 66.67, "display": "66.67%"})
        self.assertEqual(sorted(w1["pending_tickets"]), ["helpdesk:E"])
        self.assertEqual(w1["overdue_tickets"], ["helpdesk:A"])
        self.assertEqual(sorted(w1["met_tickets"]), ["helpdesk:B", "helpdesk:D"])
        self.assertEqual(sorted(w1["closing_open_tickets"]),
                         ["helpdesk:A", "helpdesk:C", "helpdesk:D", "helpdesk:E"])
        s1 = weeks[1]["per_site"]
        self.assertEqual((s1["east"]["open_at_start"], s1["east"]["new_tickets"], s1["east"]["resolved_count"],
                          s1["east"]["reopened_count"], s1["east"]["open_at_end"], s1["east"]["first_reply_met"],
                          s1["east"]["first_reply_due"], s1["east"]["pending_tickets"],
                          s1["east"]["overdue_tickets"]),
                         (1, 2, 1, 0, 2, 1, 1, ["helpdesk:E"], ["helpdesk:A"]))
        self.assertEqual(s1["east"]["first_reply_rate"]["display"], "100.00%")
        self.assertEqual((s1["south"]["new_tickets"], s1["south"]["resolved_count"], s1["south"]["open_at_end"],
                          s1["south"]["first_reply_met"], s1["south"]["first_reply_due"],
                          s1["south"]["overdue_tickets"]), (1, 0, 1, 1, 1, []))
        self.assertEqual(s1["south"]["first_reply_rate"]["display"], "100.00%")
        self.assertEqual((s1["north"]["new_tickets"], s1["north"]["resolved_count"], s1["north"]["reopened_count"],
                          s1["north"]["open_at_end"], s1["north"]["first_reply_met"],
                          s1["north"]["first_reply_due"]), (1, 1, 1, 1, 0, 1))
        self.assertEqual(s1["north"]["first_reply_rate"]["display"], "0.00%")

        # Every week conserves; 07-20 starts at 07-13 closing (4180) and adds only BIG-BND-01.
        for w in weeks:
            t = w["totals"]
            self.assertEqual(t["open_at_start"] + t["new_tickets"] - t["resolved_count"] + t["reopened_count"],
                             t["open_at_end"], f"conservation {w['week_start']}")
            self.assertEqual(t["conservation_diff"], 0)
        w13 = agg_week(agg, "2026-07-13")["totals"]
        w20 = agg_week(agg, "2026-07-20")["totals"]
        self.assertEqual(w13["open_at_end"], 4180)
        self.assertEqual((w20["open_at_start"], w20["new_tickets"], w20["resolved_count"], w20["reopened_count"],
                          w20["open_at_end"]), (4180, 1, 0, 0, 4181))
        self.assertEqual(len(w20["closing_open_tickets"]), 4181)
        self.assertIn("helpdesk:BIG-BND-01", w20["closing_open_tickets"])
        self.assertIn("helpdesk:A", w20["closing_open_tickets"])
        self.assertEqual(w20["new_tickets_list"], ["helpdesk:BIG-BND-01"])
        self.assertEqual((w20["first_reply_met"], w20["first_reply_due"], w20["first_reply_pending"]), (0, 0, 1))
        self.assertEqual(w20["first_reply_rate"]["display"], "暂无到期样本")
        self.assertEqual(w20["pending_tickets"], ["helpdesk:BIG-BND-01"])
        # Overdue set at 07-20 == the set open & still overdue at the end of 07-13 (nothing new is due).
        self.assertEqual(sorted(w20["overdue_tickets"]), sorted(w13["overdue_tickets"]))
        self.assertEqual(w20["overdue_unreplied"], w13["overdue_unreplied"])
        self.assertEqual(w20["overdue_unreplied"], 1473)

        expected = expected_of("big")
        self.assertEqual(expected["materialized_weeks"], [w["week_start"] for w in weeks])
        self.assertEqual(expected["complete_weeks"], [w["week_start"] for w in weeks[:8]])
        self.assertEqual(expected["partial_weeks"], ["2026-07-20"])
        check_state(self, agg, expected["state"], "big", "source", lists_included=False, events=plan.events)
        check_expected_weeks(self, expected, agg, "big", "source", compact=True)


class BatchFixturesTests(unittest.TestCase):
    """plan_batch() against fixtures/expected.json batch_views and batches."""

    def _view_keys(self, view: dict) -> tuple:
        keys = ("input_rows", "new_rows", "duplicate_rows", "rejected_rows", "blocked_rows", "outcome")
        return tuple(view[k] for k in keys)

    def test_all_batches_match_plan(self):
        BATCH_CORE = {"file", "sha256", "scenario", "input_rows", "new_rows", "duplicate_rows",
                      "rejected_rows", "blocked_rows", "outcome", "error_code", "reject_rows"}
        for name in ALL:
            with self.subTest(fixture=name):
                expected = expected_of(name)
                scenarios = BATCH_SCENARIOS[name]
                self.assertEqual(set(expected["batch_views"]), set(scenarios), f"{name}: batch_views scenarios")
                batches = expected["batches"]
                self.assertEqual([b["scenario"] for b in batches], list(scenarios), f"{name}: batches order")
                raw = fixture_csv_bytes(name)
                raw_sha = sha256_bytes(raw)
                for b in batches:
                    self.assertTrue(BATCH_CORE <= set(b), f"{name}.{b['scenario']}: missing batch keys")
                    self.assertEqual(b["file"], f"fixtures/{RELS[name]}/events.csv")
                    self.assertEqual(b["sha256"], raw_sha)
                for scenario, existing_spec in scenarios.items():
                    plan = batch_plan(name, scenario)
                    view = expected["batch_views"][scenario]
                    entry = next(b for b in batches if b["scenario"] == scenario)
                    where = f"{name}.{scenario}"
                    self.assertEqual(self._view_keys(view), self._view_keys(entry), f"{where}: view vs batch counts")
                    self.assertEqual(
                        (plan.input_rows, plan.new_rows, plan.duplicate_rows, plan.rejected_rows,
                         plan.blocked_rows, plan.outcome),
                        self._view_keys(view), f"{where}: plan vs batch_view")
                    if view.get("error_code") is not None:
                        self.assertEqual(plan.error_code, view["error_code"], f"{where}: error_code")
                        self.assertEqual(entry["error_code"], view["error_code"], f"{where}: batch error_code")
                    else:
                        self.assertIsNone(plan.error_code, f"{where}: plan error_code")
                    rej = project_reject_rows(plan.reject_rows)
                    self.assertEqual(rej, view["reject_rows"], f"{where}: reject_rows vs batch_view")
                    self.assertEqual(rej, entry["reject_rows"], f"{where}: reject_rows vs batches entry")
                    # Row-level status accounting must agree with the batch counts.
                    statuses = [r.parse_status for r in plan.rows]
                    self.assertEqual(statuses.count(rules.STATUS_ACCEPTED), plan.new_rows, f"{where}: accepted")
                    self.assertEqual(statuses.count(rules.STATUS_DUPLICATE), plan.duplicate_rows, f"{where}: duplicate")
                    self.assertEqual(statuses.count(rules.STATUS_BLOCKED), plan.blocked_rows, f"{where}: blocked")
                    self.assertEqual(statuses.count(rules.STATUS_REJECTED), plan.rejected_rows, f"{where}: rejected")
                    self.assertEqual(len(plan.rows), plan.input_rows, f"{where}: one row per data row")
                    for r in rej:
                        if r["row_no"] == 0:
                            self.assertIsNone(r["data_row"], f"{where}: batch row data_row")
                        else:
                            self.assertEqual(r["data_row"], r["row_no"] - 1, f"{where}: data_row == row_no-1")
                    if plan.outcome == rules.OUTCOME_COMMIT:
                        # A committed plan returns the full post-import event list:
                        # previously committed events plus the newly accepted rows.
                        self.assertEqual(len(plan.events),
                                         len(existing_for(existing_spec)) + plan.new_rows,
                                         f"{where}: committed events")
                        self.assertEqual(plan.rejected_rows, 0, f"{where}: committed rejected")
                        self.assertEqual(plan.blocked_rows, 0, f"{where}: committed blocked")
                        self.assertIn(plan.error_message, (None, ""), f"{where}: committed message")
                    else:
                        self.assertEqual(plan.outcome, rules.OUTCOME_REJECTED, f"{where}: rejected outcome")
                        self.assertEqual(plan.events, [], f"{where}: rejected publishes no events")
                        self.assertTrue(plan.error_code, f"{where}: rejected error_code")
                        self.assertTrue(plan.error_message.startswith("whole batch rejected:"), f"{where}: message")
                        self.assertTrue(rej and rej[0]["row_no"] == 0 and rej[0]["error_code"] == rules.ERR_BATCH,
                                        f"{where}: batch-level reject row first")

    def test_conflict_scenarios(self):
        expected = expected_of("conflict")
        raw = fixture_csv_bytes("conflict")
        # after golden: B-02 and E-01 conflict with committed content; G is valid but blocked.
        p_after = batch_plan("conflict", "after_golden")
        self.assertEqual(p_after.outcome, rules.OUTCOME_REJECTED)
        self.assertEqual((p_after.input_rows, p_after.new_rows, p_after.duplicate_rows,
                          p_after.rejected_rows, p_after.blocked_rows), (3, 0, 0, 2, 1))
        rej = project_reject_rows(p_after.reject_rows)
        self.assertEqual([(r["row_no"], r["data_row"], r["error_code"]) for r in rej],
                         [(0, None, rules.ERR_BATCH), (2, 1, rules.ERR_CONFLICT),
                          (3, 2, rules.ERR_BLOCKED), (4, 3, rules.ERR_CONFLICT)])
        self.assertEqual([r.parse_status for r in p_after.rows],
                         [rules.STATUS_REJECTED, rules.STATUS_BLOCKED, rules.STATUS_REJECTED])
        self.assertEqual(p_after.events, [])
        # standalone: B-02 is a REPLY with no CREATE -> MISSING_CREATE; G and E are blocked.
        p_alone = batch_plan("conflict", "standalone")
        self.assertEqual(p_alone.outcome, rules.OUTCOME_REJECTED)
        self.assertEqual((p_alone.input_rows, p_alone.new_rows, p_alone.duplicate_rows,
                          p_alone.rejected_rows, p_alone.blocked_rows), (3, 0, 0, 1, 2))
        rej_alone = project_reject_rows(p_alone.reject_rows)
        self.assertEqual([(r["row_no"], r["data_row"], r["error_code"]) for r in rej_alone],
                         [(0, None, rules.ERR_BATCH), (2, 1, rules.ERR_MISSING_CREATE),
                          (3, 2, rules.ERR_BLOCKED), (4, 3, rules.ERR_BLOCKED)])
        self.assertEqual(sorted(r["error_code"] for r in rej_alone if r["row_no"] > 0),
                         [rules.ERR_BLOCKED, rules.ERR_BLOCKED, rules.ERR_MISSING_CREATE])
        # Importing conflict after golden must leave the golden state untouched.
        self.assertEqual(expected["state"], expected_of("golden")["state"])
        self.assertEqual(expected["published_rows"], 0)
        merged_info = expected["merged_with_golden"]
        self.assertEqual(merged_info["merged_rows"], 14)
        self.assertEqual(merged_info["golden_rows"], 11)
        self.assertEqual(merged_info["incoming_rows"], 3)
        self.assertEqual([tuple(k) for k in merged_info["duplicate_event_keys"]],
                         [("helpdesk", "EVT-HELPDESK-B-02"), ("helpdesk", "EVT-HELPDESK-E-01")])
        self.assertEqual(merged_info["merged_parse_errors"], [])
        self.assertEqual(merged_info["golden_alone_errors"], [])

        # Independently merge golden CSV + conflict CSV and run plan_batch on the combined file.
        golden_raw = fixture_csv_bytes("golden")
        merged = golden_raw + raw.split(b"\n", 1)[1]
        mp = rules.plan_batch(merged, [], SITE_MAP, TEAM_MAP)
        self.assertEqual(mp.outcome, rules.OUTCOME_REJECTED)
        self.assertEqual((mp.input_rows, mp.new_rows, mp.duplicate_rows, mp.rejected_rows, mp.blocked_rows),
                         (14, 0, 0, 2, 12))
        mrej = project_reject_rows(mp.reject_rows)
        merged_codes = {r["data_row"]: r["error_code"] for r in mrej if r["data_row"] is not None}
        # data rows 12..14 are the appended conflict rows (B-02, G, E-01).
        self.assertEqual(merged_codes.get(12), rules.ERR_CONFLICT)
        self.assertEqual(merged_codes.get(13), rules.ERR_BLOCKED)
        self.assertEqual(merged_codes.get(14), rules.ERR_CONFLICT)
        self.assertEqual(sum(1 for c in merged_codes.values() if c == rules.ERR_CONFLICT), 2)
        self.assertEqual(sorted(r["error_code"] for r in mrej if r["row_no"] > 0).count(rules.ERR_CONFLICT), 2)
        self.assertEqual(mp.events, [])
        rows_by_no = {r.row_no: r for r in mp.rows}
        self.assertEqual(rows_by_no[13].parse_status, rules.STATUS_REJECTED)
        self.assertEqual(rows_by_no[13].error_code, rules.ERR_CONFLICT)
        self.assertEqual(rows_by_no[14].parse_status, rules.STATUS_BLOCKED)
        self.assertEqual(rows_by_no[15].parse_status, rules.STATUS_REJECTED)
        self.assertEqual(rows_by_no[15].error_code, rules.ERR_CONFLICT)

    def test_bad_mixed_scenario(self):
        expected = expected_of("bad_mixed")
        plan = batch_plan("bad_mixed", "standalone")
        self.assertEqual(plan.outcome, rules.OUTCOME_REJECTED)
        self.assertEqual((plan.input_rows, plan.new_rows, plan.duplicate_rows, plan.rejected_rows,
                          plan.blocked_rows), (18, 0, 0, 9, 9))
        self.assertEqual(plan.events, [])
        self.assertEqual(plan.error_code, rules.ERR_BATCH)
        self.assertEqual(
            plan.error_message,
            "whole batch rejected: 9 invalid/conflicting row(s), 9 valid row(s) blocked, "
            "0 duplicate row(s); no events or version were published",
        )
        rej = project_reject_rows(plan.reject_rows)
        want = [
            (0, None, rules.ERR_BATCH),
            (2, 1, rules.ERR_BLOCKED),
            (3, 2, rules.ERR_BLOCKED),
            (4, 3, rules.ERR_BLOCKED),
            (5, 4, rules.ERR_MALFORMED),
            (6, 5, rules.ERR_OCCURRED),
            (7, 6, rules.ERR_PRIORITY),
            (8, 7, rules.ERR_MISSING_CREATE),
            (9, 8, rules.ERR_BLOCKED),
            (10, 9, rules.ERR_AMBIGUOUS),
            (11, 10, rules.ERR_AMBIGUOUS),
            (12, 11, rules.ERR_BLOCKED),
            (13, 12, rules.ERR_BLOCKED),
            (14, 13, rules.ERR_BLOCKED),
            (15, 14, rules.ERR_TRANSITION),
            (16, 15, rules.ERR_BLOCKED),
            (17, 16, rules.ERR_TRANSITION),
            (18, 17, rules.ERR_BLOCKED),
            (19, 18, rules.ERR_ATTRIBUTE),
        ]
        self.assertEqual([(r["row_no"], r["data_row"], r["error_code"]) for r in rej], want)
        # H, I were syntactically valid but must not publish under batch atomicity.
        rows_by_no = {r.row_no: r for r in plan.rows}
        self.assertEqual(len(plan.rows), 18)
        for row_no in (2, 3, 4):
            self.assertEqual(rows_by_no[row_no].parse_status, rules.STATUS_BLOCKED, f"row {row_no}")
        self.assertEqual(rows_by_no[5].parse_status, rules.STATUS_REJECTED)
        self.assertEqual(rows_by_no[5].error_code, rules.ERR_MALFORMED)
        self.assertEqual(rows_by_no[2].raw["ticket_id"], "H")
        self.assertEqual(rows_by_no[3].raw["ticket_id"], "H")
        self.assertEqual(rows_by_no[4].raw["ticket_id"], "I")
        self.assertEqual(sorted({rows_by_no[2].raw["ticket_id"], rows_by_no[3].raw["ticket_id"],
                                 rows_by_no[4].raw["ticket_id"]}), ["H", "I"])
        # Rejected rows are exactly the non-valid ones; blocked rows are the 9 valid rows.
        blocked = [r for r in plan.rows if r.parse_status == rules.STATUS_BLOCKED]
        self.assertEqual(len(blocked), 9)
        rejected = [r for r in plan.rows if r.parse_status == rules.STATUS_REJECTED]
        self.assertEqual(len(rejected), 9)
        # expected.json batch view mirrors the same accounting.
        view = expected["batch_views"]["standalone"]
        self.assertEqual((view["input_rows"], view["new_rows"], view["duplicate_rows"],
                          view["rejected_rows"], view["blocked_rows"], view["outcome"]),
                         (18, 0, 0, 9, 9, "rejected"))
        self.assertEqual(view["reject_rows"], rej)


class ValidatePureTests(unittest.TestCase):
    """src/validate.py pure helpers that need no database."""

    def test_norm_helpers(self):
        self.assertEqual(validate.norm_ts(None), "")
        self.assertEqual(validate.norm_ts(""), "")
        self.assertEqual(validate.norm_ts("2026-06-01T00:00:00Z"), "2026-06-01 00:00:00")
        self.assertEqual(validate.norm_ts("2026-06-01T00:00:00+08:00"), "2026-06-01 00:00:00")
        self.assertEqual(validate.norm_ts("2026-06-01 00:00"), "2026-06-01 00:00:00")
        self.assertEqual(validate.norm_ts(datetime(2026, 6, 1, 0, 0, 0)), "2026-06-01 00:00:00")
        self.assertEqual(validate.norm_week("2026-06-01T00:00:00+08:00"), "2026-06-01")
        self.assertEqual(validate.norm_week("2026-06-01"), "2026-06-01")
        self.assertEqual(validate.norm_ticket("helpdesk:A"), "helpdesk:A")
        self.assertEqual(validate.norm_ticket("a|b"), "a:b")
        self.assertEqual(validate.norm_ticket({"ticket_code": "helpdesk:A"}), "helpdesk:A")
        self.assertEqual(validate.norm_ticket({"source": "helpdesk", "ticket_id": "A"}), "helpdesk:A")
        self.assertEqual(validate.norm_list(["helpdesk:B", "helpdesk:A"]), ["helpdesk:A", "helpdesk:B"])
        self.assertEqual(validate.norm_list([]), [])
        self.assertEqual(validate.norm_list(None), [])

    def test_list_match(self):
        # Bare expected ids: compare the ticket_id part of the DB's source:ticket_id codes.
        self.assertEqual(validate.list_match(["helpdesk:A", "email:B"], ["A", "B"]),
                         (True, ["A", "B"], ["A", "B"]))
        self.assertEqual(validate.list_match(["helpdesk:A", "email:B"], ["B", "A"]),
                         (True, ["A", "B"], ["A", "B"]))
        self.assertEqual(validate.list_match(["helpdesk:A"], ["A"]), (True, ["A"], ["A"]))
        # Expected carries source prefixes: compare full disambiguated codes.
        self.assertEqual(validate.list_match(["helpdesk:A", "email:A"], ["email:A", "helpdesk:A"]),
                         (True, ["email:A", "helpdesk:A"], ["email:A", "helpdesk:A"]))
        # Same bare id under two sources must not collapse into one ticket.
        ok, db_cmp, exp_cmp = validate.list_match(["helpdesk:A", "email:A"], ["helpdesk:A"])
        self.assertIs(ok, False)
        self.assertEqual(db_cmp, ["email:A", "helpdesk:A"])
        self.assertEqual(exp_cmp, ["helpdesk:A"])
        ok, db_cmp, exp_cmp = validate.list_match(["helpdesk:A"], ["A", "B"])
        self.assertIs(ok, False)
        self.assertEqual(db_cmp, ["A"])
        self.assertEqual(exp_cmp, ["A", "B"])
        self.assertEqual(validate.list_match([], []), (True, [], []))

    def test_constants(self):
        self.assertEqual(set(validate.TOTAL_KEYS),
                         {"open_at_start", "new_tickets", "resolved_count", "reopened_count", "open_at_end",
                          "first_reply_met", "first_reply_due", "first_reply_pending", "overdue_unreplied"})
        for canonical, aliases in validate.TOTAL_KEYS.items():
            self.assertIsInstance(aliases, tuple, canonical)
            self.assertIn(canonical, aliases, canonical)
        self.assertEqual(validate.LIST_MAP, {
            "new_tickets_list": "new",
            "resolved_list": "resolved",
            "reopened_list": "reopened",
            "closing_open_tickets": "closing",
            "pending_tickets": "pending",
            "overdue_tickets": "overdue",
            "met_tickets": "met",
            "due_tickets": "due",
        })
        self.assertEqual(set(validate.LIST_MAP), set(LIST_KEYS))

    def test_checker(self):
        c = validate.Checker()
        self.assertTrue(c.check("ok", True))
        self.assertTrue(c.check("ok-b", True, "detail"))
        self.assertTrue(c.eq("eq-ok", 3, 3))
        self.assertTrue(c.eq("eq-str", 3, "3"))
        self.assertFalse(c.check("bad", False, "why"))
        self.assertFalse(c.eq("eq-bad", 1, 2))
        s = c.summary()
        self.assertEqual((s["total"], s["failures"], s["warnings"], s["passed"]), (6, 2, 0, False))
        self.assertEqual(len(s["checks"]), 6)
        self.assertEqual([ch["ok"] for ch in s["checks"]], [True, True, True, True, False, False])
        c2 = validate.Checker()
        c2.check("warn", False, "soft", severity="warning")
        s2 = c2.summary()
        self.assertEqual((s2["total"], s2["failures"], s2["warnings"], s2["passed"]), (1, 0, 1, True))

    def _db_lists(self, bucket: dict) -> dict:
        return {k: list(bucket[k]) for k in LIST_KEYS}

    def test_compare_bucket_matches_expected_for_clean_fixtures(self):
        """compare_bucket() accepts every expected state bucket when fed rules.aggregate() output."""
        for name in ("golden", "big", "pending", "edge", "pending_only", "boundary", "custom_week"):
            with self.subTest(fixture=name):
                plan, mat, agg, verify_errors = clean_flow(name)
                self.assertEqual(verify_errors, [])
                expected = expected_of(name)
                state = expected["state"]
                skip = state["lists_included"] is False
                self.assertEqual(len(state["weeks"]), len(agg["weeks"]))
                for exp_w, agg_w in zip(state["weeks"], agg["weeks"]):
                    wk = agg_w["week_start"]
                    c = validate.Checker()
                    totals = agg_w["totals"]
                    validate.compare_bucket(c, f"{name}.{wk}.totals", totals, exp_w["totals"],
                                            db_lists=self._db_lists(totals), skip_empty_lists=skip)
                    self.assertEqual(c.summary()["failures"], 0,
                                     f"{name}.{wk}.totals: {c.summary()['checks']}")
                    for code in SITE_CODES:
                        agg_b = agg_w["per_site"].get(code, zero_bucket())
                        c = validate.Checker()
                        validate.compare_bucket(c, f"{name}.{wk}.site.{code}", agg_b, exp_w["per_site"][code],
                                                db_lists=self._db_lists(agg_b), skip_empty_lists=skip)
                        self.assertEqual(c.summary()["failures"], 0,
                                         f"{name}.{wk}.site.{code}: {c.summary()['checks']}")
                    for code in TEAM_CODES:
                        agg_b = agg_w["per_team"].get(code, zero_bucket())
                        c = validate.Checker()
                        validate.compare_bucket(c, f"{name}.{wk}.team.{code}", agg_b, exp_w["per_team"][code],
                                                db_lists=self._db_lists(agg_b), skip_empty_lists=skip)
                        self.assertEqual(c.summary()["failures"], 0,
                                         f"{name}.{wk}.team.{code}: {c.summary()['checks']}")
                    # per_site_team buckets (site-team pairs) are consistent with the totals.
                    pts = agg_w.get("per_site_team", {})
                    self.assertTrue(pts, f"{name}.{wk}: per_site_team buckets missing")
                    for key in NUMBER_KEYS:
                        self.assertEqual(sum(b[key] for b in pts.values()), totals[key],
                                         f"{name}.{wk}: per_site_team sum({key})")
                    for pair, b in pts.items():
                        self.assertEqual(b["conservation_diff"], 0, f"{name}.{wk}: per_site_team {pair} conservation")
                    for lk in LIST_KEYS:
                        self.assertEqual(
                            sorted(chain.from_iterable(b[lk] for b in pts.values())),
                            sorted(totals[lk]), f"{name}.{wk}: per_site_team partition {lk}")

    def test_compare_bucket_detects_mismatches(self):
        plan, mat, agg, _ = clean_flow("golden")
        expected = expected_of("golden")
        exp_t = expected["state"]["weeks"][1]["totals"]
        db_t = dict(agg_week(agg, "2026-06-01")["totals"])
        db_lists = self._db_lists(db_t)
        c = validate.Checker()
        validate.compare_bucket(c, "base", db_t, exp_t, db_lists=db_lists)
        self.assertEqual(c.summary()["failures"], 0)
        # numeric drift
        bad = dict(db_t)
        bad["new_tickets"] = bad["new_tickets"] + 1
        c = validate.Checker()
        validate.compare_bucket(c, "num", bad, exp_t, db_lists=db_lists)
        self.assertGreaterEqual(c.summary()["failures"], 1)
        self.assertTrue(any("new_tickets" in ch["name"] for ch in c.summary()["checks"] if not ch["ok"]))
        # missing list entry
        bad_lists = self._db_lists(db_t)
        bad_lists["pending_tickets"] = []
        c = validate.Checker()
        validate.compare_bucket(c, "list", db_t, exp_t, db_lists=bad_lists)
        self.assertGreaterEqual(c.summary()["failures"], 1)
        self.assertTrue(any("pending_tickets" in ch["name"] for ch in c.summary()["checks"] if not ch["ok"]))
        # wrong expected rate (percent)
        exp_bad = json.loads(json.dumps(exp_t))
        exp_bad["first_reply_rate"]["rate_percent"] = 50.0
        c = validate.Checker()
        validate.compare_bucket(c, "rate", db_t, exp_bad, db_lists=db_lists)
        self.assertGreaterEqual(c.summary()["failures"], 1)
        # source-aware list comparison: dropping one of two same-id tickets must fail.
        edge_agg = clean_flow("edge")[2]
        edge_exp = expected_of("edge")["state"]["weeks"][0]["totals"]
        edge_db = dict(agg_week(edge_agg, "2026-09-07")["totals"])
        edge_lists = self._db_lists(edge_db)
        edge_lists["overdue_tickets"] = []  # portal:T-1001 was the only overdue ticket
        c = validate.Checker()
        validate.compare_bucket(c, "edge", edge_db, edge_exp, db_lists=edge_lists)
        self.assertGreaterEqual(c.summary()["failures"], 1)

    def test_find_expected(self):
        for name in ALL:
            with self.subTest(fixture=name):
                got = validate.find_expected(name, None)
                want = (fixture_dir(name) / "expected.json").resolve()
                self.assertEqual(got.resolve(), want)
                self.assertTrue(got.exists())
        explicit = str(fixture_dir("golden") / "expected.json")
        self.assertEqual(validate.find_expected("golden", explicit).resolve(),
                         (fixture_dir("golden") / "expected.json").resolve())
        with self.assertRaises(SystemExit):
            validate.find_expected("golden", str(fixture_dir("golden") / "no-such-expected.json"))


class ExpectedJsonConsistencyTests(unittest.TestCase):
    """expected.json must be internally consistent before any database is involved."""

    # ---- generic schema helpers ----

    def _assert_label(self, label, label_style: str, where: str) -> None:
        self.assertIsInstance(label, str, f"{where}: label type")
        self.assertTrue(label, f"{where}: empty label")
        if label_style == "source":
            self.assertIn(":", label, f"{where}: source label must be source:ticket_id")
            parts = label.split(":")
            self.assertEqual(len(parts), 2, f"{where}: source label has one colon")
            self.assertIn(parts[0], SOURCES, f"{where}: label source")
            self.assertTrue(parts[1], f"{where}: label ticket id")
        else:
            self.assertNotIn(":", label, f"{where}: ticket_id label must be bare")

    def _assert_state_bucket(self, bucket: dict, where: str, lists_included: bool, label_style: str) -> None:
        for key in NUMBER_KEYS:
            self.assertIn(key, bucket, f"{where}: missing {key}")
            self.assertIsInstance(bucket[key], int, f"{where}: {key} not int")
            self.assertGreaterEqual(bucket[key], 0, f"{where}: {key} negative")
        self.assertIs(bucket["conservation_ok"], True, f"{where}: conservation_ok")
        self.assertEqual(
            bucket["open_at_start"] + bucket["new_tickets"] - bucket["resolved_count"] + bucket["reopened_count"],
            bucket["open_at_end"], f"{where}: conservation identity")
        self.assertLessEqual(bucket["first_reply_met"], bucket["first_reply_due"], f"{where}: met <= due")
        rate = bucket["first_reply_rate"]
        self.assertEqual(set(rate), {"numerator", "denominator", "rate_percent", "display"},
                         f"{where}: rate keys")
        self.assertEqual(rate["numerator"], bucket["first_reply_met"], f"{where}: rate numerator")
        self.assertEqual(rate["denominator"], bucket["first_reply_due"], f"{where}: rate denominator")
        # Recompute the rate/display exactly as documented for expected.json.
        if bucket["first_reply_due"] == 0:
            self.assertIsNone(rate["rate_percent"], f"{where}: zero denom -> null rate")
            self.assertEqual(rate["display"], "暂无到期样本", f"{where}: zero denom display")
        else:
            want = round(bucket["first_reply_met"] * 100.0 / bucket["first_reply_due"], 2)
            self.assertEqual(rate["rate_percent"], want, f"{where}: rate_percent formula")
            self.assertEqual(rate["display"], f"{bucket['first_reply_met']}/{bucket['first_reply_due']} = {want:.2f}%",
                             f"{where}: rate display formula")
        # Lists
        for lk in LIST_KEYS:
            count_key = LIST_COUNT_KEYS[lk]
            if not lists_included and lk in OMITTED_WHEN_COMPACT:
                self.assertEqual(bucket.get(lk, []), [], f"{where}: compact omits {lk}")
                continue
            self.assertIn(lk, bucket, f"{where}: missing list {lk}")
            labels = bucket[lk]
            self.assertEqual(len(labels), bucket[count_key], f"{where}: len({lk}) == {count_key}")
            self.assertEqual(len(set(labels)), len(labels), f"{where}: {lk} unique")
            for label in labels:
                self._assert_label(label, label_style, f"{where}.{lk}")

    def test_all_files_exist_and_parse(self):
        for name in ALL:
            with self.subTest(fixture=name):
                d = fixture_dir(name)
                for fname in ("events.csv", "expected.json", "manifest.json", "EXPECTED.md"):
                    p = d / fname
                    self.assertTrue(p.is_file(), f"{name}: missing {fname}")
                    self.assertGreater(p.stat().st_size, 0, f"{name}: {fname} empty")
                expected = expected_of(name)
                self.assertEqual(expected["fixture"], name)
                self.assertEqual(expected["profile"], name)
                self.assertEqual(expected["source_file"], "events.csv")
                self.assertEqual(expected["expected_result"],
                                 {"conflict": "rejected", "bad_mixed": "blocked"}.get(name, "committed"))
                csv_info = expected["csv"]
                self.assertEqual(csv_info["path"], f"fixtures/{RELS[name]}/events.csv")
                self.assertEqual(csv_info["header"], HEADER_LINE.split(","))
                self.assertEqual(csv_info["sha256"], sha256_bytes(fixture_csv_bytes(name)))
                self.assertEqual(csv_info["data_rows"], len(fixture_csv_bytes(name).splitlines()) - 1)
                parsed = parse_fixture_rows(name)
                self.assertEqual(csv_info["parsed_rows"], len(parsed), f"{name}: parsed_rows")
                self.assertEqual(expected["seed"], SEED if name == "big" else None)
                self.assertIn("seed_note", expected)

    def test_state_invariants_for_clean_fixtures(self):
        for name in CLEAN:
            if name == "late":
                expected = expected_of("late")
                state = expected["state"]
                self.assertIs(expected["intermediate_state"] == expected_of("golden")["state"], True)
            else:
                expected = expected_of(name)
                state = expected["state"]
            with self.subTest(fixture=name):
                label_style = LABEL_STYLE[name]
                lists_included = state["lists_included"]
                self.assertEqual(lists_included, name != "big", f"{name}: lists_included")
                self.assertEqual(state["materialized_weeks"], [w["week_start"] for w in state["weeks"]])
                self.assertEqual(state["cutoff_local"], expected["data_cutoff_local"])
                self.assertEqual(state["cutoff_utc"],
                                 iso_z(datetime.fromisoformat(expected["data_cutoff"]).astimezone(timezone.utc).replace(tzinfo=None)))
                self.assertEqual(len(state["weeks"]), expected["week_count"])
                self.assertEqual(state["weeks"][0]["week_start"], expected["materialized_weeks"][0])
                self.assertEqual(state["weeks"][-1]["week_start"], expected["materialized_weeks"][-1])
                # ticket_count == sum of new tickets over all weeks (every ticket has exactly one CREATE).
                self.assertEqual(state["ticket_count"],
                                 sum(w["totals"]["new_tickets"] for w in state["weeks"]),
                                 f"{name}: ticket_count == sum(new_tickets)")
                for w in state["weeks"]:
                    wk = w["week_start"]
                    where = f"{name}.state.{wk}"
                    self.assertEqual(w["week_end"], (date.fromisoformat(wk) + timedelta(days=7)).isoformat())
                    self.assertIs(w["is_complete"], (datetime.fromisoformat(expected["data_cutoff"]).date()
                                                     >= date.fromisoformat(wk) + timedelta(days=7)),
                                  f"{where}: is_complete")
                    totals = w["totals"]
                    self._assert_state_bucket(totals, f"{where}.totals", lists_included, label_style)
                    self.assertEqual(set(w["per_site"]), set(SITE_CODES), f"{where}: per_site codes")
                    self.assertEqual(set(w["per_team"]), set(TEAM_CODES), f"{where}: per_team codes")
                    for code in SITE_CODES:
                        b = w["per_site"][code]
                        self.assertEqual(b["site_name"], SITE_BY_CODE[code], f"{where}.site.{code}: site_name")
                        self._assert_state_bucket(b, f"{where}.site.{code}", lists_included, label_style)
                    for code in TEAM_CODES:
                        b = w["per_team"][code]
                        self.assertEqual(b["team_name"], TEAM_BY_CODE[code], f"{where}.team.{code}: team_name")
                        self._assert_state_bucket(b, f"{where}.team.{code}", lists_included, label_style)
                    # totals == sum(per_site) == sum(per_team) for every numeric counter.
                    for key in NUMBER_KEYS:
                        self.assertEqual(sum(w["per_site"][c][key] for c in SITE_CODES), totals[key],
                                         f"{where}: totals {key} == sum(per_site)")
                        self.assertEqual(sum(w["per_team"][c][key] for c in TEAM_CODES), totals[key],
                                         f"{where}: totals {key} == sum(per_team)")
                    # ... and list partitions where lists are present.
                    partition_keys = LIST_KEYS if lists_included else ("pending_tickets", "overdue_tickets")
                    for lk in partition_keys:
                        for group in ("per_site", "per_team"):
                            codes = SITE_CODES if group == "per_site" else TEAM_CODES
                            self.assertEqual(
                                sorted(chain.from_iterable(w[group][c][lk] for c in codes)),
                                sorted(totals[lk]),
                                f"{where}: {lk} partitions over {group}",
                            )

    def test_weeks_and_key_answers_invariants(self):
        for name in CLEAN:
            expected = expected_of(name)
            weeks = expected["weeks"]
            compact = name == "big"
            label_style = LABEL_STYLE[name]
            cutoff = datetime.fromisoformat(expected["data_cutoff"])
            with self.subTest(fixture=name):
                self.assertEqual(list(weeks), list(expected["key_answers"]))
                self.assertEqual(list(weeks), expected["materialized_weeks"])
                self.assertEqual(expected["week_count"], len(weeks))
                self.assertEqual(expected["complete_weeks"], [w for w in weeks if weeks[w]["is_complete"]])
                self.assertEqual(expected["partial_weeks"], [w for w in weeks if not weeks[w]["is_complete"]])
                self.assertEqual(expected["complete_weeks"] + expected["partial_weeks"],
                                 sorted(expected["materialized_weeks"], key=expected["materialized_weeks"].index))
                for i, wk in enumerate(expected["materialized_weeks"]):
                    self.assertEqual(date.fromisoformat(wk).weekday(), 0, f"{name}.{wk}: Monday")
                    if i:
                        self.assertEqual((date.fromisoformat(wk) - date.fromisoformat(expected["materialized_weeks"][i - 1])).days,
                                         7, f"{name}.{wk}: consecutive weeks")
                for wk, ew in weeks.items():
                    where = f"{name}.weeks.{wk}"
                    required = {"week_start", "period_end", "period_end_local", "is_complete", "opening_open",
                                "new_tickets", "resolved", "reopened", "closing_open", "conservation",
                                "first_response", "pending", "pending_tickets", "overdue_unanswered", "per_site"}
                    self.assertTrue(required <= set(ew), f"{where}: missing keys {required - set(ew)}")
                    self.assertEqual(ew["week_start"], wk)
                    # period_end == min(week_end, cutoff); completeness == week_end <= cutoff.
                    ws_date = date.fromisoformat(wk)
                    week_end_dt = datetime(ws_date.year, ws_date.month, ws_date.day, tzinfo=cutoff.tzinfo) + timedelta(days=7)
                    want_pe = min(week_end_dt, cutoff)
                    self.assertEqual(ew["period_end"], want_pe.isoformat(), f"{where}: period_end formula")
                    self.assertEqual(ew["period_end_local"], want_pe.strftime("%Y-%m-%d %H:%M"),
                                     f"{where}: period_end_local formula")
                    self.assertIs(ew["is_complete"], week_end_dt <= cutoff, f"{where}: is_complete formula")
                    # conservation
                    self.assertIs(ew["conservation"]["balanced"], True)
                    self.assertEqual(ew["conservation"]["opening_open"], ew["opening_open"])
                    self.assertEqual(ew["conservation"]["new_tickets"], ew["new_tickets"])
                    self.assertEqual(ew["conservation"]["resolved"], ew["resolved"])
                    self.assertEqual(ew["conservation"]["reopened"], ew["reopened"])
                    self.assertEqual(ew["conservation"]["closing_open"], ew["closing_open"])
                    self.assertEqual(
                        ew["conservation"]["expression"],
                        f"{ew['opening_open']} + {ew['new_tickets']} - {ew['resolved']} + {ew['reopened']} = {ew['closing_open']}")
                    self.assertEqual(ew["opening_open"] + ew["new_tickets"] - ew["resolved"] + ew["reopened"],
                                     ew["closing_open"], f"{where}: conservation identity")
                    # first response block
                    fr = ew["first_response"]
                    base_fr = {"numerator", "denominator", "rate_percent", "display", "pending", "pending_tickets"}
                    if compact:
                        self.assertEqual(set(fr), base_fr, f"{where}: compact first_response keys")
                    else:
                        self.assertEqual(set(fr), base_fr | {"numerator_tickets", "denominator_tickets"},
                                         f"{where}: first_response keys")
                    self.assertLessEqual(fr["numerator"], fr["denominator"])
                    self.assertEqual(fr["pending"], ew["pending"])
                    self.assertEqual(fr["pending_tickets"], ew["pending_tickets"])
                    self.assertEqual(ew["pending"], fr["pending"])
                    if fr["denominator"] == 0:
                        self.assertIsNone(fr["rate_percent"])
                        self.assertEqual(fr["display"], "暂无到期样本")
                    else:
                        want = round(fr["numerator"] * 100.0 / fr["denominator"], 2)
                        self.assertEqual(fr["rate_percent"], want, f"{where}: rate formula")
                        self.assertEqual(fr["display"], f"{fr['numerator']}/{fr['denominator']} = {want:.2f}%")
                    if not compact:
                        self.assertEqual(len(fr["numerator_tickets"]), fr["numerator"])
                        self.assertEqual(len(fr["denominator_tickets"]), fr["denominator"])
                        self.assertTrue(set(fr["numerator_tickets"]) <= set(fr["denominator_tickets"]))
                        for lk in ("numerator_tickets", "denominator_tickets"):
                            self.assertEqual(sorted(fr[lk]), fr[lk], f"{where}: {lk} sorted")
                            for label in fr[lk]:
                                self._assert_label(label, label_style, f"{where}.{lk}")
                    # pending / overdue lists
                    if compact:
                        self.assertEqual(len(set(ew["pending_tickets"])), len(ew["pending_tickets"]),
                                         f"{where}: pending unique")
                    else:
                        self.assertEqual(sorted(ew["pending_tickets"]), ew["pending_tickets"],
                                         f"{where}: pending sorted")
                    for label in ew["pending_tickets"]:
                        self._assert_label(label, label_style, f"{where}.pending")
                    ou = ew["overdue_unanswered"]
                    if compact:
                        self.assertEqual(set(ou), {"count", "tickets"}, f"{where}: compact overdue keys")
                    else:
                        self.assertEqual(set(ou), {"count", "tickets", "details"}, f"{where}: overdue keys")
                    self.assertEqual(ou["count"], len(ou["tickets"]))
                    if compact:
                        self.assertEqual(len(set(ou["tickets"])), len(ou["tickets"]), f"{where}: overdue unique")
                    else:
                        self.assertEqual(sorted(ou["tickets"]), ou["tickets"])
                    for label in ou["tickets"]:
                        self._assert_label(label, label_style, f"{where}.overdue")
                    if compact:
                        self.assertNotIn("closing_open_tickets", ew)
                    else:
                        self.assertEqual(len(ew["closing_open_tickets"]), ew["closing_open"])
                        self.assertEqual(sorted(ew["closing_open_tickets"]), ew["closing_open_tickets"])
                        for label in ew["closing_open_tickets"]:
                            self._assert_label(label, label_style, f"{where}.closing")
                        details = ou["details"]
                        self.assertEqual(len(details), ou["count"])
                        self.assertEqual(sorted(d["ticket"] for d in details), sorted(ou["tickets"]))
                        order = []
                        for d in details:
                            self.assertEqual(set(d), OVERDUE_DETAIL_KEYS, f"{where}: detail keys")
                            self._assert_label(d["ticket"], label_style, f"{where}.detail")
                            self.assertIn(d["priority"], TARGET_MINUTES)
                            created = datetime.strptime(d["created"], "%Y-%m-%d %H:%M")
                            due = datetime.strptime(d["due"], "%Y-%m-%d %H:%M")
                            pe = datetime.strptime(ew["period_end_local"], "%Y-%m-%d %H:%M")
                            self.assertEqual(due - created, timedelta(minutes=TARGET_MINUTES[d["priority"]]))
                            self.assertLessEqual(due, pe)
                            want_h = round((pe - due).total_seconds() / 3600.0, 1)
                            self.assertEqual(d["overdue_hours"], want_h)
                            self.assertEqual(d["overdue_length"], f"{want_h:g}h")
                            order.append((PRIORITY_RANK[d["priority"]], -d["overdue_hours"], d["ticket"]))
                        self.assertEqual(order, sorted(order), f"{where}: overdue detail ordering")
                    # per-site breakdown
                    self.assertEqual(set(ew["per_site"]), set(SITE_NAMES), f"{where}: per_site names")
                    for site_name in SITE_NAMES:
                        b = ew["per_site"][site_name]
                        req_b = {"opening_open", "new_tickets", "resolved", "reopened", "closing_open",
                                 "conservation", "first_response", "pending", "pending_tickets",
                                 "overdue_unanswered"}
                        self.assertTrue(req_b <= set(b), f"{where}.{site_name}: missing keys")
                        self.assertIs(b["conservation"]["balanced"], True, f"{where}.{site_name}: conservation")
                        self.assertEqual(b["opening_open"] + b["new_tickets"] - b["resolved"] + b["reopened"],
                                         b["closing_open"], f"{where}.{site_name}: identity")
                        self.assertEqual(b["first_response"]["display"],
                                         "暂无到期样本" if b["first_response"]["denominator"] == 0
                                         else b["first_response"]["display"])
                        for label in b["pending_tickets"] + b["overdue_unanswered"]["tickets"]:
                            self._assert_label(label, label_style, f"{where}.{site_name}")
                        if compact:
                            self.assertNotIn("closing_open_tickets", b)
                            self.assertNotIn("details", b["overdue_unanswered"])
                            self.assertNotIn("numerator_tickets", b["first_response"])
                        else:
                            self.assertEqual(len(b["closing_open_tickets"]), b["closing_open"])
                            self.assertEqual(len(b["first_response"]["numerator_tickets"]),
                                             b["first_response"]["numerator"])
                            self.assertEqual(len(b["first_response"]["denominator_tickets"]),
                                             b["first_response"]["denominator"])
                            self.assertEqual(len(b["overdue_unanswered"]["details"]),
                                             b["overdue_unanswered"]["count"])
                    # totals == sum(per_site) and list partitions
                    for key in ("opening_open", "new_tickets", "resolved", "reopened", "closing_open", "pending"):
                        self.assertEqual(sum(ew["per_site"][s][key] for s in SITE_NAMES), ew[key],
                                         f"{where}: totals {key} == sum(per_site)")
                    for key in ("numerator", "denominator", "pending"):
                        self.assertEqual(sum(ew["per_site"][s]["first_response"][key] for s in SITE_NAMES),
                                         ew["first_response"][key], f"{where}: fr {key} == sum(per_site)")
                    self.assertEqual(sum(ew["per_site"][s]["overdue_unanswered"]["count"] for s in SITE_NAMES),
                                     ew["overdue_unanswered"]["count"])
                    part_keys = ["pending_tickets", "overdue_unanswered"]
                    for s in SITE_NAMES:
                        self.assertEqual(len(ew["per_site"][s]["pending_tickets"]),
                                         ew["per_site"][s]["pending"])
                        self.assertEqual(ew["per_site"][s]["overdue_unanswered"]["count"],
                                         len(ew["per_site"][s]["overdue_unanswered"]["tickets"]))
                    self.assertEqual(
                        sorted(chain.from_iterable(ew["per_site"][s]["pending_tickets"] for s in SITE_NAMES)),
                        sorted(ew["pending_tickets"]))
                    self.assertEqual(
                        sorted(chain.from_iterable(ew["per_site"][s]["overdue_unanswered"]["tickets"]
                                                   for s in SITE_NAMES)),
                        sorted(ew["overdue_unanswered"]["tickets"]))
                    if not compact:
                        self.assertEqual(
                            sorted(chain.from_iterable(ew["per_site"][s]["overdue_unanswered"]["details"]
                                                       for s in SITE_NAMES), key=lambda d: d["ticket"]),
                            sorted(ew["overdue_unanswered"]["details"], key=lambda d: d["ticket"]))
                        self.assertEqual(
                            sorted(chain.from_iterable(ew["per_site"][s]["closing_open_tickets"]
                                                       for s in SITE_NAMES)),
                            sorted(ew["closing_open_tickets"]))
                        for key in ("numerator_tickets", "denominator_tickets"):
                            self.assertEqual(
                                sorted(chain.from_iterable(ew["per_site"][s]["first_response"][key]
                                                           for s in SITE_NAMES)),
                                sorted(ew["first_response"][key]))
                    # key_answers mirrors the same week
                    ka = expected["key_answers"][wk]
                    self.assertEqual(set(ka), {"opening_open", "new_tickets", "resolved", "reopened", "closing_open",
                                               "is_complete", "period_end", "conservation", "closing_open_tickets",
                                               "first_response", "first_response_numerator",
                                               "first_response_denominator", "first_response_rate_percent",
                                               "pending", "pending_tickets", "overdue_unanswered_count",
                                               "overdue_unanswered_tickets"}, f"{where}.ka keys")
                    self.assertEqual(ka["opening_open"], ew["opening_open"])
                    self.assertEqual(ka["new_tickets"], ew["new_tickets"])
                    self.assertEqual(ka["resolved"], ew["resolved"])
                    self.assertEqual(ka["reopened"], ew["reopened"])
                    self.assertEqual(ka["closing_open"], ew["closing_open"])
                    self.assertEqual(ka["first_response"], ew["first_response"]["display"])
                    self.assertEqual(ka["first_response_numerator"], ew["first_response"]["numerator"])
                    self.assertEqual(ka["first_response_denominator"], ew["first_response"]["denominator"])
                    self.assertEqual(ka["first_response_rate_percent"], ew["first_response"]["rate_percent"])
                    self.assertEqual(ka["pending"], ew["pending"])
                    self.assertEqual(ka["pending_tickets"], ew["pending_tickets"])
                    self.assertEqual(ka["overdue_unanswered_count"], ew["overdue_unanswered"]["count"])
                    self.assertEqual(ka["overdue_unanswered_tickets"], ew["overdue_unanswered"]["tickets"])

    def test_rules_block(self):
        expected_rule_keys = {
            "week_window", "data_cutoff", "period_end", "ticket_key", "opening_open", "new_tickets",
            "resolved", "reopened", "closing_open", "first_response", "pending", "overdue_unanswered",
            "week_attribution", "first_reopen",
        }
        for name in CLEAN:
            with self.subTest(fixture=name):
                expected = expected_of(name)
                self.assertEqual(set(expected["rules"]), expected_rule_keys, f"{name}: rules keys")
                for k, v in expected["rules"].items():
                    self.assertTrue(v, f"{name}: empty rule {k}")
                self.assertTrue(expected["computed_by"], f"{name}: computed_by")
                self.assertTrue(expected["notes"], f"{name}: notes")
                self.assertTrue(expected["title"], f"{name}: title")
                self.assertTrue(expected["applies_to"], f"{name}: applies_to")
                # label style matches the labels actually used in the fixture
                self.assertEqual(expected["label_style"], LABEL_STYLE[name])

    def test_scenario_sections(self):
        # ---- golden: ticket conclusions cover A-F ----
        gold = expected_of("golden")
        self.assertEqual(set(gold["ticket_conclusions"]), set("ABCDEF"))
        self.assertEqual(set(gold["weekly_notes"]), {"2026-05-25", "2026-06-01", "2026-06-08"})
        for k in "ABCDEF":
            self.assertGreater(len(gold["ticket_conclusions"][k]), 10, f"golden tc {k}")
        # C replied (late) -> due but never overdue; explicitly documented.
        self.assertIn("超时未响应", gold["ticket_conclusions"]["C"])
        # ---- late: delta vs golden ----
        late = expected_of("late")
        self.assertEqual(late["import_order"], ["golden", "late"])
        self.assertEqual(late["applies_to"], ["late"])
        delta = late["delta_vs_golden"]
        self.assertEqual(delta["added_event"]["ticket_id"], "D")
        self.assertEqual(delta["added_event"]["event_type"], "REPLY")
        self.assertEqual(delta["week_2026_06_01"]["first_response"], "1/3=33.33% -> 2/3=66.67%")
        self.assertEqual(delta["week_2026_06_01"]["overdue_unanswered"], "[A,D] -> [A]")
        self.assertEqual(delta["week_2026_06_01"]["closing_open"], "4 (unchanged)")
        self.assertEqual(delta["week_2026_06_08"]["overdue_unanswered"], "[A,D] -> [A]")
        self.assertEqual(delta["site_2026_06_01_华南站点"]["first_response"], "0/1=0.00% -> 1/1=100%")
        self.assertEqual(delta["site_2026_06_01_华南站点"]["overdue_unanswered"], "[D] -> []")
        self.assertEqual(late["intermediate_state"], gold["state"])
        self.assertTrue(late["state_note"])
        # ---- pending: empty week 2025-12-08 ----
        pending = expected_of("pending")
        self.assertEqual(pending["materialized_weeks"], ["2025-12-01"])
        self.assertEqual(pending["empty_week"]["week"], "2025-12-08")
        self.assertIs(pending["empty_week"]["materialized"], False)
        self.assertIs(pending["empty_week"]["has_events"], False)
        self.assertNotIn("2025-12-08", pending["weeks"])
        self.assertEqual(pending["empty_week"]["expected_display_if_rendered_as_empty_week"]["first_response"],
                         "暂无到期样本")
        # ---- edge: scenario_checks ----
        edge = expected_of("edge")
        sc = edge["scenario_checks"]
        self.assertEqual(set(sc), {"a_cross_source_same_id", "b_cross_week_reopen", "c_p2_boundary",
                                   "d_pending_not_due", "e_timezone_week_boundary"})
        a = sc["a_cross_source_same_id"]
        self.assertEqual(a["ticket_id"], "T-1001")
        self.assertEqual(a["ticket_keys"], ["email:T-1001", "portal:T-1001"])
        self.assertIs(a["independent"], True)
        self.assertEqual(a["email:T-1001"]["site"], "华东站点")
        self.assertEqual(a["email:T-1001"]["team"], "实施一组")
        self.assertEqual(a["email:T-1001"]["priority"], "P1")
        self.assertEqual(a["portal:T-1001"]["site"], "华南站点")
        self.assertEqual(a["portal:T-1001"]["team"], "实施二组")
        self.assertIn("两张不同工单", a["why_not_merged"])
        b = sc["b_cross_week_reopen"]
        self.assertEqual(b["ticket"], "helpdesk:T-1002")
        self.assertEqual(b["create_week"], "2026-09-07")
        self.assertEqual(b["reopen_week"], "2026-09-14")
        self.assertEqual(b["single_ticket_conservation_2026_09_14"], "期初 0 + 新增 0 - 解决 0 + 重开 1 = 期末 1")
        self.assertEqual(b["full_dataset_conservation_2026_09_14"], "期初 2 + 新增 0 - 解决 0 + 重开 1 = 期末 3")
        self.assertIn("首响仍为 2026-09-07 01:00", b["first_response_not_reset"])
        self.assertIn("不进 09-14 首响分母", b["first_response_not_reset"])
        c = sc["c_p2_boundary"]
        self.assertEqual(c["exact_4h_hit"]["ticket"], "helpdesk:T-1003")
        self.assertEqual(c["exact_4h_hit"]["latency_seconds"], 14400)
        self.assertIn("达标", c["exact_4h_hit"]["verdict"])
        self.assertEqual(c["over_by_1s_miss"]["ticket"], "helpdesk:T-1004")
        self.assertEqual(c["over_by_1s_miss"]["latency_seconds"], 14401)
        self.assertIn("未达标", c["over_by_1s_miss"]["verdict"])
        self.assertIn("不进超时未响应清单", c["over_by_1s_miss"]["verdict"])
        d = sc["d_pending_not_due"]
        self.assertEqual(d["ticket"], "helpdesk:T-1005")
        self.assertEqual(d["priority"], "P2")
        self.assertIn("2026-09-13 23:30:00", d["created"])
        self.assertIn("2026-09-14 03:30:00", d["due"])
        self.assertIn("2026-09-14 00:00:00", d["period_end_2026_09_07"])
        self.assertIn("待定", d["verdict"])
        e = sc["e_timezone_week_boundary"]
        self.assertTrue(e["rule"])
        ops = {r["occurred_at"]: r for r in e["rows"]}
        want_week = {
            "2026-09-06T16:30:00Z": "2026-09-07",
            "2026-09-08T01:00:00+00:00": "2026-09-07",
            "2026-09-07T20:00:00-05:00": "2026-09-07",
            "2026-09-08T00:00:01-05:00": "2026-09-07",
            "2026-09-13T23:59:59+08:00": "2026-09-07",
            "2026-09-13T16:00:00Z": "2026-09-14",
        }
        for occurred, wk in want_week.items():
            self.assertIn(occurred, ops, f"edge e rows missing {occurred}")
            self.assertEqual(ops[occurred]["week"], wk, f"edge e {occurred}")
            self.assertEqual(set(ops[occurred]), {"event_id", "occurred_at", "beijing", "week", "role"})
        self.assertEqual(ops["2026-09-07T20:00:00-05:00"]["beijing"], "2026-09-08 09:00:00 +08:00")
        self.assertEqual(ops["2026-09-06T16:30:00Z"]["beijing"], "2026-09-07 00:30:00 +08:00")
        self.assertIn("2026-09-14", e["boundary_summary"])
        self.assertIn("2026-09-07", e["boundary_summary"])
        # ---- custom_week ----
        cw = expected_of("custom_week")
        self.assertEqual(cw["cross_source_pair"]["ticket_id"], "T-9001")
        self.assertEqual(cw["cross_source_pair"]["keys"], ["helpdesk:T-9001", "email:T-9001"])
        self.assertIn("不得合并", cw["cross_source_pair"]["note"])
        self.assertEqual(set(cw["ticket_conclusions"]),
                         {"helpdesk:T-9001", "email:T-9001", "helpdesk:T-9002", "helpdesk:T-9003",
                          "helpdesk:T-9004"})
        for key, text in cw["ticket_conclusions"].items():
            self.assertGreater(len(text), 10, f"custom_week tc {key}")
        # ---- boundary ----
        bd = expected_of("boundary")
        self.assertEqual(set(bd["boundary_notes"]), {"sunday_last_second", "monday_first_second",
                                                     "cutoff_equals_monday"})
        self.assertIn("T-9101", bd["boundary_notes"]["sunday_last_second"])
        self.assertIn("T-9102", bd["boundary_notes"]["monday_first_second"])
        self.assertIn("06-01", bd["boundary_notes"]["cutoff_equals_monday"])
        # ---- conflict ----
        cf = expected_of("conflict")
        self.assertEqual(cf["expected_result"], "rejected")
        self.assertEqual(cf["published_rows"], 0)
        self.assertEqual(cf["state_equals"], "golden")
        self.assertEqual(cf["state"], gold["state"])
        self.assertEqual(len(cf["defects"]), 3)
        self.assertEqual(len(cf["row_plan"]), 3)
        self.assertEqual(cf["baseline"], "fixtures/golden")
        mg = cf["merged_with_golden"]
        self.assertEqual(mg["golden_rows"], 11)
        self.assertEqual(mg["incoming_rows"], 3)
        self.assertEqual(mg["merged_rows"], 14)
        self.assertEqual(mg["merged_parse_errors"], [])
        self.assertEqual(mg["merged_error_count"], len(mg["merged_validate_errors"]))
        self.assertEqual(mg["merged_error_count"], 6)
        self.assertEqual(mg["golden_alone_errors"], [])
        self.assertEqual(mg["golden_alone_parse_errors"], [])
        self.assertEqual(mg["published_rows"], 0)
        self.assertEqual(mg["result"], "rejected")
        self.assertEqual([tuple(k) for k in mg["duplicate_event_keys"]],
                         [("helpdesk", "EVT-HELPDESK-B-02"), ("helpdesk", "EVT-HELPDESK-E-01")])
        sa = cf["standalone"]
        self.assertEqual(sa["parsed_rows"], 3)
        self.assertEqual(sa["validate_errors"], ["ticket ('helpdesk', 'B'): first event is REPLY, expected CREATE"])
        all_msgs = "\n".join(mg["merged_validate_errors"])
        self.assertIn("EVT-HELPDESK-B-02", all_msgs)
        self.assertIn("EVT-HELPDESK-E-01", all_msgs)
        self.assertIn("attribute differs from CREATE", all_msgs)
        # ---- bad_mixed ----
        bm = expected_of("bad_mixed")
        self.assertEqual(bm["expected_result"], "blocked")
        self.assertEqual(bm["published_rows"], 0)
        self.assertEqual(bm["state_equals"], "empty")
        self.assertEqual(bm["state"]["weeks"], [])
        self.assertEqual(bm["state"]["ticket_count"], 0)
        self.assertEqual(bm["state"]["event_count"], 0)
        self.assertIsNone(bm["state"]["cutoff_utc"])
        sa = bm["standalone"]
        self.assertEqual(sa["data_rows"], 18)
        self.assertEqual(sa["parsed_rows"], 16)
        self.assertEqual(sa["parse_error_rows"], [4, 5])
        self.assertEqual(len(sa["parse_errors"]), 2)
        self.assertEqual(len(sa["validate_errors"]), 6)
        self.assertEqual(sa["valid_rows_parsed"], [1, 2, 3] + list(range(6, 19)))
        self.assertEqual(len(bm["defects"]), 9)
        self.assertEqual(len(bm["row_plan"]), 18)
        self.assertEqual([r["row"] for r in bm["row_plan"]], list(range(1, 19)))
        self.assertEqual({r["row"] for r in bm["row_plan"] if r["status"] == "valid"}, {1, 2, 3})
        self.assertEqual(bm["batch_views"]["standalone"]["reject_rows"], bm["batches"][0]["reject_rows"])
        self.assertIn("MALFORMED_ROW", " ".join(r["error_code"] for r in bm["batches"][0]["reject_rows"]
                                                if r["error_code"]))
        self.assertIn("ATTRIBUTE_CHANGE", " ".join(r["error_code"] for r in bm["batches"][0]["reject_rows"]
                                                   if r["error_code"]))


if __name__ == "__main__":
    unittest.main()

