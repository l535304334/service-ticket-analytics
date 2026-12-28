#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Deterministic synthetic fixture generator for service-ops-bi.

Pure Python standard library.  Deliberately independent from the production
loader / aggregation code (src/load.py, src/timeutil.py, sql/views): it never
imports them, so fixture answers stay an independent reference.

Weekly fixtures (fixtures/<name>/):
  golden       plan section 5 A-F (week 2026-06-01)
  late         one late REPLY for D (occurred 2026-06-04 09:30 +08:00)
  big          8 weeks 2026-05-25..2026-07-13, 10,500 random ticket keys
  pending      2 P2 pending tickets in week 2025-12-01 (zero denominator)
  edge         boundary samples: cross-source same id, cross-week reopen,
               P2 exactly 4h / +1s, pending, mixed UTC offsets, horizon edges
Scenario fixtures (fixtures/scenarios/<name>/):
  pending_only  one P2 ticket, partial week ending at cutoff -> 0/0 pending
  conflict      same (source,event_id) as golden with changed content -> batch rejected
  bad_mixed     valid rows + bad rows -> whole batch blocked, no partial publish
  custom_week   hand-checkable week pair: cross-source pair, cross-week reopen,
               P2 4h / +1s, pending
  boundary      Monday 00:00:00 vs Sunday 23:59:59, cutoff exactly Monday 00:00:00

Time model (matches sql/migrations/001_schema.sql + sql/views):
  * Events belong to Beijing weeks [Mon 00:00, next Mon 00:00) by occurred_at.
  * data_cutoff = MAX(occurred_at) of the dataset (a snapshot as-of instant).
  * For each week: week_end = week_start + 7d; period_end = min(week_end, cutoff);
    is_complete = (week_end <= cutoff).  The latest week is usually partial.
  * due / pending / overdue / overdue length are all evaluated at period_end,
    never at the natural week_end when the week is partial.

CLI:
  python src/generate.py                      # all 10 fixtures + README + MANIFEST
  python src/generate.py --all --out fixtures
  python src/generate.py --fixture golden --out fixtures/golden
  python src/generate.py --profile edge --out fixtures/edge --seed 20260601
  python src/generate.py --fixture pending_only --out fixtures/scenarios/pending_only
"""
from __future__ import annotations

import argparse
import hashlib
import json
import random
import sys
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable, Sequence

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUT_ROOT = REPO_ROOT / "fixtures"
DEFAULT_SEED = 20260601
GENERATED_AT = "2026-12-28T00:00:00+08:00"

WEEKLY_FIXTURES = ("golden", "late", "big", "pending", "edge")
SCENARIO_FIXTURES = ("pending_only", "conflict", "bad_mixed", "custom_week", "boundary")
ALL_FIXTURES = WEEKLY_FIXTURES + SCENARIO_FIXTURES
BATCH_FIXTURES = ("conflict", "bad_mixed")  # expected to be rejected as a whole batch

BEIJING = timezone(timedelta(hours=8))
UTC = timezone.utc

HEADER = (
    "source", "event_id", "ticket_id", "site", "team",
    "priority", "event_type", "occurred_at", "ingested_at",
)
EVENT_TYPES = ("CREATE", "REPLY", "RESOLVE", "REOPEN")
PRIORITIES = ("P1", "P2")
TARGET_MINUTES = {"P1": 60, "P2": 240}
TARGET_SECONDS = {"P1": 3600, "P2": 14400}

SITES = ("华东站点", "华南站点", "华北站点")
TEAMS = ("实施一组", "实施二组", "实施三组")
# Golden fixes this mapping: 华东->一组, 华北->二组, 华南->三组.
SITE_TEAM = {"华东站点": "实施一组", "华北站点": "实施二组", "华南站点": "实施三组"}
SOURCES = ("helpdesk", "email", "portal")

GOLDEN_WEEK = "2026-06-01"
GOLDEN_WEEKS = ("2026-05-25", "2026-06-01", "2026-06-08")
PENDING_WEEK = "2025-12-01"
PENDING_EMPTY_WEEK = "2025-12-08"
EDGE_WEEKS = ("2026-09-07", "2026-09-14")

BIG_WEEKS = (
    "2026-05-25", "2026-06-01", "2026-06-08", "2026-06-15",
    "2026-06-22", "2026-06-29", "2026-07-06", "2026-07-13",
)
BIG_RANDOM_WEEKS = BIG_WEEKS[2:]  # random tickets created in 06-08 .. 07-13 only
BIG_HORIZON = datetime(2026, 7, 20, 0, 0, 0, tzinfo=BEIJING)  # random/boundary tickets stay < this
BIG_LAST_EVENT = datetime(2026, 7, 20, 0, 0, 0, tzinfo=BEIJING)  # single hand-made boundary CREATE
BIG_INGESTED_LATEST = datetime(2026, 7, 20, 0, 5, 0, tzinfo=BEIJING)  # ingested clamp (>= occurred)
BIG_N_RANDOM = 10500
BIG_CROSS_SOURCE_PAIRS = 60
BIG_REOPEN_TICKETS = 150
BIG_P2_EXACT = 24
BIG_P2_OVER = 24
BIG_P2_SUNDAY = 24
BIG_BOUNDARY_IDS = ("T-00283", "T-00284")

PRIORITY_ORDER = {"P1": 0, "P2": 1}


# ---------------------------------------------------------------------------
# Time helpers (self-contained; never import src/timeutil.py)
# ---------------------------------------------------------------------------

def parse_ts(text: str) -> datetime:
    """Parse ISO-8601 that MUST carry an explicit UTC offset."""
    value = datetime.fromisoformat(text)
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"timestamp missing explicit UTC offset: {text!r}")
    return value


def format_ts(dt: datetime, as_z: bool = False) -> str:
    """Format aware datetime as ISO-8601 with offset (or Z for UTC rows)."""
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError(f"cannot format naive datetime: {dt!r}")
    base = dt.strftime("%Y-%m-%dT%H:%M:%S")
    offset = dt.utcoffset()
    assert offset is not None
    if offset == timedelta(0) and as_z:
        return base + "Z"
    total = int(offset.total_seconds())
    sign = "+" if total >= 0 else "-"
    total = abs(total)
    return f"{base}{sign}{total // 3600:02d}:{(total % 3600) // 60:02d}"


def local_text(dt: datetime, with_seconds: bool = False) -> str:
    fmt = "%Y-%m-%d %H:%M:%S" if with_seconds else "%Y-%m-%d %H:%M"
    return dt.astimezone(BEIJING).strftime(fmt)


def iso_bj(dt: datetime) -> str:
    return dt.astimezone(BEIJING).strftime("%Y-%m-%dT%H:%M:%S+08:00")


def week_start_dt(week: str) -> datetime:
    return datetime.fromisoformat(week + "T00:00:00+08:00")


def week_end_dt(week: str) -> datetime:
    return week_start_dt(week) + timedelta(days=7)


def beijing_week_of(dt: datetime) -> str:
    local = dt.astimezone(BEIJING)
    monday = local.date() - timedelta(days=local.weekday())
    return monday.isoformat()


def week_range(first_week: str, last_week: str) -> list[str]:
    current = date.fromisoformat(first_week)
    last = date.fromisoformat(last_week)
    out: list[str] = []
    while current <= last:
        out.append(current.isoformat())
        current += timedelta(days=7)
    return out


# ---------------------------------------------------------------------------
# Event model and CSV rendering
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class FixtureEvent:
    source: str
    event_id: str
    ticket_id: str
    site: str
    team: str
    priority: str
    event_type: str
    occurred_at: datetime   # aware; carries the offset written to CSV
    ingested_at: datetime   # aware; carries the offset written to CSV
    z_occurred: bool = False
    z_ingested: bool = False

    @property
    def occurred_utc(self) -> datetime:
        return self.occurred_at.astimezone(UTC)

    @property
    def ingested_utc(self) -> datetime:
        return self.ingested_at.astimezone(UTC)

    @property
    def ticket_key(self) -> tuple[str, str]:
        return (self.source, self.ticket_id)

    def csv_row(self) -> list[str]:
        return [
            self.source, self.event_id, self.ticket_id, self.site, self.team,
            self.priority, self.event_type,
            format_ts(self.occurred_at, self.z_occurred),
            format_ts(self.ingested_at, self.z_ingested),
        ]


def raw_event(
    source: str, event_id: str, ticket_id: str, site: str, team: str,
    priority: str, event_type: str, occurred: str | datetime,
    ingested: str | datetime, *, z_occurred: bool = False,
    z_ingested: bool = False,
) -> FixtureEvent:
    occ = parse_ts(occurred) if isinstance(occurred, str) else occurred
    ing = parse_ts(ingested) if isinstance(ingested, str) else ingested
    return FixtureEvent(
        source=source, event_id=event_id, ticket_id=ticket_id, site=site,
        team=team, priority=priority, event_type=event_type,
        occurred_at=occ, ingested_at=ing, z_occurred=z_occurred,
        z_ingested=z_ingested,
    )


def event_sort_key(ev: FixtureEvent) -> tuple[datetime, str, str]:
    """Deterministic CSV row order: occurred_at (UTC), source, event_id."""
    return (ev.occurred_utc, ev.source, ev.event_id)


def render_csv(events: Sequence[FixtureEvent]) -> str:
    ordered = sorted(events, key=event_sort_key)
    lines = [",".join(HEADER)]
    lines.extend(",".join(ev.csv_row()) for ev in ordered)
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# Weekly fixture builders
# ---------------------------------------------------------------------------

def build_golden_events() -> list[FixtureEvent]:
    """Plan section 5 A-F.  D has NO reply in golden (late adds it)."""
    hd = "helpdesk"
    rows = [
        ("EVT-HELPDESK-A-01", "A", "华东站点", "实施一组", "P1", "CREATE", "2026-05-31T22:00:00+08:00", "2026-05-31T22:00:20+08:00"),
        ("EVT-HELPDESK-B-01", "B", "华东站点", "实施一组", "P1", "CREATE", "2026-06-01T00:00:00+08:00", "2026-06-01T00:00:25+08:00"),
        ("EVT-HELPDESK-B-02", "B", "华东站点", "实施一组", "P1", "REPLY", "2026-06-01T01:00:00+08:00", "2026-06-01T01:00:30+08:00"),
        ("EVT-HELPDESK-B-03", "B", "华东站点", "实施一组", "P1", "RESOLVE", "2026-06-01T02:00:00+08:00", "2026-06-01T02:00:40+08:00"),
        ("EVT-HELPDESK-C-01", "C", "华北站点", "实施二组", "P1", "CREATE", "2026-06-02T10:00:00+08:00", "2026-06-02T10:00:15+08:00"),
        ("EVT-HELPDESK-C-02", "C", "华北站点", "实施二组", "P1", "REPLY", "2026-06-02T11:01:00+08:00", "2026-06-02T11:01:25+08:00"),
        ("EVT-HELPDESK-C-03", "C", "华北站点", "实施二组", "P1", "RESOLVE", "2026-06-02T12:00:00+08:00", "2026-06-02T12:00:35+08:00"),
        ("EVT-HELPDESK-C-04", "C", "华北站点", "实施二组", "P1", "REOPEN", "2026-06-03T09:00:00+08:00", "2026-06-03T09:00:45+08:00"),
        ("EVT-HELPDESK-D-01", "D", "华南站点", "实施三组", "P1", "CREATE", "2026-06-04T09:00:00+08:00", "2026-06-04T09:00:20+08:00"),
        ("EVT-HELPDESK-E-01", "E", "华东站点", "实施一组", "P2", "CREATE", "2026-06-07T23:30:00+08:00", "2026-06-07T23:30:30+08:00"),
        ("EVT-HELPDESK-F-01", "F", "华南站点", "实施三组", "P1", "CREATE", "2026-06-08T00:00:00+08:00", "2026-06-08T00:00:30+08:00"),
    ]
    return [raw_event(hd, *r) for r in rows]


def build_late_events() -> list[FixtureEvent]:
    """Only D's REPLY: occurred inside week 2026-06-01, ingested late (06-12).

    event_id EVT-HELPDESK-D-02 follows golden's naming scheme (D events are
    EVT-HELPDESK-D-01..) and is unique, so under "same key + same content =
    skip" it is a NEW event.  Late alone cannot be imported (REPLY before CREATE);
    import it AFTER golden (M04).
    """
    return [
        raw_event(
            "helpdesk", "EVT-HELPDESK-D-02", "D", "华南站点", "实施三组", "P1",
            "REPLY", "2026-06-04T09:30:00+08:00", "2026-06-12T10:00:00+08:00",
        )
    ]


def build_pending_events() -> list[FixtureEvent]:
    """Week 2025-12-01: two P2 tickets created Sunday night, unanswered, not due."""
    return [
        raw_event(
            "helpdesk", "EVT-HELPDESK-PEND-01-01", "PEND-01", "华东站点", "实施一组",
            "P2", "CREATE", "2025-12-07T23:00:00+08:00", "2025-12-07T23:00:25+08:00",
        ),
        raw_event(
            "helpdesk", "EVT-HELPDESK-PEND-02-01", "PEND-02", "华东站点", "实施一组",
            "P2", "CREATE", "2025-12-07T23:30:00+08:00", "2025-12-07T23:30:30+08:00",
        ),
    ]


def build_edge_events() -> list[FixtureEvent]:
    """Boundary fixture; weeks 2026-09-07 and 2026-09-14 only; cutoff = 2026-09-14 00:00:00.

    Ticket layout (lead ruling A: pending = is_new & no REPLY & due > period_end,
    independent of resolved; only OPEN at period_end counts as backlog/overdue):
      email/T-1001   华东 一组 P1  CREATE 09-08 09:00 (+00:00), REPLY 09:20, RESOLVE 09:40
      portal/T-1001  华南 二组 P1  CREATE 09-08 10:00, no reply, stays OPEN -> overdue
      helpdesk/T-1002 华北 三组 P1 CREATE 2026-09-06T16:30:00Z (= 09-07 00:30),
                      REPLY 09-07 01:00 (hit), RESOLVE 09-10 10:00,
                      REOPEN 2026-09-13T16:00:00Z (= 09-14 00:00, first instant of 09-14)
      helpdesk/T-1003 华东 一组 P2 CREATE 09-08 09:00, REPLY 13:00 (= due, hit), RESOLVE 14:00
      helpdesk/T-1004 华东 一组 P2 CREATE 09-07T20:00:00-05:00 (= 09-08 09:00),
                      REPLY 2026-09-08T00:00:01-05:00 (= 13:00:01, +1s miss),
                      RESOLVE 2026-09-13T23:59:59+08:00 (last second of 09-07 week;
                      ingested 2026-09-14 00:00:25, crossing the boundary)
      helpdesk/T-1005 华南 二组 P2 CREATE 09-13 23:30 (Sunday), no REPLY, due 09-14 03:30,
                      stays OPEN (lead final ruling m00098: no RESOLVE) -> pending in 09-07
                      (not due at period_end 09-14 00:00) and still OPEN in 09-14 opening.
    Mixed offsets: +08:00, Z, +00:00, -05:00.
    """
    rows = [
        # (source, event_id, ticket_id, site, team, priority, type, occurred, ingested, z_occ, z_ing)
        ("helpdesk", "EVT-HELPDESK-T-1002-01", "T-1002", "华北站点", "实施三组", "P1", "CREATE", "2026-09-06T16:30:00Z", "2026-09-06T16:30:30Z", True, True),
        ("helpdesk", "EVT-HELPDESK-T-1002-02", "T-1002", "华北站点", "实施三组", "P1", "REPLY", "2026-09-07T01:00:00+08:00", "2026-09-07T01:00:25+08:00", False, False),
        ("email", "EVT-EMAIL-T-1001-01", "T-1001", "华东站点", "实施一组", "P1", "CREATE", "2026-09-08T01:00:00+00:00", "2026-09-08T01:00:20+00:00", False, False),
        ("helpdesk", "EVT-HELPDESK-T-1003-01", "T-1003", "华东站点", "实施一组", "P2", "CREATE", "2026-09-08T09:00:00+08:00", "2026-09-08T09:00:20+08:00", False, False),
        ("helpdesk", "EVT-HELPDESK-T-1004-01", "T-1004", "华东站点", "实施一组", "P2", "CREATE", "2026-09-07T20:00:00-05:00", "2026-09-07T20:00:25-05:00", False, False),
        ("email", "EVT-EMAIL-T-1001-02", "T-1001", "华东站点", "实施一组", "P1", "REPLY", "2026-09-08T01:20:00+00:00", "2026-09-08T01:20:25+00:00", False, False),
        ("email", "EVT-EMAIL-T-1001-03", "T-1001", "华东站点", "实施一组", "P1", "RESOLVE", "2026-09-08T01:40:00+00:00", "2026-09-08T01:40:25+00:00", False, False),
        ("portal", "EVT-PORTAL-T-1001-01", "T-1001", "华南站点", "实施二组", "P1", "CREATE", "2026-09-08T10:00:00+08:00", "2026-09-08T10:00:20+08:00", False, False),
        ("helpdesk", "EVT-HELPDESK-T-1003-02", "T-1003", "华东站点", "实施一组", "P2", "REPLY", "2026-09-08T13:00:00+08:00", "2026-09-08T13:00:20+08:00", False, False),
        ("helpdesk", "EVT-HELPDESK-T-1003-03", "T-1003", "华东站点", "实施一组", "P2", "RESOLVE", "2026-09-08T14:00:00+08:00", "2026-09-08T14:00:20+08:00", False, False),
        ("helpdesk", "EVT-HELPDESK-T-1004-02", "T-1004", "华东站点", "实施一组", "P2", "REPLY", "2026-09-08T00:00:01-05:00", "2026-09-08T00:00:25-05:00", False, False),
        ("helpdesk", "EVT-HELPDESK-T-1002-03", "T-1002", "华北站点", "实施三组", "P1", "RESOLVE", "2026-09-10T10:00:00+08:00", "2026-09-10T10:00:20+08:00", False, False),
        ("helpdesk", "EVT-HELPDESK-T-1005-01", "T-1005", "华南站点", "实施二组", "P2", "CREATE", "2026-09-13T23:30:00+08:00", "2026-09-13T23:30:25+08:00", False, False),
        ("helpdesk", "EVT-HELPDESK-T-1004-03", "T-1004", "华东站点", "实施一组", "P2", "RESOLVE", "2026-09-13T23:59:59+08:00", "2026-09-14T00:00:25+08:00", False, False),
        ("helpdesk", "EVT-HELPDESK-T-1002-04", "T-1002", "华北站点", "实施三组", "P1", "REOPEN", "2026-09-13T16:00:00Z", "2026-09-13T16:00:35Z", True, True),
    ]
    return [
        raw_event(src, eid, tid, site, team, prio, etype, occ, ing, z_occurred=zocc, z_ingested=zing)
        for (src, eid, tid, site, team, prio, etype, occ, ing, zocc, zing) in rows
    ]


# ---------------------------------------------------------------------------
# Big fixture builders (deterministic pseudo-random, fixed seed)
# ---------------------------------------------------------------------------

def _ingested_after(occurred: datetime, rng: random.Random) -> datetime:
    """occurred + 30..600 s, clamped to <= 2026-07-19 23:59:59 +08:00."""
    ing = occurred + timedelta(seconds=rng.randint(30, 600))
    if ing > BIG_INGESTED_LATEST:
        ing = BIG_INGESTED_LATEST
    if ing < occurred:
        ing = occurred
    return ing.astimezone(BEIJING)


def _mk(source: str, ticket_id: str, site: str, team: str, priority: str,
        event_type: str, occurred: datetime, ingested: datetime, seq: int) -> FixtureEvent:
    return raw_event(
        source, f"EVT-{source.upper()}-{ticket_id}-{seq:02d}", ticket_id, site, team,
        priority, event_type, occurred.astimezone(BEIJING),
        ingested.astimezone(BEIJING),
    )


def _materialize(rng: random.Random, source: str, ticket_id: str, site: str,
                 team: str, priority: str,
                 plan: Sequence[tuple[str, datetime]]) -> list[FixtureEvent]:
    out: list[FixtureEvent] = []
    seq = 0
    for event_type, occurred in plan:
        occurred = occurred.astimezone(BEIJING)
        if occurred >= BIG_HORIZON:
            break
        seq += 1
        out.append(_mk(source, ticket_id, site, team, priority, event_type,
                       occurred, _ingested_after(occurred, rng), seq))
    return out


def _pick_source(rng: random.Random) -> str:
    r = rng.random()
    if r < 0.50:
        return "helpdesk"
    if r < 0.75:
        return "email"
    return "portal"


def _pick_priority(rng: random.Random) -> str:
    return "P1" if rng.random() < 0.60 else "P2"


def _pick_site(rng: random.Random) -> str:
    return SITES[rng.randrange(len(SITES))]


def _random_created(rng: random.Random, week: str) -> datetime:
    """Random created time; Sunday ends at 20:59 so Sunday>=21:00 is reserved for P2 samples."""
    r = rng.random()
    if r < 0.86:
        day = rng.randint(0, 4)
    elif r < 0.93:
        day = 5
    else:
        day = 6
    if day == 6:
        sec = rng.randint(8 * 3600, 20 * 3600 + 59 * 60 + 59)
    else:
        sec = rng.randint(8 * 3600, 21 * 3600 + 59 * 60 + 59)
    return week_start_dt(week) + timedelta(days=day, seconds=sec)


def _normal_plan(rng: random.Random, priority: str,
                 created: datetime) -> list[tuple[str, datetime]]:
    """CREATE, optional first REPLY, 0-2 extra REPLYs, optional RESOLVE (replied only).

    Latencies never equal the SLA target exactly; exact/+1s boundary cases are
    reserved for the explicit P2 samples so those counts stay crisp.
    RESOLVE only for replied tickets: pending/overdue answers never depend on
    the "resolved without reply" calibration point.
    """
    target = TARGET_SECONDS[priority]
    plan: list[tuple[str, datetime]] = [("CREATE", created)]
    if rng.random() < 0.86:
        if rng.random() < 0.68:
            latency = rng.randint(120, target - 60)
        else:
            latency = target + rng.randint(60, 5400)
        reply_dt = created + timedelta(seconds=latency)
        plan.append(("REPLY", reply_dt))
        last = reply_dt
        r = rng.random()
        extras = 2 if r < 0.08 else (1 if r < 0.33 else 0)
        for _ in range(extras):
            last = last + timedelta(seconds=rng.randint(180, 3600))
            plan.append(("REPLY", last))
        if rng.random() < 0.72:
            plan.append(("RESOLVE", last + timedelta(seconds=rng.randint(300, 10800))))
    return plan


def _normal_ticket(rng: random.Random, ticket_id: str,
                   source: str | None = None) -> list[FixtureEvent]:
    if source is None:
        source = _pick_source(rng)
    site = _pick_site(rng)
    team = SITE_TEAM[site]
    priority = _pick_priority(rng)
    week = BIG_RANDOM_WEEKS[rng.randrange(len(BIG_RANDOM_WEEKS))]
    created = _random_created(rng, week)
    return _materialize(rng, source, ticket_id, site, team, priority,
                        _normal_plan(rng, priority, created))


def _reopen_ticket(rng: random.Random, ticket_id: str) -> list[FixtureEvent]:
    """CREATE/REPLY/RESOLVE in week W, REOPEN in a later week."""
    site = _pick_site(rng)
    team = SITE_TEAM[site]
    priority = _pick_priority(rng)
    source = _pick_source(rng)
    target = TARGET_SECONDS[priority]
    week_idx = rng.randrange(5)             # 06-08 .. 07-06 (later week must exist)
    week = BIG_RANDOM_WEEKS[week_idx]
    created = week_start_dt(week) + timedelta(
        days=rng.randrange(7), seconds=rng.randint(8 * 3600, 11 * 3600 + 59 * 60 + 59))
    if rng.random() < 0.68:
        latency = rng.randint(120, target - 60)
    else:
        latency = target + rng.randint(60, 3600)
    reply_dt = created + timedelta(seconds=latency)
    # worst P2 miss: 11:59 + 5h reply + 2h resolve = 18:59 same day < Monday 00:00
    resolve_dt = reply_dt + timedelta(seconds=rng.randint(300, 7200))
    later = [k for k in (1, 2) if week_idx + k <= 5]
    reopen_week = BIG_RANDOM_WEEKS[week_idx + later[rng.randrange(len(later))]]
    reopen_dt = week_start_dt(reopen_week) + timedelta(
        days=rng.randrange(7), seconds=rng.randint(8 * 3600, 18 * 3600 + 59 * 60 + 59))
    plan: list[tuple[str, datetime]] = [
        ("CREATE", created), ("REPLY", reply_dt), ("RESOLVE", resolve_dt),
        ("REOPEN", reopen_dt),
    ]
    r = rng.random()
    if r < 0.40:
        plan.append(("REPLY", reopen_dt + timedelta(seconds=rng.randint(300, 3600))))
    if r < 0.15:
        plan.append(("RESOLVE", reopen_dt + timedelta(seconds=rng.randint(7200, 21600))))
    return _materialize(rng, source, ticket_id, site, team, priority, plan)


def _p2_boundary_ticket(rng: random.Random, ticket_id: str,
                        exact: bool) -> list[FixtureEvent]:
    site = _pick_site(rng)
    team = SITE_TEAM[site]
    source = _pick_source(rng)
    week = BIG_RANDOM_WEEKS[rng.randrange(len(BIG_RANDOM_WEEKS))]
    created = week_start_dt(week) + timedelta(
        days=rng.randrange(7), seconds=rng.randint(8 * 3600, 11 * 3600))
    latency = TARGET_SECONDS["P2"] if exact else TARGET_SECONDS["P2"] + 1
    reply_dt = created + timedelta(seconds=latency)
    plan: list[tuple[str, datetime]] = [("CREATE", created), ("REPLY", reply_dt)]
    if rng.random() < 0.5:
        plan.append(("RESOLVE", reply_dt + timedelta(seconds=rng.randint(600, 5400))))
    return _materialize(rng, source, ticket_id, site, team, "P2", plan)


def _p2_sunday_ticket(rng: random.Random, ticket_id: str) -> list[FixtureEvent]:
    """P2 created Sunday 21:00-23:30, never answered -> pending in creation week."""
    site = _pick_site(rng)
    team = SITE_TEAM[site]
    source = _pick_source(rng)
    week = BIG_RANDOM_WEEKS[rng.randrange(len(BIG_RANDOM_WEEKS))]
    sec = rng.randint(21 * 3600, 23 * 3600 + 30 * 60)
    created = week_start_dt(week) + timedelta(days=6, seconds=sec)
    return _materialize(rng, source, ticket_id, site, team, "P2", [("CREATE", created)])


def build_big_events(seed: int = DEFAULT_SEED) -> list[FixtureEvent]:
    """golden + late rows + 10,500 random ticket keys (10,440 random ticket_ids)
    + one hand-made cut-off boundary ticket BIG-BND-01 at 2026-07-20T00:00:00+08:00.

    Ticket id allocation:
      T-00001..T-00060  cross-source pairs (each id in 2 sources -> 120 keys)
      T-00061..T-00210  cross-week reopen samples (150)
      T-00211..T-00234  P2 exactly 4h samples (24)
      T-00235..T-00258  P2 over-by-1s samples (24)
      T-00259..T-00282  P2 Sunday-night pending samples (24)
      T-00283..T-00284  horizon boundary samples (2)
      T-00285..T-10440  normal random tickets (10,156)
    """
    rng = random.Random(seed)
    events: list[FixtureEvent] = []
    events.extend(build_golden_events())
    events.extend(build_late_events())

    pair_sources = [("email", "portal")] * 30 + [("email", "helpdesk")] * 15 + [("portal", "helpdesk")] * 15
    for p in range(1, BIG_CROSS_SOURCE_PAIRS + 1):
        ticket_id = f"T-{p:05d}"
        for source in pair_sources[p - 1]:
            events.extend(_normal_ticket(rng, ticket_id, source=source))

    next_tid = BIG_CROSS_SOURCE_PAIRS + 1
    for _ in range(BIG_REOPEN_TICKETS):
        events.extend(_reopen_ticket(rng, f"T-{next_tid:05d}"))
        next_tid += 1
    for exact, count in ((True, BIG_P2_EXACT), (False, BIG_P2_OVER)):
        for _ in range(count):
            events.extend(_p2_boundary_ticket(rng, f"T-{next_tid:05d}", exact=exact))
            next_tid += 1
    for _ in range(BIG_P2_SUNDAY):
        events.extend(_p2_sunday_ticket(rng, f"T-{next_tid:05d}"))
        next_tid += 1

    assert next_tid == 283, next_tid
    b1, b2 = BIG_BOUNDARY_IDS
    events.append(raw_event(
        "helpdesk", f"EVT-HELPDESK-{b1}-01", b1, "华东站点", "实施一组", "P1",
        "CREATE", "2026-07-19T23:59:59+08:00", "2026-07-19T23:59:59+08:00",
    ))
    events.append(raw_event(
        "portal", f"EVT-PORTAL-{b2}-01", b2, "华南站点", "实施二组", "P1",
        "CREATE", "2026-07-19T23:59:00+08:00", "2026-07-19T23:59:30+08:00",
    ))
    events.append(raw_event(
        "portal", f"EVT-PORTAL-{b2}-02", b2, "华南站点", "实施二组", "P1",
        "REPLY", "2026-07-19T23:59:30+08:00", "2026-07-19T23:59:55+08:00",
    ))
    # Hand-made cut-off boundary: the only event at 2026-07-20T00:00:00+08:00.
    # It makes data_cutoff = 2026-07-20 00:00:00 so that 05-25..07-13 are 8 full
    # weeks and 07-20 is materialised as a partial week (period_end = cutoff,
    # is_complete = 0) carrying the OPEN tickets as opening balance + this new one.
    events.append(raw_event(
        "helpdesk", "EVT-HELPDESK-BIG-BND-01-01", "BIG-BND-01", "华东站点", "实施一组",
        "P1", "CREATE", "2026-07-20T00:00:00+08:00", "2026-07-20T00:00:30+08:00",
    ))
    next_tid = 285
    while next_tid <= 10440:
        events.extend(_normal_ticket(rng, f"T-{next_tid:05d}"))
        next_tid += 1
    return sorted(events, key=event_sort_key)


# ---------------------------------------------------------------------------
# Scenario fixture builders
# ---------------------------------------------------------------------------

def build_pending_only_events() -> list[FixtureEvent]:
    """One P2 ticket created Sunday 2026-06-07 23:30, unanswered -> pending at cutoff."""
    return [raw_event(
        "helpdesk", "EVT-HELPDESK-T-7001-01", "T-7001", "华东站点", "实施一组",
        "P2", "CREATE", "2026-06-07T23:30:00+08:00", "2026-06-07T23:30:25+08:00",
    )]


def build_conflict_events() -> list[FixtureEvent]:
    """Apply after golden: 2 same-key-different-content conflicts + 1 valid new ticket G.

    Row 1: EVT-HELPDESK-B-02 same key as golden B REPLY but occurred 01:05 (golden 01:00).
    Row 2: EVT-HELPDESK-G-01 valid new ticket G (must NOT be published: whole batch rejected).
    Row 3: EVT-HELPDESK-E-01 same key as golden E CREATE but priority P1 (golden P2).
    """
    return [
        raw_event("helpdesk", "EVT-HELPDESK-B-02", "B", "华东站点", "实施一组", "P1",
                  "REPLY", "2026-06-01T01:05:00+08:00", "2026-06-01T01:05:30+08:00"),
        raw_event("helpdesk", "EVT-HELPDESK-G-01", "G", "华东站点", "实施一组", "P1",
                  "CREATE", "2026-06-05T10:00:00+08:00", "2026-06-05T10:00:20+08:00"),
        raw_event("helpdesk", "EVT-HELPDESK-E-01", "E", "华东站点", "实施一组", "P1",
                  "CREATE", "2026-06-07T23:30:00+08:00", "2026-06-07T23:30:30+08:00"),
    ]


def build_bad_mixed_rows() -> list[str]:
    """18 data rows: valid new tickets H/I plus 8 defect classes -> whole batch blocked.

    Row plan (data row = 1-based, CSV line = row + 1):
      1,2  H CREATE + REPLY (VALID new ticket, would be new+hit if published)
      3    I CREATE (VALID new ticket, would be new if published)
      4    J missing ingested_at (8 columns)
      5    K occurred_at without timezone
      6    L priority P3 (unknown)
      7    M RESOLVE with no CREATE (resolve-before-create)
      8-10 N CREATE, RESOLVE 15:10:00, REOPEN 15:10:00 (same instant, unordered conflict)
      11-14 O CREATE, REPLY, RESOLVE, REPLY (REPLY while RESOLVED)
      15-16 P CREATE, REOPEN (REOPEN while OPEN)
      17-18 Q CREATE 华东站点 then REPLY 华北站点 (attribute changed mid-ticket)
    """
    return [
        "helpdesk,EVT-HELPDESK-H-01,H,华东站点,实施一组,P1,CREATE,2026-06-05T09:00:00+08:00,2026-06-05T09:00:20+08:00",
        "helpdesk,EVT-HELPDESK-H-02,H,华东站点,实施一组,P1,REPLY,2026-06-05T09:20:00+08:00,2026-06-05T09:20:20+08:00",
        "helpdesk,EVT-HELPDESK-I-01,I,华南站点,实施三组,P2,CREATE,2026-06-05T10:00:00+08:00,2026-06-05T10:00:20+08:00",
        "helpdesk,EVT-HELPDESK-J-01,J,华东站点,实施一组,P1,CREATE,2026-06-05T11:00:00+08:00",
        "helpdesk,EVT-HELPDESK-K-01,K,华东站点,实施一组,P1,CREATE,2026-06-05T12:00:00,2026-06-05T12:00:20+08:00",
        "helpdesk,EVT-HELPDESK-L-01,L,华北站点,实施二组,P3,CREATE,2026-06-05T13:00:00+08:00,2026-06-05T13:00:20+08:00",
        "helpdesk,EVT-HELPDESK-M-01,M,华南站点,实施三组,P1,RESOLVE,2026-06-05T14:00:00+08:00,2026-06-05T14:00:20+08:00",
        "helpdesk,EVT-HELPDESK-N-01,N,华东站点,实施一组,P1,CREATE,2026-06-05T15:00:00+08:00,2026-06-05T15:00:20+08:00",
        "helpdesk,EVT-HELPDESK-N-02,N,华东站点,实施一组,P1,RESOLVE,2026-06-05T15:10:00+08:00,2026-06-05T15:10:20+08:00",
        "helpdesk,EVT-HELPDESK-N-03,N,华东站点,实施一组,P1,REOPEN,2026-06-05T15:10:00+08:00,2026-06-05T15:10:25+08:00",
        "helpdesk,EVT-HELPDESK-O-01,O,华北站点,实施二组,P1,CREATE,2026-06-05T16:00:00+08:00,2026-06-05T16:00:20+08:00",
        "helpdesk,EVT-HELPDESK-O-02,O,华北站点,实施二组,P1,REPLY,2026-06-05T16:20:00+08:00,2026-06-05T16:20:20+08:00",
        "helpdesk,EVT-HELPDESK-O-03,O,华北站点,实施二组,P1,RESOLVE,2026-06-05T16:40:00+08:00,2026-06-05T16:40:20+08:00",
        "helpdesk,EVT-HELPDESK-O-04,O,华北站点,实施二组,P1,REPLY,2026-06-05T16:50:00+08:00,2026-06-05T16:50:20+08:00",
        "helpdesk,EVT-HELPDESK-P-01,P,华东站点,实施一组,P1,CREATE,2026-06-05T17:00:00+08:00,2026-06-05T17:00:20+08:00",
        "helpdesk,EVT-HELPDESK-P-02,P,华东站点,实施一组,P1,REOPEN,2026-06-05T17:10:00+08:00,2026-06-05T17:10:20+08:00",
        "helpdesk,EVT-HELPDESK-Q-01,Q,华东站点,实施一组,P1,CREATE,2026-06-05T18:00:00+08:00,2026-06-05T18:00:20+08:00",
        "helpdesk,EVT-HELPDESK-Q-02,Q,华北站点,实施一组,P1,REPLY,2026-06-05T18:20:00+08:00,2026-06-05T18:20:20+08:00",
    ]


def build_custom_week_events() -> list[FixtureEvent]:
    """Hand-checkable pair of weeks 2026-09-07 (complete) and 2026-09-14 (partial).

    cutoff = 2026-09-14 09:00:00 (email:T-9001 REOPEN); 09-14 period_end = 09-14 09:00.
      helpdesk:T-9001 华东 一组 P1: CREATE 09-08 09:00, REPLY 09:30, RESOLVE 10:00,
                       REOPEN 09-09 09:00 (same-week reopen; stays OPEN through 09-14)
      email:T-9001   华东 一组 P1: CREATE 09-08 09:10, REPLY 09:40, RESOLVE 10:30,
                       REOPEN 09-14 09:00 (cross-week reopen; resolved at 09-14 00:00)
      helpdesk:T-9002 华南 三组 P2: CREATE 09-08 09:00, REPLY 13:00 (= due 13:00, hit),
                       RESOLVE 14:00
      helpdesk:T-9003 华南 三组 P2: CREATE 09-08 09:00, REPLY 13:00:01 (+1s, miss),
                       RESOLVE 14:30
      helpdesk:T-9004 华北 二组 P2: CREATE 09-13 23:30 (Sunday), no reply; due 09-14 03:30
                       > 09-14 00:00 -> pending in 09-07; at 09-14 09:00 it is open,
                       unanswered and due -> overdue 5.5h in 09-14
    """
    return [
        raw_event("helpdesk", "EVT-HELPDESK-T-9001-01", "T-9001", "华东站点", "实施一组", "P1", "CREATE", "2026-09-08T09:00:00+08:00", "2026-09-08T09:00:20+08:00"),
        raw_event("helpdesk", "EVT-HELPDESK-T-9002-01", "T-9002", "华南站点", "实施三组", "P2", "CREATE", "2026-09-08T09:00:00+08:00", "2026-09-08T09:00:20+08:00"),
        raw_event("helpdesk", "EVT-HELPDESK-T-9003-01", "T-9003", "华南站点", "实施三组", "P2", "CREATE", "2026-09-08T09:00:00+08:00", "2026-09-08T09:00:20+08:00"),
        raw_event("email", "EVT-EMAIL-T-9001-01", "T-9001", "华东站点", "实施一组", "P1", "CREATE", "2026-09-08T09:10:00+08:00", "2026-09-08T09:10:20+08:00"),
        raw_event("helpdesk", "EVT-HELPDESK-T-9001-02", "T-9001", "华东站点", "实施一组", "P1", "REPLY", "2026-09-08T09:30:00+08:00", "2026-09-08T09:30:20+08:00"),
        raw_event("email", "EVT-EMAIL-T-9001-02", "T-9001", "华东站点", "实施一组", "P1", "REPLY", "2026-09-08T09:40:00+08:00", "2026-09-08T09:40:20+08:00"),
        raw_event("helpdesk", "EVT-HELPDESK-T-9001-03", "T-9001", "华东站点", "实施一组", "P1", "RESOLVE", "2026-09-08T10:00:00+08:00", "2026-09-08T10:00:20+08:00"),
        raw_event("email", "EVT-EMAIL-T-9001-03", "T-9001", "华东站点", "实施一组", "P1", "RESOLVE", "2026-09-08T10:30:00+08:00", "2026-09-08T10:30:20+08:00"),
        raw_event("helpdesk", "EVT-HELPDESK-T-9002-02", "T-9002", "华南站点", "实施三组", "P2", "REPLY", "2026-09-08T13:00:00+08:00", "2026-09-08T13:00:20+08:00"),
        raw_event("helpdesk", "EVT-HELPDESK-T-9003-02", "T-9003", "华南站点", "实施三组", "P2", "REPLY", "2026-09-08T13:00:01+08:00", "2026-09-08T13:00:25+08:00"),
        raw_event("helpdesk", "EVT-HELPDESK-T-9002-03", "T-9002", "华南站点", "实施三组", "P2", "RESOLVE", "2026-09-08T14:00:00+08:00", "2026-09-08T14:00:20+08:00"),
        raw_event("helpdesk", "EVT-HELPDESK-T-9003-03", "T-9003", "华南站点", "实施三组", "P2", "RESOLVE", "2026-09-08T14:30:00+08:00", "2026-09-08T14:30:20+08:00"),
        raw_event("helpdesk", "EVT-HELPDESK-T-9001-04", "T-9001", "华东站点", "实施一组", "P1", "REOPEN", "2026-09-09T09:00:00+08:00", "2026-09-09T09:00:20+08:00"),
        raw_event("helpdesk", "EVT-HELPDESK-T-9004-01", "T-9004", "华北站点", "实施二组", "P2", "CREATE", "2026-09-13T23:30:00+08:00", "2026-09-13T23:30:25+08:00"),
        raw_event("email", "EVT-EMAIL-T-9001-04", "T-9001", "华东站点", "实施一组", "P1", "REOPEN", "2026-09-14T09:00:00+08:00", "2026-09-14T09:00:20+08:00"),
    ]


def build_boundary_events() -> list[FixtureEvent]:
    """F-style boundary: Sunday 23:59:59 (week 06-01) and Monday 00:00:00 (week 06-08).

    cutoff = MAX(occurred_at) = 2026-06-08 00:00:00 -> week 06-01 complete
    (period_end 06-08 00:00), week 06-08 partial (period_end = week_start = cutoff).
    Both tickets are P1 and due after cutoff, so both are pending, not overdue.
    """
    return [
        raw_event("helpdesk", "EVT-HELPDESK-T-9101-01", "T-9101", "华东站点", "实施一组", "P1", "CREATE", "2026-06-07T23:59:59+08:00", "2026-06-08T00:00:04+08:00"),
        raw_event("helpdesk", "EVT-HELPDESK-T-9102-01", "T-9102", "华南站点", "实施三组", "P1", "CREATE", "2026-06-08T00:00:00+08:00", "2026-06-08T00:00:25+08:00"),
    ]


def build_fixture(name: str, seed: int = DEFAULT_SEED) -> list[FixtureEvent]:
    """Return the event list for a clean (non bad_mixed) fixture."""
    if name == "golden":
        return build_golden_events()
    if name == "late":
        return build_late_events()
    if name == "big":
        return build_big_events(seed)
    if name == "pending":
        return build_pending_events()
    if name == "edge":
        return build_edge_events()
    if name == "pending_only":
        return build_pending_only_events()
    if name == "conflict":
        return build_conflict_events()
    if name == "custom_week":
        return build_custom_week_events()
    if name == "boundary":
        return build_boundary_events()
    raise ValueError(f"unknown fixture: {name!r}")


def render_fixture_csv(name: str, seed: int = DEFAULT_SEED) -> str:
    """Render the exact events.csv text for any fixture (bad_mixed keeps raw bad rows)."""
    if name == "bad_mixed":
        rows = build_bad_mixed_rows()
        return "\n".join([",".join(HEADER)] + rows) + "\n"
    return render_csv(build_fixture(name, seed))

# ---------------------------------------------------------------------------
# Parsing / contract validation (reads the bytes back from disk)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class ParsedEvent:
    """A CSV row parsed back from disk (independent self-check representation)."""

    source: str
    event_id: str
    ticket_id: str
    site: str
    team: str
    priority: str
    event_type: str
    occurred: datetime       # aware, as written
    ingested: datetime       # aware, as written
    occurred_utc: datetime   # aware UTC
    ingested_utc: datetime   # aware UTC
    occurred_bj: datetime    # aware +08:00
    row_no: int              # 1-based data row (CSV line = row_no + 1)

    @property
    def ticket_key(self) -> tuple[str, str]:
        return (self.source, self.ticket_id)


def parse_csv_text(text: str) -> tuple[list[ParsedEvent], list[str]]:
    """Parse fixture CSV text strictly; return (events, structural errors)."""
    errors: list[str] = []
    if text.startswith("\ufeff"):
        errors.append("file starts with UTF-8 BOM")
    if "\r" in text:
        errors.append("CR character found; LF line endings required")
    if not text.endswith("\n"):
        errors.append("file does not end with a newline")
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    if not lines:
        return [], errors + ["empty file"]
    header = tuple(lines[0].split(","))
    if header != HEADER:
        errors.append(f"bad header: {header!r}")
        return [], errors
    events: list[ParsedEvent] = []
    for row_no, line in enumerate(lines[1:], start=1):
        csv_line = row_no + 1
        parts = line.split(",")
        if len(parts) != len(HEADER):
            errors.append(f"data row {row_no} (CSV line {csv_line}): expected {len(HEADER)} columns, got {len(parts)}")
            continue
        if any(p == "" for p in parts):
            errors.append(f"data row {row_no} (CSV line {csv_line}): empty field")
            continue
        source, event_id, ticket_id, site, team, priority, event_type, occ_s, ing_s = parts
        try:
            occ = parse_ts(occ_s)
            ing = parse_ts(ing_s)
        except ValueError as exc:
            errors.append(f"data row {row_no} (CSV line {csv_line}): {exc}")
            continue
        events.append(ParsedEvent(
            source=source, event_id=event_id, ticket_id=ticket_id, site=site,
            team=team, priority=priority, event_type=event_type,
            occurred=occ, ingested=ing, occurred_utc=occ.astimezone(UTC),
            ingested_utc=ing.astimezone(UTC), occurred_bj=occ.astimezone(BEIJING),
            row_no=row_no,
        ))
    return events, errors


def replay_states(event_types: Sequence[str]) -> str | None:
    """Replay the ticket state machine; raise ValueError on an illegal transition."""
    state: str | None = None
    for event_type in event_types:
        if event_type == "CREATE":
            if state is not None:
                raise ValueError(f"CREATE while state={state}")
            state = "OPEN"
        elif event_type == "REPLY":
            if state != "OPEN":
                raise ValueError(f"REPLY while state={state}")
        elif event_type == "RESOLVE":
            if state != "OPEN":
                raise ValueError(f"RESOLVE while state={state}")
            state = "RESOLVED"
        elif event_type == "REOPEN":
            if state != "RESOLVED":
                raise ValueError(f"REOPEN while state={state}")
            state = "OPEN"
        else:
            raise ValueError(f"unknown event_type={event_type!r}")
    return state


def validate_contract(events: Sequence[ParsedEvent], *, check_sorted: bool = True) -> list[str]:
    """Semantic contract checks on parsed rows; returns list of error strings."""
    errors: list[str] = []
    seen_ids: dict[tuple[str, str], int] = {}
    seen_global: dict[str, int] = {}
    for ev in events:
        if ev.event_type not in EVENT_TYPES:
            errors.append(f"row {ev.row_no}: bad event_type {ev.event_type!r}")
        if ev.priority not in PRIORITIES:
            errors.append(f"row {ev.row_no}: bad priority {ev.priority!r}")
        if ev.source not in SOURCES:
            errors.append(f"row {ev.row_no}: bad source {ev.source!r}")
        if ev.site not in SITES:
            errors.append(f"row {ev.row_no}: bad site {ev.site!r}")
        if ev.team not in TEAMS:
            errors.append(f"row {ev.row_no}: bad team {ev.team!r}")
        if ev.ingested_utc < ev.occurred_utc:
            errors.append(f"row {ev.row_no}: ingested_at < occurred_at ({ev.event_id})")
        key = (ev.source, ev.event_id)
        if key in seen_ids:
            errors.append(f"duplicate (source, event_id) {key} rows {seen_ids[key]} and {ev.row_no}")
        elif ev.event_id in seen_global:
            errors.append(f"duplicate event_id across sources: {ev.event_id} (rows {seen_global[ev.event_id]} and {ev.row_no})")
        seen_ids.setdefault(key, ev.row_no)
        seen_global.setdefault(ev.event_id, ev.row_no)
    if check_sorted:
        sort_keys = [(e.occurred_utc, e.source, e.event_id) for e in events]
        if sort_keys != sorted(sort_keys):
            errors.append("rows are not sorted by (occurred_at, source, event_id)")
    tickets: dict[tuple[str, str], list[ParsedEvent]] = {}
    for ev in events:
        tickets.setdefault(ev.ticket_key, []).append(ev)
    for key, rows in tickets.items():
        ordered = sorted(rows, key=lambda e: (e.occurred_utc, e.event_id))
        if ordered[0].event_type != "CREATE":
            errors.append(f"ticket {key}: first event is {ordered[0].event_type}, expected CREATE")
            continue
        create = ordered[0]
        for ev in ordered:
            if (ev.site, ev.team, ev.priority) != (create.site, create.team, create.priority):
                errors.append(f"ticket {key}: attribute differs from CREATE at row {ev.row_no}")
            if ev.event_type == "CREATE" and ev is not create:
                errors.append(f"ticket {key}: multiple CREATE events")
        for prev, cur in zip(ordered, ordered[1:]):
            if cur.occurred_utc == prev.occurred_utc:
                errors.append(
                    f"ticket {key}: events {prev.event_id} and {cur.event_id} share "
                    f"occurred_at {cur.occurred_bj.isoformat()} (ambiguous order; "
                    f"two events of one ticket must have distinct occurred_at)"
                )
        try:
            replay_states([e.event_type for e in ordered])
        except ValueError as exc:
            errors.append(f"ticket {key}: illegal transition: {exc}")
    return errors


# ---------------------------------------------------------------------------
# Independent reference aggregation (cutoff / partial-week semantics)
# ---------------------------------------------------------------------------

def _ticket_label(source: str, ticket_id: str, label_style: str) -> str:
    if label_style == "ticket_id":
        return ticket_id
    return f"{source}:{ticket_id}"


def _conservation(opening: int, new: int, resolved: int, reopened: int, closing: int) -> dict[str, Any]:
    balanced = (opening + new - resolved + reopened) == closing
    return {
        "opening_open": opening, "new_tickets": new, "resolved": resolved,
        "reopened": reopened, "closing_open": closing, "balanced": balanced,
        "expression": f"{opening} + {new} - {resolved} + {reopened} = {closing}",
    }


def _first_response_obj(num: int, den: int, pending_tickets: Sequence[str],
                        num_tickets: Sequence[str] | None,
                        den_tickets: Sequence[str] | None,
                        *, include_lists: bool = True,
                        include_pending_list: bool = True) -> dict[str, Any]:
    if den == 0:
        rate: float | None = None
        display = "暂无到期样本"
    else:
        rate = round(num * 100.0 / den, 2)
        display = f"{num}/{den} = {rate:.2f}%"
    obj: dict[str, Any] = {
        "numerator": num, "denominator": den, "rate_percent": rate, "display": display,
    }
    if include_lists:
        obj["numerator_tickets"] = list(num_tickets or [])
        obj["denominator_tickets"] = list(den_tickets or [])
    obj["pending"] = len(pending_tickets)
    if include_pending_list:
        obj["pending_tickets"] = list(pending_tickets)
    return obj


def _overdue_detail(ticket: str, source: str, ticket_id: str, priority: str,
                    site: str, team: str, created_utc: datetime, due_utc: datetime,
                    period_end_utc: datetime) -> dict[str, Any]:
    seconds = (period_end_utc - due_utc).total_seconds()
    hours = round(seconds / 3600.0, 2)
    return {
        "ticket": ticket, "source": source, "ticket_id": ticket_id,
        "priority": priority, "site": site, "team": team,
        "created": local_text(created_utc), "due": local_text(due_utc),
        "overdue_hours": hours, "overdue_length": f"{hours:g}h",
    }


def _overdue_obj(details: Sequence[dict[str, Any]], *, include_details: bool = True) -> dict[str, Any]:
    tickets = [d["ticket"] for d in details]
    obj: dict[str, Any] = {"count": len(tickets), "tickets": tickets}
    if include_details:
        obj["details"] = [dict(d) for d in details]
    return obj


def _assemble_week(*, week: str, data_cutoff_utc: datetime, opening: int, new: int,
                   resolved: int, reopened: int, closing: int,
                   closing_tickets: Sequence[str], num: int, den: int,
                   num_tickets: Sequence[str] | None, den_tickets: Sequence[str] | None,
                   pending_tickets: Sequence[str], overdue_details: Sequence[dict[str, Any]],
                   per_site: dict[str, dict[str, Any]],
                   include_ticket_lists: bool = True,
                   include_overdue_details: bool = True) -> dict[str, Any]:
    week_end = week_end_dt(week)
    period_end = min(week_end, data_cutoff_utc)
    is_complete = week_end <= data_cutoff_utc
    if include_ticket_lists:
        assert len(closing_tickets) == closing, (week, closing, closing_tickets)
        assert len(pending_tickets) == len(pending_tickets)
    if include_ticket_lists and num_tickets is not None and den_tickets is not None:
        assert len(num_tickets) == num and len(den_tickets) == den, (week, num, den)
    entry: dict[str, Any] = {
        "week_start": week,
        "week_end": week_end.date().isoformat(),
        "period_end": iso_bj(period_end),
        "period_end_local": local_text(period_end),
        "is_complete": is_complete,
        "opening_open": opening,
        "new_tickets": new,
        "resolved": resolved,
        "reopened": reopened,
        "closing_open": closing,
    }
    if include_ticket_lists:
        entry["closing_open_tickets"] = list(closing_tickets)
    entry["conservation"] = _conservation(opening, new, resolved, reopened, closing)
    entry["first_response"] = _first_response_obj(
        num, den, pending_tickets, num_tickets, den_tickets,
        include_lists=include_ticket_lists,
    )
    entry["pending"] = len(pending_tickets)
    entry["pending_tickets"] = list(pending_tickets)
    entry["overdue_unanswered"] = _overdue_obj(overdue_details, include_details=include_overdue_details)
    entry["per_site"] = per_site
    return entry


def _new_bucket() -> dict[str, Any]:
    return {
        "opening": 0, "new": 0, "resolved": 0, "reopened": 0, "closing": 0,
        "closing_tickets": [], "num": 0, "den": 0, "num_tickets": [],
        "den_tickets": [], "pending_tickets": [], "overdue": [],
    }


def _bucket_week(bucket: dict[str, Any], *, week: str, data_cutoff_utc: datetime,
                 include_ticket_lists: bool, include_overdue_details: bool,
                 include_per_site_lists: bool, is_site: bool = False) -> dict[str, Any]:
    lists = include_ticket_lists if not is_site else include_per_site_lists
    if lists:
        closing_tickets = sorted(bucket["closing_tickets"])
        num_tickets = sorted(bucket["num_tickets"])
        den_tickets = sorted(bucket["den_tickets"])
    else:
        closing_tickets = []
        num_tickets = None
        den_tickets = None
    pending_tickets = sorted(bucket["pending_tickets"])
    overdue_details = bucket["overdue"]
    return _assemble_week(
        week=week, data_cutoff_utc=data_cutoff_utc,
        opening=bucket["opening"], new=bucket["new"], resolved=bucket["resolved"],
        reopened=bucket["reopened"], closing=bucket["closing"],
        closing_tickets=closing_tickets, num=bucket["num"], den=bucket["den"],
        num_tickets=num_tickets, den_tickets=den_tickets,
        pending_tickets=pending_tickets, overdue_details=overdue_details,
        per_site={}, include_ticket_lists=lists,
        include_overdue_details=include_overdue_details,
    )


def compute_weeks(cutoff_utc: datetime, min_occurred_utc: datetime) -> list[str]:
    return week_range(beijing_week_of(min_occurred_utc.astimezone(BEIJING)),
                      beijing_week_of(cutoff_utc.astimezone(BEIJING)))


def reference_weeks(events: Sequence[ParsedEvent], *, label_style: str = "source",
                    site_order: Sequence[str] = SITES,
                    include_ticket_lists: bool = True,
                    include_overdue_details: bool = True,
                    include_per_site: bool = True,
                    include_per_site_lists: bool = True) -> dict[str, Any]:
    """Independent weekly reference aggregation using cutoff / partial-week rules.

    Rules:
      * data_cutoff = MAX(occurred_at); weeks = first event week .. cutoff week.
      * week window [Mon 00:00, next Mon 00:00); period_end = min(week_end, cutoff).
      * due_at = created + 60/240 min; due_by_end = due_at <= period_end.
      * pending = is_new AND no REPLY before week_end AND NOT due_by_end
        (independent of whether the ticket was resolved; lead ruling A).
      * overdue = OPEN at period_end AND no REPLY before week_end AND due_by_end.
      * overdue length = period_end - due_at.
      * first_response = earliest REPLY with occurred_at < week_end.
    """
    if not events:
        raise ValueError("no events")
    cutoff = max(e.occurred_utc for e in events)
    min_occ = min(e.occurred_utc for e in events)
    weeks = compute_weeks(cutoff, min_occ)
    tickets: dict[tuple[str, str], list[ParsedEvent]] = {}
    for ev in events:
        tickets.setdefault(ev.ticket_key, []).append(ev)
    for rows in tickets.values():
        rows.sort(key=lambda e: (e.occurred_utc, e.event_id))
    result: dict[str, Any] = {}
    for week in weeks:
        ws_utc = week_start_dt(week).astimezone(UTC)
        we_utc = week_end_dt(week).astimezone(UTC)
        period_end = min(we_utc, cutoff)
        total = _new_bucket()
        sites = {site: _new_bucket() for site in site_order}
        for key, rows in tickets.items():
            before_end = [e for e in rows if e.occurred_utc < we_utc]
            if not before_end:
                continue
            create = before_end[0]
            if create.event_type != "CREATE":
                raise ValueError(f"ticket {key} first event is not CREATE")
            before_start = [e for e in before_end if e.occurred_utc < ws_utc]
            open_start = False
            if before_start:
                open_start = replay_states([e.event_type for e in before_start]) == "OPEN"
            open_end = replay_states([e.event_type for e in before_end]) == "OPEN"
            new = ws_utc <= create.occurred_utc < we_utc
            resolved = sum(1 for e in before_end if e.occurred_utc >= ws_utc and e.event_type == "RESOLVE")
            reopened = sum(1 for e in before_end if e.occurred_utc >= ws_utc and e.event_type == "REOPEN")
            replies = [e for e in before_end if e.event_type == "REPLY"]
            first_reply = min((e.occurred_utc for e in replies), default=None)
            responded = first_reply is not None
            due = create.occurred_utc + timedelta(seconds=TARGET_SECONDS[create.priority])
            due_by_end = due <= period_end
            hit = responded and first_reply <= due
            pending_flag = new and not responded and not due_by_end
            in_den = new and (responded or due_by_end)
            in_num = new and hit
            overdue_flag = open_end and not responded and due_by_end
            label = _ticket_label(create.source, create.ticket_id, label_style)
            for bucket in (total, sites[create.site]):
                if open_start:
                    bucket["opening"] += 1
                if new:
                    bucket["new"] += 1
                bucket["resolved"] += resolved
                bucket["reopened"] += reopened
                if open_end:
                    bucket["closing"] += 1
                    bucket["closing_tickets"].append(label)
                if in_num:
                    bucket["num"] += 1
                    bucket["num_tickets"].append(label)
                if in_den:
                    bucket["den"] += 1
                    bucket["den_tickets"].append(label)
                if pending_flag:
                    bucket["pending_tickets"].append(label)
                if overdue_flag:
                    bucket["overdue"].append(
                        _overdue_detail(label, create.source, create.ticket_id, create.priority,
                                        create.site, create.team, create.occurred_utc, due,
                                        period_end))
        for bucket in [total] + list(sites.values()):
            bucket["overdue"].sort(key=lambda d: (
                PRIORITY_ORDER.get(d["priority"], 9), -d["overdue_hours"],
                d["ticket"],
            ))
        per_site_obj: dict[str, Any] = {}
        if include_per_site:
            for site in site_order:
                site_entry = _bucket_week(
                    sites[site], week=week, data_cutoff_utc=cutoff,
                    include_ticket_lists=include_ticket_lists,
                    include_overdue_details=include_overdue_details,
                    include_per_site_lists=include_per_site_lists, is_site=True)
                for omit in ("week_start", "week_end", "period_end", "period_end_local",
                             "is_complete", "per_site"):
                    site_entry.pop(omit, None)
                if not include_per_site_lists:
                    site_entry.pop("closing_open_tickets", None)
                per_site_obj[site] = site_entry
        result[week] = _assemble_week(
            week=week, data_cutoff_utc=cutoff,
            opening=total["opening"], new=total["new"], resolved=total["resolved"],
            reopened=total["reopened"], closing=total["closing"],
            closing_tickets=sorted(total["closing_tickets"]),
            num=total["num"], den=total["den"],
            num_tickets=sorted(total["num_tickets"]) if include_ticket_lists else None,
            den_tickets=sorted(total["den_tickets"]) if include_ticket_lists else None,
            pending_tickets=sorted(total["pending_tickets"]),
            overdue_details=total["overdue"], per_site=per_site_obj,
            include_ticket_lists=include_ticket_lists,
            include_overdue_details=include_overdue_details,
        )
    return result


def compute_stats(events: Sequence[ParsedEvent]) -> dict[str, Any]:
    """File-level statistics recomputed from parsed CSV rows (for manifest checks)."""
    if not events:
        return {
            "event_rows": 0, "distinct_tickets": 0, "distinct_ticket_keys": 0,
            "event_type_counts": {t: 0 for t in EVENT_TYPES},
            "per_week_rows": {}, "per_week_new_tickets": {}, "weeks": [],
            "sites": [], "teams": [], "sources": [], "priorities": [],
            "event_types": [],
        }
    occurred = [e.occurred_utc for e in events]
    weeks = compute_weeks(max(occurred), min(occurred))
    per_week_rows = {w: 0 for w in weeks}
    per_week_new: dict[str, set[tuple[str, str]]] = {w: set() for w in weeks}
    type_counts = {t: 0 for t in EVENT_TYPES}
    for ev in events:
        week = beijing_week_of(ev.occurred_bj)
        per_week_rows[week] = per_week_rows.get(week, 0) + 1
        type_counts[ev.event_type] = type_counts.get(ev.event_type, 0) + 1
        if ev.event_type == "CREATE":
            per_week_new.setdefault(week, set()).add(ev.ticket_key)
    def present(values: Iterable[str], order: Sequence[str]) -> list[str]:
        have = set(values)
        return [v for v in order if v in have]
    return {
        "event_rows": len(events),
        "distinct_tickets": len({e.ticket_id for e in events}),
        "distinct_ticket_keys": len({e.ticket_key for e in events}),
        "event_type_counts": type_counts,
        "per_week_rows": per_week_rows,
        "per_week_new_tickets": {w: len(s) for w, s in per_week_new.items()},
        "weeks": weeks,
        "sites": present((e.site for e in events), SITES),
        "teams": present((e.team for e in events), TEAMS),
        "sources": present((e.source for e in events), SOURCES),
        "priorities": present((e.priority for e in events), PRIORITIES),
        "event_types": present((e.event_type for e in events), EVENT_TYPES),
        "min_occurred_bj": min(events, key=lambda e: e.occurred_bj).occurred_bj,
        "max_occurred_bj": max(events, key=lambda e: e.occurred_bj).occurred_bj,
        "min_ingested_bj": min(events, key=lambda e: e.ingested_utc).ingested_utc.astimezone(BEIJING),
        "max_ingested_bj": max(events, key=lambda e: e.ingested_utc).ingested_utc.astimezone(BEIJING),
    }


# ---------------------------------------------------------------------------
# Manual expected-answer helpers (hand-derived numbers are passed explicitly)
# ---------------------------------------------------------------------------

def _chk(cond: bool, msg: str) -> None:
    if not cond:
        raise AssertionError(msg)


def _m_overdue(items: Sequence[dict[str, Any]]) -> dict[str, Any]:
    return _overdue_obj(items, include_details=True)


def _od(ticket: str, source: str, ticket_id: str, priority: str, site: str, team: str,
        created: str, due: str, hours: float) -> dict[str, Any]:
    return {
        "ticket": ticket, "source": source, "ticket_id": ticket_id,
        "priority": priority, "site": site, "team": team, "created": created,
        "due": due, "overdue_hours": hours, "overdue_length": f"{hours:g}h",
    }


def _m_site(*, opening: int, new: int, resolved: int, reopened: int, closing: int,
            closing_tickets: Sequence[str], num: int, den: int,
            num_tickets: Sequence[str], den_tickets: Sequence[str],
            pending_tickets: Sequence[str], overdue: Sequence[dict[str, Any]]) -> dict[str, Any]:
    _chk(opening + new - resolved + reopened == closing,
         f"conservation broken: {opening}+{new}-{resolved}+{reopened}!={closing}")
    _chk(len(closing_tickets) == closing, f"closing tickets {closing_tickets} vs {closing}")
    _chk(len(num_tickets) == num, f"numerator tickets {num_tickets} vs {num}")
    _chk(len(den_tickets) == den, f"denominator tickets {den_tickets} vs {den}")
    _chk(list(closing_tickets) == sorted(closing_tickets), "closing tickets must be sorted")
    _chk(list(num_tickets) == sorted(num_tickets), "numerator tickets must be sorted")
    _chk(list(den_tickets) == sorted(den_tickets), "denominator tickets must be sorted")
    _chk(list(pending_tickets) == sorted(pending_tickets), "pending tickets must be sorted")
    return {
        "opening_open": opening,
        "new_tickets": new,
        "resolved": resolved,
        "reopened": reopened,
        "closing_open": closing,
        "closing_open_tickets": list(closing_tickets),
        "conservation": _conservation(opening, new, resolved, reopened, closing),
        "first_response": _first_response_obj(num, den, pending_tickets, num_tickets, den_tickets),
        "pending": len(pending_tickets),
        "pending_tickets": list(pending_tickets),
        "overdue_unanswered": _overdue_obj(overdue),
    }


def _m_week(*, week: str, data_cutoff: str, opening: int, new: int, resolved: int,
            reopened: int, closing: int, closing_tickets: Sequence[str],
            num: int, den: int, num_tickets: Sequence[str], den_tickets: Sequence[str],
            pending_tickets: Sequence[str], overdue: Sequence[dict[str, Any]],
            per_site: dict[str, dict[str, Any]]) -> dict[str, Any]:
    cutoff_dt = parse_ts(data_cutoff) if isinstance(data_cutoff, str) else data_cutoff
    site_entry = _m_site(
        opening=opening, new=new, resolved=resolved, reopened=reopened, closing=closing,
        closing_tickets=closing_tickets, num=num, den=den, num_tickets=num_tickets,
        den_tickets=den_tickets, pending_tickets=pending_tickets, overdue=overdue)
    _chk(list(per_site.keys()) == list(SITES), f"per_site keys must be {SITES}")
    week_end = week_end_dt(week)
    period_end = min(week_end, cutoff_dt)
    entry: dict[str, Any] = {
        "week_start": week,
        "week_end": week_end.date().isoformat(),
        "period_end": iso_bj(period_end),
        "period_end_local": local_text(period_end),
        "is_complete": week_end <= cutoff_dt,
    }
    entry.update(site_entry)
    entry["per_site"] = per_site
    return entry

# ===========================================================================
# PART 3: hand-derived expected answers, self-check, manifest, rendering, CLI
# ===========================================================================

GOLDEN_CUTOFF = "2026-06-08T00:00:00+08:00"
LATE_CUTOFF = "2026-06-08T00:00:00+08:00"
PENDING_CUTOFF = "2025-12-07T23:30:00+08:00"
EDGE_CUTOFF = "2026-09-14T00:00:00+08:00"
PENDING_ONLY_CUTOFF = "2026-06-07T23:30:00+08:00"
BOUNDARY_CUTOFF = "2026-06-08T00:00:00+08:00"
CUSTOM_CUTOFF = "2026-09-14T09:00:00+08:00"

EXPECTED_RULES: dict[str, Any] = {
    "week_window": "北京时间周一 00:00 至下周一 00:00，左闭右开 [start, end)",
    "data_cutoff": "data_cutoff = MAX(occurred_at)；物化周 = 最早事件周 .. data_cutoff 所在周（含），空周不物化",
    "period_end": "period_end = min(week_end, data_cutoff)；is_complete = (week_end <= data_cutoff)",
    "ticket_key": "工单唯一键 = (source, ticket_id)；同 ticket_id 不同 source 是两张独立工单，绝不合并",
    "opening_open": "opening_open = 周初 00:00 之前最后一个状态为 OPEN 的工单数（首事件为 CREATE 且状态机回放结果为 OPEN）",
    "new_tickets": "new_tickets = 本周 [week_start, week_end) 内 CREATE 的工单数；REOPEN 不算新增",
    "resolved": "resolved = 本周内 RESOLVE 事件次数（每张工单可多次解决）",
    "reopened": "reopened = 本周内 REOPEN 事件次数",
    "closing_open": "closing_open = period_end 时最后状态为 OPEN 的工单数；守恒：opening + new - resolved + reopened = closing",
    "first_response": "首响 = 最早 REPLY 的 occurred_at（只取 occurred_at < week_end 的事件）；due = CREATE + 60min(P1) / 240min(P2)；分母 = 本周新建 ∧ (已回复 OR due <= period_end)；分子 = 本周新建 ∧ 已回复 ∧ first_reply <= due（相等算达标）；分母为 0 时显示“暂无到期样本”，rate_percent 为 null",
    "pending": "待定 = 本周新建 ∧ 无 REPLY(occurred < week_end) ∧ due > period_end（与是否已解决无关）",
    "overdue_unanswered": "超时未响应 = period_end 时 OPEN ∧ 无 REPLY(occurred < week_end) ∧ due <= period_end（含结转工单）；超时长度 = period_end - due；排序：优先级 P1 先，超时小时降序，ticket 升序；已回复但超 SLA 的工单只进首响分母，绝不进本清单",
    "week_attribution": "事件归周只按 occurred_at（转成北京时间一次）判断；ingested_at 只影响是否已入库，不改变发生时间归属（迟到数据补录后按 occurred_at 回填历史周）",
    "first_reopen": "重开不重置首响：首响始终是最早 REPLY；跨周重开的工单在重开周不是新增，已有回复 → 不进首响分母/待定/超时未响应清单",
}


def _zero_site() -> dict[str, Any]:
    """All-zero per-site bucket (fresh dict each call)."""
    return _m_site(
        opening=0, new=0, resolved=0, reopened=0, closing=0, closing_tickets=[],
        num=0, den=0, num_tickets=[], den_tickets=[], pending_tickets=[], overdue=[],
    )


def _key_answers(weeks: dict[str, Any]) -> dict[str, Any]:
    """Compact answer table extracted from the per-week objects (for quick checking)."""
    out: dict[str, Any] = {}
    for week, entry in weeks.items():
        fr = entry["first_response"]
        out[week] = {
            "is_complete": entry["is_complete"],
            "period_end": entry["period_end"],
            "opening_open": entry["opening_open"],
            "new_tickets": entry["new_tickets"],
            "resolved": entry["resolved"],
            "reopened": entry["reopened"],
            "closing_open": entry["closing_open"],
            "closing_open_tickets": list(entry.get("closing_open_tickets", [])),
            "conservation": entry["conservation"]["expression"],
            "first_response": fr["display"],
            "first_response_numerator": fr["numerator"],
            "first_response_denominator": fr["denominator"],
            "first_response_rate_percent": fr["rate_percent"],
            "pending": entry["pending"],
            "pending_tickets": list(entry["pending_tickets"]),
            "overdue_unanswered_count": entry["overdue_unanswered"]["count"],
            "overdue_unanswered_tickets": list(entry["overdue_unanswered"]["tickets"]),
        }
    return out


def _expected_doc(
    fixture: str,
    *,
    title: str,
    source_file: str,
    applies_to: Sequence[str],
    data_cutoff: str,
    materialized_weeks: Sequence[str],
    weeks: dict[str, Any],
    label_style: str = "ticket_id",
    computed_by: str | None = None,
    notes: Sequence[str] = (),
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build the machine-readable expected.json document for one fixture."""
    cutoff_dt = parse_ts(data_cutoff)
    mw = list(materialized_weeks)
    _chk(list(weeks.keys()) == mw, f"{fixture}: weeks keys {list(weeks.keys())} != {mw}")
    complete = [w for w in mw if week_end_dt(w) <= cutoff_dt]
    partial = [w for w in mw if week_end_dt(w) > cutoff_dt]
    doc: dict[str, Any] = {
        "fixture": fixture,
        "profile": fixture,
        "kind": "clean",
        "title": title,
        "source_file": source_file,
        "applies_to": list(applies_to),
        "data_cutoff": iso_bj(cutoff_dt),
        "data_cutoff_local": local_text(cutoff_dt),
        "materialized_weeks": mw,
        "week_count": len(mw),
        "complete_weeks": complete,
        "partial_weeks": partial,
        "label_style": label_style,
        "computed_by": computed_by or (
            "hand-computed by the fixture author from the plan / acceptance-instruction formulas "
            "(see notes and EXPECTED.md for the arithmetic); independent of src/load.py, "
            "src/timeutil.py and sql/views"
        ),
        "rules": EXPECTED_RULES,
        "key_answers": _key_answers(weeks),
        "weeks": weeks,
        "notes": list(notes),
    }
    if extra:
        for k, v in extra.items():
            doc[k] = v
    return doc


# ---------------------------------------------------------------------------
# Manual weekly expected answers (numbers typed by hand, one per fixture)
# ---------------------------------------------------------------------------

def _golden_like_weeks(*, d_replied: bool) -> dict[str, Any]:
    """Shared weeks for golden (D unanswered) and late (D replied 06-04 09:30)."""
    a_1h = _od("A", "helpdesk", "A", "P1", "华东站点", "实施一组",
               "2026-05-31 22:00", "2026-05-31 23:00", 1.0)
    a_169h = _od("A", "helpdesk", "A", "P1", "华东站点", "实施一组",
                 "2026-05-31 22:00", "2026-05-31 23:00", 169.0)
    d_86h = _od("D", "helpdesk", "D", "P1", "华南站点", "实施三组",
                "2026-06-04 09:00", "2026-06-04 10:00", 86.0)

    # ---- week 2026-05-25 (complete): only A is created (Sun 05-31 22:00) ----
    w0525 = _m_week(
        week="2026-05-25", data_cutoff=GOLDEN_CUTOFF,
        opening=0, new=1, resolved=0, reopened=0, closing=1, closing_tickets=["A"],
        num=0, den=1, num_tickets=[], den_tickets=["A"],
        pending_tickets=[], overdue=[a_1h],
        per_site={
            "华东站点": _m_site(
                opening=0, new=1, resolved=0, reopened=0, closing=1,
                closing_tickets=["A"], num=0, den=1, num_tickets=[],
                den_tickets=["A"], pending_tickets=[], overdue=[a_1h]),
            "华南站点": _zero_site(),
            "华北站点": _zero_site(),
        })

    if d_replied:
        # ---- week 2026-06-01 with late D REPLY (09:30 <= due 10:00 -> hit) ----
        w0601 = _m_week(
            week="2026-06-01", data_cutoff=LATE_CUTOFF,
            opening=1, new=4, resolved=2, reopened=1, closing=4,
            closing_tickets=["A", "C", "D", "E"],
            num=2, den=3, num_tickets=["B", "D"], den_tickets=["B", "C", "D"],
            pending_tickets=["E"], overdue=[a_169h],
            per_site={
                "华东站点": _m_site(
                    opening=1, new=2, resolved=1, reopened=0, closing=2,
                    closing_tickets=["A", "E"], num=1, den=1,
                    num_tickets=["B"], den_tickets=["B"],
                    pending_tickets=["E"], overdue=[a_169h]),
                "华南站点": _m_site(
                    opening=0, new=1, resolved=0, reopened=0, closing=1,
                    closing_tickets=["D"], num=1, den=1,
                    num_tickets=["D"], den_tickets=["D"],
                    pending_tickets=[], overdue=[]),
                "华北站点": _m_site(
                    opening=0, new=1, resolved=1, reopened=1, closing=1,
                    closing_tickets=["C"], num=0, den=1,
                    num_tickets=[], den_tickets=["C"],
                    pending_tickets=[], overdue=[]),
            })
        # ---- week 2026-06-08 (partial): D replied, only A overdue ----
        w0608 = _m_week(
            week="2026-06-08", data_cutoff=LATE_CUTOFF,
            opening=4, new=1, resolved=0, reopened=0, closing=5,
            closing_tickets=["A", "C", "D", "E", "F"],
            num=0, den=0, num_tickets=[], den_tickets=[],
            pending_tickets=["F"], overdue=[a_169h],
            per_site={
                "华东站点": _m_site(
                    opening=2, new=0, resolved=0, reopened=0, closing=2,
                    closing_tickets=["A", "E"], num=0, den=0,
                    num_tickets=[], den_tickets=[], pending_tickets=[],
                    overdue=[a_169h]),
                "华南站点": _m_site(
                    opening=1, new=1, resolved=0, reopened=0, closing=2,
                    closing_tickets=["D", "F"], num=0, den=0,
                    num_tickets=[], den_tickets=[], pending_tickets=["F"],
                    overdue=[]),
                "华北站点": _m_site(
                    opening=1, new=0, resolved=0, reopened=0, closing=1,
                    closing_tickets=["C"], num=0, den=0,
                    num_tickets=[], den_tickets=[], pending_tickets=[],
                    overdue=[]),
            })
    else:
        # ---- week 2026-06-01 for golden: D unanswered -> miss + overdue ----
        w0601 = _m_week(
            week="2026-06-01", data_cutoff=GOLDEN_CUTOFF,
            opening=1, new=4, resolved=2, reopened=1, closing=4,
            closing_tickets=["A", "C", "D", "E"],
            num=1, den=3, num_tickets=["B"], den_tickets=["B", "C", "D"],
            pending_tickets=["E"], overdue=[a_169h, d_86h],
            per_site={
                "华东站点": _m_site(
                    opening=1, new=2, resolved=1, reopened=0, closing=2,
                    closing_tickets=["A", "E"], num=1, den=1,
                    num_tickets=["B"], den_tickets=["B"],
                    pending_tickets=["E"], overdue=[a_169h]),
                "华南站点": _m_site(
                    opening=0, new=1, resolved=0, reopened=0, closing=1,
                    closing_tickets=["D"], num=0, den=1,
                    num_tickets=[], den_tickets=["D"],
                    pending_tickets=[], overdue=[d_86h]),
                "华北站点": _m_site(
                    opening=0, new=1, resolved=1, reopened=1, closing=1,
                    closing_tickets=["C"], num=0, den=1,
                    num_tickets=[], den_tickets=["C"],
                    pending_tickets=[], overdue=[]),
            })
        # ---- week 2026-06-08 for golden: D still unanswered -> overdue ----
        w0608 = _m_week(
            week="2026-06-08", data_cutoff=GOLDEN_CUTOFF,
            opening=4, new=1, resolved=0, reopened=0, closing=5,
            closing_tickets=["A", "C", "D", "E", "F"],
            num=0, den=0, num_tickets=[], den_tickets=[],
            pending_tickets=["F"], overdue=[a_169h, d_86h],
            per_site={
                "华东站点": _m_site(
                    opening=2, new=0, resolved=0, reopened=0, closing=2,
                    closing_tickets=["A", "E"], num=0, den=0,
                    num_tickets=[], den_tickets=[], pending_tickets=[],
                    overdue=[a_169h]),
                "华南站点": _m_site(
                    opening=1, new=1, resolved=0, reopened=0, closing=2,
                    closing_tickets=["D", "F"], num=0, den=0,
                    num_tickets=[], den_tickets=[], pending_tickets=["F"],
                    overdue=[d_86h]),
                "华北站点": _m_site(
                    opening=1, new=0, resolved=0, reopened=0, closing=1,
                    closing_tickets=["C"], num=0, den=0,
                    num_tickets=[], den_tickets=[], pending_tickets=[],
                    overdue=[]),
            })
    return {"2026-05-25": w0525, "2026-06-01": w0601, "2026-06-08": w0608}


def _manual_golden_weeks() -> dict[str, Any]:
    return _golden_like_weeks(d_replied=False)


def _manual_late_weeks() -> dict[str, Any]:
    return _golden_like_weeks(d_replied=True)


def _manual_pending_weeks() -> dict[str, Any]:
    """Week 2025-12-01: two P2 pending tickets, zero denominator -> 暂无到期样本."""
    pend = ["PEND-01", "PEND-02"]
    w = _m_week(
        week="2025-12-01", data_cutoff=PENDING_CUTOFF,
        opening=0, new=2, resolved=0, reopened=0, closing=2, closing_tickets=pend,
        num=0, den=0, num_tickets=[], den_tickets=[],
        pending_tickets=pend, overdue=[],
        per_site={
            "华东站点": _m_site(
                opening=0, new=2, resolved=0, reopened=0, closing=2,
                closing_tickets=pend, num=0, den=0,
                num_tickets=[], den_tickets=[], pending_tickets=pend, overdue=[]),
            "华南站点": _zero_site(),
            "华北站点": _zero_site(),
        })
    return {"2025-12-01": w}


def _manual_edge_weeks() -> dict[str, Any]:
    """Weeks 2026-09-07 (complete) and 2026-09-14 (partial): boundary samples."""
    portal_od = _od("portal:T-1001", "portal", "T-1001", "P1", "华南站点", "实施二组",
                    "2026-09-08 10:00", "2026-09-08 11:00", 133.0)
    w0907 = _m_week(
        week="2026-09-07", data_cutoff=EDGE_CUTOFF,
        opening=0, new=6, resolved=4, reopened=0, closing=2,
        closing_tickets=["helpdesk:T-1005", "portal:T-1001"],
        num=3, den=5,
        num_tickets=["email:T-1001", "helpdesk:T-1002", "helpdesk:T-1003"],
        den_tickets=["email:T-1001", "helpdesk:T-1002", "helpdesk:T-1003",
                     "helpdesk:T-1004", "portal:T-1001"],
        pending_tickets=["helpdesk:T-1005"], overdue=[portal_od],
        per_site={
            "华东站点": _m_site(
                opening=0, new=3, resolved=3, reopened=0, closing=0,
                closing_tickets=[], num=2, den=3,
                num_tickets=["email:T-1001", "helpdesk:T-1003"],
                den_tickets=["email:T-1001", "helpdesk:T-1003", "helpdesk:T-1004"],
                pending_tickets=[], overdue=[]),
            "华南站点": _m_site(
                opening=0, new=2, resolved=0, reopened=0, closing=2,
                closing_tickets=["helpdesk:T-1005", "portal:T-1001"],
                num=0, den=1, num_tickets=[], den_tickets=["portal:T-1001"],
                pending_tickets=["helpdesk:T-1005"], overdue=[portal_od]),
            "华北站点": _m_site(
                opening=0, new=1, resolved=1, reopened=0, closing=0,
                closing_tickets=[], num=1, den=1,
                num_tickets=["helpdesk:T-1002"], den_tickets=["helpdesk:T-1002"],
                pending_tickets=[], overdue=[]),
        })
    w0914 = _m_week(
        week="2026-09-14", data_cutoff=EDGE_CUTOFF,
        opening=2, new=0, resolved=0, reopened=1, closing=3,
        closing_tickets=["helpdesk:T-1002", "helpdesk:T-1005", "portal:T-1001"],
        num=0, den=0, num_tickets=[], den_tickets=[],
        pending_tickets=[], overdue=[portal_od],
        per_site={
            "华东站点": _zero_site(),
            "华南站点": _m_site(
                opening=2, new=0, resolved=0, reopened=0, closing=2,
                closing_tickets=["helpdesk:T-1005", "portal:T-1001"],
                num=0, den=0, num_tickets=[], den_tickets=[],
                pending_tickets=[], overdue=[portal_od]),
            "华北站点": _m_site(
                opening=0, new=0, resolved=0, reopened=1, closing=1,
                closing_tickets=["helpdesk:T-1002"],
                num=0, den=0, num_tickets=[], den_tickets=[],
                pending_tickets=[], overdue=[]),
        })
    return {"2026-09-07": w0907, "2026-09-14": w0914}


def _manual_pending_only_weeks() -> dict[str, Any]:
    w = _m_week(
        week="2026-06-01", data_cutoff=PENDING_ONLY_CUTOFF,
        opening=0, new=1, resolved=0, reopened=0, closing=1, closing_tickets=["T-7001"],
        num=0, den=0, num_tickets=[], den_tickets=[],
        pending_tickets=["T-7001"], overdue=[],
        per_site={
            "华东站点": _m_site(
                opening=0, new=1, resolved=0, reopened=0, closing=1,
                closing_tickets=["T-7001"], num=0, den=0,
                num_tickets=[], den_tickets=[], pending_tickets=["T-7001"], overdue=[]),
            "华南站点": _zero_site(),
            "华北站点": _zero_site(),
        })
    return {"2026-06-01": w}


def _manual_boundary_weeks() -> dict[str, Any]:
    w0601 = _m_week(
        week="2026-06-01", data_cutoff=BOUNDARY_CUTOFF,
        opening=0, new=1, resolved=0, reopened=0, closing=1, closing_tickets=["T-9101"],
        num=0, den=0, num_tickets=[], den_tickets=[],
        pending_tickets=["T-9101"], overdue=[],
        per_site={
            "华东站点": _m_site(
                opening=0, new=1, resolved=0, reopened=0, closing=1,
                closing_tickets=["T-9101"], num=0, den=0,
                num_tickets=[], den_tickets=[], pending_tickets=["T-9101"], overdue=[]),
            "华南站点": _zero_site(),
            "华北站点": _zero_site(),
        })
    w0608 = _m_week(
        week="2026-06-08", data_cutoff=BOUNDARY_CUTOFF,
        opening=1, new=1, resolved=0, reopened=0, closing=2,
        closing_tickets=["T-9101", "T-9102"],
        num=0, den=0, num_tickets=[], den_tickets=[],
        pending_tickets=["T-9102"], overdue=[],
        per_site={
            "华东站点": _m_site(
                opening=1, new=0, resolved=0, reopened=0, closing=1,
                closing_tickets=["T-9101"], num=0, den=0,
                num_tickets=[], den_tickets=[], pending_tickets=[], overdue=[]),
            "华南站点": _m_site(
                opening=0, new=1, resolved=0, reopened=0, closing=1,
                closing_tickets=["T-9102"], num=0, den=0,
                num_tickets=[], den_tickets=[], pending_tickets=["T-9102"], overdue=[]),
            "华北站点": _zero_site(),
        })
    return {"2026-06-01": w0601, "2026-06-08": w0608}


def _manual_custom_week_weeks() -> dict[str, Any]:
    t9004_od = _od("helpdesk:T-9004", "helpdesk", "T-9004", "P2", "华北站点", "实施二组",
                   "2026-09-13 23:30", "2026-09-14 03:30", 5.5)
    w0907 = _m_week(
        week="2026-09-07", data_cutoff=CUSTOM_CUTOFF,
        opening=0, new=5, resolved=4, reopened=1, closing=2,
        closing_tickets=["helpdesk:T-9001", "helpdesk:T-9004"],
        num=3, den=4,
        num_tickets=["email:T-9001", "helpdesk:T-9001", "helpdesk:T-9002"],
        den_tickets=["email:T-9001", "helpdesk:T-9001", "helpdesk:T-9002", "helpdesk:T-9003"],
        pending_tickets=["helpdesk:T-9004"], overdue=[],
        per_site={
            "华东站点": _m_site(
                opening=0, new=2, resolved=2, reopened=1, closing=1,
                closing_tickets=["helpdesk:T-9001"], num=2, den=2,
                num_tickets=["email:T-9001", "helpdesk:T-9001"],
                den_tickets=["email:T-9001", "helpdesk:T-9001"],
                pending_tickets=[], overdue=[]),
            "华南站点": _m_site(
                opening=0, new=2, resolved=2, reopened=0, closing=0,
                closing_tickets=[], num=1, den=2,
                num_tickets=["helpdesk:T-9002"],
                den_tickets=["helpdesk:T-9002", "helpdesk:T-9003"],
                pending_tickets=[], overdue=[]),
            "华北站点": _m_site(
                opening=0, new=1, resolved=0, reopened=0, closing=1,
                closing_tickets=["helpdesk:T-9004"], num=0, den=0,
                num_tickets=[], den_tickets=[], pending_tickets=["helpdesk:T-9004"],
                overdue=[]),
        })
    w0914 = _m_week(
        week="2026-09-14", data_cutoff=CUSTOM_CUTOFF,
        opening=2, new=0, resolved=0, reopened=1, closing=3,
        closing_tickets=["email:T-9001", "helpdesk:T-9001", "helpdesk:T-9004"],
        num=0, den=0, num_tickets=[], den_tickets=[],
        pending_tickets=[], overdue=[t9004_od],
        per_site={
            "华东站点": _m_site(
                opening=1, new=0, resolved=0, reopened=1, closing=2,
                closing_tickets=["email:T-9001", "helpdesk:T-9001"],
                num=0, den=0, num_tickets=[], den_tickets=[],
                pending_tickets=[], overdue=[]),
            "华南站点": _zero_site(),
            "华北站点": _m_site(
                opening=1, new=0, resolved=0, reopened=0, closing=1,
                closing_tickets=["helpdesk:T-9004"],
                num=0, den=0, num_tickets=[], den_tickets=[],
                pending_tickets=[], overdue=[t9004_od]),
        })
    return {"2026-09-07": w0907, "2026-09-14": w0914}

# ---------------------------------------------------------------------------
# File-level helpers used by manifest / expected
# ---------------------------------------------------------------------------

def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _sample_counts(events: Sequence[ParsedEvent]) -> dict[str, Any]:
    """Count boundary samples directly from parsed rows (shared by all fixtures)."""
    by_ticket: dict[tuple[str, str], list[ParsedEvent]] = {}
    by_id: dict[str, set[str]] = {}
    for ev in events:
        by_ticket.setdefault(ev.ticket_key, []).append(ev)
        by_id.setdefault(ev.ticket_id, set()).add(ev.source)
    for rows in by_ticket.values():
        rows.sort(key=lambda e: (e.occurred_utc, e.event_id))
    cross_ids = sorted(tid for tid, srcs in by_id.items() if len(srcs) > 1)
    cross_keys = sum(len(by_id[tid]) for tid in cross_ids)
    reopen_cross: list[str] = []
    p2_exact: list[str] = []
    p2_over: list[str] = []
    p2_sunday: list[str] = []
    for (source, tid), rows in sorted(by_ticket.items()):
        create = rows[0]
        if create.event_type != "CREATE":
            continue
        if any(e.event_type == "REOPEN"
               and beijing_week_of(e.occurred_bj) > beijing_week_of(create.occurred_bj)
               for e in rows):
            reopen_cross.append(tid)
        replies = [e for e in rows if e.event_type == "REPLY"]
        if create.priority == "P2" and replies:
            latency = int((replies[0].occurred_utc - create.occurred_utc).total_seconds())
            if latency == TARGET_SECONDS["P2"]:
                p2_exact.append(tid)
            elif latency == TARGET_SECONDS["P2"] + 1:
                p2_over.append(tid)
        if create.priority == "P2":
            cs = create.occurred_bj
            week = beijing_week_of(cs)
            we_utc = week_end_dt(week).astimezone(UTC)
            first_reply = min((e.occurred_utc for e in replies if e.occurred_utc < we_utc), default=None)
            if cs.weekday() == 6 and cs.hour >= 21 and first_reply is None:
                p2_sunday.append(tid)
    return {
        "cross_source_same_ticket_id": {
            "ticket_id_count": len(cross_ids),
            "ticket_key_count": cross_keys,
            "ticket_ids": cross_ids,
        },
        "cross_week_reopen": {"count": len(reopen_cross), "ticket_ids": sorted(reopen_cross)},
        "p2_exactly_4h_first_reply": {"count": len(p2_exact), "ticket_ids": sorted(p2_exact)},
        "p2_over_by_1s_first_reply": {"count": len(p2_over), "ticket_ids": sorted(p2_over)},
        "p2_sunday_night_unanswered_pending": {"count": len(p2_sunday), "ticket_ids": sorted(p2_sunday)},
    }


def _event_sig(e: ParsedEvent) -> tuple[Any, ...]:
    """Full-content identity of one event (used to prove golden/late rows are unchanged in big)."""
    return (e.source, e.event_id, e.ticket_id, e.site, e.team, e.priority,
            e.event_type, e.occurred_utc, e.ingested_utc)


def _golden_late_info(name: str, parsed: Sequence[ParsedEvent]) -> dict[str, Any]:
    """Describe how the golden / late rows are contained in a fixture (verified on parsed rows)."""
    import_fixture = {e.event_id: e for e in parsed}
    golden_events = build_golden_events()
    late_events = build_late_events()
    g_parsed, _ = parse_csv_text(render_csv(golden_events))
    l_parsed, _ = parse_csv_text(render_csv(late_events))
    g_sigs = [_event_sig(e) for e in g_parsed]
    l_sigs = [_event_sig(e) for e in l_parsed]
    have = {_event_sig(e) for e in parsed}
    g_present = [s for s in g_sigs if s in have]
    l_present = [s for s in l_sigs if s in have]
    g_complete = len(g_present) == len(g_sigs)
    l_complete = len(l_present) == len(l_sigs)
    info: dict[str, Any] = {
        "golden_event_ids": [e.event_id for e in g_parsed],
        "late_event_ids": [e.event_id for e in l_parsed],
        "golden_rows": len(g_sigs),
        "late_rows": len(l_sigs),
        "golden_rows_present_identical": len(g_present),
        "late_rows_present_identical": len(l_present),
        "match_rule": "整行内容完全一致：source/event_id/ticket_id/site/team/priority/event_type/occurred_at(UTC 瞬时)/ingested_at(UTC 瞬时)",
    }
    if name == "golden":
        info.update({"golden_included": True, "late_included": False, "requires_golden": False,
                     "note": "golden 含 A–F 全部 11 行；D 在 golden 中只有 CREATE（无 REPLY），迟到回复在 fixtures/late 中单独提供。"})
    elif name == "late":
        info.update({"golden_included": False, "late_included": True, "requires_golden": True,
                     "note": "late 只有 1 行：D 的 REPLY（EVT-HELPDESK-D-02，occurred 2026-06-04 09:30 +08:00，ingested 2026-06-12 10:00 +08:00 迟到）。单独导入会因 D 首事件是 REPLY 而失败；必须先导入 golden 再导入 late。"})
    elif name == "big":
        ok = g_complete and l_complete
        info.update({"golden_included": True, "late_included": True, "requires_golden": False,
                     "golden_rows_identical": g_complete, "late_rows_identical": l_complete,
                     "note": "big 自包含 golden 的 11 行与 late 的 1 行（source/event_id/ticket_id/occurred_at/ingested_at 及全部属性逐字段一致）；另外按 (source,ticket_id) 唯一计数，随机工单使用 T-00001..T-10440，与 A–F 不重叠；BIG-BND-01 为额外手工边界单。顺序导入 golden/late/big 时，重复事件按相同 (source,event_id) 且内容一致跳过（skip），不会重复计数。"})
    else:
        info.update({"golden_included": False, "late_included": False, "requires_golden": False,
                     "note": "本夹具不含 golden/late 的 A–F 工单。"})
    _chk(name != "big" or (g_complete and l_complete), "big must contain golden + late rows unchanged")
    return info


# ---------------------------------------------------------------------------
# Expected documents per fixture (hand answers for clean fixtures)
# ---------------------------------------------------------------------------

def _ticket_conclusions_golden(*, d_replied: bool) -> dict[str, str]:
    if d_replied:
        d_text = ("06-01 新增；late 补录 REPLY occurred 06-04 09:30 <= due 10:00 → 达标（首响 30 分钟）；"
                  "不进入超时未响应清单；06-01 期末仍 OPEN（含在期末 4 张 A,C,D,E 中）。")
    else:
        d_text = ("06-01 新增；golden 无 REPLY；P1 due 06-04 10:00 <= period_end 06-08 00:00 → 计入首响分母且未达标；"
                  "期末 OPEN 且无回复 → 06-01 与 06-08 周超时未响应（06-08 00:00 - 06-04 10:00 = 86h）。")
    return {
        "A": ("05-25 新增（05-31 22:00，周日）；无 REPLY；P1 due 05-31 23:00。05-31 周（complete，period_end 06-01 00:00）："
              "计入首响分母 1、分子 0（0.00%），due 已到且无回复 → 超时未响应 [A]，超时 1h = 06-01 00:00 - 05-31 23:00（按 period_end 计，不按全周）；"
              "非待定。06-01 与 06-08 周 A 为期初结转的开放工单，仍无回复 → 超时 169h（06-08 00:00 - 05-31 23:00），但不再计入首响分母（只统计本周新建）。"),
        "B": ("06-01 新增（06-01 00:00）；REPLY 01:00 = due 01:00 → 达标（相等算达标）；RESOLVE 02:00 → 已解决，期末关闭；"
              "不进超时清单；06-01 期末 4 张开放工单不含 B。"),
        "C": ("06-01 新增（06-02 10:00，周二）；REPLY 11:01 > due 11:00 → 未达标（仍计入首响分母，已回复故不进超时未响应清单）；"
              "RESOLVE 06-02 12:00（解决 1）；REOPEN 06-03 09:00（重开 1）→ 期末 OPEN；重开不重置首响（首响仍为 06-02 11:01）。"),
        "D": d_text,
        "E": ("06-01 新增（06-07 周日 23:30）；P2，due = 06-08 03:30 > period_end 06-08 00:00；无 REPLY → 待定 1；"
              "不计入首响分母（未到期）、不进超时清单；期末 OPEN，含在期末 4 张中；06-08 周作为期初结转。"),
        "F": ("06-08 周新增（06-08 00:00 创建，恰为 cutoff 与 06-08 周起点）；P1，due 06-08 01:00 > period_end 06-08 00:00；无 REPLY → 待定 1；"
              "不计首响分母、不进超时清单、不计入 06-01 周（occurred 不早于 06-01 周末 06-08 00:00）。"),
    }


def _expected_golden() -> dict[str, Any]:
    """Plan section 5 A–F answers: week 2026-06-01 is the showcase week."""
    weeks = _manual_golden_weeks()
    notes = [
        "人工手算依据（仅按计划 §4.1/§4.2/§5 与验收指令公式推导；未调用 src/load.py、src/timeutil.py、sql/views 等被测聚合逻辑，也不 import 它们）。",
        "周界：北京时间周一 00:00 至下周一 00:00，左闭右开。事件归周只看 occurred_at（转北京时间一次）；ingested_at 只表示入库时刻。",
        "物化周：data_cutoff = MAX(occurred_at) = 2026-06-08T00:00:00+08:00（F 的 CREATE）；最早事件周 2026-05-25 .. cutoff 所在周 2026-06-08，共 3 周：05-25 完整、06-01 完整、06-08 部分（period_end = cutoff = 06-08 00:00）。",
        "05-25 周（period_end 06-01 00:00）：期初 0；新增 A(1)；解决 0；重开 0；期末 1 [A]（0+1-0+0=1）。A P1 due 05-31 23:00 <= 06-01 00:00 且无 REPLY：首响分母 1、分子 0 → 0.00%，待定 0，超时未响应 [A]（超时 1h = 06-01 00:00 - 05-31 23:00）。",
        "06-01 周（period_end 06-08 00:00）：期初 A(1)；新增 B(06-01 00:00)、C(06-02 10:00)、D(06-04 09:00)、E(06-07 23:30) 共 4；解决 B(06-01 02:00)、C(06-02 12:00) 共 2；重开 C(06-03 09:00) 共 1；期末 A、C、D、E 共 4（1+4-2+1=4）。",
        "06-01 首响：B reply 01:00 = due 01:00 → 达标；C reply 11:01 > due 11:00 → 未达标；D 无 reply 且 P1 due 06-04 10:00 <= 06-08 00:00 → 计入分母、未达标；E P2 due 06-08 03:30 > 06-08 00:00 → 未到期、无回复 → 待定，不计分母。分母 3（B,C,D）、分子 1（B）→ 1/3 = 33.33%。待定 1（E）。",
        "06-01 超时未响应：期末 OPEN 且无 REPLY 且 due <= 06-08 00:00 → A（06-08 00:00 - 05-31 23:00 = 169h）、D（06-08 00:00 - 06-04 10:00 = 86h）；排序 P1 同优先级按超时小时降序 [A, D]。C 有 REPLY 即使超 SLA 也不进清单；E 未到期不进清单。",
        "06-08 周（部分，period_end = 06-08 00:00）：期初 4（A,C,D,E）；新增 F(1，06-08 00:00)；解决 0；重开 0；期末 5（A,C,D,E,F）（4+1-0+0=5）。首响分母 0 → 暂无到期样本（不得显示 100%）；待定 1（F，P1 due 06-08 01:00 > period_end 06-08 00:00 且无回复）；超时未响应 [A(169h), D(86h)]。",
        "另注：2026-05-25 周只有 A 新建；2026-06-08 周只有 F 新建。",
        "逐站点：05-25 仅华东（A）；06-01 华东 期初1 新增2(B,E) 解决1(B) 重开0 期末2(A,E) 首响 1/1=100% 待定1(E) 超时[A]；华南 期初0 新增1(D) 解决0 重开0 期末1(D) 首响 0/1=0.00% 超时[D]；华北 期初0 新增1(C) 解决1 重开1 期末1(C) 首响 0/1=0.00% 超时[]。06-08 华东 期初2(A,E) 新增0 期末2(A,E) 超时[A]；华南 期初1(D) 新增1(F) 期末2(D,F) 待定1(F) 超时[D]；华北 期初1(C) 期末1(C)。",
        "导入提示：golden 单独即可导入并通过 M02–M06（06-01 周达标 1/3=33.33%、待定 1、超时 [A,D]）；D 的迟到回复在 fixtures/late 中，补录后 06-01 周变为 2/3=66.67%、超时仅 [A]。",
    ]
    extra = {
        "weekly_notes": {
            "2026-05-25": "只有 A 新建（05-31 22:00，周日）；完整周；首响 0/1=0.00%；超时未响应 [A]（1h）；期末 1。",
            "2026-06-01": "计划 §5 展示周：新增 4、期初 1、解决 2、重开 1、期末 4（A,C,D,E）；首响 1/3=33.33%；待定 1（E）；超时 [A,D]。",
            "2026-06-08": "部分周（period_end 06-08 00:00）：只有 F 新建；首响 0/0 暂无到期样本；待定 1（F）；超时 [A,D]；期末 5。",
        },
        "ticket_conclusions": _ticket_conclusions_golden(d_replied=False),
    }
    return _expected_doc(
        "golden",
        title="Golden 周 2026-06-01（计划 §5 的 A–F）",
        source_file="events.csv",
        applies_to=["golden"],
        data_cutoff=GOLDEN_CUTOFF,
        materialized_weeks=GOLDEN_WEEKS,
        weeks=weeks,
        label_style="ticket_id",
        notes=notes,
        extra=extra,
    )


def _expected_late() -> dict[str, Any]:
    """Late D reply applied on top of golden: 06-01 becomes 2/3 = 66.67%."""
    weeks = _manual_late_weeks()
    notes = [
        "人工手算依据（独立推导，未调用被测聚合逻辑）。",
        "late 只有 1 行：D 的 REPLY（EVT-HELPDESK-D-02，occurred 06-04 09:30 +08:00，ingested 06-12 10:00 +08:00 迟到入库）。必须先导入 golden；导入 golden+late 后的完整数据集与 golden 相比只有这一条新事件。",
        "归周：按 occurred_at 06-04 09:30 归 06-01 周（不是按 ingested_at 06-12 归 06-08 周）；data_cutoff 仍为 MAX(occurred_at) = 06-08 00:00（F 的 CREATE），物化周仍为 05-25、06-01、06-08。",
        "06-01 首响：D 首响 06-04 09:30，due 06-04 10:00 → 09:30 <= 10:00 达标（首响 30 分钟）；分母仍为 B、C、D 三张；分子 B、D 两张 → 2/3 = 66.67%。",
        "06-01 超时未响应：D 已有 REPLY → 不进超时清单；C 有 REPLY 不进；E 未到期不进 → 仅 [A]（169h）。",
        "06-01 守恒不变：期初 1(A) + 新增 4(B,C,D,E) - 解决 2(B,C) + 重开 1(C) = 期末 4(A,C,D,E)；解决 2、重开 1、待定 1(E) 均不变。",
        "06-08 周（部分，period_end 06-08 00:00）：期初 4(A,C,D,E)；新增 F(1)；解决 0；重开 0；期末 5(A,C,D,E,F)；首响分母 0 → 暂无到期样本；待定 1(F)；超时未响应仅 [A(169h)]（D 已回复，从清单移除）。",
        "逐站点变化只在 06-01 华南：D 达标 → 华南 06-01 首响 1/1=100%（原 golden 0/1=0.00%），超时未响应 []（原 [D]）；06-08 华南 超时 []（原 [D]）；华东、华北不变。",
        "05-25 周与 golden 完全一致。",
    ]
    extra = {
        "import_order": ["golden", "late"],
        "delta_vs_golden": {
            "added_event": {"source": "helpdesk", "event_id": "EVT-HELPDESK-D-02", "ticket_id": "D", "event_type": "REPLY", "occurred_at": "2026-06-04T09:30:00+08:00", "ingested_at": "2026-06-12T10:00:00+08:00"},
            "week_2026_06_01": {"first_response": "1/3=33.33% -> 2/3=66.67%", "overdue_unanswered": "[A,D] -> [A]", "closing_open": "4 (unchanged)", "resolved": "2 (unchanged)", "reopened": "1 (unchanged)", "pending": "1 (unchanged)"},
            "week_2026_06_08": {"overdue_unanswered": "[A,D] -> [A]", "other_fields": "unchanged"},
            "site_2026_06_01_华南站点": {"first_response": "0/1=0.00% -> 1/1=100%", "overdue_unanswered": "[D] -> []"},
        },
        "ticket_conclusions": _ticket_conclusions_golden(d_replied=True),
    }
    return _expected_doc(
        "late",
        title="Late 补录：D 的迟到 REPLY（导入 golden 之后生效）",
        source_file="events.csv",
        applies_to=["late"],
        data_cutoff=LATE_CUTOFF,
        materialized_weeks=GOLDEN_WEEKS,
        weeks=weeks,
        label_style="ticket_id",
        notes=notes,
        extra=extra,
    )


def _expected_pending() -> dict[str, Any]:
    """Week 2025-12-01: 2 P2 pending tickets; denominator 0 -> 暂无到期样本."""
    weeks = _manual_pending_weeks()
    notes = [
        "人工手算依据（独立推导，未调用被测聚合逻辑）。",
        "事件：PEND-01 CREATE 2025-12-07(周日) 23:00:00 +08:00，P2，due = 12-08 03:00:00；PEND-02 CREATE 2025-12-07 23:30:00 +08:00，P2，due = 12-08 03:30:00；二者均无 REPLY；site=华东站点、team=实施一组、source=helpdesk。",
        "data_cutoff = MAX(occurred_at) = 2025-12-07T23:30:00+08:00；最早事件周 = 2025-12-01；物化周只有 2025-12-01（部分周，period_end = cutoff = 2025-12-07 23:30）。",
        "2025-12-01 周：期初 0；新增 2（PEND-01 23:00、PEND-02 23:30，均在 [12-01 00:00, 12-08 00:00) 内）；解决 0；重开 0；期末 2（0+2-0+0=2），两张均 OPEN。",
        "首响：分母 = 本周新建 ∧ (已回复 OR due <= period_end)。两张均无回复；PEND-01 due 12-08 03:00 > period_end 12-07 23:30；PEND-02 due 12-08 03:30 > 12-07 23:30（即使按自然周末 12-08 00:00 也未到期）→ 分母 0、分子 0 → rate_percent 为 null，显示“暂无到期样本”（不得显示 100% 或 0%）。",
        "待定：两张均 本周新建 ∧ 无 REPLY ∧ due > period_end → 待定 2（清单 [PEND-01, PEND-02]）。",
        "超时未响应：要求 due <= period_end；两张均未到期 → 0，清单为空 []。",
        "逐站点：仅华东站点（2 张均华东/一组）：期初 0 新增 2 解决 0 重开 0 期末 2 [PEND-01, PEND-02] 首响 0/0 暂无到期样本 待定 2 超时 []；华南站点、华北站点全 0（首响 0/0 暂无到期样本）。",
        "另注：周 2025-12-08 无任何事件（空周），且不早于也可晚于 cutoff 所在周；物化范围只到 2025-12-01 周，因此周 2025-12-08 不物化、无数据（查询空周态：全 0，首响显示暂无到期样本）。",
    ]
    empty_week = {
        "week": PENDING_EMPTY_WEEK,
        "week_start": "2025-12-08T00:00:00+08:00",
        "week_end": "2025-12-15T00:00:00+08:00",
        "has_events": False,
        "materialized": False,
        "reason": "2025-12-08 周没有任何事件，且晚于 data_cutoff（2025-12-07 23:30）所在周；物化周 = 最早事件周..cutoff 所在周，故该周不物化（无数据/空周）。",
        "expected_display_if_rendered_as_empty_week": {
            "opening_open": 0, "new_tickets": 0, "resolved": 0, "reopened": 0, "closing_open": 0,
            "first_response": "暂无到期样本", "pending": 0, "overdue_unanswered_count": 0,
        },
    }
    extra = {"empty_week": empty_week}
    return _expected_doc(
        "pending",
        title="Pending 待定周 2025-12-01（分母 0 → 暂无到期样本）",
        source_file="events.csv",
        applies_to=["pending"],
        data_cutoff=PENDING_CUTOFF,
        materialized_weeks=[PENDING_WEEK],
        weeks=weeks,
        label_style="ticket_id",
        notes=notes,
        extra=extra,
    )

def _expected_edge() -> dict[str, Any]:
    """Weeks 2026-09-07 and 2026-09-14: the five required boundary scenarios."""
    weeks = _manual_edge_weeks()
    notes = [
        "人工手算依据（独立推导，未调用被测聚合逻辑）。所有 occurred_at 先转成绝对时刻，再转北京时间一次归周；绝不二次换算。",
        "事件（15 行）：",
        "  email/T-1001   华东/一组/P1：CREATE 09-08T01:00:00+00:00 (= 北京 09-08 09:00)，REPLY 09-08T01:20+00:00 (= 09:20)，RESOLVE 09-08T01:40+00:00 (= 09:40)。",
        "  portal/T-1001  华南/二组/P1：CREATE 09-08 10:00+08:00，无 REPLY，期末仍 OPEN。",
        "  helpdesk/T-1002 华北/三组/P1：CREATE 2026-09-06T16:30:00Z (= 北京 09-07 00:30)，REPLY 09-07 01:00+08:00，RESOLVE 09-10 10:00+08:00，REOPEN 2026-09-13T16:00:00Z (= 北京 09-14 00:00)。",
        "  helpdesk/T-1003 华东/一组/P2：CREATE 09-08 09:00+08:00，REPLY 09-08 13:00+08:00 (= due)，RESOLVE 09-08 14:00+08:00。",
        "  helpdesk/T-1004 华东/一组/P2：CREATE 2026-09-07T20:00:00-05:00 (= 北京 09-08 09:00)，REPLY 2026-09-08T00:00:01-05:00 (= 北京 09-08 13:00:01 = due + 1s)，RESOLVE 2026-09-13T23:59:59+08:00（09-07 周最后一秒），ingested 2026-09-14T00:00:25+08:00（跨周边界入库）。",
        "  helpdesk/T-1005 华南/二组/P2：CREATE 09-13(周日) 23:30+08:00，无 REPLY，仍 OPEN。",
        "data_cutoff = MAX(occurred_at) = 2026-09-14T00:00:00+08:00（T-1002 的 REOPEN，2026-09-13T16:00:00Z）；物化周 = 2026-09-07（完整，period_end 09-14 00:00）与 2026-09-14（部分，period_end = cutoff = 09-14 00:00）；没有第三周（无事件 >= 09-21 00:00，也无事件早于 09-07 00:00 +08:00：最早为 T-1002 CREATE 09-07 00:30 +08:00）。",
        "09-07 周：期初 0；新增 6（email/T-1001、portal/T-1001、T-1002、T-1003、T-1004、T-1005）；解决 4（email/T-1001、T-1002、T-1003、T-1004）；重开 0（T-1002 的 REOPEN 恰在 09-14 00:00，属 09-14 周，左闭右开）；期末 2（helpdesk/T-1005、portal/T-1001；0+6-4+0=2）。",
        "09-07 首响分母：email/T-1001（回复 09:20 <= due 10:00 → 达标）；portal/T-1001（无回复，P1 due 11:00 <= 09-14 00:00 → 进分母、未达标）；T-1002（回复 01:00 <= due 01:30 → 达标）；T-1003（回复 13:00 = due 13:00 → 达标）；T-1004（回复 13:00:01 > due 13:00 → 进分母、未达标）；T-1005（无回复，due 09-14 03:30 > period_end 09-14 00:00 → 未到期 → 不进分母）。分母 5、分子 3 → 3/5 = 60.00%。",
        "09-07 待定：T-1005（本周新建、无 REPLY、due 09-14 03:30 > period_end 09-14 00:00）→ 1。",
        "09-07 超时未响应：期末 OPEN 且无 REPLY 且 due <= 09-14 00:00 → 仅 portal/T-1001（P1，华南站点，实施二组，created 09-08 10:00，due 09-08 11:00，超时 133h = 09-14 00:00 - 09-08 11:00）。T-1005 未到期不进；T-1004 已回复不进。",
        "09-14 周：期初 2（helpdesk/T-1005、portal/T-1001：09-14 00:00 前 T-1002 已于 09-10 10:00 解决、不在期初开放）；新增 0（无 CREATE）；解决 0；重开 1（helpdesk/T-1002 于 09-14 00:00 REOPEN）；期末 3（helpdesk/T-1002、helpdesk/T-1005、portal/T-1001；2+0-0+1=3）。",
        "09-14 首响：无新增 → 分母 0 → 暂无到期样本；待定 0；超时未响应 [portal/T-1001]（133h，仍 OPEN、无回复、due 已到）；T-1002 已有首响 09-07 01:00（重开不重置）且已回复 → 不进首响分母、不进待定、不进超时清单。",
        "逐站点守恒：09-07 华东 0+3-3+0=0；华南 0+2-0+0=2；华北 0+1-1+0=0。09-14 华东 0+0-0+0=0；华南 2+0-0+0=2；华北 0+0-0+1=1。",
        "关于 09-14 单张 T-1002 口径：若只看 T-1002 一张，09-14 周为期初 0 + 新增 0 - 解决 0 + 重开 1 = 期末 1（它在 09-14 00:00 前状态为 RESOLVED，不计期初；REOPEN 后 OPEN）。全量数据 09-14 周还包含 09-14 00:00 前已 OPEN 的 T-1005、portal/T-1001 两张期初，故全量守恒为 2+0-0+1=3；两种口径并不矛盾，见 scenario_checks.b_cross_week_reopen。",
    ]
    extra = {
        "week_notes": {
            "2026-09-07": "完整周：期初 0、新增 6、解决 4、重开 0、期末 2；首响 3/5=60.00%；待定 1（T-1005）；超时未响应 [portal:T-1001]（133h）。",
            "2026-09-14": "部分周（period_end = cutoff = 09-14 00:00）：期初 2、新增 0、解决 0、重开 1、期末 3；首响 0/0 暂无到期样本；待定 0；超时未响应 [portal:T-1001]（133h）。",
        },
        "ticket_conclusions": {
            "email:T-1001": "跨来源同号之一（与 portal:T-1001 相互独立）：华东/一组/P1；CREATE 09-08 09:00，REPLY 09:20 <= due 10:00 → 达标；RESOLVE 09:40 → 09-07 周期末关闭，不进 09-14 周。",
            "portal:T-1001": "跨来源同号之二（与 email:T-1001 相互独立）：华南/二组/P1；CREATE 09-08 10:00，无 REPLY；due 11:00 <= 09-14 00:00 → 首响分母未达标；期末 OPEN → 09-07 周与 09-14 周均超时未响应，超时 133h（09-14 00:00 - 09-08 11:00）；未与 email:T-1001 合并（不同 source → 两个 ticket key）。",
            "helpdesk:T-1002": "跨周重开：华北/三组/P1；CREATE 2026-09-06T16:30:00Z = 北京 09-07 00:30（属 09-07 周）；REPLY 09-07 01:00 <= due 01:30 → 达标；RESOLVE 09-10 10:00；REOPEN 2026-09-13T16:00:00Z = 北京 09-14 00:00（恰为 09-14 周起点，属 09-14 周，是 data_cutoff）。09-14 周：非新增（不计 09-14 新增）、已回复（首响仍为 09-07 01:00，重开不重置；不计 09-14 首响分母/待定）、不进超时未响应清单；重开 1；期末 OPEN。单张守恒 0+0-0+1=1；全量 09-14 守恒 2+0-0+1=3。",
            "helpdesk:T-1003": "P2 恰好 4 小时：华东/一组/P2；CREATE 09-08 09:00，REPLY 13:00 = due 13:00 → 达标（<= 即达标）；RESOLVE 14:00 → 09-07 周期末关闭。",
            "helpdesk:T-1004": "P2 超 1 秒：华东/一组/P2；CREATE 2026-09-07T20:00:00-05:00 = 北京 09-08 09:00，REPLY 2026-09-08T00:00:01-05:00 = 北京 09-08 13:00:01 = due 13:00:00 + 1s → 未达标（进分母、不进分子；已回复故不进超时清单）；RESOLVE 09-13 23:59:59+08:00 属 09-07 周最后一秒；ingested 09-14 00:00:25 跨周边界，但归周按 occurred_at → 仍计 09-07 周解决 1、09-14 周无该票任何事件。",
            "helpdesk:T-1005": "未回复且尚未到期：华南/二组/P2；CREATE 09-13(周日) 23:30，due 09-14 03:30 > period_end 09-14 00:00；无 REPLY → 09-07 周待定 1（不计分母、不进超时清单）；09-14 周期初仍 OPEN，但不是 09-14 新增 → 不计 09-14 待定、不计 09-14 首响分母；due 03:30 > 09-14 period_end 00:00 → 也不进 09-14 超时清单。",
        },
        "scenario_checks": {
            "a_cross_source_same_id": {
                "ticket_id": "T-1001",
                "ticket_keys": ["email:T-1001", "portal:T-1001"],
                "independent": True,
                "email:T-1001": {"site": "华东站点", "team": "实施一组", "priority": "P1", "verdict": "09-07 周新增、达标（09:20 <= 10:00）、09:40 解决；09-07 周期末关闭"},
                "portal:T-1001": {"site": "华南站点", "team": "实施二组", "priority": "P1", "verdict": "09-07 周新增、无回复、未达标；09-07 与 09-14 周期末 OPEN → 超时未响应（133h）"},
                "why_not_merged": "工单唯一键是 (source, ticket_id)：email:T-1001 与 portal:T-1001 是两张不同工单，各自有独立属性（站点/团队不同）、独立状态机、独立首响与守恒。若错误地只按 ticket_id 合并，会把 09-07 周新增算成 5、期末变成 3、超时清单漏掉 portal:T-1001、首响分子分母错误。",
            },
            "b_cross_week_reopen": {
                "ticket": "helpdesk:T-1002",
                "create_week": "2026-09-07",
                "reopen_week": "2026-09-14",
                "single_ticket_conservation_2026_09_14": "期初 0 + 新增 0 - 解决 0 + 重开 1 = 期末 1",
                "full_dataset_conservation_2026_09_14": "期初 2 + 新增 0 - 解决 0 + 重开 1 = 期末 3",
                "first_response_not_reset": "首响仍为 2026-09-07 01:00（09-07 周 REPLY）；09-14 周不是新增，故不进 09-14 首响分母；已回复，故不进 09-14 待定或超时未响应清单。",
                "explanation": "09-14 00:00 前 T-1002 状态为 RESOLVED（09-10 10:00 解决），故不计 09-14 期初开放；REOPEN 发生在 09-14 00:00（= cutoff），归 09-14 周，计重开 1、期末 OPEN。仅看 T-1002 单张时守恒为 0+0-0+1=1；全量 09-14 周另有期初开放 T-1005 与 portal:T-1001 两张，故全量期末 3。",
            },
            "c_p2_boundary": {
                "exact_4h_hit": {"ticket": "helpdesk:T-1003", "created": "2026-09-08 09:00:00 +08:00", "due": "2026-09-08 13:00:00 +08:00", "first_reply": "2026-09-08 13:00:00 +08:00", "latency_seconds": 14400, "verdict": "达标（首响 <= due，相等算达标）"},
                "over_by_1s_miss": {"ticket": "helpdesk:T-1004", "created": "2026-09-08 09:00:00 +08:00 (2026-09-07T20:00:00-05:00)", "due": "2026-09-08 13:00:00 +08:00", "first_reply": "2026-09-08 13:00:01 +08:00 (2026-09-08T00:00:01-05:00)", "latency_seconds": 14401, "verdict": "未达标（超 1 秒）；仍进首响分母，不进超时未响应清单（已回复）"},
                "week_totals": "09-07 周 P2 边界样本 2 张：1 张达标（T-1003）、1 张分母未达标（T-1004）；两者均不在 09-14 周。",
            },
            "d_pending_not_due": {
                "ticket": "helpdesk:T-1005",
                "created": "2026-09-13 23:30:00 +08:00 (Sunday)",
                "priority": "P2",
                "due": "2026-09-14 03:30:00 +08:00",
                "period_end_2026_09_07": "2026-09-14 00:00:00 +08:00",
                "verdict": "due 03:30 > period_end 00:00 且无 REPLY → 09-07 周待定 1；不计首响分母、不进超时清单。09-14 周不是新增 → 不计待定/分母（若到 09-14 period_end=00:00 仍未到期）。",
            },
            "e_timezone_week_boundary": {
                "rule": "occurred_at 带任意显式偏移（+08:00 / Z / +00:00 / -05:00），解析为绝对时刻后只转一次北京时间再归周；ingested_at 不参与归周。",
                "rows": [
                    {"event_id": "EVT-HELPDESK-T-1002-01", "occurred_at": "2026-09-06T16:30:00Z", "beijing": "2026-09-07 00:30:00 +08:00", "week": "2026-09-07", "role": "Z 偏移：周日 UTC 16:30 = 北京周一 00:30，属 09-07 周（最早事件；不是 09-06 周）"},
                    {"event_id": "EVT-EMAIL-T-1001-01", "occurred_at": "2026-09-08T01:00:00+00:00", "beijing": "2026-09-08 09:00:00 +08:00", "week": "2026-09-07", "role": "+00:00 偏移 = 北京 +8h"},
                    {"event_id": "EVT-HELPDESK-T-1004-01", "occurred_at": "2026-09-07T20:00:00-05:00", "beijing": "2026-09-08 09:00:00 +08:00", "week": "2026-09-07", "role": "-05:00 偏移 = 北京 +13h"},
                    {"event_id": "EVT-HELPDESK-T-1004-02", "occurred_at": "2026-09-08T00:00:01-05:00", "beijing": "2026-09-08 13:00:01 +08:00", "week": "2026-09-07", "role": "-05:00 偏移：P2 首响 = due 13:00:00 + 1s"},
                    {"event_id": "EVT-HELPDESK-T-1004-03", "occurred_at": "2026-09-13T23:59:59+08:00", "beijing": "2026-09-13 23:59:59 +08:00", "week": "2026-09-07", "role": "09-07 周最后一秒；ingested 09-14 00:00:25 跨周，但归周按 occurred_at → 仍属 09-07 周解决"},
                    {"event_id": "EVT-HELPDESK-T-1002-04", "occurred_at": "2026-09-13T16:00:00Z", "beijing": "2026-09-14 00:00:00 +08:00", "week": "2026-09-14", "role": "Z 偏移：= 北京周一 00:00，09-07 周左闭右开不包含，属 09-14 周（且为 data_cutoff）"},
                ],
                "boundary_summary": "09-07 周 = [2026-09-07 00:00:00 +08:00, 2026-09-14 00:00:00 +08:00)；09-14 周 = [2026-09-14 00:00:00 +08:00, 2026-09-21 00:00:00 +08:00)。2026-09-13T16:00:00Z 恰落在 09-14 周起点；2026-09-13T23:59:59+08:00 是 09-07 周最后一秒；两者相差 8 小时但分属两周。",
            },
        },
    }
    return _expected_doc(
        "edge",
        title="Edge 边界样本：跨来源同号 / 跨周重开 / P2 4h 与 +1s / 待定 / 时区周界",
        source_file="events.csv",
        applies_to=["edge"],
        data_cutoff=EDGE_CUTOFF,
        materialized_weeks=EDGE_WEEKS,
        weeks=weeks,
        label_style="source",
        notes=notes,
        extra=extra,
    )


def _expected_pending_only() -> dict[str, Any]:
    """One P2 ticket created Sunday 23:30, cutoff at creation -> 0/0 pending."""
    weeks = _manual_pending_only_weeks()
    notes = [
        "人工手算依据（独立推导）。",
        "唯一事件：helpdesk/T-7001 华东站点/实施一组/P2 CREATE 2026-06-07(周日) 23:30:00 +08:00，ingested 23:30:25；无 REPLY。",
        "data_cutoff = MAX(occurred_at) = 2026-06-07T23:30:00+08:00；最早事件周 2026-06-01；物化周只有 2026-06-01（部分，period_end = cutoff = 06-07 23:30）。",
        "06-01 周：期初 0、新增 1、解决 0、重开 0、期末 1（0+1-0+0=1，OPEN）。P2 due = 06-08 03:30 > period_end 06-07 23:30；无 REPLY → 待定 1；首响分母 0、分子 0 → 暂无到期样本；超时未响应 0（[]）。",
        "逐站点：华东站点 期初0 新增1 期末1 待定1；华南、华北全 0。",
    ]
    return _expected_doc(
        "pending_only",
        title="Scenario pending_only：唯一工单待定（部分周，分母 0）",
        source_file="events.csv",
        applies_to=["pending_only"],
        data_cutoff=PENDING_ONLY_CUTOFF,
        materialized_weeks=["2026-06-01"],
        weeks=weeks,
        label_style="ticket_id",
        notes=notes,
    )


def _expected_boundary() -> dict[str, Any]:
    """Sunday 23:59:59 vs Monday 00:00:00; cutoff exactly Monday 00:00:00."""
    weeks = _manual_boundary_weeks()
    notes = [
        "人工手算依据（独立推导）。",
        "事件：T-9101 helpdesk 华东站点/实施一组/P1 CREATE 2026-06-07(周日) 23:59:59 +08:00，ingested 06-08 00:00:04 +08:00（跨周入库）；T-9102 helpdesk 华南站点/实施三组/P1 CREATE 2026-06-08(周一) 00:00:00 +08:00，ingested 06-08 00:00:25 +08:00。",
        "data_cutoff = MAX(occurred_at) = 2026-06-08T00:00:00+08:00（= T-9102 创建时刻）；物化周：2026-06-01（完整，week_end = 06-08 00:00 <= cutoff，period_end = 06-08 00:00）与 2026-06-08（部分，period_end = cutoff = 06-08 00:00，= 周起点）。",
        "T-9101：occurred 06-07 23:59:59 属 06-01 周（左闭右开）；ingested 06-08 00:00:04 只表示入库晚 5 秒，不改变归周。06-01 周：期初 0 新增 1 解决 0 重开 0 期末 1；P1 due 06-08 00:59:59 > period_end 06-08 00:00 → 未到期、无 REPLY → 待定 1；不进首响分母；不进超时清单。",
        "T-9102：occurred 06-08 00:00:00 恰为 06-01 周右端点（不含），属 06-08 周；06-08 周：期初 1（T-9101 在 06-08 00:00 仍 OPEN）、新增 1（T-9102）、解决 0、重开 0、期末 2（T-9101、T-9102；1+1-0+0=2）。T-9102 P1 due 06-08 01:00 > period_end 06-08 00:00 → 待定 1（不计分母、不进超时清单）。",
        "06-08 周 T-9101：非本周新增（首响分母/待定不统计）；无 REPLY，due 06-08 00:59:59 > period_end 06-08 00:00 → 不进超时清单；期末仍 OPEN。",
        "逐站点：06-01 华东 期初0 新增1(T-9101) 期末1 待定1；华南、华北 0。06-08 华东 期初1(T-9101) 新增0 期末1；华南 期初0 新增1(T-9102) 期末1 待定1；华北 0。",
        "06-01 与 06-08 两周首响分母均为 0 → 均显示“暂无到期样本”；整库无超时未响应（[]）。",
    ]
    extra = {
        "boundary_notes": {
            "sunday_last_second": "T-9101 06-07 23:59:59 属 06-01 周；其 ingested 06-08 00:00:04 跨周不改变归周。",
            "monday_first_second": "T-9102 06-08 00:00:00 属 06-08 周，恰为 cutoff；06-01 周末 06-08 00:00 左闭右开不含它。",
            "cutoff_equals_monday": "cutoff = 06-08 00:00:00 使 06-01 周为完整周（week_end <= cutoff），06-08 周为部分周且 period_end = 周起点。",
        },
    }
    return _expected_doc(
        "boundary",
        title="Scenario boundary：周日 23:59:59 vs 周一 00:00:00（cutoff 恰为周一 00:00）",
        source_file="events.csv",
        applies_to=["boundary"],
        data_cutoff=BOUNDARY_CUTOFF,
        materialized_weeks=["2026-06-01", "2026-06-08"],
        weeks=weeks,
        label_style="ticket_id",
        notes=notes,
        extra=extra,
    )


def _expected_custom_week() -> dict[str, Any]:
    """Hand-checkable week pair 2026-09-07 / 2026-09-14 with all scenario shapes."""
    weeks = _manual_custom_week_weeks()
    notes = [
        "人工手算依据（独立推导）。",
        "事件（15 行，均 +08:00）：",
        "  helpdesk/T-9001  华东/一组/P1：CREATE 09-08 09:00，REPLY 09:30（<= due 10:00 → 达标），RESOLVE 10:00，REOPEN 09-09 09:00（同周重开）。",
        "  email/T-9001     华东/一组/P1：CREATE 09-08 09:10，REPLY 09:40（<= due 10:10 → 达标），RESOLVE 10:30，REOPEN 09-14 09:00（跨周重开；= cutoff）。",
        "  helpdesk/T-9002  华南/三组/P2：CREATE 09-08 09:00，REPLY 13:00（= due 13:00 → 达标），RESOLVE 14:00。",
        "  helpdesk/T-9003  华南/三组/P2：CREATE 09-08 09:00，REPLY 13:00:01（= due + 1s → 未达标），RESOLVE 14:30。",
        "  helpdesk/T-9004  华北/二组/P2：CREATE 09-13(周日) 23:30，无 REPLY，due 09-14 03:30。",
        "data_cutoff = MAX(occurred_at) = 2026-09-14T09:00:00+08:00（email/T-9001 REOPEN）；物化周 09-07（完整，period_end 09-14 00:00）与 09-14（部分，period_end = cutoff = 09-14 09:00）。",
        "09-07 周：期初 0；新增 5（helpdesk/T-9001、email/T-9001、T-9002、T-9003、T-9004）；解决 4（helpdesk/T-9001 10:00、email/T-9001 10:30、T-9002 14:00、T-9003 14:30）；重开 1（helpdesk/T-9001 09-09 09:00）；期末 2（helpdesk/T-9001 重开后再未解决、T-9004 未回复；0+5-4+1=2）。",
        "09-07 首响：helpdesk/T-9001 09:30 <= 10:00 达标；email/T-9001 09:40 <= 10:10 达标；T-9002 13:00 = 13:00 达标；T-9003 13:00:01 > 13:00 未达标（进分母）；T-9004 无回复且 due 09-14 03:30 > period_end 09-14 00:00 → 待定、不进分母。分母 4、分子 3 → 75.00%；待定 1（T-9004）；超时 0（[]）。",
        "09-14 周：09-14 00:00 时开放工单：helpdesk/T-9001（09-09 重开后 OPEN）、T-9004（09-13 23:30 创建 OPEN）→ 期初 2；email/T-9001 在 09-14 00:00 为 RESOLVED（10:30 解决），不计期初。新增 0；解决 0；重开 1（email/T-9001 09-14 09:00，= cutoff）；期末 3（email/T-9001、helpdesk/T-9001、T-9004；2+0-0+1=3）。",
        "09-14 首响：无新增 → 0/0 暂无到期样本；待定 0；超时未响应：T-9004（华北/二组/P2，created 09-13 23:30，due 09-14 03:30，period_end 09-14 09:00 → 超时 5.5h = 09:00 - 03:30；期末 OPEN、无回复、due 已到）；portal 类无；T-9001 两张均已回复 → 不进清单。",
        "逐站点：09-07 华东 期初0 新增2(email/T-9001,helpdesk/T-9001) 解决2 重开1 期末1(helpdesk/T-9001) 首响 2/2=100%；华南 期初0 新增2(T-9002,T-9003) 解决2 期末0 首响 1/2=50.00%；华北 期初0 新增1(T-9004) 期末1 待定1。09-14 华东 期初1 重开1 期末2(email/T-9001,helpdesk/T-9001)；华南 0；华北 期初1 期末1 超时 [T-9004]（5.5h）。",
    ]
    extra = {
        "ticket_conclusions": {
            "helpdesk:T-9001": "同周重开：09-07 周新增、达标、解决、重开（09-09），期末 OPEN；09-14 周期初 1，首响仍为 09-08 09:30（不重置），不进 09-14 首响分母/待定/超时清单。",
            "email:T-9001": "跨周重开：09-07 周新增、达标、09-08 10:30 解决 → 09-14 00:00 前为 RESOLVED，不计 09-14 期初；09-14 09:00（= cutoff）REOPEN → 09-14 周重开 1、期末 OPEN；非 09-14 新增，不进 09-14 首响分母/待定/超时清单；首响仍为 09-08 09:40。",
            "helpdesk:T-9002": "P2 恰好 4h：09-08 09:00 创建、13:00 回复（= due）→ 达标；14:00 解决；09-07 周期末关闭。",
            "helpdesk:T-9003": "P2 超 1s：09-08 09:00 创建、13:00:01 回复（due 13:00:00 + 1s）→ 未达标（进分母）；14:30 解决；09-07 周期末关闭。",
            "helpdesk:T-9004": "未回复未到期：09-13 23:30 创建，P2 due 09-14 03:30 > period_end 09-14 00:00 → 09-07 周待定 1；到 09-14 09:00（cutoff）仍 OPEN、无回复且 due 已过 → 09-14 周超时未响应 5.5h（非 09-14 新增，不计 09-14 首响分母/待定）。",
        },
        "cross_source_pair": {"ticket_id": "T-9001", "keys": ["helpdesk:T-9001", "email:T-9001"], "note": "同 ticket_id 不同 source → 两张独立工单（各有自己的 CREATE/REPLY/RESOLVE/REOPEN 与首响）；不得合并。"},
    }
    return _expected_doc(
        "custom_week",
        title="Scenario custom_week：09-07/09-14 两周手算样本（跨来源同号/跨周重开/P2 边界/待定）",
        source_file="events.csv",
        applies_to=["custom_week"],
        data_cutoff=CUSTOM_CUTOFF,
        materialized_weeks=["2026-09-07", "2026-09-14"],
        weeks=weeks,
        label_style="source",
        notes=notes,
        extra=extra,
    )

# ---------------------------------------------------------------------------
# Batch rejection fixtures (conflict / bad_mixed): whole batch must be blocked
# ---------------------------------------------------------------------------

def _raw_data_row_count(csv_text: str) -> int:
    """Physical data rows in a fixture CSV text (header excluded)."""
    lines = csv_text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    return max(0, len(lines) - 1)


def _pick_errors(errors: Sequence[str], *needles: str) -> list[str]:
    """Subset of error strings that contain every needle (used as defect evidence)."""
    return [e for e in errors if all(n in e for n in needles)]


def _expected_conflict(csv_text: str, parsed: Sequence[ParsedEvent],
                       parse_errors: Sequence[str]) -> dict[str, Any]:
    """expected.json for fixtures/conflict: apply AFTER golden -> whole batch rejected."""
    merged_csv = render_csv(build_golden_events() + build_conflict_events())
    merged_parsed, merged_parse_errors = parse_csv_text(merged_csv)
    merged_errors = validate_contract(merged_parsed)
    standalone_errors = validate_contract(parsed)
    golden_parsed, golden_parse_errors = parse_csv_text(render_csv(build_golden_events()))
    golden_errors = validate_contract(golden_parsed)
    g_only = [e for e in build_conflict_events() if e.ticket_id == "G"]
    g_parsed, g_parse_errors = parse_csv_text(render_csv(g_only))
    g_errors = validate_contract(g_parsed)

    defects = [
        {
            "class": "same_event_key_conflicting_content",
            "rows": [1],
            "event_key": ["helpdesk", "EVT-HELPDESK-B-02"],
            "ticket_key": ["helpdesk", "B"],
            "incoming": "REPLY occurred 2026-06-01T01:05:00+08:00, ingested 01:05:30",
            "existing": "golden 中同键事件为 REPLY occurred 2026-06-01T01:00:00+08:00, ingested 01:00:30",
            "why_conflict": "同一 (source, event_id) 只允许一个版本；若按事件键覆盖，B 的首响会从 01:00（= due 01:00，达标）翻成 01:05（> due，未达标），06-01 周首响从 1/3=33.33% 变成 0/3=0.00%；必须报冲突并拒绝整批，不能 last-write-wins",
            "detected_by": "duplicate (source, event_id) / conflicting row content",
            "evidence": _pick_errors(merged_errors, "EVT-HELPDESK-B-02"),
        },
        {
            "class": "same_event_key_conflicting_content",
            "rows": [3],
            "event_key": ["helpdesk", "EVT-HELPDESK-E-01"],
            "ticket_key": ["helpdesk", "E"],
            "incoming": "CREATE priority=P1 occurred 2026-06-07T23:30:00+08:00, ingested 23:30:30",
            "existing": "golden 中同键事件为 CREATE priority=P2 occurred 2026-06-07T23:30:00+08:00, ingested 23:30:30",
            "why_conflict": "priority 由 CREATE 唯一确定（P1 due = +60min、P2 due = +240min）；同一 CREATE 事件出现两个 priority 版本，属性与工单内一致性同时被破坏，不能任选其一",
            "detected_by": "duplicate (source, event_id) + attribute differs from CREATE + multiple CREATE",
            "evidence": _pick_errors(merged_errors, "EVT-HELPDESK-E-01") + _pick_errors(merged_errors, "ticket ('helpdesk', 'E')"),
        },
        {
            "class": "valid_row_must_not_publish",
            "rows": [2],
            "event_key": ["helpdesk", "EVT-HELPDESK-G-01"],
            "ticket_key": ["helpdesk", "G"],
            "incoming": "CREATE G 2026-06-05T10:00:00+08:00 华东站点/实施一组/P1, ingested 10:00:20",
            "why_conflict": "G 本身完全合法（单独校验 0 错误），但同批另有冲突行 → 整批原子拒绝，G 不得入库；只丢冲突行而偷偷保留 G 是错误行为",
            "detected_by": "batch atomicity (whole batch rejected when any row conflicts)",
            "evidence": [],
        },
    ]
    doc: dict[str, Any] = {
        "fixture": "conflict",
        "profile": "conflict",
        "kind": "rejected_batch",
        "title": "Batch conflict：golden 之后追加同键不同内容 + 合法新单 G → 整批拒绝",
        "source_file": "events.csv",
        "applies_to": ["conflict", "golden"],
        "baseline": "fixtures/golden",
        "import_order": "必须在 fixtures/golden 已导入（A–F 共 11 行）之后作为第二批导入",
        "expected_result": "rejected",
        "published_rows": 0,
        "reason": "同批 3 行中有 2 行与已入库 golden 的同 (source, event_id) 事件内容冲突；整批原子拒绝，旧版本保持不变。",
        "rules_ref": "fixtures/golden/expected.json 的 rules（首响/待定/超时/守恒口径不变）",
        "how_to_apply": [
            "先导入 fixtures/golden，得到 A–F 共 11 行基线（06-01：1/3=33.33%，超时 [A,D]，期末 4）。",
            "再导入 fixtures/conflict 作为第二批：整批 3 行必须被拒绝，published_rows = 0。",
            "核对失败原因：出现 EVT-HELPDESK-B-02 与 EVT-HELPDESK-E-01 的同键冲突错误（见 merged_with_golden.merged_validate_errors）。",
            "核对拒绝后状态：库内仍为 golden 11 行；G 不存在；B 的首响仍为 01:00（达标）；E 仍为 P2；06-01 周指标与 golden expected 完全一致。",
        ],
        "standalone": {
            "note": "未经 golden 直接解析/导入本文件：3 行均 9 列且时间带偏移，但 B 的首事件是 REPLY（缺 CREATE 上下文），单独校验即失败，同样不能入库。",
            "parsed_rows": len(parsed),
            "parse_errors": list(parse_errors),
            "validate_errors": standalone_errors,
            "g_ticket_alone": {
                "event_ids": [e.event_id for e in g_parsed],
                "parse_errors": g_parse_errors,
                "validate_errors": g_errors,
                "verdict": "G 单独导入是合法的（0 错误），但它不得随冲突批次一起入库",
            },
        },
        "merged_with_golden": {
            "note": "golden 11 行 + conflict 3 行（同 (occurred_at, source, event_id) 时现有 golden 行在前）= 14 行；校验在入库前的整批阶段失败。",
            "golden_rows": len(golden_parsed),
            "incoming_rows": len(parsed),
            "merged_rows": len(merged_parsed),
            "merged_parse_errors": merged_parse_errors,
            "merged_validate_errors": merged_errors,
            "merged_error_count": len(merged_errors),
            "duplicate_event_keys": [["helpdesk", "EVT-HELPDESK-B-02"], ["helpdesk", "EVT-HELPDESK-E-01"]],
            "golden_alone_errors": golden_errors,
            "golden_alone_parse_errors": golden_parse_errors,
            "published_rows": 0,
            "result": "rejected",
            "state_after": "与 fixtures/golden 导入完成后的状态完全一致（11 行不变、无 G、B 首响 01:00、E 为 P2）",
        },
        "defects": defects,
        "row_plan": [
            {"row": 1, "ticket": "B", "event_id": "EVT-HELPDESK-B-02", "status": "conflict:same_event_key_conflicting_content"},
            {"row": 2, "ticket": "G", "event_id": "EVT-HELPDESK-G-01", "status": "valid_but_blocked_by_batch"},
            {"row": 3, "ticket": "E", "event_id": "EVT-HELPDESK-E-01", "status": "conflict:same_event_key_conflicting_content"},
        ],
        "rules": EXPECTED_RULES,
    }
    return doc


def _expected_bad_mixed(csv_text: str, parsed: Sequence[ParsedEvent],
                        parse_errors: Sequence[str],
                        validate_errors: Sequence[str]) -> dict[str, Any]:
    """expected.json for fixtures/bad_mixed: 8 defect classes in one batch -> blocked."""
    data_rows = _raw_data_row_count(csv_text)
    valid_row_nos = sorted(e.row_no for e in parsed)
    bad_row_nos = [n for n in range(1, data_rows + 1) if n not in valid_row_nos]

    def defect(cls: str, rows: list[int], ticket: str, event_id: str, detail: str,
               detected_by: str, evidence: list[str], why: str) -> dict[str, Any]:
        return {
            "class": cls, "rows": rows, "ticket": ticket, "event_id": event_id,
            "detail": detail, "why_it_matters": why, "detected_by": detected_by,
            "evidence": evidence,
        }

    defects = [
        defect(
            "missing_column", [4], "J", "EVT-HELPDESK-J-01",
            "只有 8 列：缺 ingested_at（行尾直接结束）；CSV 列数必须恰为 9",
            "parse (column count)", _pick_errors(parse_errors, "row 4 ", "expected 9 columns"),
            "拒绝畸形行；整批 blocked，不能猜测缺失字段",
        ),
        defect(
            "missing_timezone", [5], "K", "EVT-HELPDESK-K-01",
            "occurred_at = '2026-06-05T12:00:00' 没有显式时区偏移；occurred_at/ingested_at 都必须带偏移（+08:00 或 Z 等）",
            "parse (explicit UTC offset)", _pick_errors(parse_errors, "row 5 ", "missing explicit UTC offset"),
            "无偏移时间无法唯一映射到绝对时刻，归周/首响不可判定；必须拒绝而不是默认按本地时区补齐",
        ),
        defect(
            "unknown_priority", [6], "L", "EVT-HELPDESK-L-01",
            "priority = P3，不在 P1/P2 枚举内；SLA 目标（60/240 分钟）无法确定",
            "validate (enum)", _pick_errors(validate_errors, "row 6:", "bad priority"),
            "优先级枚举必须严格校验",
        ),
        defect(
            "resolve_before_create", [7], "M", "EVT-HELPDESK-M-01",
            "工单 M 的首事件是 RESOLVE，缺 CREATE；状态机必须先 CREATE 才能 REPLY/RESOLVE/REOPEN",
            "validate (state machine: first event)", _pick_errors(validate_errors, "ticket ('helpdesk', 'M')", "first event is RESOLVE"),
            "无 CREATE 就无法确定 site/team/priority 与创建时间，首响/待定/守恒全部不可算",
        ),
        defect(
            "same_instant_conflict", [8, 9, 10], "N", "EVT-HELPDESK-N-02/EVT-HELPDESK-N-03",
            "N-02 RESOLVE 与 N-03 REOPEN 的 occurred_at 同为 2026-06-05T15:10:00+08:00；同一工单的事件必须按 occurred_at 可严格排序，不允许同刻二义",
            "validate (distinct occurred_at per ticket)", _pick_errors(validate_errors, "ticket ('helpdesk', 'N')", "share occurred_at"),
            "同刻事件顺序不确定会导致状态机是否合法、解决/重开计数随排序变化；必须拒绝",
        ),
        defect(
            "reply_while_resolved", [11, 12, 13, 14], "O", "EVT-HELPDESK-O-04",
            "O-03 RESOLVE 之后 O-04 又 REPLY；REPLY 只允许在 OPEN 状态",
            "validate (state machine: REPLY while state=RESOLVED)", _pick_errors(validate_errors, "ticket ('helpdesk', 'O')", "REPLY while state=RESOLVED"),
            "已解决工单的回复不是合法状态迁移；若允许，首响/待定/超时的状态判定不确定",
        ),
        defect(
            "reopen_while_open", [15, 16], "P", "EVT-HELPDESK-P-02",
            "P-01 CREATE 后直接 P-02 REOPEN；REOPEN 只允许在 RESOLVED 状态",
            "validate (state machine: REOPEN while state=OPEN)", _pick_errors(validate_errors, "ticket ('helpdesk', 'P')", "REOPEN while state=OPEN"),
            "只有已解决工单才能重开；非法重开会虚增重开计数并破坏守恒",
        ),
        defect(
            "attribute_changed", [17, 18], "Q", "EVT-HELPDESK-Q-02",
            "Q-01 CREATE 为 华东站点，Q-02 REPLY 改成 华北站点；site/team/priority 必须由 CREATE 唯一确定，后续行必须一致",
            "validate (attribute consistency)", _pick_errors(validate_errors, "ticket ('helpdesk', 'Q')", "attribute differs from CREATE"),
            "工单属性中途变化会让同一工单在站点/团队维度被重复或错分，逐站点守恒失真；必须拒绝",
        ),
        defect(
            "valid_rows_blocked_by_atomicity", [1, 2, 3], "H/I", "EVT-HELPDESK-H-01/H-02/I-01",
            "H（CREATE 06-05 09:00 华东/一组/P1 + REPLY 09:20）与 I（CREATE 06-05 10:00 华南/三组/P2）本身合法；若入库：H 首响 20 分钟达标，I 无回复且 P2 due 14:00 <= 06-08 00:00 → 超时未响应。",
            "batch atomicity (whole batch blocked when any row is defective)",
            _pick_errors(validate_errors, "ticket ('helpdesk', 'H')") + _pick_errors(validate_errors, "ticket ('helpdesk', 'I')"),
            "合法行不得因同批坏行而部分入库：整批 blocked 后 H、I、L、M、N、O、P、Q 均不得出现在库中，旧版本不变",
        ),
    ]

    row_plan = [
        (1, "H", "EVT-HELPDESK-H-01", "CREATE", "valid"),
        (2, "H", "EVT-HELPDESK-H-02", "REPLY", "valid"),
        (3, "I", "EVT-HELPDESK-I-01", "CREATE", "valid"),
        (4, "J", "EVT-HELPDESK-J-01", "CREATE", "defect:missing_column"),
        (5, "K", "EVT-HELPDESK-K-01", "CREATE", "defect:missing_timezone"),
        (6, "L", "EVT-HELPDESK-L-01", "CREATE", "defect:unknown_priority"),
        (7, "M", "EVT-HELPDESK-M-01", "RESOLVE", "defect:resolve_before_create"),
        (8, "N", "EVT-HELPDESK-N-01", "CREATE", "context_of_defective_ticket:same_instant_conflict"),
        (9, "N", "EVT-HELPDESK-N-02", "RESOLVE", "defect:same_instant_conflict"),
        (10, "N", "EVT-HELPDESK-N-03", "REOPEN", "defect:same_instant_conflict"),
        (11, "O", "EVT-HELPDESK-O-01", "CREATE", "context_of_defective_ticket:reply_while_resolved"),
        (12, "O", "EVT-HELPDESK-O-02", "REPLY", "context_of_defective_ticket:reply_while_resolved"),
        (13, "O", "EVT-HELPDESK-O-03", "RESOLVE", "context_of_defective_ticket:reply_while_resolved"),
        (14, "O", "EVT-HELPDESK-O-04", "REPLY", "defect:reply_while_resolved"),
        (15, "P", "EVT-HELPDESK-P-01", "CREATE", "context_of_defective_ticket:reopen_while_open"),
        (16, "P", "EVT-HELPDESK-P-02", "REOPEN", "defect:reopen_while_open"),
        (17, "Q", "EVT-HELPDESK-Q-01", "CREATE", "context_of_defective_ticket:attribute_changed"),
        (18, "Q", "EVT-HELPDESK-Q-02", "REPLY", "defect:attribute_changed"),
    ]
    doc: dict[str, Any] = {
        "fixture": "bad_mixed",
        "profile": "bad_mixed",
        "kind": "rejected_batch",
        "title": "Batch bad_mixed：合法新单 H/I + 8 类坏行混在同一批 → 整批 blocked",
        "source_file": "events.csv",
        "applies_to": ["bad_mixed"],
        "baseline": None,
        "import_order": "可单独导入，或在任意已入库数据之后作为新批次导入（两种场景均应整批 blocked）",
        "expected_result": "blocked",
        "published_rows": 0,
        "reason": "同一批 18 行含 2 行解析失败（结构/时区）+ 6 条语义校验失败（覆盖 6 类状态机/属性缺陷），整批原子拒绝：0 行入库。",
        "rules_ref": "fixtures/golden/expected.json 的 rules",
        "how_to_apply": [
            "解析阶段：CSV 行 4（缺列）与行 5（无时区）产生 2 条结构错误，整批不得进入校验入库。",
            "语义校验阶段：行 6 优先级 P3；工单 M 首事件 RESOLVE；工单 N 同刻 RESOLVE+REOPEN；工单 O 已解决后 REPLY；工单 P 开放状态 REOPEN；工单 Q 属性中途变更 → 共 6 条错误。",
            "整批原子拒绝：published_rows = 0；合法工单 H、I 也不得入库。",
            "若在已有数据（如 golden）之后导入：旧版本完全不变，库内不出现 H、I、J、K、L、M、N、O、P、Q 任何一行。",
        ],
        "standalone": {
            "parsed_rows": len(parsed),
            "data_rows": data_rows,
            "valid_rows_parsed": valid_row_nos,
            "parse_error_rows": bad_row_nos,
            "parse_errors": list(parse_errors),
            "validate_errors": list(validate_errors),
        },
        "published_rows": 0,
        "row_plan": [
            {"row": r, "ticket": t, "event_id": e, "event_type": ty, "status": st}
            for r, t, e, ty, st in row_plan
        ],
        "defects": defects,
        "defect_classes": [d["class"] for d in defects],
        "valid_rows_that_must_not_publish": [
            {"row": 1, "event_id": "EVT-HELPDESK-H-01", "ticket": "H", "would_be": "06-01 周新增；首响 09:20 <= due 10:00 → 达标"},
            {"row": 2, "event_id": "EVT-HELPDESK-H-02", "ticket": "H", "would_be": "H 的 REPLY"},
            {"row": 3, "event_id": "EVT-HELPDESK-I-01", "ticket": "I", "would_be": "06-01 周新增；P2 无回复、due 06-05 14:00 <= 06-08 00:00 → 超时未响应"},
        ],
        "rules": EXPECTED_RULES,
    }
    return doc


# ---------------------------------------------------------------------------
# Big fixture: engineered sample verification + expected answers
# ---------------------------------------------------------------------------

def _engineered_big_samples(events: Sequence[ParsedEvent]) -> dict[str, Any]:
    """Verify the engineered big-sample ID ranges directly on parsed rows."""
    by_key: dict[tuple[str, str], list[ParsedEvent]] = {}
    by_id: dict[str, set[str]] = {}
    for ev in events:
        by_key.setdefault(ev.ticket_key, []).append(ev)
        by_id.setdefault(ev.ticket_id, set()).add(ev.source)
    for rows in by_key.values():
        rows.sort(key=lambda e: (e.occurred_utc, e.event_id))

    def num(tid: str) -> int | None:
        if tid.startswith("T-") and tid[2:].isdigit():
            return int(tid[2:])
        return None

    def ids_for(lo: int, hi: int) -> list[str]:
        return sorted(tid for tid in by_id if (n := num(tid)) is not None and lo <= n <= hi)

    def keys_for(lo: int, hi: int) -> list[tuple[str, str]]:
        return sorted(k for k in by_key if (n := num(k[1])) is not None and lo <= n <= hi)

    problems: list[str] = []

    def check(label: str, cond: bool, msg: str) -> bool:
        if not cond:
            problems.append(f"{label}: {msg}")
        return bool(cond)

    plan = [
        ("cross_source_pairs", 1, 60, 60, 120),
        ("cross_week_reopen", 61, 210, 150, 150),
        ("p2_exactly_4h_first_reply", 211, 234, 24, 24),
        ("p2_over_by_1s_first_reply", 235, 258, 24, 24),
        ("p2_sunday_night_unanswered_pending", 259, 282, 24, 24),
        ("horizon_boundary", 283, 284, 2, 2),
        ("normal_random", 285, 10440, 10156, 10156),
    ]
    ranges: dict[str, Any] = {}
    per_range: dict[str, tuple[list[str], list[tuple[str, str]]]] = {}
    for label, lo, hi, want_ids, want_keys in plan:
        ids = ids_for(lo, hi)
        keys = keys_for(lo, hi)
        per_range[label] = (ids, keys)
        ok = check(label, len(ids) == want_ids and len(keys) == want_keys,
                   f"ids {len(ids)} (want {want_ids}), keys {len(keys)} (want {want_keys})")
        ranges[label] = {
            "ticket_id_range": f"T-{lo:05d}..T-{hi:05d}",
            "ids": len(ids), "keys": len(keys),
            "expected_ids": want_ids, "expected_keys": want_keys, "ok": ok,
        }

    def first_reply(rows: Sequence[ParsedEvent]) -> ParsedEvent | None:
        replies = [e for e in rows if e.event_type == "REPLY"]
        return replies[0] if replies else None

    # (a) cross-source pairs: each ticket_id in T-00001..T-00060 has exactly 2 source keys
    pair_ids, pair_keys = per_range["cross_source_pairs"]
    pair_bad: list[str] = []
    for tid in pair_ids:
        srcs = by_id[tid]
        keys = [k for k in pair_keys if k[1] == tid]
        rows_by_source_ok = all(by_key[k][0].event_type == "CREATE" for k in keys)
        if len(srcs) != 2 or len(keys) != 2 or not rows_by_source_ok:
            pair_bad.append(tid)
    check("cross_source_pairs.detail", not pair_bad, f"bad ids {pair_bad[:5]}")
    ranges["cross_source_pairs"]["source_pairs"] = sorted({tuple(sorted(by_id[tid])) for tid in pair_ids})
    ranges["cross_source_pairs"]["ok"] = ranges["cross_source_pairs"]["ok"] and not pair_bad

    # (b) cross-week reopen: REOPEN in a strictly later Beijing week than CREATE
    _, reopen_keys = per_range["cross_week_reopen"]
    reopen_bad: list[str] = []
    for key in reopen_keys:
        rows = by_key[key]
        create_week = beijing_week_of(rows[0].occurred_bj)
        reopen_weeks = [beijing_week_of(e.occurred_bj) for e in rows if e.event_type == "REOPEN"]
        if rows[0].event_type != "CREATE" or not reopen_weeks or max(reopen_weeks) <= create_week:
            reopen_bad.append(f"{key[0]}:{key[1]}")
    check("cross_week_reopen.detail", not reopen_bad, f"bad keys {reopen_bad[:5]}")
    ranges["cross_week_reopen"]["ok"] = ranges["cross_week_reopen"]["ok"] and not reopen_bad

    # (c) P2 boundary latencies: exactly 14400s (hit) vs 14401s (miss by 1s)
    for label, want_latency in (("p2_exactly_4h_first_reply", TARGET_SECONDS["P2"]),
                                ("p2_over_by_1s_first_reply", TARGET_SECONDS["P2"] + 1)):
        _, keys = per_range[label]
        bad: list[str] = []
        for key in keys:
            rows = by_key[key]
            rep = first_reply(rows)
            if rows[0].event_type != "CREATE" or rows[0].priority != "P2" or rep is None:
                bad.append(f"{key[0]}:{key[1]}")
                continue
            latency = int((rep.occurred_utc - rows[0].occurred_utc).total_seconds())
            if latency != want_latency:
                bad.append(f"{key[0]}:{key[1]} latency={latency}")
        check(f"{label}.detail", not bad, f"bad keys {bad[:5]}")
        ranges[label]["expected_latency_seconds"] = want_latency
        ranges[label]["ok"] = ranges[label]["ok"] and not bad

    # (d) P2 Sunday-night unanswered: created Sunday >= 21:00, no REPLY before week end
    _, sunday_keys = per_range["p2_sunday_night_unanswered_pending"]
    sunday_bad: list[str] = []
    for key in sunday_keys:
        rows = by_key[key]
        c = rows[0]
        we_utc = week_end_dt(beijing_week_of(c.occurred_bj)).astimezone(UTC)
        replied = any(e.event_type == "REPLY" and e.occurred_utc < we_utc for e in rows)
        if not (c.event_type == "CREATE" and c.priority == "P2"
                and c.occurred_bj.weekday() == 6 and c.occurred_bj.hour >= 21 and not replied):
            sunday_bad.append(f"{key[0]}:{key[1]}")
    check("p2_sunday_night_unanswered_pending.detail", not sunday_bad, f"bad keys {sunday_bad[:5]}")
    ranges["p2_sunday_night_unanswered_pending"]["ok"] = (
        ranges["p2_sunday_night_unanswered_pending"]["ok"] and not sunday_bad)

    # (e) horizon boundary: T-00283 and T-00284 are the last-second 07-19 tickets
    h283 = by_key.get(("helpdesk", "T-00283"), [])
    h284 = by_key.get(("portal", "T-00284"), [])
    horizon_ok = check(
        "horizon_boundary.detail",
        len(h283) == 1 and h283[0].event_type == "CREATE"
        and h283[0].occurred_bj == datetime(2026, 7, 19, 23, 59, 59, tzinfo=BEIJING)
        and len(h284) == 2 and h284[0].event_type == "CREATE"
        and h284[0].occurred_bj == datetime(2026, 7, 19, 23, 59, 0, tzinfo=BEIJING)
        and h284[1].event_type == "REPLY"
        and h284[1].occurred_bj == datetime(2026, 7, 19, 23, 59, 30, tzinfo=BEIJING)
        and all(e.occurred_utc < BIG_HORIZON for e in h283 + h284),
        "T-00283/T-00284 must be the 07-19 23:59:xx boundary rows",
    )
    ranges["horizon_boundary"]["ok"] = ranges["horizon_boundary"]["ok"] and horizon_ok
    too_late = [e.event_id for e in events if e.occurred_utc > BIG_LAST_EVENT]
    check("horizon_boundary.no_event_after_cutoff", not too_late, f"after cutoff: {too_late[:5]}")

    # (f) cut-off boundary: BIG-BND-01 CREATE exactly at 2026-07-20 00:00:00 +08:00
    bnd_rows = by_key.get(("helpdesk", "BIG-BND-01"), [])
    bnd_ok = check(
        "cutoff_boundary.detail",
        len(bnd_rows) == 1 and bnd_rows[0].event_type == "CREATE"
        and bnd_rows[0].occurred_bj == BIG_LAST_EVENT
        and bnd_rows[0].occurred_bj == datetime(2026, 7, 20, 0, 0, 0, tzinfo=BEIJING)
        and bnd_rows[0].ingested_utc == (BIG_LAST_EVENT + timedelta(seconds=30)).astimezone(UTC)
        and bnd_rows[0].priority == "P1",
        "BIG-BND-01 must be the single event at 2026-07-20T00:00:00+08:00",
    )
    at_cutoff = [e.event_id for e in events if e.occurred_utc == BIG_LAST_EVENT]
    check("cutoff_boundary.single_event_at_cutoff", at_cutoff == ["EVT-HELPDESK-BIG-BND-01-01"],
          f"events at cutoff: {at_cutoff}")
    max_other = max(e.occurred_utc for e in events if e.ticket_id != "BIG-BND-01")
    check("cutoff_boundary.others_before_cutoff", max_other < BIG_HORIZON,
          f"max occurred of non-boundary tickets = {iso_bj(max_other)}")

    # (g) golden + late presence (full identical check lives in _golden_late_info)
    golden_eids = {e.event_id for e in build_golden_events()}
    late_eids = {e.event_id for e in build_late_events()}
    golden_rows_in_big = sum(1 for e in events if e.event_id in golden_eids)
    late_rows_in_big = sum(1 for e in events if e.event_id in late_eids)
    check("golden_late.golden_rows", golden_rows_in_big == len(golden_eids),
          f"golden rows in big = {golden_rows_in_big}")
    check("golden_late.late_rows", late_rows_in_big == len(late_eids), f"late rows in big = {late_rows_in_big}")

    # (h) sample counts on parsed rows (cross-source 60 ids/120 keys; reopen 150; P2 24/24; Sunday 25 incl. golden E)
    sc = _sample_counts(events)
    want_sc = {
        "cross_source_same_ticket_id": (60, 120),
        "cross_week_reopen": (150, None),
        "p2_exactly_4h_first_reply": (24, None),
        "p2_over_by_1s_first_reply": (24, None),
        "p2_sunday_night_unanswered_pending": (25, None),
    }
    summary: dict[str, Any] = {}
    for key, (want_ids, want_keys) in want_sc.items():
        if key == "cross_source_same_ticket_id":
            got = sc[key]["ticket_id_count"]
            got_keys = sc[key]["ticket_key_count"]
            ok = check(f"sample_counts.{key}", got == want_ids and got_keys == want_keys,
                       f"ids {got} keys {got_keys} (want {want_ids}/{want_keys})")
            summary[key] = {"count": got, "ticket_key_count": got_keys, "ok": ok}
        else:
            got = sc[key]["count"]
            ok = check(f"sample_counts.{key}", got == want_ids, f"count {got} (want {want_ids})")
            summary[key] = {"count": got, "ok": ok}

    return {
        "ticket_id_ranges": ranges,
        "horizon_boundary": {
            "T-00283": "helpdesk/CREATE 2026-07-19 23:59:59 +08:00（ingested 同刻）",
            "T-00284": "portal/CREATE 2026-07-19 23:59:00 +08:00、REPLY 23:59:30 +08:00",
            "note": "全库 occurred_at < 2026-07-20 00:00:00 +08:00 的最后两张单（BIG-BND-01 除外）",
        },
        "cutoff_boundary": {
            "ticket_key": "helpdesk:BIG-BND-01",
            "event_id": "EVT-HELPDESK-BIG-BND-01-01",
            "event_type": "CREATE",
            "priority": "P1",
            "site": "华东站点",
            "team": "实施一组",
            "occurred_at": "2026-07-20T00:00:00+08:00",
            "ingested_at": "2026-07-20T00:00:30+08:00",
            "role": "唯一发生在 data_cutoff 的事件：使 cutoff = 2026-07-20 00:00:00，从而 05-25..07-13 为 8 个完整周，07-20 为部分周（period_end = cutoff = 周起点）",
            "ok": bnd_ok,
        },
        "golden_rows_in_big": golden_rows_in_big,
        "late_rows_in_big": late_rows_in_big,
        "sample_counts_summary": summary,
        "all_ok": not problems,
        "problems": problems,
    }


def _expected_big(events: Sequence[ParsedEvent], seed: int) -> dict[str, Any]:
    """expected.json for fixtures/big: independent reference engine at scale + hand anchors."""
    weeks = reference_weeks(
        events, label_style="source", include_ticket_lists=False,
        include_overdue_details=False, include_per_site=True,
        include_per_site_lists=False,
    )
    stats = compute_stats(events)
    cutoff = max(e.occurred_utc for e in events)
    materialized = list(weeks.keys())
    engineered = _engineered_big_samples(events)
    min_occ = min(e.occurred_utc for e in events)
    max_ing = max(e.ingested_utc for e in events)
    notes = [
        "人工锚点：05-25 周只有 golden A（新建 1、0/1=0.00%、超时 A 1h）；06-01 周只有 golden+late 的 A–F（新增 4、解决 2、重开 1、期末 4、首响 2/3=66.67%、待定 E、超时 A 169h、D 由 late 回复达标）；这两周的每周与逐站点指标在 self_check 中与 golden/late 的人工答案逐项核对一致。",
        "8 个完整周：2026-05-25、06-01、06-08、06-15、06-22、06-29、07-06、07-13（北京时间周一 00:00 至下周一 00:00，左闭右开）；全部事件 occurred_at < 2026-07-20T00:00:00+08:00（BIG-BND-01 恰为 07-20 00:00:00，是唯一等于边界的行）。",
        "多出的第 9 个物化周 2026-07-20 是部分周：cutoff = MAX(occurred_at) = 2026-07-20 00:00:00（BIG-BND-01）；period_end = cutoff = 周起点；07-20 周期初 = 07-13 周期末、新增 1、解决 0、重开 0、首响 0/0 暂无到期样本、待定 1（BIG-BND-01）、超时清单与 07-13 周相同（或按 period_end 规则同集）。M10 只把 05-25..07-13 当 8 个完整周使用；行数/统计含 07-20 周的 BIG-BND-01。",
        "随机工单（10,440 个 ticket_id、10,500 个 ticket key：60 个跨来源同号各占 2 个 key）只在 06-08..07-13 这 6 个完整周内创建；05-25、06-01 两周没有随机事件；无任何事件早于 2026-05-25T00:00:00+08:00 或晚于 2026-07-20T00:00:00+08:00。",
        "源/站点/团队/优先级：source ∈ helpdesk/email/portal（随机约 50%/25%/25%）；site ∈ 华东站点/华南站点/华北站点（均匀）；team 与 site 固定对应（华东→实施一组、华北→实施二组、华南→实施三组）；priority P1/P2 约 60%/40%。",
        "状态机合法：CREATE 先行；REPLY/RESOLVE 仅 OPEN；REOPEN 仅 RESOLVED；同一工单可多次 REPLY、可多次 RESOLVE→REOPEN；事件 occurred_at 互不相同且按时间升序；重开不重置首响（首响始终是最早 REPLY）。",
        "跨来源同号：T-00001..T-00060 各出现于 2 个 source（30 对 email+portal、15 对 email+helpdesk、15 对 portal+helpdesk），共 60 个 ticket_id / 120 个 ticket key；每个 key 是独立工单（各自 CREATE、属性、状态机），绝不按 ticket_id 合并。",
        "跨周重开：T-00061..T-00210 共 150 个 key：在 06-08..07-06 某周 CREATE/REPLY/RESOLVE，在之后 1 或 2 周 REOPEN（40% 重开后再 REPLY、15% 再 RESOLVE）；重开周不计新增、不重置首响，不因重开进入超时清单。",
        "P2 边界：恰 4h 首响 24 张（T-00211..T-00234，reply = CREATE + 14400s，达标）；超 1 秒首响 24 张（T-00235..T-00258，+14401s，未达标仍进分母）；周日晚（21:00–23:30）创建且未回复 24 张（T-00259..T-00282，创建周待定，不进分母；due = 周一 01:00–03:30 > 创建周 period_end 00:00）。",
        "额外边界：T-00283 helpdesk 07-19 23:59:59 CREATE；T-00284 portal 07-19 23:59:00 CREATE + 23:59:30 REPLY（07-13 周内达标）；BIG-BND-01 helpdesk 华东/一组/P1 CREATE 2026-07-20 00:00:00 +08:00。",
        f"生成方式：seed={seed}；events.csv 行序按 (occurred_at 绝对时刻, source, event_id) 升序；ingested_at = occurred + 30..600s，夹紧到 <= 2026-07-20 00:05:00 +08:00 且 >= occurred_at，不改变归周（归周只按 occurred_at）。",
        "expected 的周/站点数字由 src/generate.py 内独立参考引擎 reference_weeks 计算（不导入被测 src/load.py、src/timeutil.py、sql/views；规则与 EXPECTED_RULES 一致）；因规模较大，省略 closing/首响分子分母票列表与超时明细，保留每周/逐站点计数、待定票列表与超时票列表（tickets）。",
    ]
    extra = {
        "big_profile": {
            "seed": seed,
            "random_ticket_id_range": "T-00001..T-10440",
            "random_ticket_ids": 10440,
            "random_ticket_keys": 10500,
            "hand_made_ticket_ids": ["T-00283", "T-00284", "BIG-BND-01"],
            "golden_ticket_ids": ["A", "B", "C", "D", "E", "F"],
            "random_created_weeks": list(BIG_RANDOM_WEEKS),
            "required_full_weeks": list(BIG_WEEKS),
            "full_week_count": 8,
            "materialized_week_count": len(materialized),
            "partial_week": materialized[-1],
            "partial_week_reason": "BIG-BND-01 CREATE at 2026-07-20T00:00:00+08:00 makes data_cutoff = 07-20 00:00:00; week 07-20 is materialised as partial with period_end = week start = cutoff.",
            "cutoff": iso_bj(cutoff),
            "occurred_window": [iso_bj(min_occ), iso_bj(max(e.occurred_utc for e in events))],
            "ingested_window": [iso_bj(min(e.ingested_utc for e in events)), iso_bj(max_ing)],
            "site_list": list(SITES),
            "team_list": list(TEAMS),
            "source_list": list(SOURCES),
            "priority_list": list(PRIORITIES),
            "event_type_counts": stats["event_type_counts"],
            "distinct_tickets": stats["distinct_tickets"],
            "distinct_ticket_keys": stats["distinct_ticket_keys"],
            "event_rows": stats["event_rows"],
            "per_week_rows": stats["per_week_rows"],
            "per_week_new_tickets": stats["per_week_new_tickets"],
            "golden_late_weeks_hand_checked": {
                "2026-05-25": "= golden 05-25：期初 0、新增 1（A）、解决 0、重开 0、期末 1；首响 0/1=0.00%；待定 0；超时 [helpdesk:A] 1h",
                "2026-06-01": "= late 06-01：期初 1、新增 4（B,C,D,E）、解决 2（B,C）、重开 1（C）、期末 4（A,C,D,E）；首响 2/3=66.67%（B,D）；待定 1（E）；超时 [helpdesk:A] 169h；D 的 REPLY 来自 late",
            },
            "engineered_samples": engineered,
            "import_order": "big 自包含，可单独导入；若按 golden → late → big 顺序导入同一库：重复的 12 行（golden 11 行 + late 1 行）按 (source, event_id) 相同且内容一致跳过（skip），不重复计数；新增 10,500+T 边界等其余行入库。",
            "omitted_lists": "为避免超出可读规模，expected 不列出 closing_open_tickets 与 first_response 分子/分母票列表，也不列超时明细 details；保留每周/逐站点计数、pending_tickets 与 overdue_unanswered.tickets。",
        },
    }
    return _expected_doc(
        "big",
        title="Big 规模夹具：8 个完整周 + 10,500 个随机 ticket key + golden/late 内嵌 + 手工边界单",
        source_file="events.csv",
        applies_to=["big"],
        data_cutoff=iso_bj(cutoff),
        materialized_weeks=materialized,
        weeks=weeks,
        label_style="source",
        computed_by=(
            "large-scale reference answers computed by the independent reference_weeks engine "
            "in src/generate.py (cutoff / partial-week / first-response / pending / overdue rules "
            "reimplemented from the plan; does not import src/load.py, src/timeutil.py or sql/views); "
            "weeks 2026-05-25 and 2026-06-01 are additionally hand-checked against fixtures/golden "
            "and fixtures/late inside self_check"
        ),
        notes=notes,
        extra=extra,
    )


def build_expected(name: str, parsed: Sequence[ParsedEvent], csv_text: str,
                   seed: int = DEFAULT_SEED,
                   parse_errors: Sequence[str] | None = None,
                   validate_errors: Sequence[str] | None = None) -> dict[str, Any]:
    """Build the expected.json document for any fixture name."""
    parse_errors = list(parse_errors or [])
    validate_errors = list(validate_errors or [])
    doc: dict[str, Any]
    if name == "golden":
        doc = _expected_golden()
    elif name == "late":
        doc = _expected_late()
    elif name == "pending":
        doc = _expected_pending()
    elif name == "edge":
        doc = _expected_edge()
    elif name == "pending_only":
        doc = _expected_pending_only()
    elif name == "boundary":
        doc = _expected_boundary()
    elif name == "custom_week":
        doc = _expected_custom_week()
    elif name == "big":
        doc = _expected_big(parsed, seed)
    elif name == "conflict":
        doc = _expected_conflict(csv_text, parsed, parse_errors)
    elif name == "bad_mixed":
        doc = _expected_bad_mixed(csv_text, parsed, parse_errors, validate_errors)
    else:
        raise ValueError(f"unknown fixture: {name!r}")
    if doc.get("kind") == "rejected_batch":
        # rejected batches publish nothing; expose the state week list at top level too
        doc.setdefault("materialized_weeks", list(doc.get("state", {}).get("materialized_weeks", [])))
    return _attach_machine_fields(doc, name, parsed, csv_text, seed)


# === PART3E ===
# ---------------------------------------------------------------------------
# Machine-readable expected.json extras: csv / batches / state (lead schema)
# ---------------------------------------------------------------------------
SITE_CODES = {"华东站点": "east", "华南站点": "south", "华北站点": "north"}
TEAM_CODES = {"实施一组": "team1", "实施二组": "team2", "实施三组": "team3"}

FIXTURE_TITLES = {
    "golden": "Golden 周 2026-06-01（计划 §5 的 A–F）",
    "late": "Late 补录：D 的迟到 REPLY（导入 golden 之后生效）",
    "big": "Big 规模夹具：8 个完整周 + 10,500 个随机 ticket key + golden/late 内嵌 + 手工边界单",
    "pending": "Pending 待定样本：2 张 P2 周日深夜创建、周末未到期（分母 0）",
    "edge": "Edge 边界样本：跨来源同号、跨周重开、P2 恰 4h/+1s、待定、混合时区与周界",
    "pending_only": "场景 pending_only：单张 P2 待定工单（部分周，0/0 暂无到期样本）",
    "conflict": "场景 conflict：golden 之后追加同键不同内容 + 合法新单 G → 整批拒绝",
    "bad_mixed": "场景 bad_mixed：合法新单 H/I + 8 类坏行混在同一批 → 整批 blocked",
    "custom_week": "场景 custom_week：两周手工可核验（跨来源同号、跨周重开、P2 4h/+1s、待定、超时）",
    "boundary": "场景 boundary：周日 23:59:59 与周一 00:00:00 的事件归周边界，cutoff 恰为周一 00:00:00",
}

FIXTURE_IMPORT_ORDER = (
    "golden", "late", "big", "pending", "edge",
    "pending_only", "conflict", "bad_mixed", "custom_week", "boundary",
)


def fixture_rel_path(name: str) -> str:
    """Repo-relative path of a fixture's events.csv (scenario fixtures live under fixtures/scenarios/)."""
    if name in SCENARIO_FIXTURES:
        return f"fixtures/scenarios/{name}/events.csv"
    return f"fixtures/{name}/events.csv"


def _utc_z(dt: datetime) -> str:
    """Format an aware datetime as UTC ISO-8601 with trailing Z (whole seconds kept)."""
    u = dt.astimezone(UTC)
    if u.microsecond:
        return u.strftime("%Y-%m-%dT%H:%M:%S.%f").rstrip("0").rstrip(".") + "Z"
    return u.strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------------------------------------------------------------------------
# Batches: expected loader outcome per import scenario (verified against
# src/rules.py plan_batch on 2026-12-28; the generator itself never imports it).
# row_no = physical CSV line number (header is line 1); data_row = 1-based data row.
# ---------------------------------------------------------------------------

_CONFLICT_BATCH_REJECT_ROWS_AFTER_GOLDEN = [
    (0, None, "BATCH_REJECTED", None,
     "whole batch rejected: 2 invalid/conflicting row(s), 1 valid row(s) blocked, 0 duplicate row(s); no events or version were published"),
    (2, 1, "CONFLICT_KEY_CONTENT", None,
     "event key helpdesk:EVT-HELPDESK-B-02 already exists with different content; overwriting is forbidden"),
    (3, 2, "BLOCKED_BY_BATCH", None,
     "valid row withheld: the batch was rejected because of 2 invalid row(s); nothing was published"),
    (4, 3, "CONFLICT_KEY_CONTENT", None,
     "event key helpdesk:EVT-HELPDESK-E-01 already exists with different content; overwriting is forbidden"),
]

_CONFLICT_BATCH_REJECT_ROWS_STANDALONE = [
    (0, None, "BATCH_REJECTED", None,
     "whole batch rejected: 1 invalid/conflicting row(s), 2 valid row(s) blocked, 0 duplicate row(s); no events or version were published"),
    (2, 1, "MISSING_CREATE", "event_type",
     "REPLY for ticket helpdesk:B without an earlier CREATE event"),
    (3, 2, "BLOCKED_BY_BATCH", None,
     "valid row withheld: the batch was rejected because of 1 invalid row(s); nothing was published"),
    (4, 3, "BLOCKED_BY_BATCH", None,
     "valid row withheld: the batch was rejected because of 1 invalid row(s); nothing was published"),
]

# (physical row_no, error_code, field_name, message) recorded in reject_row by src/load.py
_BAD_MIXED_REJECT_ROWS = [
    (0, "BATCH_REJECTED", None,
     "whole batch rejected: 9 invalid/conflicting row(s), 9 valid row(s) blocked, 0 duplicate row(s); no events or version were published"),
    (2, "BLOCKED_BY_BATCH", None,
     "valid row withheld: the batch was rejected because of 9 invalid row(s); nothing was published"),
    (3, "BLOCKED_BY_BATCH", None,
     "valid row withheld: the batch was rejected because of 9 invalid row(s); nothing was published"),
    (4, "BLOCKED_BY_BATCH", None,
     "valid row withheld: the batch was rejected because of 9 invalid row(s); nothing was published"),
    (5, "MALFORMED_ROW", None, "expected 9 columns, got 8; missing: ingested_at"),
    (6, "INVALID_OCCURRED_AT", "occurred_at",
     "occurred_at: missing explicit UTC offset: '2026-06-05T12:00:00'"),
    (7, "INVALID_PRIORITY", "priority", "unknown priority: 'P3'; expected P1 or P2"),
    (8, "MISSING_CREATE", "event_type",
     "RESOLVE for ticket helpdesk:M without an earlier CREATE event"),
    (9, "BLOCKED_BY_BATCH", None,
     "valid row withheld: the batch was rejected because of 9 invalid row(s); nothing was published"),
    (10, "AMBIGUOUS_ORDER", "occurred_at",
     "ticket helpdesk:N has 2 events at 2026-06-05 15:10:00 (Asia/Shanghai); ordering is ambiguous"),
    (11, "AMBIGUOUS_ORDER", "occurred_at",
     "ticket helpdesk:N has 2 events at 2026-06-05 15:10:00 (Asia/Shanghai); ordering is ambiguous"),
    (12, "BLOCKED_BY_BATCH", None,
     "valid row withheld: the batch was rejected because of 9 invalid row(s); nothing was published"),
    (13, "BLOCKED_BY_BATCH", None,
     "valid row withheld: the batch was rejected because of 9 invalid row(s); nothing was published"),
    (14, "BLOCKED_BY_BATCH", None,
     "valid row withheld: the batch was rejected because of 9 invalid row(s); nothing was published"),
    (15, "INVALID_TRANSITION", "event_type",
     "REPLY on ticket helpdesk:O while state=resolved; REPLY requires an open ticket"),
    (16, "BLOCKED_BY_BATCH", None,
     "valid row withheld: the batch was rejected because of 9 invalid row(s); nothing was published"),
    (17, "INVALID_TRANSITION", "event_type",
     "REOPEN on ticket helpdesk:P while state=open; REOPEN requires a resolved ticket"),
    (18, "BLOCKED_BY_BATCH", None,
     "valid row withheld: the batch was rejected because of 9 invalid row(s); nothing was published"),
    (19, "ATTRIBUTE_CHANGE", None,
     "ticket helpdesk:Q attribute change is not allowed mid-ticket: got site=north, team=team1, priority=P1; CREATE fixed site=east, team=team1, priority=P1"),
]


def _reject_row(row_no: int, data_row: int | None, code: str, field_name: str | None,
                message: str) -> dict[str, Any]:
    return {
        "row_no": row_no,
        "data_row": data_row,
        "error_code": code,
        "field_name": field_name,
        "message": message,
    }


def _clean_batch(name: str, csv_text: str, parsed: Sequence[ParsedEvent], *,
                 scenario: str, canonical: bool, **extra: Any) -> dict[str, Any]:
    batch: dict[str, Any] = {
        "file": fixture_rel_path(name),
        "sha256": _sha256_text(csv_text),
        "scenario": scenario,
        "canonical": canonical,
        "input_rows": _raw_data_row_count(csv_text),
        "new_rows": len(parsed),
        "duplicate_rows": 0,
        "rejected_rows": 0,
        "blocked_rows": 0,
        "outcome": "committed",
        "error_code": None,
        "reject_rows": [],
    }
    batch.update(extra)
    return batch


def _build_batches(name: str, csv_text: str, parsed: Sequence[ParsedEvent],
                   ) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    """Return (batches, batch_views) for the expected.json machine schema.

    canonical batch = the scenario a validator should normally replay:
      * golden / big / pending / edge / scenarios: standalone (fresh DB);
      * late: after golden; conflict: after golden; bad_mixed: standalone.
    All supported scenarios are also exposed under batch_views[scenario].
    """
    sha = _sha256_text(csv_text)
    rows = _raw_data_row_count(csv_text)
    if name == "late":
        b = _clean_batch(
            name, csv_text, parsed, scenario="after_golden", canonical=True,
            applies_to=["golden", "late"], after="fixtures/golden",
            note="late 只有 D 的 REPLY；必须先导入 fixtures/golden（A–F 11 行）再导入本批；本批 1 行新增，state 为 golden+late 最终态。",
        )
        return [b], {"after_golden": b}
    if name == "big":
        g_parsed, _ = parse_csv_text(render_fixture_csv("golden"))
        l_parsed, _ = parse_csv_text(render_fixture_csv("late"))
        prior_keys = {(e.source, e.event_id) for e in list(g_parsed) + list(l_parsed)}
        dup = sum(1 for e in parsed if (e.source, e.event_id) in prior_keys)
        standalone = _clean_batch(
            name, csv_text, parsed, scenario="standalone", canonical=True,
            note="big 自包含（golden 11 行 + late 1 行 + 随机工单 + 手工边界单），可在空库单独导入：本批全部行新增。",
        )
        after = _clean_batch(
            name, csv_text, parsed, scenario="after_golden_late", canonical=False,
            applies_to=["golden", "late", "big"], after="fixtures/golden + fixtures/late",
            new_rows=len(parsed) - dup, duplicate_rows=dup,
            note=(
                f"若按 golden → late → big 顺序导入同一库：big 中与已入库 golden/late 完全相同的 {dup} 行"
                "（相同 (source,event_id) 且内容一致）作为重复事件跳过，不计入新增；其余行新增入库。"
            ),
        )
        return [standalone, after], {"standalone": standalone, "after_golden_late": after}
    if name == "conflict":
        after = {
            "file": fixture_rel_path(name),
            "sha256": sha,
            "scenario": "after_golden",
            "canonical": True,
            "applies_to": ["golden", "conflict"],
            "after": "fixtures/golden",
            "input_rows": rows,
            "new_rows": 0,
            "duplicate_rows": 0,
            "rejected_rows": 2,
            "blocked_rows": 1,
            "outcome": "rejected",
            "error_code": "BATCH_REJECTED",
            "error_message": "whole batch rejected: 2 invalid/conflicting row(s), 1 valid row(s) blocked, 0 duplicate row(s); no events or version were published",
            "reject_rows": [_reject_row(rn, dr, c, f, m) for rn, dr, c, f, m in _CONFLICT_BATCH_REJECT_ROWS_AFTER_GOLDEN],
            "note": (
                "推荐流程：先导入 golden，再导入 conflict。B-02 与 E-01 与库内同键事件内容冲突（2 行 rejected）；"
                "合法新单 G 被同批阻塞（1 行 blocked）；整批 rejected，published_rows=0，库内状态仍为 golden。"
            ),
        }
        standalone = {
            "file": fixture_rel_path(name),
            "sha256": sha,
            "scenario": "standalone",
            "canonical": False,
            "input_rows": rows,
            "new_rows": 0,
            "duplicate_rows": 0,
            "rejected_rows": 1,
            "blocked_rows": 2,
            "outcome": "rejected",
            "error_code": "BATCH_REJECTED",
            "error_message": "whole batch rejected: 1 invalid/conflicting row(s), 2 valid row(s) blocked, 0 duplicate row(s); no events or version were published",
            "reject_rows": [_reject_row(rn, dr, c, f, m) for rn, dr, c, f, m in _CONFLICT_BATCH_REJECT_ROWS_STANDALONE],
            "note": "未导入 golden 时单独导入 conflict：3 行里 B 的首事件是 REPLY（缺 CREATE 上下文）被拒，G 与 E 行被阻塞；同样整批 rejected。",
        }
        return [after, standalone], {"after_golden": after, "standalone": standalone}
    if name == "bad_mixed":
        b = {
            "file": fixture_rel_path(name),
            "sha256": sha,
            "scenario": "standalone",
            "canonical": True,
            "applies_to": ["bad_mixed"],
            "after": None,
            "input_rows": rows,
            "new_rows": 0,
            "duplicate_rows": 0,
            "rejected_rows": 9,
            "blocked_rows": 9,
            "outcome": "rejected",
            "error_code": "BATCH_REJECTED",
            "error_message": "whole batch rejected: 9 invalid/conflicting row(s), 9 valid row(s) blocked, 0 duplicate row(s); no events or version were published",
            "reject_rows": [
                _reject_row(rn, (rn - 1) if rn >= 2 else None, c, f, m)
                for rn, c, f, m in _BAD_MIXED_REJECT_ROWS
            ],
            "note": (
                "bad_mixed 可单独导入，或在任意已入库数据之后作为新批次导入：两种场景均整批 rejected（0 行入库）。"
                "reject_rows 为 src/load.py 写入 reject_row 表的完整内容：row_no=0 的 BATCH_REJECTED + 9 行 rejected + 9 行 blocked。"
            ),
        }
        return [b], {"standalone": b}
    if name in SCENARIO_FIXTURES:
        b = _clean_batch(
            name, csv_text, parsed, scenario="standalone", canonical=True,
            applies_to=[name], after=None,
            note="独立场景夹具：可在空库单独导入（--file 指向该文件）；所有行均合法并新增入库。",
        )
        return [b], {"standalone": b}
    b = _clean_batch(
        name, csv_text, parsed, scenario="standalone", canonical=True,
        applies_to=[name], after=None,
        note="独立夹具：在空库单独导入，全部行新增入库。",
    )
    return [b], {"standalone": b}


# ---------------------------------------------------------------------------
# state: machine-readable weekly aggregation keyed by site_code / team_code
# (lead's validate.py schema).  Built from the independent reference engine.
# ---------------------------------------------------------------------------

def _agg_totals(bucket: dict[str, Any], labels: dict[str, list[str]], *,
                include_lists: bool) -> dict[str, Any]:
    """Flatten one weekly bucket (total / site / team) into state totals keys."""
    fr = bucket["first_response"]
    od = bucket["overdue_unanswered"]
    if include_lists:
        new_list = sorted(labels["new"])
        resolved_list = sorted(labels["resolved"])
        reopened_list = sorted(labels["reopened"])
        closing_list = list(bucket["closing_open_tickets"])
        met_list = list(fr["numerator_tickets"])
        due_list = list(fr["denominator_tickets"])
    else:
        new_list, resolved_list, reopened_list = [], [], []
        closing_list, met_list, due_list = [], [], []
    return {
        "open_at_start": bucket["opening_open"],
        "new_tickets": bucket["new_tickets"],
        "resolved_count": bucket["resolved"],
        "reopened_count": bucket["reopened"],
        "open_at_end": bucket["closing_open"],
        "first_reply_met": fr["numerator"],
        "first_reply_due": fr["denominator"],
        "first_reply_pending": fr["pending"],
        "overdue_unreplied": od["count"],
        "first_reply_rate": {
            "numerator": fr["numerator"],
            "denominator": fr["denominator"],
            "rate_percent": fr["rate_percent"],
            "display": fr["display"],
        },
        "conservation_ok": bool(bucket["conservation"]["balanced"]),
        "new_tickets_list": new_list,
        "resolved_list": resolved_list,
        "reopened_list": reopened_list,
        "closing_open_tickets": closing_list,
        "pending_tickets": list(bucket["pending_tickets"]),
        "overdue_tickets": list(od["tickets"]),
        "met_tickets": met_list,
        "due_tickets": due_list,
    }


def _state_event_labels(events: Sequence[ParsedEvent], label_style: str,
                        weeks: Sequence[str]) -> dict[str, dict[str, Any]]:
    """Per-week new / resolved / reopened ticket labels by week attribution (occurred_at)."""
    labels: dict[str, dict[str, Any]] = {
        w: {
            "new": [], "resolved": [], "reopened": [],
            "by_site": {s: {"new": [], "resolved": [], "reopened": []} for s in SITES},
            "by_team": {t: {"new": [], "resolved": [], "reopened": []} for t in TEAMS},
        }
        for w in weeks
    }
    tickets: dict[tuple[str, str], list[ParsedEvent]] = {}
    for ev in events:
        tickets.setdefault(ev.ticket_key, []).append(ev)
    for key in sorted(tickets):
        rows = sorted(tickets[key], key=lambda e: (e.occurred_utc, e.event_id))
        create = rows[0]
        label = _ticket_label(create.source, create.ticket_id, label_style)
        week = beijing_week_of(create.occurred_bj)
        for bucket in (labels[week], labels[week]["by_site"][create.site],
                       labels[week]["by_team"][create.team]):
            bucket["new"].append(label)
        for ev in rows[1:]:
            kind = {"RESOLVE": "resolved", "REOPEN": "reopened"}.get(ev.event_type)
            if kind is None:
                continue
            w = beijing_week_of(ev.occurred_bj)
            for bucket in (labels[w], labels[w]["by_site"][ev.site], labels[w]["by_team"][ev.team]):
                bucket[kind].append(label)
    for entry in labels.values():
        entry["new"].sort()
        entry["resolved"].sort()
        entry["reopened"].sort()
        for group in ("by_site", "by_team"):
            for bucket in entry[group].values():
                for k in ("new", "resolved", "reopened"):
                    bucket[k].sort()
    return labels


def _state_from_reference(events: Sequence[ParsedEvent], *, label_style: str,
                          include_lists: bool = True,
                          lists_note: str | None = None) -> dict[str, Any]:
    """Build the machine-readable state block from the independent reference engine."""
    if not events:
        return {
            "cutoff_utc": None,
            "cutoff_local": None,
            "ticket_count": 0,
            "distinct_ticket_ids": 0,
            "event_count": 0,
            "materialized_weeks": [],
            "lists_included": include_lists,
            "weeks": [],
        }
    cutoff = max(e.occurred_utc for e in events)
    ref = reference_weeks(
        events, label_style=label_style,
        include_ticket_lists=include_lists, include_overdue_details=include_lists,
        include_per_site=True, include_per_site_lists=include_lists,
    )
    weeks = list(ref.keys())
    labels = _state_event_labels(events, label_style, weeks)
    # Per-team buckets: re-run the same reference engine with each event's site
    # replaced by its team name, so per_team gets exactly the same rule engine
    # (team <-> site is 1:1 in golden/big, but edge/custom_week mix them).
    team_events = [replace(e, site=e.team) for e in events]
    team_ref = reference_weeks(
        team_events, label_style=label_style, site_order=list(TEAMS),
        include_ticket_lists=include_lists, include_overdue_details=include_lists,
        include_per_site=True, include_per_site_lists=include_lists,
    )
    weeks_out: list[dict[str, Any]] = []
    for week in weeks:
        entry = ref[week]
        wl = labels[week]
        totals = _agg_totals(entry, wl, include_lists=include_lists)
        per_site: dict[str, Any] = {}
        for site in SITES:
            per_site[SITE_CODES[site]] = {
                "site_name": site,
                **_agg_totals(entry["per_site"][site], wl["by_site"][site],
                              include_lists=include_lists),
            }
        per_team: dict[str, Any] = {}
        for team in TEAMS:
            per_team[TEAM_CODES[team]] = {
                "team_name": team,
                **_agg_totals(team_ref[week]["per_site"][team], wl["by_team"][team],
                              include_lists=include_lists),
            }
        weeks_out.append({
            "week_start": week,
            "week_end": entry["week_end"],
            "week_end_utc": _utc_z(week_end_dt(week).astimezone(UTC)),
            "period_end_utc": _utc_z(parse_ts(entry["period_end"])),
            "period_end_local": entry["period_end_local"],
            "is_complete": entry["is_complete"],
            "totals": totals,
            "per_site": per_site,
            "per_team": per_team,
        })
    state: dict[str, Any] = {
        "cutoff_utc": _utc_z(cutoff),
        "cutoff_local": local_text(cutoff),
        "ticket_count": len({e.ticket_key for e in events}),
        "distinct_ticket_ids": len({e.ticket_id for e in events}),
        "event_count": len(events),
        "materialized_weeks": weeks,
        "lists_included": include_lists,
        "weeks": weeks_out,
    }
    if lists_note:
        state["lists_note"] = lists_note
    return state


def _attach_machine_fields(doc: dict[str, Any], name: str,
                           parsed: Sequence[ParsedEvent], csv_text: str,
                           seed: int) -> dict[str, Any]:
    """Attach the lead-schema machine-readable fields: seed / csv / batches / state."""
    is_big = name == "big"
    rows = _raw_data_row_count(csv_text)
    doc["seed"] = seed if is_big else None
    doc["seed_note"] = (
        f"seed={seed}；big 的随机工单、跨来源对、重开/P2 边界样本与行序完全由该种子决定"
        if is_big else
        "本夹具为手工固定数据，seed 不影响输出；保留 seed 字段（null）以统一 expected.json schema。"
    )
    doc["csv"] = {
        "file": "events.csv",
        "path": fixture_rel_path(name),
        "header": list(HEADER),
        "data_rows": rows,
        "parsed_rows": len(parsed),
        "encoding": "UTF-8 (no BOM)",
        "line_endings": "LF",
        "sha256": _sha256_text(csv_text),
        "bytes": len(csv_text.encode("utf-8")),
    }
    if "expected_result" not in doc:
        doc["expected_result"] = "committed"
    batches, views = _build_batches(name, csv_text, parsed)
    doc["batches"] = batches
    doc["batch_views"] = views
    label_style = doc.get("label_style", "ticket_id")
    if name == "late":
        g_parsed, _ = parse_csv_text(render_fixture_csv("golden"))
        combined = sorted(list(g_parsed) + list(parsed),
                          key=lambda e: (e.occurred_utc, e.source, e.event_id))
        doc["state"] = _state_from_reference(combined, label_style=label_style, include_lists=True)
        doc["intermediate_state"] = _state_from_reference(g_parsed, label_style=label_style, include_lists=True)
        doc["state_note"] = "state = golden + late 应用后的最终态；intermediate_state = 仅 golden 导入后的首态。"
    elif name == "conflict":
        g_parsed, _ = parse_csv_text(render_fixture_csv("golden"))
        doc["state"] = _state_from_reference(g_parsed, label_style="ticket_id", include_lists=True)
        doc["state_source"] = "fixtures/golden"
        doc["state_equals"] = "golden"
        doc["state_note"] = "conflict 整批被拒绝后库内状态 = golden 导入完成后的状态（完全不变）。"
    elif name == "bad_mixed":
        doc["state"] = _state_from_reference([], label_style="ticket_id", include_lists=True)
        doc["state_source"] = "empty"
        doc["state_equals"] = "empty"
        doc["state_note"] = "bad_mixed 整批 blocked；若在空库首次导入，状态仍为空态（0 工单/0 事件/0 周）。"
    elif is_big:
        doc["state"] = _state_from_reference(
            parsed, label_style=label_style, include_lists=False,
            lists_note=(
                "规模夹具：为避免列出上万工单，new/resolved/reopened/closing/met/due 列表留空（[]），"
                "以计数与 pending_tickets/overdue_tickets 为准；如需完整列表可用 reference_weeks 复算。"
            ),
        )
    else:
        doc["state"] = _state_from_reference(parsed, label_style=label_style, include_lists=True)
    return doc


# === PART3E-B ===
# ---------------------------------------------------------------------------
# Self-check: independent direct tally + hand-answer anchors + contract checks
# ---------------------------------------------------------------------------

def _has_utc_offset(text: str) -> bool:
    """True when an ISO-8601 timestamp string ends with Z or a +/-HH:MM offset."""
    if text.endswith("Z"):
        return True
    if len(text) >= 6 and text[-6] in "+-" and text[-3] == ":":
        return True
    return False


def _tally_blank() -> dict[str, Any]:
    return {
        "opening": 0, "new": 0, "resolved": 0, "reopened": 0, "closing": 0,
        "num": 0, "den": 0,
        "new_list": [], "resolved_list": [], "reopened_list": [], "closing_list": [],
        "met_list": [], "due_list": [], "pending_list": [], "overdue_list": [],
    }


def _simple_tally(events: Sequence[ParsedEvent], weeks: Sequence[str],
                  label_style: str) -> dict[str, Any]:
    """Direct per-week tally used to cross-check state (does not call reference_weeks).

    Replays the state machine per (source, ticket_id) and counts every quantity
    straight from the rules; returns per-week total / per-site / per-team buckets
    with counts and ticket lists.
    """
    cutoff = max(e.occurred_utc for e in events)
    rows_by_key: dict[tuple[str, str], list[ParsedEvent]] = {}
    for ev in events:
        rows_by_key.setdefault(ev.ticket_key, []).append(ev)
    for rows in rows_by_key.values():
        rows.sort(key=lambda e: (e.occurred_utc, e.event_id))
    out: dict[str, Any] = {
        w: {"total": _tally_blank(),
            "site": {s: _tally_blank() for s in SITES},
            "team": {t: _tally_blank() for t in TEAMS}}
        for w in weeks
    }
    for key, rows in rows_by_key.items():
        create = rows[0]
        due = create.occurred_utc + timedelta(seconds=TARGET_SECONDS[create.priority])
        label = _ticket_label(create.source, create.ticket_id, label_style)
        for w in weeks:
            ws = week_start_dt(w).astimezone(UTC)
            we = week_end_dt(w).astimezone(UTC)
            pe = min(we, cutoff)
            be = [e for e in rows if e.occurred_utc < we]
            if not be:
                continue
            bs = [e for e in be if e.occurred_utc < ws]
            open_start = (replay_states([e.event_type for e in bs]) == "OPEN") if bs else False
            open_end = replay_states([e.event_type for e in be]) == "OPEN"
            new = ws <= create.occurred_utc < we
            resolved_events = [e for e in be if e.occurred_utc >= ws and e.event_type == "RESOLVE"]
            reopened_events = [e for e in be if e.occurred_utc >= ws and e.event_type == "REOPEN"]
            replies = [e.occurred_utc for e in be if e.event_type == "REPLY"]
            first = min(replies) if replies else None
            responded = first is not None
            due_end = due <= pe
            hit = responded and first <= due
            pending = new and not responded and not due_end
            overdue = open_end and not responded and due_end
            for bucket in (out[w]["total"], out[w]["site"][create.site],
                           out[w]["team"][create.team]):
                if open_start:
                    bucket["opening"] += 1
                if new:
                    bucket["new"] += 1
                    bucket["new_list"].append(label)
                for _ev in resolved_events:
                    bucket["resolved"] += 1
                    bucket["resolved_list"].append(label)
                for _ev in reopened_events:
                    bucket["reopened"] += 1
                    bucket["reopened_list"].append(label)
                if open_end:
                    bucket["closing"] += 1
                    bucket["closing_list"].append(label)
                if new and hit:
                    bucket["num"] += 1
                    bucket["met_list"].append(label)
                if new and (responded or due_end):
                    bucket["den"] += 1
                    bucket["due_list"].append(label)
                if pending:
                    bucket["pending_list"].append(label)
                if overdue:
                    bucket["overdue_list"].append(label)
    for entry in out.values():
        for bucket in [entry["total"]] + list(entry["site"].values()) + list(entry["team"].values()):
            bucket["new_list"].sort()
            bucket["resolved_list"].sort()
            bucket["reopened_list"].sort()
            bucket["closing_list"].sort()
            bucket["met_list"].sort()
            bucket["due_list"].sort()
            bucket["pending_list"].sort()
            bucket["overdue_list"].sort()
    return out


_STATE_COUNT_KEYS = (
    ("open_at_start", "opening"),
    ("new_tickets", "new"),
    ("resolved_count", "resolved"),
    ("reopened_count", "reopened"),
    ("open_at_end", "closing"),
    ("first_reply_met", "num"),
    ("first_reply_due", "den"),
    ("first_reply_pending", "pending_list"),
    ("overdue_unreplied", "overdue_list"),
)

_STATE_LIST_KEYS = (
    ("new_tickets_list", "new_list"),
    ("resolved_list", "resolved_list"),
    ("reopened_list", "reopened_list"),
    ("closing_open_tickets", "closing_list"),
    ("met_tickets", "met_list"),
    ("due_tickets", "due_list"),
)


def _bucket_diffs(bucket: dict[str, Any], tally: dict[str, Any],
                  lists_included: bool) -> list[str]:
    """Compare one state bucket (totals / site / team) with the direct tally."""
    diffs: list[str] = []
    for st_key, t_key in _STATE_COUNT_KEYS:
        want = len(tally[t_key]) if t_key.endswith("_list") else tally[t_key]
        if bucket[st_key] != want:
            diffs.append(f"{st_key}={bucket[st_key]}!={want}")
    if lists_included:
        for st_key, t_key in _STATE_LIST_KEYS:
            have = sorted(bucket[st_key])
            want = sorted(tally[t_key])
            if have != want:
                diffs.append(f"{st_key} ({len(have)} vs {len(want)})")
    if sorted(bucket["pending_tickets"]) != sorted(tally["pending_list"]):
        diffs.append("pending_tickets")
    if sorted(bucket["overdue_tickets"]) != sorted(tally["overdue_list"]):
        diffs.append("overdue_tickets")
    return diffs


def _rate_and_conservation_problem(t: dict[str, Any]) -> str | None:
    """Validate rate/display, conservation, and count<->list consistency of one bucket."""
    fr = t["first_reply_rate"]
    if fr["denominator"] == 0:
        if not (fr["numerator"] == 0 and fr["rate_percent"] is None
                and fr["display"] == "暂无到期样本"):
            return f"zero-denominator rate {fr!r}"
    else:
        rate = round(fr["numerator"] * 100.0 / fr["denominator"], 2)
        if fr["numerator"] > fr["denominator"]:
            return f"numerator>denominator {fr!r}"
        if fr["rate_percent"] != rate:
            return f"rate_percent {fr['rate_percent']!r} != {rate}"
        if fr["display"] != f"{fr['numerator']}/{fr['denominator']} = {rate:.2f}%":
            return f"display {fr['display']!r}"
    if t["open_at_start"] + t["new_tickets"] - t["resolved_count"] + t["reopened_count"] != t["open_at_end"]:
        return "conservation arithmetic broken"
    if not t["conservation_ok"]:
        return "conservation_ok is False"
    if t["first_reply_pending"] != len(t["pending_tickets"]):
        return "first_reply_pending != len(pending_tickets)"
    if t["overdue_unreplied"] != len(t["overdue_tickets"]):
        return "overdue_unreplied != len(overdue_tickets)"
    if t["first_reply_met"] > t["first_reply_due"]:
        return "first_reply_met > first_reply_due"
    return None


def _state_checks(events: Sequence[ParsedEvent], state: dict[str, Any],
                  expected: dict[str, Any], label_style: str, add, eq) -> None:
    """Cross-check the machine-readable state against a direct tally and hand answers."""
    weeks = list(state["materialized_weeks"])
    eq("state.materialized_weeks_vs_expected", weeks, expected["materialized_weeks"])
    if not events:
        eq("state.empty.weeks", state["weeks"], [])
        eq("state.empty.ticket_count", state["ticket_count"], 0)
        eq("state.empty.event_count", state["event_count"], 0)
        eq("state.empty.cutoff", state["cutoff_utc"], None)
        return
    cutoff = max(e.occurred_utc for e in events)
    eq("state.cutoff_utc", state["cutoff_utc"], _utc_z(cutoff))
    eq("state.cutoff_local", state["cutoff_local"], local_text(cutoff))
    eq("state.ticket_count", state["ticket_count"], len({e.ticket_key for e in events}))
    eq("state.distinct_ticket_ids", state["distinct_ticket_ids"], len({e.ticket_id for e in events}))
    eq("state.event_count", state["event_count"], len(events))
    eq("state.weeks_count", len(state["weeks"]), len(weeks))
    tally = _simple_tally(events, weeks, label_style)
    lists_included = bool(state["lists_included"])
    count_keys = [k for k, _ in _STATE_COUNT_KEYS]
    for w in state["weeks"]:
        wk = w["week_start"]
        tw = tally[wk]
        d = _bucket_diffs(w["totals"], tw["total"], lists_included)
        add(f"state.{wk}.totals_vs_direct_tally", not d, "; ".join(d[:6]))
        d = []
        for site in SITES:
            code = SITE_CODES[site]
            sb = w["per_site"][code]
            diff = _bucket_diffs(sb, tw["site"][site], lists_included)
            if sb.get("site_name") != site:
                diff.append(f"site_name={sb.get('site_name')!r}")
            d.extend(f"{code}: {x}" for x in diff)
        add(f"state.{wk}.per_site_vs_direct_tally", not d, "; ".join(d[:6]))
        d = []
        for team in TEAMS:
            code = TEAM_CODES[team]
            tb = w["per_team"][code]
            diff = _bucket_diffs(tb, tw["team"][team], lists_included)
            if tb.get("team_name") != team:
                diff.append(f"team_name={tb.get('team_name')!r}")
            d.extend(f"{code}: {x}" for x in diff)
        add(f"state.{wk}.per_team_vs_direct_tally", not d, "; ".join(d[:6]))
        # per-site and per-team sums must equal totals
        bad: list[str] = []
        for k in count_keys:
            for grp, codes in (("per_site", [SITE_CODES[s] for s in SITES]),
                               ("per_team", [TEAM_CODES[t] for t in TEAMS])):
                total = sum(w[grp][c][k] for c in codes)
                if total != w["totals"][k]:
                    bad.append(f"{grp}.{k} sum={total} != totals={w['totals'][k]}")
        add(f"state.{wk}.sites_and_teams_sum_to_totals", not bad, "; ".join(bad[:6]))
        # rate / display / conservation / count<->list for every bucket
        bad = []
        buckets: list[tuple[str, dict[str, Any]]] = [("total", w["totals"])]
        buckets += [(f"site.{c}", w["per_site"][c]) for c in [SITE_CODES[s] for s in SITES]]
        buckets += [(f"team.{c}", w["per_team"][c]) for c in [TEAM_CODES[t] for t in TEAMS]]
        for label, bucket in buckets:
            problem = _rate_and_conservation_problem(bucket)
            if problem:
                bad.append(f"{label}: {problem}")
        add(f"state.{wk}.rate_conservation_lists", not bad, "; ".join(bad[:6]))
        # compare totals with the hand-answer key_answers
        ka = expected["key_answers"][wk]
        mapping = (
            ("open_at_start", "opening_open"), ("new_tickets", "new_tickets"),
            ("resolved_count", "resolved"), ("reopened_count", "reopened"),
            ("open_at_end", "closing_open"), ("first_reply_met", "first_response_numerator"),
            ("first_reply_due", "first_response_denominator"), ("first_reply_pending", "pending"),
            ("overdue_unreplied", "overdue_unanswered_count"),
        )
        d = []
        for sk, ek in mapping:
            if w["totals"][sk] != ka[ek]:
                d.append(f"{sk}={w['totals'][sk]}!={ka[ek]}")
        if sorted(w["totals"]["pending_tickets"]) != sorted(ka["pending_tickets"]):
            d.append("pending_tickets")
        if sorted(w["totals"]["overdue_tickets"]) != sorted(ka["overdue_unanswered_tickets"]):
            d.append("overdue_tickets")
        add(f"state.{wk}.totals_vs_expected_key_answers", not d, "; ".join(d[:6]))
        # compare per-site buckets with the hand-answer per_site objects
        d = []
        ew = expected["weeks"][wk]
        site_mapping = (
            ("open_at_start", "opening_open"), ("new_tickets", "new_tickets"),
            ("resolved_count", "resolved"), ("reopened_count", "reopened"),
            ("open_at_end", "closing_open"),
            ("first_reply_met", "first_response.numerator"),
            ("first_reply_due", "first_response.denominator"),
            ("first_reply_pending", "pending"),
            ("overdue_unreplied", "overdue_unanswered.count"),
        )
        for site in SITES:
            sb = w["per_site"][SITE_CODES[site]]
            es = ew["per_site"][site]
            for sk, ek in site_mapping:
                want = es
                for part_key in ek.split("."):
                    want = want[part_key]
                if sb[sk] != want:
                    d.append(f"{site}.{sk}={sb[sk]}!={want}")
            if sorted(sb["pending_tickets"]) != sorted(es["pending_tickets"]):
                d.append(f"{site}.pending_tickets")
            if sorted(sb["overdue_tickets"]) != sorted(es["overdue_unanswered"]["tickets"]):
                d.append(f"{site}.overdue_tickets")
            if "closing_open_tickets" in es and sorted(sb["closing_open_tickets"]) != sorted(es["closing_open_tickets"]):
                d.append(f"{site}.closing_open_tickets")
            efr = es["first_response"]
            if "numerator_tickets" in efr and sorted(sb["met_tickets"]) != sorted(efr["numerator_tickets"]):
                d.append(f"{site}.met_tickets")
            if "denominator_tickets" in efr and sorted(sb["due_tickets"]) != sorted(efr["denominator_tickets"]):
                d.append(f"{site}.due_tickets")
        add(f"state.{wk}.per_site_vs_expected", not d, "; ".join(d[:8]))


def _self_check(name: str, csv_text: str, parsed: Sequence[ParsedEvent],
                parse_errors: Sequence[str], validate_errors: Sequence[str],
                expected: dict[str, Any]) -> dict[str, Any]:
    """Independent verification of one fixture (never imports the code under test).

    Returns {"passed", "check_count", "failed_count", "checks", "failures"}.
    """
    checks: list[dict[str, Any]] = []

    def add(check: str, ok: bool, detail: str = "") -> None:
        checks.append({"check": check, "ok": bool(ok), "detail": "" if ok else detail})

    def eq(check: str, actual: Any, want: Any, detail: str = "") -> None:
        ok = actual == want
        msg = "" if ok else f"expected {want!r}, got {actual!r}"
        if detail:
            msg = (msg + "; " if msg else "") + detail
        add(check, ok, msg)

    # ---------------- generic CSV contract ----------------
    add("csv.utf8_no_bom", "\ufeff" not in csv_text and not csv_text.startswith("\ufeff"))
    add("csv.lf_only", "\r" not in csv_text)
    add("csv.trailing_newline", csv_text.endswith("\n"))
    raw_lines = csv_text.split("\n")
    if raw_lines and raw_lines[-1] == "":
        raw_lines.pop()
    add("csv.header", len(raw_lines) > 0 and raw_lines[0] == ",".join(HEADER),
        f"header={raw_lines[0] if raw_lines else None!r}")
    data_lines = raw_lines[1:]
    widths = [len(line.split(",")) for line in data_lines]
    if name == "bad_mixed":
        bad_cols = [i + 1 for i, w in enumerate(widths) if w != 9]
        eq("csv.column_counts", (len(data_lines), bad_cols), (18, [4]))
    else:
        eq("csv.column_counts", (len(data_lines), sorted(set(widths))), (len(data_lines), [9]))
    eq("csv.data_rows_vs_expected", len(data_lines), expected["csv"]["data_rows"])
    eq("csv.parsed_rows_vs_expected", len(parsed), expected["csv"]["parsed_rows"])
    eq("csv.sha256_vs_expected", _sha256_text(csv_text), expected["csv"]["sha256"])
    eq("csv.bytes_vs_expected", len(csv_text.encode("utf-8")), expected["csv"]["bytes"])

    # raw timestamp offsets (parse_csv_text rejects rows without an offset, so scan raw text)
    missing_offset: list[int] = []
    for row_no, line in enumerate(data_lines, start=1):
        parts = line.split(",")
        if len(parts) != 9:
            continue
        if not _has_utc_offset(parts[7]) or not _has_utc_offset(parts[8]):
            missing_offset.append(row_no)
    if name == "bad_mixed":
        eq("timestamps.raw_missing_offset_rows", missing_offset, [5])
    else:
        eq("timestamps.raw_missing_offset_rows", missing_offset, [])
    add("timestamps.parsed_aware",
        all(e.occurred.tzinfo is not None and e.ingested.tzinfo is not None for e in parsed))

    # unique event ids
    keys = [(e.source, e.event_id) for e in parsed]
    eq("ids.unique_source_event_id", len(keys), len(set(keys)))
    eq("ids.unique_event_id", len({e.event_id for e in parsed}), len({e.event_id for e in parsed}))
    # same ticket_id under two sources is allowed (cross-source same number); verify no accidental duplicates
    add("ids.no_pii", "@" not in csv_text)

    # enums
    bad_enums: list[str] = []
    for e in parsed:
        if e.event_type not in EVENT_TYPES:
            bad_enums.append(f"row {e.row_no}: event_type={e.event_type}")
        if e.priority not in PRIORITIES:
            bad_enums.append(f"row {e.row_no}: priority={e.priority}")
        if e.site not in SITES:
            bad_enums.append(f"row {e.row_no}: site={e.site}")
        if e.team not in TEAMS:
            bad_enums.append(f"row {e.row_no}: team={e.team}")
        if e.source not in SOURCES:
            bad_enums.append(f"row {e.row_no}: source={e.source}")
    if name == "bad_mixed":
        eq("enums.parsed_bad_values", bad_enums, ["row 6: priority=P3"])
    else:
        eq("enums.parsed_bad_values", bad_enums, [])

    # generic expected.json structure
    eq("expected.fixture", expected["fixture"], name)
    eq("expected.seed", expected["seed"], expected["seed"])
    add("expected.title", isinstance(expected.get("title"), str) and bool(expected["title"]))
    add("expected.rules", expected.get("rules") == EXPECTED_RULES)
    add("expected.batches", isinstance(expected.get("batches"), list) and len(expected["batches"]) >= 1)
    add("expected.batch_views", isinstance(expected.get("batch_views"), dict) and bool(expected["batch_views"]))
    add("expected.state", isinstance(expected.get("state"), dict) and "weeks" in expected["state"])
    add("expected.serializable", isinstance(len(json.dumps(expected, ensure_ascii=False, default=str)), int))
    canon = [b for b in expected["batches"] if b.get("canonical")]
    eq("expected.canonical_batch_count", len(canon), 1)
    if canon:
        eq("expected.canonical_batch_rows", canon[0]["input_rows"], len(data_lines))
        eq("expected.canonical_batch_sha", canon[0]["sha256"], _sha256_text(csv_text))
    if name == "big":
        eq("expected.seed_value", expected["seed"], expected["big_profile"]["seed"])
        add("expected.seed_is_int", isinstance(expected["seed"], int), f"got {expected['seed']!r}")
    else:
        eq("expected.seed_value", expected["seed"], None)

    # ---------------- clean fixtures: expected vs independent engine ----------------
    clean_names = ("golden", "late", "pending", "edge", "pending_only", "boundary", "custom_week", "big")
    if name in clean_names:
        evts: Sequence[ParsedEvent] = parsed
        if name == "late":
            g_parsed, _ = parse_csv_text(render_fixture_csv("golden"))
            evts = sorted(list(g_parsed) + list(parsed),
                          key=lambda e: (e.occurred_utc, e.source, e.event_id))
        cutoff = max(e.occurred_utc for e in evts)
        exp_weeks = compute_weeks(cutoff, min(e.occurred_utc for e in evts))
        eq("weeks.materialized", expected["materialized_weeks"], exp_weeks)
        eq("weeks.data_cutoff", expected["data_cutoff"], iso_bj(cutoff))
        complete = [w for w in exp_weeks if week_end_dt(w) <= cutoff]
        partial = [w for w in exp_weeks if week_end_dt(w) > cutoff]
        eq("weeks.complete", expected["complete_weeks"], complete)
        eq("weeks.partial", expected["partial_weeks"], partial)
        eq("expected.week_count", expected["week_count"], len(exp_weeks))
        for w in exp_weeks:
            entry = expected["weeks"][w]
            pe = min(week_end_dt(w), cutoff)
            eq(f"weeks.{w}.period_end", entry["period_end"], iso_bj(pe))
            eq(f"weeks.{w}.is_complete", entry["is_complete"], week_end_dt(w) <= cutoff)
            add(f"weeks.{w}.conservation_balanced", bool(entry["conservation"]["balanced"]),
                str(entry["conservation"]))
        eq("expected.key_answers", expected["key_answers"], _key_answers(expected["weeks"]))
        # hand answers == independent reference engine
        if name == "big":
            ref = reference_weeks(
                evts, label_style="source", include_ticket_lists=False,
                include_overdue_details=False, include_per_site=True,
                include_per_site_lists=False,
            )
        else:
            ref = reference_weeks(evts, label_style=expected["label_style"])
        eq("hand_answers.week_keys", list(expected["weeks"].keys()), list(ref.keys()))
        bad = []
        for w in expected["weeks"]:
            if expected["weeks"][w] != ref.get(w):
                bad.append(w)
        add(f"hand_answers.{name}_equal_reference_engine", not bad,
            "weeks differing: " + ", ".join(bad))
        _state_checks(evts, expected["state"], expected, expected["label_style"], add, eq)

    # ---------------- fixture-specific hand anchors ----------------
    def kt(week: str) -> tuple[Any, ...]:
        k = expected["key_answers"][week]
        return (
            k["is_complete"], k["opening_open"], k["new_tickets"], k["resolved"], k["reopened"],
            k["closing_open"], k["closing_open_tickets"], k["first_response_numerator"],
            k["first_response_denominator"], k["first_response_rate_percent"],
            k["first_response"], k["pending"], k["pending_tickets"],
            k["overdue_unanswered_count"], k["overdue_unanswered_tickets"],
        )

    def st(week: str, site: str) -> tuple[Any, ...]:
        b = expected["weeks"][week]["per_site"][site]
        fr = b["first_response"]
        return (
            b["opening_open"], b["new_tickets"], b["resolved"], b["reopened"], b["closing_open"],
            fr["numerator"], fr["denominator"], fr["rate_percent"], fr["display"],
            list(b["pending_tickets"]), list(b["overdue_unanswered"]["tickets"]),
        )

    def stt(week: str, grp: str, code: str) -> tuple[Any, ...]:
        w = next(x for x in expected["state"]["weeks"] if x["week_start"] == week)
        b = w[grp][code]
        fr = b["first_reply_rate"]
        return (
            b["open_at_start"], b["new_tickets"], b["resolved_count"], b["reopened_count"],
            b["open_at_end"], fr["numerator"], fr["denominator"], fr["rate_percent"],
            fr["display"], list(b["pending_tickets"]), list(b["overdue_tickets"]),
        )

    zero_site = (0, 0, 0, 0, 0, 0, 0, None, "暂无到期样本", [], [])
    if name == "golden":
        eq("golden.rows", len(parsed), 11)
        eq("golden.ticket_ids", sorted({e.ticket_id for e in parsed}), ["A", "B", "C", "D", "E", "F"])
        eq("golden.event_type_counts", compute_stats(parsed)["event_type_counts"],
           {"CREATE": 6, "REPLY": 2, "RESOLVE": 2, "REOPEN": 1})
        eq("golden.05-25.hand", kt("2026-05-25"),
           (True, 0, 1, 0, 0, 1, ["A"], 0, 1, 0.0, "0/1 = 0.00%", 0, [], 1, ["A"]))
        eq("golden.06-01.hand", kt("2026-06-01"),
           (True, 1, 4, 2, 1, 4, ["A", "C", "D", "E"], 1, 3, 33.33, "1/3 = 33.33%", 1, ["E"], 2, ["A", "D"]))
        eq("golden.06-08.hand", kt("2026-06-08"),
           (False, 4, 1, 0, 0, 5, ["A", "C", "D", "E", "F"], 0, 0, None, "暂无到期样本", 1, ["F"], 2, ["A", "D"]))
        eq("golden.06-01.overdue_hours",
           [d["overdue_hours"] for d in expected["weeks"]["2026-06-01"]["overdue_unanswered"]["details"]],
           [169.0, 86.0])
        eq("golden.05-25.overdue_hours",
           [d["overdue_hours"] for d in expected["weeks"]["2026-05-25"]["overdue_unanswered"]["details"]],
           [1.0])
        for wk, site, want in (
            ("2026-05-25", "华东站点", (0, 1, 0, 0, 1, 0, 1, 0.0, "0/1 = 0.00%", [], ["A"])),
            ("2026-06-01", "华东站点", (1, 2, 1, 0, 2, 1, 1, 100.0, "1/1 = 100.00%", ["E"], ["A"])),
            ("2026-06-01", "华南站点", (0, 1, 0, 0, 1, 0, 1, 0.0, "0/1 = 0.00%", [], ["D"])),
            ("2026-06-01", "华北站点", (0, 1, 1, 1, 1, 0, 1, 0.0, "0/1 = 0.00%", [], [])),
            ("2026-06-08", "华东站点", (2, 0, 0, 0, 2, 0, 0, None, "暂无到期样本", [], ["A"])),
            ("2026-06-08", "华南站点", (1, 1, 0, 0, 2, 0, 0, None, "暂无到期样本", ["F"], ["D"])),
            ("2026-06-08", "华北站点", (1, 0, 0, 0, 1, 0, 0, None, "暂无到期样本", [], [])),
        ):
            eq(f"golden.{wk}.per_site.{site}", st(wk, site), want)
        eq("golden.05-25.per_site_zero", [st("2026-05-25", s) for s in ("华南站点", "华北站点")],
           [zero_site, zero_site])
        eq("golden.ticket_conclusions_keys", sorted(expected["ticket_conclusions"]),
           ["A", "B", "C", "D", "E", "F"])
        eq("golden.state.06-01.team1", stt("2026-06-01", "per_team", "team1"),
           (1, 2, 1, 0, 2, 1, 1, 100.0, "1/1 = 100.00%", ["E"], ["A"]))
        eq("golden.state.06-01.team2", stt("2026-06-01", "per_team", "team2"),
           (0, 1, 1, 1, 1, 0, 1, 0.0, "0/1 = 0.00%", [], []))
        eq("golden.state.06-01.team3", stt("2026-06-01", "per_team", "team3"),
           (0, 1, 0, 0, 1, 0, 1, 0.0, "0/1 = 0.00%", [], ["D"]))
        eq("golden.state.cutoff", expected["state"]["cutoff_utc"], "2026-06-07T16:00:00Z")
        eq("golden.state.ticket_count", expected["state"]["ticket_count"], 6)
        eq("golden.state.event_count", expected["state"]["event_count"], 11)
        eq("golden.validate_contract", validate_contract(parsed), [])
        eq("golden.parse_errors", list(parse_errors), [])

    elif name == "late":
        eq("late.rows", len(parsed), 1)
        e = parsed[0]
        eq("late.row.event", (e.source, e.event_id, e.ticket_id, e.event_type),
           ("helpdesk", "EVT-HELPDESK-D-02", "D", "REPLY"))
        eq("late.row.occurred", e.occurred_bj.isoformat(), "2026-06-04T09:30:00+08:00")
        eq("late.row.ingested", e.ingested.astimezone(BEIJING).isoformat(), "2026-06-12T10:00:00+08:00")
        add("late.row.is_late_ingestion", (e.ingested_utc - e.occurred_utc).total_seconds() > 7 * 86400)
        eq("late.05-25.hand", kt("2026-05-25"),
           (True, 0, 1, 0, 0, 1, ["A"], 0, 1, 0.0, "0/1 = 0.00%", 0, [], 1, ["A"]))
        eq("late.06-01.hand", kt("2026-06-01"),
           (True, 1, 4, 2, 1, 4, ["A", "C", "D", "E"], 2, 3, 66.67, "2/3 = 66.67%", 1, ["E"], 1, ["A"]))
        eq("late.06-08.hand", kt("2026-06-08"),
           (False, 4, 1, 0, 0, 5, ["A", "C", "D", "E", "F"], 0, 0, None, "暂无到期样本", 1, ["F"], 1, ["A"]))
        eq("late.06-01.met_tickets", expected["weeks"]["2026-06-01"]["first_response"]["numerator_tickets"],
           ["B", "D"])
        eq("late.06-01.den_tickets", expected["weeks"]["2026-06-01"]["first_response"]["denominator_tickets"],
           ["B", "C", "D"])
        for wk, site, want in (
            ("2026-06-01", "华东站点", (1, 2, 1, 0, 2, 1, 1, 100.0, "1/1 = 100.00%", ["E"], ["A"])),
            ("2026-06-01", "华南站点", (0, 1, 0, 0, 1, 1, 1, 100.0, "1/1 = 100.00%", [], [])),
            ("2026-06-01", "华北站点", (0, 1, 1, 1, 1, 0, 1, 0.0, "0/1 = 0.00%", [], [])),
            ("2026-06-08", "华东站点", (2, 0, 0, 0, 2, 0, 0, None, "暂无到期样本", [], ["A"])),
            ("2026-06-08", "华南站点", (1, 1, 0, 0, 2, 0, 0, None, "暂无到期样本", ["F"], [])),
            ("2026-06-08", "华北站点", (1, 0, 0, 0, 1, 0, 0, None, "暂无到期样本", [], [])),
        ):
            eq(f"late.{wk}.per_site.{site}", st(wk, site), want)
        eq("late.06-01.overdue_hours",
           [d["overdue_hours"] for d in expected["weeks"]["2026-06-01"]["overdue_unanswered"]["details"]],
           [169.0])
        eq("late.standalone.validate_errors", list(validate_errors),
           ["ticket ('helpdesk', 'D'): first event is REPLY, expected CREATE"])
        g_parsed, _ = parse_csv_text(render_fixture_csv("golden"))
        comb = sorted(list(g_parsed) + list(parsed),
                      key=lambda x: (x.occurred_utc, x.source, x.event_id))
        eq("late.combined.validate_contract", validate_contract(comb), [])
        eq("late.state.final.ticket_count", expected["state"]["ticket_count"], 6)
        eq("late.state.final.event_count", expected["state"]["event_count"], 12)
        eq("late.intermediate_state.ticket_count", expected["intermediate_state"]["ticket_count"], 6)
        eq("late.intermediate_state.event_count", expected["intermediate_state"]["event_count"], 11)
        eq("late.state.06-01.met", expected["state"]["weeks"][1]["totals"]["first_reply_met"], 2)
        eq("late.state.06-01.den", expected["state"]["weeks"][1]["totals"]["first_reply_due"], 3)
        eq("late.state.06-01.overdue", expected["state"]["weeks"][1]["totals"]["overdue_tickets"], ["A"])
        eq("late.state.05-25.overdue", expected["state"]["weeks"][0]["totals"]["overdue_tickets"], ["A"])
        eq("late.delta_vs_golden_keys", sorted(expected["delta_vs_golden"]),
           ["added_event", "site_2026_06_01_华南站点", "week_2026_06_01", "week_2026_06_08"])
        eq("late.import_order", expected["import_order"], ["golden", "late"])

    elif name == "pending":
        eq("pending.rows", len(parsed), 2)
        eq("pending.week_count", expected["week_count"], 1)
        eq("pending.05-25? no: 2025-12-01.hand", kt("2025-12-01"),
           (False, 0, 2, 0, 0, 2, ["PEND-01", "PEND-02"], 0, 0, None, "暂无到期样本", 2,
            ["PEND-01", "PEND-02"], 0, []))
        eq("pending.per_site.华东站点", st("2025-12-01", "华东站点"),
           (0, 2, 0, 0, 2, 0, 0, None, "暂无到期样本", ["PEND-01", "PEND-02"], []))
        eq("pending.per_site.华南站点", st("2025-12-01", "华南站点"), zero_site)
        eq("pending.per_site.华北站点", st("2025-12-01", "华北站点"), zero_site)
        eq("pending.all_p2", sorted({e.priority for e in parsed}), ["P2"])
        eq("pending.no_reply_events", sorted({e.event_type for e in parsed}), ["CREATE"])
        eq("pending.created_times", [e.occurred_bj.isoformat() for e in parsed],
           ["2025-12-07T23:00:00+08:00", "2025-12-07T23:30:00+08:00"])
        eq("pending.cutoff", expected["data_cutoff"], "2025-12-07T23:30:00+08:00")
        eq("pending.period_end", expected["weeks"]["2025-12-01"]["period_end"],
           "2025-12-07T23:30:00+08:00")
        eq("pending.empty_week", (expected["empty_week"]["week"], expected["empty_week"]["materialized"]),
           ("2025-12-08", False))
        eq("pending.state.weeks", expected["state"]["materialized_weeks"], ["2025-12-01"])
        eq("pending.state.cutoff", expected["state"]["cutoff_utc"], "2025-12-07T15:30:00Z")
        eq("pending.state.event_count", expected["state"]["event_count"], 2)
        eq("pending.validate_contract", validate_contract(parsed), [])

    elif name == "edge":
        eq("edge.rows", len(parsed), 15)
        eq("edge.weeks", expected["materialized_weeks"], ["2026-09-07", "2026-09-14"])
        eq("edge.09-07.hand", kt("2026-09-07"),
           (True, 0, 6, 4, 0, 2, ["helpdesk:T-1005", "portal:T-1001"], 3, 5, 60.0,
            "3/5 = 60.00%", 1, ["helpdesk:T-1005"], 1, ["portal:T-1001"]))
        eq("edge.09-14.hand", kt("2026-09-14"),
           (False, 2, 0, 0, 1, 3, ["helpdesk:T-1002", "helpdesk:T-1005", "portal:T-1001"], 0, 0,
            None, "暂无到期样本", 0, [], 1, ["portal:T-1001"]))
        eq("edge.09-07.met_tickets", expected["weeks"]["2026-09-07"]["first_response"]["numerator_tickets"],
           ["email:T-1001", "helpdesk:T-1002", "helpdesk:T-1003"])
        eq("edge.09-07.den_tickets", expected["weeks"]["2026-09-07"]["first_response"]["denominator_tickets"],
           ["email:T-1001", "helpdesk:T-1002", "helpdesk:T-1003", "helpdesk:T-1004", "portal:T-1001"])
        eq("edge.09-07.overdue_hours",
           [(d["ticket"], d["overdue_hours"], d["priority"], d["site"], d["team"])
            for d in expected["weeks"]["2026-09-07"]["overdue_unanswered"]["details"]],
           [("portal:T-1001", 133.0, "P1", "华南站点", "实施二组")])
        eq("edge.09-14.overdue_hours",
           [(d["ticket"], d["overdue_hours"]) for d in expected["weeks"]["2026-09-14"]["overdue_unanswered"]["details"]],
           [("portal:T-1001", 133.0)])
        for wk, site, want in (
            ("2026-09-07", "华东站点", (0, 3, 3, 0, 0, 2, 3, 66.67, "2/3 = 66.67%", [], [])),
            ("2026-09-07", "华南站点", (0, 2, 0, 0, 2, 0, 1, 0.0, "0/1 = 0.00%", ["helpdesk:T-1005"], ["portal:T-1001"])),
            ("2026-09-07", "华北站点", (0, 1, 1, 0, 0, 1, 1, 100.0, "1/1 = 100.00%", [], [])),
            ("2026-09-14", "华东站点", zero_site),
            ("2026-09-14", "华南站点", (2, 0, 0, 0, 2, 0, 0, None, "暂无到期样本", [], ["portal:T-1001"])),
            ("2026-09-14", "华北站点", (0, 0, 0, 1, 1, 0, 0, None, "暂无到期样本", [], [])),
        ):
            eq(f"edge.{wk}.per_site.{site}", st(wk, site), want)
        # per-team: team1=华东/一组, team2=华南/二组, team3=华北/三组 in edge
        for wk, grp_val, want in (
            ("2026-09-07", "team1", (0, 3, 3, 0, 0, 2, 3, 66.67, "2/3 = 66.67%", [], [])),
            ("2026-09-07", "team2", (0, 2, 0, 0, 2, 0, 1, 0.0, "0/1 = 0.00%", ["helpdesk:T-1005"], ["portal:T-1001"])),
            ("2026-09-07", "team3", (0, 1, 1, 0, 0, 1, 1, 100.0, "1/1 = 100.00%", [], [])),
            ("2026-09-14", "team1", zero_site),
            ("2026-09-14", "team2", (2, 0, 0, 0, 2, 0, 0, None, "暂无到期样本", [], ["portal:T-1001"])),
            ("2026-09-14", "team3", (0, 0, 0, 1, 1, 0, 0, None, "暂无到期样本", [], [])),
        ):
            eq(f"edge.{wk}.per_team.{grp_val}", stt(wk, "per_team", grp_val), want)
        eq("edge.three_teams", sorted({e.team for e in parsed}), sorted(TEAMS))
        # cross-source same ticket_id: two independent tickets
        by_key = {}
        for e in parsed:
            by_key.setdefault((e.source, e.ticket_id), []).append(e)
        eq("edge.cross_source.keys", sorted(k for k in by_key if k[1] == "T-1001"),
           [("email", "T-1001"), ("portal", "T-1001")])
        eq("edge.cross_source.email_events",
           [e.event_type for e in by_key[("email", "T-1001")]], ["CREATE", "REPLY", "RESOLVE"])
        eq("edge.cross_source.portal_events",
           [e.event_type for e in by_key[("portal", "T-1001")]], ["CREATE"])
        eq("edge.cross_source.independent",
           (st("2026-09-07", "华东站点")[5], st("2026-09-07", "华南站点")[5]), (2, 0))
        # cross-week reopen: T-1002 created 09-07 week (16:30Z = 00:30 +08), reopened 09-14 week (16:00Z = 00:00 +08)
        t1002 = by_key[("helpdesk", "T-1002")]
        eq("edge.reopen.T-1002.types", [e.event_type for e in t1002], ["CREATE", "REPLY", "RESOLVE", "REOPEN"])
        eq("edge.reopen.T-1002.create_bj", t1002[0].occurred_bj.isoformat(), "2026-09-07T00:30:00+08:00")
        eq("edge.reopen.T-1002.reopen_bj", t1002[3].occurred_bj.isoformat(), "2026-09-14T00:00:00+08:00")
        eq("edge.reopen.T-1002.create_week", beijing_week_of(t1002[0].occurred_bj), "2026-09-07")
        eq("edge.reopen.T-1002.reopen_week", beijing_week_of(t1002[3].occurred_bj), "2026-09-14")
        eq("edge.reopen.T-1002.in_09-14_new", "helpdesk:T-1002" in expected["weeks"]["2026-09-14"]["per_site"]["华北站点"]["first_response"]["denominator_tickets"]
           if "denominator_tickets" in expected["weeks"]["2026-09-14"]["per_site"]["华北站点"]["first_response"] else False, False)
        eq("edge.reopen.T-1002.09-14.opening", expected["weeks"]["2026-09-14"]["per_site"]["华北站点"]["opening_open"], 0)
        eq("edge.reopen.T-1002.09-14.reopened", expected["weeks"]["2026-09-14"]["per_site"]["华北站点"]["reopened"], 1)
        eq("edge.reopen.T-1002.09-14.closing", expected["weeks"]["2026-09-14"]["per_site"]["华北站点"]["closing_open"], 1)
        # P2 exact 4h vs +1s
        t1003, t1004 = by_key[("helpdesk", "T-1003")], by_key[("helpdesk", "T-1004")]
        eq("edge.p2.T-1003.latency_seconds",
           (t1003[1].occurred_utc - t1003[0].occurred_utc).total_seconds(), 14400.0)
        eq("edge.p2.T-1004.latency_seconds",
           (t1004[1].occurred_utc - t1004[0].occurred_utc).total_seconds(), 14401.0)
        eq("edge.p2.T-1003.hit", "helpdesk:T-1003" in expected["weeks"]["2026-09-07"]["first_response"]["numerator_tickets"], True)
        eq("edge.p2.T-1004.miss_but_in_den",
           ("helpdesk:T-1004" in expected["weeks"]["2026-09-07"]["first_response"]["denominator_tickets"],
            "helpdesk:T-1004" in expected["weeks"]["2026-09-07"]["first_response"]["numerator_tickets"],
            "helpdesk:T-1004" in expected["weeks"]["2026-09-07"]["overdue_unanswered"]["tickets"]),
           (True, False, False))
        # pending not yet due: T-1005
        t1005 = by_key[("helpdesk", "T-1005")]
        eq("edge.pending.T-1005", (t1005[0].occurred_bj.isoformat(), [e.event_type for e in t1005]),
           ("2026-09-13T23:30:00+08:00", ["CREATE"]))
        # mixed offsets and "convert once" week attribution
        raw_occ = {}
        for line in data_lines:
            parts = line.split(",")
            raw_occ[parts[1]] = parts
        eq("edge.tz.offsets_used",
           sorted({("Z" if r[7].endswith("Z") else r[7][-6:]) for r in raw_occ.values()}),
           ["+00:00", "+08:00", "-05:00", "Z"])
        expected_tz = {
            "EVT-HELPDESK-T-1002-01": ("2026-09-07T00:30:00+08:00", "2026-09-07"),
            "EVT-HELPDESK-T-1002-04": ("2026-09-14T00:00:00+08:00", "2026-09-14"),
            "EVT-HELPDESK-T-1004-01": ("2026-09-08T09:00:00+08:00", "2026-09-07"),
            "EVT-HELPDESK-T-1004-02": ("2026-09-08T13:00:01+08:00", "2026-09-07"),
            "EVT-EMAIL-T-1001-01": ("2026-09-08T09:00:00+08:00", "2026-09-07"),
            "EVT-HELPDESK-T-1004-03": ("2026-09-13T23:59:59+08:00", "2026-09-07"),
        }
        for ev in parsed:
            if ev.event_id in expected_tz:
                bj, wk = expected_tz[ev.event_id]
                eq(f"edge.tz.{ev.event_id}", (ev.occurred_bj.isoformat(), beijing_week_of(ev.occurred_bj)), (bj, wk))
        add("edge.tz.ingested_leaks_next_week_but_attribution_keeps_occurred",
            any(beijing_week_of(e.ingested.astimezone(BEIJING)) != beijing_week_of(e.occurred_bj) for e in parsed))
        eq("edge.scenario_checks_keys", sorted(expected["scenario_checks"]),
           ["a_cross_source_same_id", "b_cross_week_reopen", "c_p2_boundary",
            "d_pending_not_due", "e_timezone_week_boundary"])
        eq("edge.ticket_conclusions_keys", sorted(expected["ticket_conclusions"]),
           ["email:T-1001", "helpdesk:T-1002", "helpdesk:T-1003", "helpdesk:T-1004",
            "helpdesk:T-1005", "portal:T-1001"])
        eq("edge.validate_contract", validate_contract(parsed), [])

    # scenario fixtures (clean)
    elif name == "pending_only":
        eq("pending_only.rows", len(parsed), 1)
        eq("pending_only.06-01.hand", kt("2026-06-01"),
           (False, 0, 1, 0, 0, 1, ["T-7001"], 0, 0, None, "暂无到期样本", 1, ["T-7001"], 0, []))
        eq("pending_only.per_site.华东站点", st("2026-06-01", "华东站点"), (0, 1, 0, 0, 1, 0, 0, None, "暂无到期样本", ["T-7001"], []))
        eq("pending_only.per_site_zero",
           [st("2026-06-01", s) for s in ("华南站点", "华北站点")], [zero_site, zero_site])
        eq("pending_only.weeks", expected["materialized_weeks"], ["2026-06-01"])
        eq("pending_only.cutoff", expected["data_cutoff"], "2026-06-07T23:30:00+08:00")
        eq("pending_only.validate_contract", validate_contract(parsed), [])

    elif name == "boundary":
        eq("boundary.rows", len(parsed), 2)
        eq("boundary.weeks", expected["materialized_weeks"], ["2026-06-01", "2026-06-08"])
        eq("boundary.06-01.hand", kt("2026-06-01"),
           (True, 0, 1, 0, 0, 1, ["T-9101"], 0, 0, None, "暂无到期样本", 1, ["T-9101"], 0, []))
        eq("boundary.06-08.hand", kt("2026-06-08"),
           (False, 1, 1, 0, 0, 2, ["T-9101", "T-9102"], 0, 0, None, "暂无到期样本", 1, ["T-9102"], 0, []))
        eq("boundary.06-01.per_site.华东站点", st("2026-06-01", "华东站点"),
           (0, 1, 0, 0, 1, 0, 0, None, "暂无到期样本", ["T-9101"], []))
        for wk, site, want in (
            ("2026-06-08", "华东站点", (1, 0, 0, 0, 1, 0, 0, None, "暂无到期样本", [], [])),
            ("2026-06-08", "华南站点", (0, 1, 0, 0, 1, 0, 0, None, "暂无到期样本", ["T-9102"], [])),
            ("2026-06-08", "华北站点", zero_site),
        ):
            eq(f"boundary.{wk}.per_site.{site}", st(wk, site), want)
        t9101 = [e for e in parsed if e.ticket_id == "T-9101"][0]
        t9102 = [e for e in parsed if e.ticket_id == "T-9102"][0]
        eq("boundary.9101.attribution",
           (t9101.occurred_bj.isoformat(), beijing_week_of(t9101.occurred_bj), t9101.ingested.astimezone(BEIJING).isoformat(),
            beijing_week_of(t9101.ingested.astimezone(BEIJING))),
           ("2026-06-07T23:59:59+08:00", "2026-06-01", "2026-06-08T00:00:04+08:00", "2026-06-08"))
        eq("boundary.9102.attribution",
           (t9102.occurred_bj.isoformat(), beijing_week_of(t9102.occurred_bj)),
           ("2026-06-08T00:00:00+08:00", "2026-06-08"))
        eq("boundary.06-01.period_end", expected["weeks"]["2026-06-01"]["period_end"], "2026-06-08T00:00:00+08:00")
        eq("boundary.06-08.period_end", expected["weeks"]["2026-06-08"]["period_end"], "2026-06-08T00:00:00+08:00")
        eq("boundary.validate_contract", validate_contract(parsed), [])

    elif name == "custom_week":
        eq("custom_week.rows", len(parsed), 15)
        eq("custom_week.weeks", expected["materialized_weeks"], ["2026-09-07", "2026-09-14"])
        eq("custom_week.09-07.hand", kt("2026-09-07"),
           (True, 0, 5, 4, 1, 2, ["helpdesk:T-9001", "helpdesk:T-9004"], 3, 4, 75.0,
            "3/4 = 75.00%", 1, ["helpdesk:T-9004"], 0, []))
        eq("custom_week.09-14.hand", kt("2026-09-14"),
           (False, 2, 0, 0, 1, 3, ["email:T-9001", "helpdesk:T-9001", "helpdesk:T-9004"], 0, 0,
            None, "暂无到期样本", 0, [], 1, ["helpdesk:T-9004"]))
        eq("custom_week.09-14.period_end", expected["weeks"]["2026-09-14"]["period_end"],
           "2026-09-14T09:00:00+08:00")
        eq("custom_week.09-14.overdue_hours",
           [(d["ticket"], d["overdue_hours"], d["priority"], d["site"], d["team"])
            for d in expected["weeks"]["2026-09-14"]["overdue_unanswered"]["details"]],
           [("helpdesk:T-9004", 5.5, "P2", "华北站点", "实施二组")])
        for wk, site, want in (
            ("2026-09-07", "华东站点", (0, 2, 2, 1, 1, 2, 2, 100.0, "2/2 = 100.00%", [], [])),
            ("2026-09-07", "华南站点", (0, 2, 2, 0, 0, 1, 2, 50.0, "1/2 = 50.00%", [], [])),
            ("2026-09-07", "华北站点", (0, 1, 0, 0, 1, 0, 0, None, "暂无到期样本", ["helpdesk:T-9004"], [])),
            ("2026-09-14", "华东站点", (1, 0, 0, 1, 2, 0, 0, None, "暂无到期样本", [], [])),
            ("2026-09-14", "华南站点", zero_site),
            ("2026-09-14", "华北站点", (1, 0, 0, 0, 1, 0, 0, None, "暂无到期样本", [], ["helpdesk:T-9004"])),
        ):
            eq(f"custom_week.{wk}.per_site.{site}", st(wk, site), want)
        for wk, code, want in (
            ("2026-09-07", "team1", (0, 2, 2, 1, 1, 2, 2, 100.0, "2/2 = 100.00%", [], [])),
            ("2026-09-07", "team3", (0, 2, 2, 0, 0, 1, 2, 50.0, "1/2 = 50.00%", [], [])),
            ("2026-09-07", "team2", (0, 1, 0, 0, 1, 0, 0, None, "暂无到期样本", ["helpdesk:T-9004"], [])),
            ("2026-09-14", "team1", (1, 0, 0, 1, 2, 0, 0, None, "暂无到期样本", [], [])),
            ("2026-09-14", "team3", zero_site),
            ("2026-09-14", "team2", (1, 0, 0, 0, 1, 0, 0, None, "暂无到期样本", [], ["helpdesk:T-9004"])),
        ):
            eq(f"custom_week.{wk}.per_team.{code}", stt(wk, "per_team", code), want)
        by_key = {}
        for e in parsed:
            by_key.setdefault((e.source, e.ticket_id), []).append(e)
        eq("custom_week.cross_source.helpdesk_T-9001",
           [e.event_type for e in by_key[("helpdesk", "T-9001")]], ["CREATE", "REPLY", "RESOLVE", "REOPEN"])
        eq("custom_week.cross_source.email_T-9001",
           [e.event_type for e in by_key[("email", "T-9001")]], ["CREATE", "REPLY", "RESOLVE", "REOPEN"])
        eq("custom_week.reopen.email_T-9001.week",
           beijing_week_of(by_key[("email", "T-9001")][3].occurred_bj), "2026-09-14")
        eq("custom_week.reopen.helpdesk_T-9001.first_reply_week",
           beijing_week_of(by_key[("helpdesk", "T-9001")][1].occurred_bj), "2026-09-07")
        eq("custom_week.p2.4h",
           (by_key[("helpdesk", "T-9002")][1].occurred_utc - by_key[("helpdesk", "T-9002")][0].occurred_utc).total_seconds(), 14400.0)
        eq("custom_week.p2.4h_plus_1s",
           (by_key[("helpdesk", "T-9003")][1].occurred_utc - by_key[("helpdesk", "T-9003")][0].occurred_utc).total_seconds(), 14401.0)
        eq("custom_week.p2.hit_miss",
           ("helpdesk:T-9002" in expected["weeks"]["2026-09-07"]["first_response"]["numerator_tickets"],
            "helpdesk:T-9003" in expected["weeks"]["2026-09-07"]["first_response"]["numerator_tickets"],
            "helpdesk:T-9003" in expected["weeks"]["2026-09-07"]["first_response"]["denominator_tickets"]),
           (True, False, True))
        eq("custom_week.09-14.no_new_den",
           expected["weeks"]["2026-09-14"]["first_response"]["denominator_tickets"], [])
        eq("custom_week.ticket_conclusions_keys", sorted(expected["ticket_conclusions"]),
           ["email:T-9001", "helpdesk:T-9001", "helpdesk:T-9002", "helpdesk:T-9003", "helpdesk:T-9004"])
        eq("custom_week.validate_contract", validate_contract(parsed), [])

    elif name == "big":
        default_seed = expected["seed"] == DEFAULT_SEED
        stats = compute_stats(parsed)
        add("big.rows_ge_25000", len(parsed) >= 25000, f"got {len(parsed)}")
        eq("big.distinct_ticket_keys", stats["distinct_ticket_keys"], 10507)
        eq("big.distinct_tickets", stats["distinct_tickets"], 10447)
        add("big.distinct_keys_ge_10000", stats["distinct_ticket_keys"] >= 10000,
            f"got {stats['distinct_ticket_keys']}")
        eq("big.weeks", expected["materialized_weeks"],
           ["2026-05-25", "2026-06-01", "2026-06-08", "2026-06-15", "2026-06-22",
            "2026-06-29", "2026-07-06", "2026-07-13", "2026-07-20"])
        eq("big.complete_weeks", expected["complete_weeks"], list(BIG_WEEKS))
        eq("big.full_week_count", len(expected["complete_weeks"]), 8)
        eq("big.partial_weeks", expected["partial_weeks"], ["2026-07-20"])
        eq("big.materialized_week_count", expected["week_count"], 9)
        eq("big.cutoff", expected["data_cutoff"], "2026-07-20T00:00:00+08:00")
        eq("big.sites", sorted({e.site for e in parsed}), sorted(SITES))
        eq("big.teams", sorted({e.team for e in parsed}), sorted(TEAMS))
        eq("big.sources", sorted({e.source for e in parsed}), sorted(SOURCES))
        eq("big.priorities", sorted({e.priority for e in parsed}), sorted(PRIORITIES))
        eq("big.per_week_new_sum", sum(stats["per_week_new_tickets"].values()), 10507)
        eq("big.per_week_rows_sum", sum(stats["per_week_rows"].values()), len(parsed))
        eq("big.random_weeks_new_sum",
           sum(v for k, v in stats["per_week_new_tickets"].items() if k in BIG_RANDOM_WEEKS), 10501)
        eq("big.per_week_keys", sorted(stats["per_week_rows"]), list(expected["materialized_weeks"]))
        create_priority = {p: sum(1 for e in parsed if e.event_type == "CREATE" and e.priority == p)
                           for p in PRIORITIES}
        create_site = {s: sum(1 for e in parsed if e.event_type == "CREATE" and e.site == s) for s in SITES}
        create_source = {s: sum(1 for e in parsed if e.event_type == "CREATE" and e.source == s)
                         for s in SOURCES}
        eq("big.create_counts_sum",
           (sum(create_priority.values()), sum(create_site.values()), sum(create_source.values())),
           (10507, 10507, 10507))
        add("big.create_priority_mix",
            all(v > 0 for v in create_priority.values())
            and 1.2 < create_priority["P1"] / create_priority["P2"] < 2.0,
            f"got {create_priority}")
        add("big.create_site_mix",
            all(v > 0 for v in create_site.values())
            and max(create_site.values()) - min(create_site.values()) < 0.1 * sum(create_site.values()),
            f"got {create_site}")
        add("big.create_source_mix",
            all(v > 0 for v in create_source.values())
            and create_source["helpdesk"] > create_source["email"]
            and create_source["helpdesk"] > create_source["portal"]
            and 0.6 < create_source["email"] / create_source["portal"] < 1.6,
            f"got {create_source}")
        eq("big.event_type_counts_sum", sum(stats["event_type_counts"].values()), len(parsed))
        # Exact random counts depend on the seed; they are pinned for the shipped default seed.
        if default_seed:
            eq("big.rows", len(parsed), 29826)
            eq("big.event_type_counts", stats["event_type_counts"],
               {"CREATE": 10507, "REPLY": 12691, "RESOLVE": 6477, "REOPEN": 151})
            eq("big.per_week_new_tickets", stats["per_week_new_tickets"],
               {"2026-05-25": 1, "2026-06-01": 4, "2026-06-08": 1759, "2026-06-15": 1717,
                "2026-06-22": 1737, "2026-06-29": 1754, "2026-07-06": 1791, "2026-07-13": 1743,
                "2026-07-20": 1})
            eq("big.per_week_rows", stats["per_week_rows"],
               {"2026-05-25": 1, "2026-06-01": 10, "2026-06-08": 4925, "2026-06-15": 4831,
                "2026-06-22": 4910, "2026-06-29": 5040, "2026-07-06": 5107, "2026-07-13": 5001,
                "2026-07-20": 1})
            eq("big.create_priority_counts", create_priority, {"P1": 6313, "P2": 4194})
            eq("big.create_site_counts", create_site,
               {"华东站点": 3462, "华南站点": 3496, "华北站点": 3549})
            eq("big.create_source_counts", create_source,
               {"helpdesk": 5283, "email": 2637, "portal": 2587})
        else:
            add("big.non_default_seed", True,
                f"seed={expected['seed']} differs from default {DEFAULT_SEED}; exact random counts not pinned")
        # windows
        horizon = BIG_HORIZON.astimezone(UTC)
        earliest = week_start_dt("2026-05-25").astimezone(UTC)
        eq("big.occurred_not_before_05-25", sum(1 for e in parsed if e.occurred_utc < earliest), 0)
        at_or_after = [e for e in parsed if e.occurred_utc >= horizon]
        eq("big.events_at_or_after_horizon", [(e.event_id, e.ticket_id, e.occurred_bj.isoformat()) for e in at_or_after],
           [("EVT-HELPDESK-BIG-BND-01-01", "BIG-BND-01", "2026-07-20T00:00:00+08:00")])
        eq("big.ingested_not_after_cap", sum(1 for e in parsed if e.ingested_utc > BIG_INGESTED_LATEST.astimezone(UTC)), 0)
        eq("big.ingested_ge_occurred", sum(1 for e in parsed if e.ingested_utc < e.occurred_utc), 0)
        eq("big.all_bj_offset",
           sum(1 for e in parsed if e.occurred_bj.utcoffset() != timedelta(hours=8)), 0)
        eq("big.raw_all_+08:00",
           sum(1 for line in data_lines if not (line.split(",")[7].endswith("+08:00") and line.split(",")[8].endswith("+08:00"))), 0)
        # golden / late rows identical
        info = _golden_late_info("big", parsed)
        eq("big.golden_rows_identical", (info["golden_rows"], info["golden_rows_present_identical"]), (11, 11))
        eq("big.late_rows_identical", (info["late_rows"], info["late_rows_present_identical"]), (1, 1))
        g_parsed, _ = parse_csv_text(render_fixture_csv("golden"))
        l_parsed, _ = parse_csv_text(render_fixture_csv("late"))
        eq("big.golden_sig_subset", all(_event_sig(e) in {_event_sig(x) for x in parsed} for e in g_parsed), True)
        eq("big.late_sig_subset", all(_event_sig(e) in {_event_sig(x) for x in parsed} for e in l_parsed), True)
        eq("big.05-25.rows", [e.event_id for e in parsed if beijing_week_of(e.occurred_bj) == "2026-05-25"],
           ["EVT-HELPDESK-A-01"])
        wk0601_ids = sorted(e.event_id for e in parsed if beijing_week_of(e.occurred_bj) == "2026-06-01")
        eq("big.06-01.rows", wk0601_ids,
           sorted(["EVT-HELPDESK-B-01", "EVT-HELPDESK-B-02", "EVT-HELPDESK-B-03",
                   "EVT-HELPDESK-C-01", "EVT-HELPDESK-C-02", "EVT-HELPDESK-C-03",
                   "EVT-HELPDESK-C-04", "EVT-HELPDESK-D-01", "EVT-HELPDESK-D-02",
                   "EVT-HELPDESK-E-01"]))
        # random tickets and engineered samples
        by_id: dict[str, set[str]] = {}
        for e in parsed:
            by_id.setdefault(e.ticket_id, set()).add(e.source)
        rand_ids = sorted(t for t in by_id if t.startswith("T-") and len(t) == 7)
        eq("big.random_ticket_ids", len(rand_ids), 10440)
        eq("big.random_ticket_keys", sum(len(by_id[t]) for t in rand_ids), 10500)
        rand_weeks = sorted({beijing_week_of(e.occurred_bj) for e in parsed
                             if e.ticket_id.startswith("T-") and e.event_type == "CREATE"})
        eq("big.random_created_weeks", rand_weeks, list(BIG_RANDOM_WEEKS))
        eq("big.cross_source_pairs_count",
           sum(1 for t in by_id if len(by_id[t]) > 1), 60)
        eq("big.cross_source_pairs_2_sources",
           sum(1 for t in by_id if len(by_id[t]) == 2), 60)
        eng = _engineered_big_samples(parsed)
        eq("big.engineered.all_ok", (eng["all_ok"], eng["problems"]), (True, []))
        eq("big.engineered.samples",
           (eng["sample_counts_summary"]["cross_source_same_ticket_id"]["count"],
            eng["sample_counts_summary"]["cross_source_same_ticket_id"]["ticket_key_count"],
            eng["sample_counts_summary"]["cross_week_reopen"]["count"],
            eng["sample_counts_summary"]["p2_exactly_4h_first_reply"]["count"],
            eng["sample_counts_summary"]["p2_over_by_1s_first_reply"]["count"],
            eng["sample_counts_summary"]["p2_sunday_night_unanswered_pending"]["count"]),
           (60, 120, 150, 24, 24, 25))
        # hand anchors for the two golden/late weeks and the partial 07-20 week
        # NB: the big file is a compact reference (no closing-list, so the hand tuple uses [] there);
        # the closing-open set for 05-25 / 06-01 is pinned by the state/expected per-week checks above.
        eq("big.05-25.hand", kt("2026-05-25"),
           (True, 0, 1, 0, 0, 1, [], 0, 1, 0.0, "0/1 = 0.00%", 0, [], 1, ["helpdesk:A"]))
        eq("big.06-01.hand", kt("2026-06-01"),
           (True, 1, 4, 2, 1, 4, [], 2, 3,
            66.67, "2/3 = 66.67%", 1, ["helpdesk:E"], 1, ["helpdesk:A"]))
        for wk, site, want in (
            ("2026-05-25", "华东站点", (0, 1, 0, 0, 1, 0, 1, 0.0, "0/1 = 0.00%", [], ["helpdesk:A"])),
            ("2026-05-25", "华南站点", zero_site),
            ("2026-05-25", "华北站点", zero_site),
            ("2026-06-01", "华东站点", (1, 2, 1, 0, 2, 1, 1, 100.0, "1/1 = 100.00%", ["helpdesk:E"], ["helpdesk:A"])),
            ("2026-06-01", "华南站点", (0, 1, 0, 0, 1, 1, 1, 100.0, "1/1 = 100.00%", [], [])),
            ("2026-06-01", "华北站点", (0, 1, 1, 1, 1, 0, 1, 0.0, "0/1 = 0.00%", [], [])),
        ):
            eq(f"big.{wk}.per_site.{site}", st(wk, site), want)
        w13, w20 = expected["weeks"]["2026-07-13"], expected["weeks"]["2026-07-20"]
        eq("big.07-20.partial", (w20["is_complete"], w20["period_end"]),
           (False, "2026-07-20T00:00:00+08:00"))
        eq("big.07-20.opening_equals_07-13_closing", w20["opening_open"], w13["closing_open"])
        eq("big.07-20.counts",
           (w20["new_tickets"], w20["resolved"], w20["reopened"], w20["closing_open"],
            w20["opening_open"] + 1),
           (1, 0, 0, w13["closing_open"] + 1, w20["closing_open"]))
        eq("big.07-20.first_response_display", w20["first_response"]["display"], "暂无到期样本")
        eq("big.07-20.pending", (w20["pending"], w20["pending_tickets"]), (1, ["helpdesk:BIG-BND-01"]))
        eq("big.07-20.overdue_same_as_07-13", w20["overdue_unanswered"]["tickets"], w13["overdue_unanswered"]["tickets"])
        add("big.07-20.overdue_nonempty", len(w20["overdue_unanswered"]["tickets"]) > 0,
            f"got {len(w20['overdue_unanswered']['tickets'])}")
        eq("big.07-20.per_site.华东新增1",
           (w20["per_site"]["华东站点"]["new_tickets"], w20["per_site"]["华东站点"]["pending_tickets"]),
           (1, ["helpdesk:BIG-BND-01"]))
        eq("big.07-20.per_site.华南新增0",
           (w20["per_site"]["华南站点"]["new_tickets"], w20["per_site"]["华北站点"]["new_tickets"]), (0, 0))
        eq("big.golden_late_anchors",
           (expected["big_profile"]["golden_late_weeks_hand_checked"]["2026-05-25"].startswith("= golden 05-25"),
            expected["big_profile"]["golden_late_weeks_hand_checked"]["2026-06-01"].startswith("= late 06-01")),
           (True, True))
        eq("big.batches.rows",
           [(b["scenario"], b["input_rows"], b["new_rows"] + b["duplicate_rows"]) for b in expected["batches"]],
           [("standalone", len(parsed), len(parsed)), ("after_golden_late", len(parsed), len(parsed))])
        eq("big.batches.duplicates",
           [(b["scenario"], b["duplicate_rows"], b["rejected_rows"], b["blocked_rows"]) for b in expected["batches"]],
           [("standalone", 0, 0, 0), ("after_golden_late", 12, 0, 0)])
        if default_seed:
            eq("big.batches", [(b["scenario"], b["new_rows"], b["duplicate_rows"]) for b in expected["batches"]],
               [("standalone", 29826, 0), ("after_golden_late", 29814, 12)])
        eq("big.state.lists_included", expected["state"]["lists_included"], False)
        eq("big.state.event_count", expected["state"]["event_count"], len(parsed))
        eq("big.state.ticket_count", expected["state"]["ticket_count"], 10507)
        eq("big.state.distinct_ticket_ids", expected["state"]["distinct_ticket_ids"], 10447)
        eq("big.validate_contract", validate_contract(parsed), [])
        eq("big.parse_errors", list(parse_errors), [])

    elif name == "conflict":
        eq("conflict.rows", len(parsed), 3)
        eq("conflict.expected_result", expected["expected_result"], "rejected")
        eq("conflict.published_rows", expected["published_rows"], 0)
        g_parsed, _ = parse_csv_text(render_fixture_csv("golden"))
        merge_csv = render_csv(build_golden_events() + build_conflict_events())
        m_parsed, m_pe = parse_csv_text(merge_csv)
        m_ve = validate_contract(m_parsed)
        eq("conflict.merged_rows", len(m_parsed), 14)
        eq("conflict.merged_parse_errors", m_pe, [])
        eq("conflict.merged_validate_errors", m_ve,
           expected["merged_with_golden"]["merged_validate_errors"])
        eq("conflict.merged_validate_error_count", len(m_ve), 6)
        dup = expected["merged_with_golden"]["duplicate_event_keys"]
        eq("conflict.merged_duplicate_keys", (len(dup), [tuple(x) for x in dup]),
           (2, [("helpdesk", "EVT-HELPDESK-B-02"), ("helpdesk", "EVT-HELPDESK-E-01")]))
        eq("conflict.golden_alone_errors", validate_contract(g_parsed), [])
        eq("conflict.standalone_validate", list(validate_errors),
           ["ticket ('helpdesk', 'B'): first event is REPLY, expected CREATE"])
        canon = expected["batch_views"]["after_golden"]
        eq("conflict.canonical.outcome", (canon["outcome"], canon["error_code"]),
           ("rejected", "BATCH_REJECTED"))
        eq("conflict.canonical.counts",
           (canon["input_rows"], canon["new_rows"], canon["duplicate_rows"],
            canon["rejected_rows"], canon["blocked_rows"]), (3, 0, 0, 2, 1))
        eq("conflict.canonical.reject_rows",
           [(r["row_no"], r["error_code"]) for r in canon["reject_rows"]],
           [(0, "BATCH_REJECTED"), (2, "CONFLICT_KEY_CONTENT"), (3, "BLOCKED_BY_BATCH"),
            (4, "CONFLICT_KEY_CONTENT")])
        alone = expected["batch_views"]["standalone"]
        eq("conflict.standalone_batch.counts",
           (alone["outcome"], alone["rejected_rows"], alone["blocked_rows"]), ("rejected", 1, 2))
        eq("conflict.standalone_batch.reject_rows",
           [(r["row_no"], r["error_code"]) for r in alone["reject_rows"]],
           [(0, "BATCH_REJECTED"), (2, "MISSING_CREATE"), (3, "BLOCKED_BY_BATCH"),
            (4, "BLOCKED_BY_BATCH")])
        eq("conflict.defects_count", len(expected["defects"]), 3)
        eq("conflict.row_plan_count", len(expected["row_plan"]), 3)
        eq("conflict.state_equals_golden", expected["state_equals"], "golden")
        golden_doc = _expected_golden()
        eq("conflict.state.materialized_weeks", expected["state"]["materialized_weeks"],
           golden_doc["materialized_weeks"])
        _state_checks(g_parsed, expected["state"], golden_doc, "ticket_id", add, eq)
        eq("conflict.state.same_as_golden_06-01",
           next(w for w in expected["state"]["weeks"] if w["week_start"] == "2026-06-01")["totals"]["new_tickets"], 4)
        eq("conflict.state.same_as_golden_06-01.rate",
           next(w for w in expected["state"]["weeks"] if w["week_start"] == "2026-06-01")["totals"]["first_reply_rate"]["display"],
           "1/3 = 33.33%")

    elif name == "bad_mixed":
        eq("bad_mixed.data_rows", len(data_lines), 18)
        eq("bad_mixed.parsed_rows", len(parsed), 16)
        eq("bad_mixed.parse_errors", list(parse_errors), expected["standalone"]["parse_errors"])
        eq("bad_mixed.parse_error_count", len(parse_errors), 2)
        eq("bad_mixed.validate_errors", list(validate_errors), expected["standalone"]["validate_errors"])
        eq("bad_mixed.validate_error_count", len(validate_errors), 6)
        needles = [
            ("bad priority", "bad priority 'P3'"),
            ("missing create", "first event is RESOLVE"),
            ("ambiguous order", "share occurred_at"),
            ("illegal reply", "illegal transition: REPLY while state=RESOLVED"),
            ("illegal reopen", "illegal transition: REOPEN while state=OPEN"),
            ("attribute change", "attribute differs from CREATE"),
        ]
        for label, needle in needles:
            add(f"bad_mixed.validate_needle.{label}", any(needle in e for e in validate_errors))
        eq("bad_mixed.expected_result", expected["expected_result"], "blocked")
        eq("bad_mixed.published_rows", expected["published_rows"], 0)
        batch = expected["batch_views"]["standalone"]
        eq("bad_mixed.batch.counts",
           (batch["outcome"], batch["error_code"], batch["input_rows"], batch["new_rows"],
            batch["duplicate_rows"], batch["rejected_rows"], batch["blocked_rows"]),
           ("rejected", "BATCH_REJECTED", 18, 0, 0, 9, 9))
        eq("bad_mixed.batch.reject_rows_count", len(batch["reject_rows"]), 19)
        rejected_rows = [r["row_no"] for r in batch["reject_rows"] if r["error_code"] not in ("BATCH_REJECTED", "BLOCKED_BY_BATCH")]
        blocked_rows = [r["row_no"] for r in batch["reject_rows"] if r["error_code"] == "BLOCKED_BY_BATCH"]
        eq("bad_mixed.batch.rejected_physical_rows", rejected_rows, [5, 6, 7, 8, 10, 11, 15, 17, 19])
        eq("bad_mixed.batch.blocked_physical_rows", blocked_rows, [2, 3, 4, 9, 12, 13, 14, 16, 18])
        eq("bad_mixed.defects_count", len(expected["defects"]), 9)
        eq("bad_mixed.row_plan_count", len(expected["row_plan"]), 18)
        eq("bad_mixed.state.empty", (expected["state"]["weeks"], expected["state"]["ticket_count"],
                                     expected["state"]["event_count"]), ([], 0, 0))
        _state_checks([], expected["state"], expected, "ticket_id", add, eq)
        valid_text = json.dumps(expected["valid_rows_that_must_not_publish"], ensure_ascii=False)
        add("bad_mixed.valid_rows_H_I_listed",
            "EVT-HELPDESK-H-01" in valid_text and "EVT-HELPDESK-I-01" in valid_text)
        eq("bad_mixed.H_I_rows_parsed",
           [(e.ticket_id, e.event_type) for e in parsed if e.ticket_id in ("H", "I")],
           [("H", "CREATE"), ("H", "REPLY"), ("I", "CREATE")])
    else:
        add(f"fixture.{name}.known", False, f"no fixture-specific self-check for {name!r}")

    failures = [c for c in checks if not c["ok"]]
    return {
        "passed": not failures,
        "check_count": len(checks),
        "failed_count": len(failures),
        "checks": checks,
        "failures": failures,
    }

# ---------------------------------------------------------------------------
# Manifest, human-readable EXPECTED.md, root README/MANIFEST, docs/fixtures.md
# ---------------------------------------------------------------------------

GENERATOR_VERSION = "1.0.0"
MANIFEST_SCHEMA_VERSION = 1
EXPECTED_SCHEMA_VERSION = 1
BT = chr(96)   # backtick (keeps this source free of literal code fences)
BT3 = BT * 3

# Contract ambiguities / rulings documented for reviewers.  Each entry is
# (topic, resolution) and is rendered verbatim into EXPECTED.md / README / docs.
DOC_AMBIGUITIES = [
    ("P1 / P2 首响 SLA",
     "P1 due = CREATE + 60 分钟；P2 due = CREATE + 240 分钟。首响 = 该工单最早一条 REPLY 的 occurred_at。first_reply <= due 即达标（相等算达标；P2 恰好 4h 达标、4h+1s 不达标）。"),
    ("首响分子 / 分母 / 零分母",
     "分母 = 本周新建 且（已回复 或 due <= period_end）；分子 = 本周新建 且 已回复 且 first_reply <= due。分母为 0 时显示“暂无到期样本”，rate_percent 为 null，绝不显示 100%。"),
    ("pending（待定）口径",
     "pending = 本周新建 且 无 REPLY 且 due > period_end（与是否已解决无关；采用 lead 最终口径 A）。待定工时不计入首响分母（未到期），也不计入超时未响应清单。"),
    ("overdue_unreplied（超时未响应）口径",
     "只统计 period_end 时仍为 OPEN 且从未 REPLY、且 due <= period_end 的工单；已回复但首响超过 SLA 的工单（如 golden 的 C）不计入该清单。超时长度 = period_end - due（按小时，保留 1 位小数）。排序：priority(P1<P2) 升序、超时长度降序、ticket 升序。"),
    ("重开不重置首响",
     "首响始终取该 ticket 最早一条 REPLY；REOPEN 之后的新 REPLY 不改变首响，也不把该单算作新单。跨周重开只增加 REOPEN 所在周的 reopened 与期末开放数（edge 的 helpdesk:T-1002、custom_week 的 helpdesk:T-9001）。"),
    ("物化周与空周",
     "物化周 = 最早事件所在周 .. data_cutoff 所在周（含）；data_cutoff = MAX(occurred_at)；period_end = min(week_end, data_cutoff)；is_complete = (week_end <= data_cutoff)。无任何事件的周不物化（例如 pending 的 2025-12-08 周：无数据/空周，不产生全 0 行）。"),
    ("golden/late 的期初与 A 的超时小时",
     "A 于 2026-05-31 22:00（周日，属 2026-05-25 周）创建，P1 due 23:00，周末未回复 → 2026-05-25 周首响 0/1 = 0.00%、超时 1.0h、期末开放 1 张。到 2026-06-01 周 A 是期初开放工单，超时长度按 period_end（2026-06-08 00:00）− due（2026-05-31 23:00）= 169.0h；到 2026-06-08 部分周仍为 169.0h（早期草稿的 145h 系笔误，已更正）。"),
    ("edge 2026-09-14 周守恒的两种口径",
     "全数据集守恒：期初 2（helpdesk:T-1005、portal:T-1001）+ 新增 0 − 解决 0 + 重开 1（helpdesk:T-1002）= 期末 3。任务书原文“期初 0 + 新增 0 − 解决 0 + 重开 1 = 期末 1”是单张重开工单 T-1002 的口径。两者在 expected/EXPECTED.md 中并列说明；按站点拆分后守恒同样成立。"),
    ("big 的 8 个完整周与 9 个物化周",
     "任务要求 8 个完整周 2026-05-25..2026-07-13；额外手工边界单 BIG-BND-01 的 CREATE 恰为 2026-07-20T00:00:00+08:00，使 data_cutoff = 07-20 00:00:00，因此物化周多出 2026-07-20 部分周（period_end=cutoff，期初=07-13 期末、新增 1、待定 1、首响 0/0 显示“暂无到期样本”），共 9 个物化周（8 完整 + 1 部分）。所有随机事件 occurred_at 均 < 2026-07-20T00:00:00+08:00。"),
    ("跨来源同号",
     "工单主键是 (source, ticket_id)，不是 ticket_id。同一 ticket_id 在不同 source 下是两张独立工单，各自维护状态机、首响与守恒。clean 夹具中 golden/late/pending/boundary/pending_only 的票据标签用 ticket_id；edge/custom_week 与 big 用 source:ticket_id 以区分同号。"),
    ("整批拒绝 / 阻断语义",
     "conflict 与 bad_mixed 均按整批原子处理：任何一行冲突/非法都会使整批 rejected/blocked，合法行也不得入库（0 行发布）。row_no 采用物理 CSV 行号（表头为第 1 行，数据行 i 对应 row_no=i+1），与 load.py/rules.py 的 reject_row.row_no 一致；data_row 为数据行号（1..N）。"),
    ("事件发生时间与周归属",
     "周归属只看 occurred_at 换算到北京时间后的瞬时，且只转换一次；ingested_at 只要求 >= occurred_at（或按计划及时入库），不改变周归属。CSV 中 occurred_at/ingested_at 必须带显式偏移（+08:00、Z、+00:00、-05:00 等），同一工单的事件按实际瞬时排序且不得同刻。"),
]


# ---------------------------------------------------------------------------
# Small formatting helpers
# ---------------------------------------------------------------------------

def _dumps_json(obj: Any) -> str:
    """Canonical JSON text used for every *.json artifact (UTF-8, LF, trailing newline)."""
    return json.dumps(obj, ensure_ascii=False, indent=2) + "\n"


def _file_info(text: str) -> dict[str, Any]:
    raw = text.encode("utf-8")
    return {"sha256": _sha256_text(text), "bytes": len(raw)}


def _md_cell(value: Any) -> str:
    text = "" if value is None else str(value)
    return text.replace("|", "\\|").replace("\r", " ").replace("\n", " ")


def _md_table(headers: Sequence[Any], rows: Iterable[Sequence[Any]]) -> list[str]:
    out = ["| " + " | ".join(_md_cell(h) for h in headers) + " |",
           "| " + " | ".join("---" for _ in headers) + " |"]
    for row in rows:
        out.append("| " + " | ".join(_md_cell(c) for c in row) + " |")
    return out


def _inline(value: Any) -> str:
    if value is None:
        return "—"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (list, tuple)):
        return _fmt_list(list(value))
    if isinstance(value, dict):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def _fmt_list(values: Any) -> str:
    if not values:
        return "[]"
    if all(not isinstance(x, (dict, list, tuple)) for x in values):
        return "[" + ", ".join(str(x) for x in values) + "]"
    return json.dumps(values, ensure_ascii=False)


def _render_kv_md(key: str, value: Any, level: int = 0) -> list[str]:
    """Render nested dict/list data as markdown bullets (generic, lossless)."""
    indent = "    " * level
    head = f"{indent}- **{key}**：" if key else indent
    if isinstance(value, dict):
        if not value:
            return [head + "{}"] if key else []
        if key:
            out = [head]
            for k, v in value.items():
                out.extend(_render_kv_md(str(k), v, level + 1))
            return out
        out = []
        for k, v in value.items():
            out.extend(_render_kv_md(str(k), v, level))
        return out
    if isinstance(value, (list, tuple)):
        if not value:
            return [head + "[]"]
        if all(not isinstance(x, (dict, list, tuple)) for x in value):
            if len(value) > 4 or any(len(str(x)) > 60 for x in value):
                out = [head]
                for x in value:
                    out.append(f"{indent}  - {x}")
                return out
            return [head + _fmt_list(list(value))]
        out = [head]
        for i, item in enumerate(value, 1):
            if isinstance(item, dict):
                out.append(f"{indent}  - [{i}]")
                for k, v in item.items():
                    out.extend(_render_kv_md(str(k), v, level + 2))
            elif isinstance(item, (list, tuple)):
                out.append(f"{indent}  - [{i}] {_fmt_list(list(item))}")
            else:
                out.append(f"{indent}  - [{i}] {item}")
        return out
    if value is None:
        return [head + "—"]
    return [head + str(value)]


def _render_rules_md(rules: Any) -> list[str]:
    """EXPECTED_RULES is a dict; conflict/bad_mixed use a plain list."""
    if isinstance(rules, dict):
        return _render_kv_md("", rules)
    if isinstance(rules, list):
        return [f"- {item}" for item in rules]
    return [f"- {rules}"]


def _tickets_md(values: Any, limit: int = 32) -> str:
    values = list(values or [])
    if not values:
        return "[]"
    if len(values) <= limit:
        return _fmt_list(values)
    shown = ", ".join(str(v) for v in values[:limit])
    return "[" + shown + f", … 共 {len(values)} 项（余见 expected.json）]"


# ---------------------------------------------------------------------------
# Manifest
# ---------------------------------------------------------------------------

def _beijing_cutoff(expected: dict[str, Any]) -> str | None:
    """data_cutoff (+08:00 ISO) of a fixture; batch fixtures derive it from the state."""
    cutoff = expected.get("data_cutoff")
    if cutoff:
        return cutoff
    state = expected.get("state") or {}
    cu = state.get("cutoff_utc")
    if cu:
        return parse_ts(cu).astimezone(BEIJING).isoformat()
    return None


def _manifest_weeks(name: str, expected: dict[str, Any]) -> tuple[list[str], list[str], list[str], list[str]]:
    """(weeks, materialized, complete, partial) recorded in the manifest.

    For big, "weeks" stays the 8 required full Mondays (2026-05-25..2026-07-13)
    while materialized_weeks adds the 07-20 partial week (BIG-BND-01 cutoff).
    """
    materialized = list(expected.get("materialized_weeks") or [])
    complete = list(expected.get("complete_weeks") or [])
    partial = list(expected.get("partial_weeks") or [])
    if name == "big":
        weeks = list(BIG_WEEKS)
    else:
        weeks = list(materialized)
    return weeks, materialized, complete, partial


def _weeks_note(name: str, materialized: list[str], complete: list[str], partial: list[str]) -> str:
    if name == "big":
        return ("weeks 为任务要求的 8 个完整周（2026-05-25..2026-07-13）；BIG-BND-01 的 CREATE 恰在 "
                "2026-07-20T00:00:00+08:00，使 data_cutoff=2026-07-20 00:00:00、物化周多出部分周 2026-07-20"
                "（period_end=cutoff），故 materialized_weeks 共 9 周（8 完整 + 1 部分），required_full_weeks=8。")
    if name in ("conflict", "bad_mixed"):
        baseline = "fixtures/golden 导入后的基线状态" if name == "conflict" else "空态"
        return (f"{name} 预期整批拒绝/阻断（0 行入库）；weeks/materialized_weeks 表示{baseline}的物化周；"
                f"per_week_rows/per_week_new_tickets 是本文件自身可解析行按 occurred_at 归属周的统计。")
    if name == "late":
        return ("late 只有 1 行（D 的迟到 REPLY）；weeks/materialized_weeks 为 golden + late 合并后的物化周（3 周）；"
                "per_week_rows/per_week_new_tickets 仅统计 late 文件自身行（1 行、0 张新单）。")
    return (f"物化周 = 最早事件所在周 .. data_cutoff 所在周（含），共 {len(materialized)} 周："
            f"完整 {len(complete)} 周、部分 {len(partial)} 周；period_end = min(week_end, data_cutoff)。")


def _build_manifest(name: str, csv_text: str, parsed: Sequence[ParsedEvent],
                    expected: dict[str, Any], check: dict[str, Any],
                    seed: int = DEFAULT_SEED,
                    expected_text: str | None = None) -> dict[str, Any]:
    """Build manifest.json content and merge generator + manifest self-checks."""
    if expected_text is None:
        expected_text = _dumps_json(expected)
    stats = compute_stats(parsed)
    raw_rows = _raw_data_row_count(csv_text)
    parsed_rows = len(parsed)
    state = expected.get("state") or {}
    weeks, materialized, complete, partial = _manifest_weeks(name, expected)
    cutoff = _beijing_cutoff(expected)
    is_big = name == "big"
    golden_late = _golden_late_info(name, parsed)
    boundary_samples = _sample_counts(parsed)
    csv_bytes = len(csv_text.encode("utf-8"))
    ev_info = {"sha256": _sha256_text(csv_text), "bytes": csv_bytes}
    exp_info = {"sha256": _sha256_text(expected_text), "bytes": len(expected_text.encode("utf-8"))}
    bp = expected.get("big_profile") or {}

    boundary_counts: dict[str, Any] = {}
    for k, v in boundary_samples.items():
        if isinstance(v, dict):
            boundary_counts[k] = {kk: vv for kk, vv in v.items() if kk not in ("ticket_ids", "ticket_keys")}
        else:
            boundary_counts[k] = v
    boundary_counts["ticket_ids_included"] = False

    m: dict[str, Any] = {
        "schema_version": MANIFEST_SCHEMA_VERSION,
        "fixture": name,
        "profile": name,
        "kind": expected.get("kind", "clean"),
        "title": expected.get("title", FIXTURE_TITLES.get(name, name)),
        "description": FIXTURE_TITLES.get(name, ""),
        "seed": seed,
        "seed_in_use": is_big,
        "default_seed": DEFAULT_SEED,
        "seed_note": (
            f"big 的随机工单/跨来源对/跨周重开/P2 边界样本由 seed 决定；默认 seed={DEFAULT_SEED}，重复生成字节一致。"
            if is_big else
            f"固定手写夹具：events.csv 不由 seed 决定；seed={seed} 仅记录本次生成调用参数。"
        ),
        "generated_at": GENERATED_AT,
        "generator": "src/generate.py",
        "generator_version": GENERATOR_VERSION,
        "expected_result": expected.get("expected_result", "committed"),
        "baseline": expected.get("baseline"),
        "import_sequence": list(FIXTURE_IMPORT_ORDER),
        "source_file": expected.get("source_file"),
        "applies_to": list(expected.get("applies_to") or [name]),
        "files": {
            "events.csv": ev_info,
            "expected.json": exp_info,
            "EXPECTED.md": {},
        },
        "csv": {
            "path": fixture_rel_path(name),
            "encoding": "UTF-8 (no BOM)",
            "line_endings": "LF",
            "delimiter": ",",
            "header": list(HEADER),
            "data_rows": raw_rows,
            "parsed_rows": parsed_rows,
            "sha256": ev_info["sha256"],
            "bytes": ev_info["bytes"],
        },
        "event_rows": raw_rows,
        "parsed_rows": parsed_rows,
        "distinct_tickets": stats["distinct_tickets"],
        "distinct_ticket_keys": stats["distinct_ticket_keys"],
        "event_type_counts": stats["event_type_counts"],
        "per_week_rows": stats["per_week_rows"],
        "per_week_new_tickets": stats["per_week_new_tickets"],
        "weeks": weeks,
        "weeks_note": _weeks_note(name, materialized, complete, partial),
        "full_weeks": list(BIG_WEEKS) if is_big else list(complete),
        "required_full_weeks": 8 if is_big else None,
        "materialized_weeks": materialized,
        "week_count": len(materialized),
        "full_week_count": len(complete),
        "complete_weeks": complete,
        "partial_weeks": partial,
        "period_start": materialized[0] if materialized else None,
        "data_cutoff": cutoff,
        "occurred_range": {"min": iso_bj(stats["min_occurred_bj"]), "max": iso_bj(stats["max_occurred_bj"])},
        "ingested_range": {"min": iso_bj(stats["min_ingested_bj"]), "max": iso_bj(stats["max_ingested_bj"])},
        "site_list": list(SITES), "sites": stats["sites"],
        "team_list": list(TEAMS), "teams": stats["teams"],
        "source_list": list(SOURCES), "sources": stats["sources"],
        "priority_list": list(PRIORITIES), "priorities": stats["priorities"],
        "label_style": expected.get("label_style", "ticket_id"),
        "golden_late": golden_late,
        "golden_late_events": {
            "golden_event_ids": list(golden_late["golden_event_ids"]),
            "late_event_ids": list(golden_late["late_event_ids"]),
            "golden_rows_present_identical": golden_late["golden_rows_present_identical"],
            "late_rows_present_identical": golden_late["late_rows_present_identical"],
            "golden_included": golden_late["golden_included"],
            "late_included": golden_late["late_included"],
            "requires_golden": golden_late["requires_golden"],
            "match_rule": golden_late["match_rule"],
            "note": golden_late["note"],
        },
        "boundary_samples": boundary_samples,
        "boundary_sample_counts": boundary_counts,
        "engineered_samples": (expected.get("big_profile") or {}).get("engineered_samples") if is_big else None,
    }

    # -- manifest consistency checks (merged into self_check) ---------------
    man_checks: list[dict[str, Any]] = []

    def madd(check_name: str, cond: bool, detail: str = "") -> None:
        man_checks.append({"check": "manifest." + check_name, "ok": bool(cond), "detail": detail})

    def meq(check_name: str, got: Any, want: Any) -> None:
        madd(check_name, got == want, f"got {got!r}, want {want!r}")

    meq("csv.header", m["csv"]["header"], list(HEADER))
    meq("csv.data_rows_is_physical_rows", m["event_rows"], raw_rows)
    meq("csv.parsed_rows_is_len_parsed", m["parsed_rows"], parsed_rows)
    meq("csv.sha256_matches_files", m["csv"]["sha256"], m["files"]["events.csv"]["sha256"])
    meq("csv.bytes_matches_files", m["csv"]["bytes"], m["files"]["events.csv"]["bytes"])
    meq("csv.bytes_is_utf8_len", m["csv"]["bytes"], len(csv_text.encode("utf-8")))
    meq("expected.sha256_matches_files", exp_info["sha256"], m["files"]["expected.json"]["sha256"])
    meq("stats.distinct_tickets", m["distinct_tickets"], stats["distinct_tickets"])
    meq("stats.distinct_ticket_keys", m["distinct_ticket_keys"], stats["distinct_ticket_keys"])
    meq("stats.sum_event_type_counts", sum(m["event_type_counts"].values()), parsed_rows)
    meq("stats.sum_per_week_rows", sum(m["per_week_rows"].values()), parsed_rows)
    if name in ("late", "conflict", "bad_mixed"):
        # late is a follow-up REPLY batch and conflict/bad_mixed are rejected: their
        # per_week_new_tickets only counts CREATE rows present in the file itself.
        madd("stats.new_tickets_le_keys",
             sum(m["per_week_new_tickets"].values()) <= m["distinct_ticket_keys"],
             f"new={sum(m['per_week_new_tickets'].values())} keys={m['distinct_ticket_keys']}")
    else:
        meq("stats.sum_per_week_new_tickets", sum(m["per_week_new_tickets"].values()), m["distinct_ticket_keys"])
    madd("stats.distinct_tickets_le_keys",
         m["distinct_tickets"] <= m["distinct_ticket_keys"] and m["distinct_tickets"] >= 0,
         f"tickets={m['distinct_tickets']} keys={m['distinct_ticket_keys']}")
    meq("manifest.materialized_weeks", m["materialized_weeks"], list(expected.get("materialized_weeks") or []))
    meq("manifest.complete_weeks", m["complete_weeks"], list(expected.get("complete_weeks") or []))
    meq("manifest.partial_weeks", m["partial_weeks"], list(expected.get("partial_weeks") or []))
    meq("manifest.week_count", m["week_count"], len(m["materialized_weeks"]))
    meq("manifest.full_week_count", m["full_week_count"], len(m["complete_weeks"]))
    meq("manifest.expected_result", m["expected_result"], expected.get("expected_result", "committed"))
    meq("manifest.seed", m["seed"], seed)
    meq("manifest.generated_at_is_fixed", m["generated_at"], GENERATED_AT)
    madd("manifest.date_cutoff_matches_state",
         cutoff == (parse_ts(state["cutoff_utc"]).astimezone(BEIJING).isoformat() if state.get("cutoff_utc") else None),
         f"cutoff={cutoff!r}")

    stats_match_weeks = name in ("golden", "big", "pending", "edge", "pending_only", "boundary", "custom_week")
    if stats_match_weeks:
        meq("stats.weeks_keys", sorted(m["per_week_rows"]), sorted(m["materialized_weeks"]))
        meq("stats.per_week_rows_keys", sorted(m["per_week_rows"]), sorted(m["materialized_weeks"]))
        meq("stats.per_week_new_keys", sorted(m["per_week_new_tickets"]), sorted(m["materialized_weeks"]))
    if name == "late":
        meq("late.event_rows", m["event_rows"], 1)
        meq("late.golden_rows_present", golden_late["golden_rows_present_identical"], 0)
        meq("late.late_rows_present", golden_late["late_rows_present_identical"], 1)
        madd("late.requires_golden", golden_late["requires_golden"] is True)
    if name == "golden":
        meq("golden.event_rows", m["event_rows"], 11)
        meq("golden.golden_rows_present", golden_late["golden_rows_present_identical"], 11)
        meq("golden.late_rows_present", golden_late["late_rows_present_identical"], 0)
    if name == "edge":
        meq("edge.materialized_weeks", m["materialized_weeks"], ["2026-09-07", "2026-09-14"])
        meq("edge.cross_source_ticket_id_count", (boundary_samples.get("cross_source_same_ticket_id") or {}).get("ticket_id_count"), 1)
        meq("edge.cross_source_ticket_key_count", (boundary_samples.get("cross_source_same_ticket_id") or {}).get("ticket_key_count"), 2)
        meq("edge.cross_week_reopen_count", (boundary_samples.get("cross_week_reopen") or {}).get("count"), 1)
        meq("edge.p2_exact_4h_count", (boundary_samples.get("p2_exactly_4h_first_reply") or {}).get("count"), 1)
        meq("edge.p2_over_1s_count", (boundary_samples.get("p2_over_by_1s_first_reply") or {}).get("count"), 1)
        meq("edge.p2_sunday_pending_count", (boundary_samples.get("p2_sunday_night_unanswered_pending") or {}).get("count"), 1)
    if name == "pending":
        meq("pending.materialized_weeks", m["materialized_weeks"], ["2025-12-01"])
        meq("pending.event_rows", m["event_rows"], 2)
    if name == "conflict":
        meq("conflict.event_rows", m["event_rows"], 3)
        meq("conflict.parsed_rows", m["parsed_rows"], 3)
        meq("conflict.expected_result", m["expected_result"], "rejected")
    if name == "bad_mixed":
        meq("bad_mixed.event_rows", m["event_rows"], 18)
        meq("bad_mixed.parsed_rows", m["parsed_rows"], 16)
        meq("bad_mixed.expected_result", m["expected_result"], "blocked")
        meq("bad_mixed.empty_state_weeks", m["materialized_weeks"], [])
        meq("bad_mixed.empty_state_ticket_count", m["distinct_tickets"], 8)
    if is_big:
        meq("big.weeks", m["weeks"], list(BIG_WEEKS))
        meq("big.full_weeks", m["full_weeks"], list(BIG_WEEKS))
        meq("big.required_full_weeks", m["required_full_weeks"], 8)
        meq("big.full_week_count", m["full_week_count"], 8)
        meq("big.week_count", m["week_count"], 9)
        meq("big.materialized_weeks", m["materialized_weeks"], list(BIG_WEEKS) + ["2026-07-20"])
        meq("big.partial_weeks", m["partial_weeks"], ["2026-07-20"])
        meq("big.data_cutoff", m["data_cutoff"], "2026-07-20T00:00:00+08:00")
        meq("big.distinct_ticket_keys", m["distinct_ticket_keys"], 10507)
        meq("big.distinct_tickets", m["distinct_tickets"], 10447)
        meq("big.event_rows", m["event_rows"], bp.get("event_rows"))
        meq("big.event_type_counts", m["event_type_counts"], bp.get("event_type_counts"))
        meq("big.per_week_rows", m["per_week_rows"], bp.get("per_week_rows"))
        meq("big.per_week_new_tickets", m["per_week_new_tickets"], bp.get("per_week_new_tickets"))
        meq("big.sites_set", sorted(m["sites"]), sorted(SITES))
        meq("big.teams_set", sorted(m["teams"]), sorted(TEAMS))
        meq("big.sources_set", sorted(m["sources"]), sorted(SOURCES))
        meq("big.priorities_set", sorted(m["priorities"]), sorted(PRIORITIES))
        meq("big.random_week_new_sum", sum(v for k, v in m["per_week_new_tickets"].items() if k in BIG_RANDOM_WEEKS), 10501)
        meq("big.golden_rows_present", golden_late["golden_rows_present_identical"], 11)
        meq("big.late_rows_present", golden_late["late_rows_present_identical"], 1)
        eng = m.get("engineered_samples") or {}
        madd("big.engineered_all_ok", bool(eng.get("all_ok")) and not eng.get("problems"), f"problems={eng.get('problems')!r}")
        meq("big.engineered_problems", eng.get("problems"), [])
        meq("big.engineered_golden_rows", eng.get("golden_rows_in_big"), 11)
        meq("big.engineered_late_rows", eng.get("late_rows_in_big"), 1)
        sc = eng.get("sample_counts_summary") or {}
        cs = sc.get("cross_source_same_ticket_id") or {}
        meq("big.sample_cross_source_count", cs.get("count"), 60)
        meq("big.sample_cross_source_keys", cs.get("ticket_key_count"), 120)
        meq("big.sample_cross_week_reopen", (sc.get("cross_week_reopen") or {}).get("count"), 150)
        meq("big.sample_p2_exact_4h", (sc.get("p2_exactly_4h_first_reply") or {}).get("count"), 24)
        meq("big.sample_p2_over_1s", (sc.get("p2_over_by_1s_first_reply") or {}).get("count"), 24)
        meq("big.sample_p2_sunday_pending", (sc.get("p2_sunday_night_unanswered_pending") or {}).get("count"), 25)
        madd("big.random_ids_within_range",
             bp.get("random_ticket_ids") == 10440 and bp.get("random_ticket_keys") == 10500,
             f"ids={bp.get('random_ticket_ids')} keys={bp.get('random_ticket_keys')}")
        madd("big.occurred_lt_horizon",
             iso_bj(stats["max_occurred_bj"]) == "2026-07-20T00:00:00+08:00" and iso_bj(stats["min_occurred_bj"]) >= "2026-05-31T22:00:00+08:00",
             f"min={iso_bj(stats['min_occurred_bj'])} max={iso_bj(stats['max_occurred_bj'])}")

    base_checks = list(check.get("checks") or [])
    base_failed = [c for c in base_checks if not c.get("ok")]
    man_failed = [c for c in man_checks if not c.get("ok")]
    all_checks = base_checks + man_checks
    failures = base_failed + man_failed
    m["self_check"] = {
        "passed": (not failures) and bool(check.get("passed", False)),
        "check_count": len(all_checks),
        "failed_count": len(failures),
        "generator_check_count": len(base_checks),
        "generator_failed_count": len(base_failed),
        "manifest_check_count": len(man_checks),
        "manifest_failed_count": len(man_failed),
        "checks": all_checks,
        "failures": failures,
    }
    m["notes"] = [
        "self_check 由生成器独立运行：只使用本文件内的 CSV 解析、合同校验、状态机重放与参考周聚合（不 import src/load.py、src/timeutil.py、sql/views）。",
        "manifest.<check> 项核对本 manifest 的统计数字与 events.csv 实际解析结果一致；generator 项核对 expected 与独立重算结果、手算锚点及各夹具专项断言。",
        "events.csv 行序：按 (occurred_at 瞬时, source, event_id) 升序；UTF-8 无 BOM、LF、末尾换行、9 列固定表头。",
        "generated_at 为固定占位值（2026-12-28T00:00:00+08:00），不取当前时间，保证重复生成字节一致。",
    ]
    return m

# === PART3E-C2 ===


# ---------------------------------------------------------------------------
# EXPECTED.md renderer
# ---------------------------------------------------------------------------

def _weeks_summary(expected: dict[str, Any]) -> list[dict[str, Any]]:
    """Compact per-week digest reused by the root MANIFEST/README/docs."""
    out: list[dict[str, Any]] = []
    for wk, w in (expected.get("weeks") or {}).items():
        fr = w.get("first_response") or {}
        od = w.get("overdue_unanswered") or {}
        out.append({
            "week": wk,
            "is_complete": bool(w.get("is_complete")),
            "period_end": w.get("period_end"),
            "opening_open": w.get("opening_open"),
            "new_tickets": w.get("new_tickets"),
            "resolved": w.get("resolved"),
            "reopened": w.get("reopened"),
            "closing_open": w.get("closing_open"),
            "first_response": fr.get("display"),
            "pending": w.get("pending"),
            "overdue_unanswered": od.get("count"),
            "conservation_balanced": bool((w.get("conservation") or {}).get("balanced")),
        })
    return out


def _key_answers_table(expected: dict[str, Any], *, limit: int = 32) -> list[str]:
    ka = expected.get("key_answers") or {}
    weeks = expected.get("weeks") or {}
    rows = []
    for wk, a in ka.items():
        cons_ok = bool(((weeks.get(wk) or {}).get("conservation") or {}).get("balanced"))
        rows.append((wk, "完整" if a.get("is_complete") else "部分", a.get("period_end"),
                     a.get("opening_open"), a.get("new_tickets"), a.get("resolved"), a.get("reopened"), a.get("closing_open"),
                     a.get("first_response"), a.get("pending"), _tickets_md(a.get("pending_tickets") or [], limit),
                     a.get("overdue_unanswered_count"), _tickets_md(a.get("overdue_unanswered_tickets") or [], limit),
                     "OK" if cons_ok else "FAIL"))
    return _md_table(["周", "类型", "period_end", "期初", "新增", "解决", "重开", "期末", "首响", "待定", "待定票据", "超时", "超时未响应票据", "守恒"], rows)


def _clean_week_block(wk: str, w: dict[str, Any], *, state_week: dict[str, Any] | None,
                      is_big: bool, label_style: str, limit: int = 32) -> list[str]:
    """One week of a clean fixture: conservation, first response, lists, per-site/team tables."""
    out: list[str] = []
    a = out.append
    kind = "完整周" if w.get("is_complete") else "部分周"
    cons = w.get("conservation") or {}
    fr = w.get("first_response") or {}
    od = w.get("overdue_unanswered") or {}
    a(f"### 周 {wk}（{kind}；period_end = {w.get('period_end')} ≈ {w.get('period_end_local')} 北京时间）")
    a("")
    a(f"- 守恒：{cons.get('expression')} → {'平衡' if cons.get('balanced') else '不平衡'}")
    a(f"- 首响：**{fr.get('display')}**（分子 {fr.get('numerator')} / 分母 {fr.get('denominator')}；rate_percent = {_inline(fr.get('rate_percent'))}；待定 {w.get('pending')}；分母为 0 时显示“暂无到期样本”，不是 100%）")
    a(f"- 超时未响应：{od.get('count')} 张 → {_tickets_md(od.get('tickets') or [], limit)}")
    if w.get("pending"):
        a(f"- 待定票据：{_tickets_md(w.get('pending_tickets') or [], limit)}")
    a("")
    out.extend(_md_table(["本周指标", "值"], [
        ("期初开放（opening_open）", w.get("opening_open")),
        ("新增（new_tickets）", w.get("new_tickets")),
        ("解决（resolved）", w.get("resolved")),
        ("重开（reopened）", w.get("reopened")),
        ("期末开放（closing_open）", w.get("closing_open")),
        ("守恒（期初 + 新增 − 解决 + 重开 = 期末）", f"{cons.get('expression')}（{'平衡' if cons.get('balanced') else '不平衡'}）"),
        ("首响达标分子 / 分母", f"{fr.get('numerator')} / {fr.get('denominator')}"),
        ("首响达标率", fr.get("display")),
        ("待定数（本周新建、无回复、到期晚于 period_end）", w.get("pending")),
        ("超时未响应数（期末仍开放、无回复、已到期）", od.get("count")),
    ]))
    a("")
    list_rows: list[tuple[str, str]] = []
    if "closing_open_tickets" in w:
        list_rows.append(("期末开放票据（closing_open_tickets）", _tickets_md(w.get("closing_open_tickets") or [], limit)))
    if "numerator_tickets" in fr:
        list_rows.append(("首响达标票据（numerator_tickets）", _tickets_md(fr.get("numerator_tickets") or [], limit)))
        list_rows.append(("首响分母票据（denominator_tickets）", _tickets_md(fr.get("denominator_tickets") or [], limit)))
    list_rows.append(("待定票据（pending_tickets）", _tickets_md(w.get("pending_tickets") or [], limit)))
    list_rows.append(("超时未响应票据（overdue_unanswered.tickets）", _tickets_md(od.get("tickets") or [], limit)))
    out.extend(_md_table(["票据清单", "值"], list_rows))
    a("")
    details = od.get("details") or []
    if details:
        a("超时未响应明细（排序：priority 升序、超时长度降序、ticket 升序）：")
        a("")
        out.extend(_md_table(
            ["票据", "source", "ticket_id", "优先级", "站点", "团队", "创建（北京）", "到期（北京）", "超时"],
            [(d.get("ticket"), d.get("source"), d.get("ticket_id"), d.get("priority"), d.get("site"), d.get("team"),
              d.get("created"), d.get("due"), d.get("overdue_length") or f"{d.get('overdue_hours')}h") for d in details]))
        a("")
    a("逐站点守恒（期初 + 新增 − 解决 + 重开 = 期末）：")
    a("")
    out.extend(_md_table(["站点", "期初", "新增", "解决", "重开", "期末", "首响（达标率）", "待定", "超时", "守恒"], [
        (site, s.get("opening_open"), s.get("new_tickets"), s.get("resolved"), s.get("reopened"), s.get("closing_open"),
         (s.get("first_response") or {}).get("display"), s.get("pending"), (s.get("overdue_unanswered") or {}).get("count"),
         "OK" if (s.get("conservation") or {}).get("balanced") else "FAIL")
        for site, s in (w.get("per_site") or {}).items()]))
    a("")
    if state_week:
        pt = state_week.get("per_team") or {}
        if pt:
            a("逐团队守恒（state.per_team；团队与站点并非总是一一对应：golden 为 华东→一组、华北→二组、华南→三组，edge 额外出现 华北/三组、华南/二组）：")
            a("")
            out.extend(_md_table(["团队", "期初", "新增", "解决", "重开", "期末", "首响（达标率）", "待定", "超时", "守恒"], [
                (f"{t.get('team_name')}（{code}）", t.get("open_at_start"), t.get("new_tickets"), t.get("resolved_count"),
                 t.get("reopened_count"), t.get("open_at_end"), (t.get("first_reply_rate") or {}).get("display"),
                 t.get("first_reply_pending"), t.get("overdue_unreplied"), "OK" if t.get("conservation_ok") else "FAIL")
                for code, t in pt.items()]))
            a("")
    if is_big:
        a("注：big 为避免超出可读规模，不列出 closing_open_tickets 与首响达标/分母票据清单，也不列超时明细；待定/超时票据清单保留（超长时截断显示，完整列表见 expected.json）；逐站点/逐团队各桶亦只保留计数，清单见 expected.json 的 state。")
        a("")
    elif label_style != "ticket_id":
        a(f"注：票据标签为 {BT}source:ticket_id{BT}（区分跨来源同号）；周表上的票据清单是全来源并集，逐站点/逐团队各桶的票据清单见 expected.json 的 weeks.{wk}.per_site。")
        a("")
    return out


def _state_core_lines(state: dict[str, Any]) -> list[str]:
    """Compact markdown view of expected.state (weeks + totals)."""
    state = state or {}
    out: list[str] = []
    if not state.get("weeks"):
        out.append(f"- 空态：cutoff_utc = {_inline(state.get('cutoff_utc'))}；ticket_count = {state.get('ticket_count', 0)}；event_count = {state.get('event_count', 0)}；materialized_weeks = {_fmt_list(state.get('materialized_weeks') or [])}")
        if state.get("state_note"):
            out.append(f"- 说明：{state['state_note']}")
        return out
    out.append(f"- cutoff_utc：{BT}{state.get('cutoff_utc')}{BT}；cutoff_local：{BT}{state.get('cutoff_local')}{BT}；ticket_count = {state.get('ticket_count')}；distinct_ticket_ids = {state.get('distinct_ticket_ids')}；event_count = {state.get('event_count')}；materialized_weeks = {_fmt_list(state.get('materialized_weeks') or [])}")
    if state.get("lists_included") is False:
        out.append(f"- 票据清单：{state.get('lists_note') or '未列出全量清单，仅保留计数。'}")
    out.append("")
    rows = []
    for w in state.get("weeks", []):
        t = w.get("totals") or {}
        rows.append((w.get("week_start"), "完整" if w.get("is_complete") else "部分", w.get("period_end_utc"),
                     t.get("open_at_start"), t.get("new_tickets"), t.get("resolved_count"), t.get("reopened_count"), t.get("open_at_end"),
                     (t.get("first_reply_rate") or {}).get("display"), t.get("first_reply_pending"), t.get("overdue_unreplied"),
                     "OK" if t.get("conservation_ok") else "FAIL"))
    out.extend(_md_table(["周", "类型", "period_end_utc", "期初", "新增", "解决", "重开", "期末", "首响", "待定", "超时", "守恒"], rows))
    out.append("")
    out.append("state.weeks[*].per_site（键 east/south/north = 华东/华南/华北站点）与 per_team（键 team1/team2/team3 = 实施一组/二组/三组）的逐周计数与 expected.json 完全一致；state.weeks[*].per_site 的各桶字段与逐周章节的逐站点表相同。")
    return out


def _big_profile_lines(bp: dict[str, Any]) -> list[str]:
    out: list[str] = []
    out.extend(_md_table(["项目", "值"], [
        ("seed", bp.get("seed")),
        ("随机 ticket_id 区间", bp.get("random_ticket_id_range")),
        ("随机 ticket_id 数 / ticket key 数", f"{bp.get('random_ticket_ids')} / {bp.get('random_ticket_keys')}"),
        ("手工边界单", _fmt_list(bp.get("hand_made_ticket_ids") or [])),
        ("golden 工单", _fmt_list(bp.get("golden_ticket_ids") or [])),
        ("随机创建周", _fmt_list(bp.get("random_created_weeks") or [])),
        ("要求完整周数 / 实际完整周数", f"{bp.get('required_full_weeks')} / {bp.get('full_week_count')}"),
        ("物化周数（含部分周）", bp.get("materialized_week_count")),
        ("部分周", bp.get("partial_week")),
        ("部分周原因", bp.get("partial_week_reason")),
        ("data_cutoff", bp.get("cutoff")),
        ("occurred_at 窗口", " ~ ".join(bp.get("occurred_window") or [])),
        ("ingested_at 窗口", " ~ ".join(bp.get("ingested_window") or [])),
        ("站点 / 团队 / 来源 / 优先级", f"{_fmt_list(bp.get('site_list') or [])} / {_fmt_list(bp.get('team_list') or [])} / {_fmt_list(bp.get('source_list') or [])} / {_fmt_list(bp.get('priority_list') or [])}"),
        ("事件行数 / 工单 key / 工单 id", f"{bp.get('event_rows')} / {bp.get('distinct_ticket_keys')} / {bp.get('distinct_tickets')}"),
        ("事件类型计数", _inline(bp.get("event_type_counts"))),
        ("per_week_new_tickets", _inline(bp.get("per_week_new_tickets"))),
        ("per_week_rows", _inline(bp.get("per_week_rows"))),
        ("导入顺序", _inline(bp.get("import_order"))),
        ("清单省略说明", bp.get("omitted_lists")),
    ]))
    out.append("")
    glh = bp.get("golden_late_weeks_hand_checked") or {}
    if glh:
        out.append("手工锚点（与 golden/late 人工答案逐项核对）：")
        out.append("")
        out.extend(_render_kv_md("", glh))
        out.append("")
    eng = bp.get("engineered_samples") or {}
    if eng:
        out.append("构造样本核验（engineered_samples，按 ticket_id 区间逐类验证）：")
        out.append("")
        out.extend(_render_kv_md("", eng))
        out.append("")
    return out


def render_expected_md(name: str, expected: dict[str, Any], manifest: dict[str, Any]) -> str:
    """Render the human-readable EXPECTED.md for one fixture."""
    L: list[str] = []
    a = L.append
    sec_no = [0]
    is_big = name == "big"
    limit = 8 if is_big else 32
    label_style = expected.get("label_style", "ticket_id")
    kind = expected.get("kind", "clean")
    title = expected.get("title") or FIXTURE_TITLES.get(name, name)

    def sec(title_text: str) -> None:
        sec_no[0] += 1
        L.append(f"## {sec_no[0]}. {title_text}")
        L.append("")

    a(f"# {title}")
    a("")
    a(f"> 夹具 {BT}{name}{BT}（kind = {BT}{kind}{BT}）的预期答案 · 可读版。机器可读版：同目录 {BT}expected.json{BT}；元数据与自检：同目录 {BT}manifest.json{BT}。")
    a(f"> 自动生成（{BT}src/generate.py{BT} v{GENERATOR_VERSION}；generated_at = {GENERATED_AT} 为固定值；纯 Python 标准库，不 import 被测聚合代码）；请勿手改，口径变更请改生成器后重新生成。")
    a("")

    sec("夹具与文件")
    info = [
        ("夹具", f"{BT}{name}{BT}（kind = {kind}；预期导入结果 = {BT}{manifest.get('expected_result', 'committed')}{BT}）"),
        ("说明", manifest.get("description") or title),
        ("CSV 文件", f"{BT}{manifest['csv']['path']}{BT}（UTF-8 无 BOM、LF、逗号分隔、固定 9 列表头）"),
        ("CSV 行数", f"物理数据行 {manifest['event_rows']}；独立解析成功 {manifest['parsed_rows']} 行"),
        ("CSV SHA-256 / 字节", f"{BT}{manifest['csv']['sha256']}{BT} / {manifest['csv']['bytes']}"),
        ("物化周", f"{manifest['week_count']} 周：{', '.join(manifest['materialized_weeks']) or '无'}（完整 {manifest['full_week_count']}、部分 {len(manifest['partial_weeks'])}）"),
        ("完整周 / 部分周", f"{_fmt_list(manifest['complete_weeks'])} / {_fmt_list(manifest['partial_weeks'])}"),
        ("data_cutoff", f"{manifest.get('data_cutoff') or '—'}（= MAX(occurred_at) 换算到 +08:00）"),
        ("标签风格（label_style）", f"{BT}{label_style}{BT}" + ("（source:ticket_id）" if label_style == "source" else "（ticket_id）")),
        ("seed", f"{manifest.get('seed')}（{manifest.get('seed_note', '')}）"),
        ("applies_to", _fmt_list(expected.get("applies_to") or [name])),
        ("computed_by", expected.get("computed_by") or "—"),
    ]
    L.extend(_md_table(["项目", "值"], info))
    a("")

    sec("计算口径（规则）")
    a("以下规则与 expected.json 的 rules 字段一致；判定细节、歧义与最合理解释见文末“合同歧义与最合理解释”。")
    a("")
    if kind == "rejected_batch":
        L.extend(_render_rules_md(expected.get("rules") or []))
    else:
        L.extend(_render_rules_md(expected.get("rules") or EXPECTED_RULES))
    a("")

    state = expected.get("state") or {}
    state_by_week = {w.get("week_start"): w for w in state.get("weeks", [])}

    if kind == "clean":
        sec("关键答案速览（按周）")
        a(f"首响列格式：{BT}达标分子/分母 = 达标率{BT}；分母为 0 时显示“暂无到期样本”（rate_percent=null，不显示 100%）。")
        a("")
        L.extend(_key_answers_table(expected, limit=limit))
        a("")

        sec("逐周答案")
        a("每个物化周逐项列出：守恒、首响、待定、超时未响应（含明细）、票据清单、逐站点守恒、逐团队守恒。所有列表均按标签升序；完整机器可读结构见 expected.json 的 weeks[week] 与 state.weeks。")
        a("")
        notes_by_week = expected.get("weekly_notes") or expected.get("week_notes") or {}
        for wk, w in (expected.get("weeks") or {}).items():
            L.extend(_clean_week_block(wk, w, state_week=state_by_week.get(wk), is_big=is_big,
                                       label_style=label_style, limit=limit))
            note = notes_by_week.get(wk)
            if note:
                a(f"**本周说明（{wk}）**：{note}")
                a("")

        tc = expected.get("ticket_conclusions") or {}
        if tc:
            sec("逐工单结论")
            for k, v in tc.items():
                a(f"### {k}")
                a("")
                if isinstance(v, dict):
                    L.extend(_render_kv_md("", v))
                else:
                    a(f"- {v}")
                a("")

        sc = expected.get("scenario_checks") or {}
        if sc:
            sec("场景专项核验")
            for k, v in sc.items():
                a(f"### {k}")
                a("")
                if isinstance(v, dict):
                    L.extend(_render_kv_md("", v))
                else:
                    a(f"- {v}")
                a("")

        if expected.get("delta_vs_golden"):
            sec("与 golden 的差异（late 补录效果）")
            a("补录 1 行 D 的迟到 REPLY 后，各周指标的变化（其余字段不变）：")
            a("")
            L.extend(_render_kv_md("", expected["delta_vs_golden"]))
            a("")

        if expected.get("empty_week"):
            sec("空周说明（2025-12-08）")
            L.extend(_render_kv_md("", expected["empty_week"]))
            a("")

        for extra_key, extra_title in (
            ("boundary_notes", "周期边界说明（boundary）"),
            ("cross_source_pair", "跨来源同号样本（custom_week）"),
            ("week_summary_notes", "补充说明"),
        ):
            if expected.get(extra_key):
                sec(extra_title)
                val = expected[extra_key]
                if isinstance(val, dict):
                    L.extend(_render_kv_md("", val))
                elif isinstance(val, list):
                    for item in val:
                        a(f"- {item}")
                else:
                    a(f"- {val}")
                a("")

        if expected.get("big_profile"):
            sec("Big 规模画像（big_profile）")
            L.extend(_big_profile_lines(expected["big_profile"]))
            a("")

    else:
        # rejected_batch (conflict / bad_mixed)
        sec("预期导入结果（整批拒绝）")
        rows = [
            ("expected_result", f"{BT}{expected.get('expected_result')}{BT}"),
            ("published_rows", f"{expected.get('published_rows', 0)}（整批原子拒绝，任何行都不入库）"),
            ("基线（baseline）", f"{BT}{expected.get('baseline')}{BT}；失败批次后的库内状态 = {BT}{expected.get('state_source') or expected.get('state_equals')}{BT}"),
            ("原因", expected.get("reason")),
            ("规则依据", expected.get("rules_ref")),
        ]
        L.extend(_md_table(["项目", "值"], rows))
        a("")
        if expected.get("state_note"):
            a(f"- 状态说明：{expected['state_note']}")
            a("")
        if expected.get("how_to_apply"):
            a("### 如何应用 / 验收要点")
            a("")
            for item in expected["how_to_apply"]:
                a(f"- {item}")
            a("")

        sec("行计划（row_plan）")
        rp = expected.get("row_plan") or []
        if rp:
            keys = list(rp[0].keys())
            L.extend(_md_table(keys, [[r.get(k) for k in keys] for r in rp]))
        else:
            a("（无）")
        a("")
        a("row_no 语义：物理 CSV 行号（表头为第 1 行，数据行 i 对应 row_no = i + 1），与 load.py / rules.py 的 reject_row.row_no 一致；data_row 为数据行号（1..N）。")
        a("")

        sec("缺陷明细（defects）")
        defects = expected.get("defects") or []
        for i, d in enumerate(defects, 1):
            cls = d.get("class") or d.get("defect_class") or "?"
            a(f"### 缺陷 {i}/{len(defects)}：{cls}")
            a("")
            body = {k: v for k, v in d.items() if k not in ("class", "defect_class")}
            if body:
                L.extend(_render_kv_md("", body))
            a("")

        if name == "conflict":
            sec("同一文件单独导入 vs golden 之后合并导入")
            a("### 单独导入（standalone，不经 golden）")
            a("")
            L.extend(_render_kv_md("", expected.get("standalone") or {}))
            a("")
            a("### golden 之后合并导入（merged_with_golden，canonical 场景）")
            a("")
            L.extend(_render_kv_md("", expected.get("merged_with_golden") or {}))
            a("")
        elif name == "bad_mixed":
            sec("解析/校验错误、缺陷类别与“合法行也不得入库”")
            a("### 单批解析与校验结果（standalone）")
            a("")
            L.extend(_render_kv_md("", expected.get("standalone") or {}))
            a("")
            a("### 缺陷类别汇总（defect_classes）")
            a("")
            L.extend(_render_kv_md("", expected.get("defect_classes") or {}))
            a("")
            a("### 合法行也不得入库（valid_rows_that_must_not_publish）")
            a("")
            v = expected.get("valid_rows_that_must_not_publish")
            if isinstance(v, dict):
                L.extend(_render_kv_md("", v))
            elif isinstance(v, list):
                for item in v:
                    a(f"- {item}")
            else:
                a(f"- {v}")
            a("")

    notes = expected.get("notes")
    if notes:
        sec("人工手算依据与备注")
        for note in notes:
            a(f"- {note}")
        a("")

    sec("批次预期（batches）")
    batches = expected.get("batches") or []
    if batches:
        a("按 load.py 语义（row_no = 物理 CSV 行号）给出的各导入场景结果：")
        a("")
        L.extend(_md_table(
            ["场景", "canonical", "file", "input", "new", "dup", "rejected", "blocked", "outcome", "error_code"],
            [(b.get("scenario"), b.get("canonical"), b.get("file"), b.get("input_rows"), b.get("new_rows"),
              b.get("duplicate_rows"), b.get("rejected_rows"), b.get("blocked_rows"), b.get("outcome"), b.get("error_code"))
             for b in batches]))
        a("")
        for b in batches:
            rr = b.get("reject_rows") or []
            if rr:
                a(f"场景 {BT}{b.get('scenario')}{BT} 的 reject_rows：")
                a("")
                L.extend(_md_table(
                    ["row_no", "data_row", "error_code", "field_name", "message"],
                    [(r.get("row_no"), r.get("data_row"), r.get("error_code"), r.get("field_name"), r.get("message")) for r in rr]))
                a("")
            if b.get("note"):
                a(f"- 场景 {BT}{b.get('scenario')}{BT} 说明：{b['note']}")
                a("")
    else:
        a("（无批次记录）")
        a("")

    sec("入库后状态（expected.state）")
    if name == "late" and expected.get("intermediate_state"):
        a("### golden 导入后、late 补录前（intermediate_state）")
        a("")
        L.extend(_state_core_lines(expected["intermediate_state"]))
        a("")
        a("### golden + late 补录后（state，最终态；后续所有 late 预期均以此为准）")
        a("")
    L.extend(_state_core_lines(state))
    a("")
    if expected.get("state_note"):
        a(f"- 状态说明：{expected['state_note']}")
        a("")

    sec("合同歧义与最合理解释")
    for topic, text in DOC_AMBIGUITIES:
        a(f"- **{topic}**：{text}")
    a("")
    a("---")
    a("")
    a(f"文档结束：夹具 {BT}{name}{BT}；events.csv sha256 = {BT}{manifest['csv']['sha256']}{BT}；生成器 v{GENERATOR_VERSION}（{GENERATED_AT}）。")
    return "\n".join(L) + "\n"

# === PART3E-D ===


# ---------------------------------------------------------------------------
# Fixture generation orchestration, root manifest / README / docs, CLI
# ---------------------------------------------------------------------------

ROOT_FIXTURE_ORDER = (
    "golden", "late", "big", "pending", "edge",
    "pending_only", "boundary", "custom_week", "conflict", "bad_mixed",
)
WEEKLY_LAYOUT = ("golden", "late", "big", "pending", "edge")
SCENARIO_LAYOUT = ("pending_only", "boundary", "custom_week", "conflict", "bad_mixed")

GOLDEN_AF_DOC_ROWS = [
    ("A", "华东站点", "实施一组", "P1",
     "CREATE 05-31 22:00（周日，属 05-25 周）；无 REPLY",
     "05-25 周：新增 1、首响 0/1=0.00%、超时未响应 1（1.0h，due 05-31 23:00）、期末开放 1；06-01 周与 06-08 部分周：超时未响应（06-08 00:00 时超时 169.0h）"),
    ("B", "华东站点", "实施一组", "P1",
     "CREATE 06-01 00:00 / REPLY 01:00 / RESOLVE 02:00",
     "06-01 周新增、首响 60min=due 达标；解决 1；期末不开放"),
    ("C", "华北站点", "实施二组", "P1",
     "CREATE 06-02 10:00 / REPLY 11:01 / RESOLVE 12:00 / REOPEN 06-03 09:00",
     "06-01 周新增 1、解决 1、重开 1、期末开放 1；首响 61min>60min 不达标（仍计入分母）；已回复故不进超时未响应清单"),
    ("D", "华南站点", "实施三组", "P1",
     "CREATE 06-04 09:00（golden 中无 REPLY）",
     "06-01 周新增 1、期末开放 1、超时未响应（due 06-04 10:00 → 06-08 00:00 超时 86.0h）；06-08 部分周仍超时 86.0h；late 补 09:30 REPLY 后达标（30min）"),
    ("E", "华东站点", "实施一组", "P2",
     "CREATE 06-07 23:30（周日，无 REPLY）",
     "06-01 周待定（due 06-08 03:30 > period_end 06-08 00:00，不计首响分母）；06-08 部分周仍待定"),
    ("F", "华南站点", "实施三组", "P1",
     "CREATE 06-08 00:00",
     "属 06-08 部分周：新增 1、待定（due 01:00 > period_end 06-08 00:00）；06-01 周无 F"),
]

EDGE_DOC_BULLETS = [
    "a) 跨来源同号（不合并）：ticket_id=T-1001 在 source=email（华东站点/实施一组/P1，CREATE 2026-09-08T01:00:00+00:00=北京 09:00，REPLY 09:20，RESOLVE 09:40 → 首响 20min 达标）与 source=portal（华南站点/实施二组/P1，CREATE 09-08 10:00，无 REPLY → 超时未响应 1 张）是两张独立工单，各自维护状态机与守恒；按 source:ticket_id 分别计入华东/华南。",
    "b) 跨周重开：helpdesk:T-1002（华北站点/实施三组/P1）09-07 周 CREATE 2026-09-06T16:30:00Z（=北京 09-07 00:30）/ REPLY 09-07 01:00（达标）/ RESOLVE 09-10 10:00，09-14 周 REOPEN 2026-09-13T16:00:00Z（=北京 09-14 00:00，09-14 周第一刻）。09-14 周该单不计新增、首响仍是 09-07 周的 REPLY（不重置，也不进超时清单）。09-14 周全数据集守恒：期初 2 + 新增 0 − 解决 0 + 重开 1 = 期末 3；单张 T-1002 口径：期初 0 + 新增 0 − 解决 0 + 重开 1 = 期末 1。",
    "c) P2 首响边界：helpdesk:T-1003（华东站点/实施一组/P2）CREATE 09-08 09:00 / REPLY 13:00（恰 4h，达标）/ RESOLVE 14:00；helpdesk:T-1004（华东站点/实施一组/P2）CREATE 2026-09-07T20:00:00-05:00（=北京 09-08 09:00）/ REPLY 2026-09-08T00:00:01-05:00（=北京 13:00:01，超 1 秒，不达标）/ RESOLVE 2026-09-13T23:59:59+08:00（ingested 09-14 00:00:25，跨周入库不改周归属）。09-07 周首响 3/5 = 60.00%（email:T-1001、helpdesk:T-1002、helpdesk:T-1003 达标；helpdesk:T-1004、portal:T-1001 未达标）。",
    "d) 未回复且尚未到期：helpdesk:T-1005（华南站点/实施二组/P2）CREATE 09-13 23:30（周日），至 09-14 00:00 未到期（due 09-14 03:30）→ 09-07 周待定 1、不计首响分母；09-14 周它是期初开放且仍无回复，但 due 03:30 > period_end 09-14 00:00，故既不计待定（非本周新建）也不计超时未响应；期末仍开放。",
    "e) 时区与周界（只按 occurred_at 换算北京时间一次）：2026-09-06T16:30:00Z = 北京 09-07 00:30（属 09-07 周）；2026-09-13T16:00:00Z = 北京 09-14 00:00（属 09-14 周）；2026-09-13T23:59:59+08:00（T-1004 RESOLVE）属 09-07 周；+00:00、-05:00、Z、+08:00 混用均按瞬时归属。",
]

CUSTOM_WEEK_DOC_BULLETS = [
    "跨来源同号：ticket_id=T-9001 在 source=helpdesk 与 source=email 各一张（均华东站点/实施一组/P1，标签 helpdesk:T-9001、email:T-9001），不合并；helpdesk 单 09-09 REOPEN（同周），email 单 09-14 09:00 REOPEN（跨周）。",
    "P2 首响边界（华南站点/实施三组）：helpdesk:T-9002 CREATE 09-08 09:00 / REPLY 13:00（恰 4h 达标）；helpdesk:T-9003 REPLY 13:00:01（4h+1s 不达标）→ 09-07 周华南首响 1/2 = 50.00%。",
    "待定与超时：helpdesk:T-9004（华北站点/实施二组/P2）09-13 23:30 创建无回复 → 09-07 周待定 1（due 09-14 03:30 > period_end 09-14 00:00）；cutoff=09-14 09:00，09-14 部分周 period_end=09-14 09:00 → 超时未响应 1 张，超时 5.5h。",
    "09-07 周：期初 0、新增 5、解决 4、重开 1、期末 2（helpdesk:T-9001、helpdesk:T-9004）、首响 3/4 = 75.00%、待定 1、超时 0。09-14 部分周：期初 2、新增 0、解决 0、重开 1、期末 3（email:T-9001、helpdesk:T-9001、helpdesk:T-9004）、首响 0/0=暂无到期样本、待定 0、超时 [helpdesk:T-9004 5.5h]。",
]

BOUNDARY_DOC_BULLETS = [
    "helpdesk:T-9101（华东站点/实施一组/P1）CREATE 2026-06-07T23:59:59+08:00（周日最后一秒，属 06-01 周），ingested 06-08 00:00:04（跨过周界但周归属不变）：06-01 完整周新增 1、期末开放 1、待定 1（无 REPLY，due 06-08 00:59:59 > period_end 06-08 00:00，不计首响分母）、首响 0/0=暂无到期样本。",
    "helpdesk:T-9102（华南站点/实施三组/P1）CREATE 2026-06-08T00:00:00+08:00（周一第一刻，属 06-08 周），ingested 00:00:25：06-08 部分周新增 1、期末开放 1、待定 1（due 01:00 > period_end=06-08 00:00）。",
    "cutoff 恰为周一 00:00:00（T-9102 的 CREATE）：物化周 = 06-01（完整）+ 06-08（部分，period_end=06-08 00:00）；不产生 06-15 周。06-08 周期初 1（T-9101）+ 新增 1（T-9102）= 期末 2。",
]

SCENARIO_BRIEF = {
    "pending_only": "单张 P2 待定：helpdesk:T-7001（华东站点/实施一组/P2）CREATE 2026-06-07T23:30:00+08:00 无 REPLY；cutoff=06-07 23:30 → 仅 06-01 部分周（period_end=06-07 23:30）：新增 1、期末 1、首响 0/0=暂无到期样本、待定 1、超时 0。",
    "boundary": "周界：T-9101 在 06-07 23:59:59 创建（06-01 周），T-9102 在 06-08 00:00:00 创建（06-08 周）；cutoff 恰为周一 00:00:00，物化 06-01 完整周 + 06-08 部分周（各 1 张待定，首响 0/0）。",
    "custom_week": "两周手工可核验场景：跨来源同号 T-9001（helpdesk/email）、跨周重开（email:T-9001 于 09-14 09:00）、P2 恰 4h/超 1s（T-9002/T-9003）、周日晚待定（T-9004）转 09-14 部分周超时 5.5h；09-07 首响 3/4=75.00%。",
    "conflict": "golden 之后导入：3 行（B 的 REPLY 01:05 与 golden 01:00 同键冲突；E 的 CREATE priority=P1 与 golden P2 冲突；合法新单 G）。整批 rejected（0 行入库，库内状态保持 golden）；单独导入也 rejected（B 无 CREATE）。合并校验共 6 条错误，见 expected.json。",
    "bad_mixed": "18 数据行混入 8 类坏行（缺列、无时区、P3、未创建先 REPLY、同刻 RESOLVE+REOPEN、已解决后 REPLY、开放直接 REOPEN、属性中途变更）+ 合法新单 H/I → 整批 blocked（0 行入库，含 H/I 也不得入库）。解析错 2 条 + 校验错 6 条，见 expected.json。",
}


def _fixture_rel_dir(name: str) -> Path:
    """Path of a fixture directory relative to the fixtures root ('golden' / 'scenarios/conflict')."""
    return Path(*Path(fixture_rel_path(name)).parent.parts[1:])


def _write_text(path: Path, text: str) -> None:
    """Write UTF-8 bytes exactly (LF preserved on Windows; no newline translation)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8"))


def _weeks_summary_md(rows: Sequence[dict[str, Any]], *, include_fixture: bool = False) -> list[str]:
    headers = (["夹具"] if include_fixture else []) + ["周", "类型", "期初", "新增", "解决", "重开", "期末", "首响", "待定", "超时"]
    data = []
    for r in rows:
        cells = [r["week"], "完整" if r["is_complete"] else "部分", r["opening_open"], r["new_tickets"],
                 r["resolved"], r["reopened"], r["closing_open"], r["first_response"], r["pending"], r["overdue_unanswered"]]
        data.append(([r["fixture"]] + cells) if include_fixture else cells)
    return _md_table(headers, data)


def _fixture_entry(name: str, result: dict[str, Any]) -> dict[str, Any]:
    """Compact root-manifest entry for one generated fixture."""
    m = result["manifest"]
    texts = result["texts"]
    files = {}
    for fn in ("events.csv", "expected.json", "EXPECTED.md", "manifest.json"):
        files[fn] = {"path": fixture_rel_path(name).replace("events.csv", fn), **_file_info(texts[fn])}
    gl = m["golden_late"]
    return {
        "fixture": name,
        "dir": f"fixtures/{_fixture_rel_dir(name).as_posix()}",
        "csv_path": m["csv"]["path"],
        "title": m["title"],
        "description": m["description"],
        "kind": m["kind"],
        "expected_result": m["expected_result"],
        "baseline": m["baseline"],
        "applies_to": m["applies_to"],
        "source_file": m["source_file"],
        "seed": m["seed"],
        "seed_in_use": m["seed_in_use"],
        "label_style": m["label_style"],
        "event_rows": m["event_rows"],
        "parsed_rows": m["parsed_rows"],
        "distinct_tickets": m["distinct_tickets"],
        "distinct_ticket_keys": m["distinct_ticket_keys"],
        "event_type_counts": m["event_type_counts"],
        "per_week_rows": m["per_week_rows"],
        "per_week_new_tickets": m["per_week_new_tickets"],
        "weeks": m["weeks"],
        "materialized_weeks": m["materialized_weeks"],
        "complete_weeks": m["complete_weeks"],
        "partial_weeks": m["partial_weeks"],
        "week_count": m["week_count"],
        "full_week_count": m["full_week_count"],
        "data_cutoff": m["data_cutoff"],
        "occurred_range": m["occurred_range"],
        "ingested_range": m["ingested_range"],
        "site_list": m["site_list"],
        "team_list": m["team_list"],
        "source_list": m["source_list"],
        "priority_list": m["priority_list"],
        "golden_late": {k: gl[k] for k in (
            "golden_rows", "late_rows", "golden_included", "late_included", "requires_golden",
            "golden_rows_present_identical", "late_rows_present_identical")},
        "boundary_sample_counts": m["boundary_sample_counts"],
        "weeks_summary": _weeks_summary(result["expected"]),
        "files": files,
        "self_check": {
            "passed": m["self_check"]["passed"],
            "check_count": m["self_check"]["check_count"],
            "failed_count": m["self_check"]["failed_count"],
        },
    }


def _root_core(entries: dict[str, dict[str, Any]], seed: int) -> dict[str, Any]:
    big = entries["big"]
    total_rows = sum(entries[n]["event_rows"] for n in ROOT_FIXTURE_ORDER)
    total_parsed = sum(entries[n]["parsed_rows"] for n in ROOT_FIXTURE_ORDER)
    checks = sum(entries[n]["self_check"]["check_count"] for n in ROOT_FIXTURE_ORDER)
    failed = sum(entries[n]["self_check"]["failed_count"] for n in ROOT_FIXTURE_ORDER)
    return {
        "schema_version": MANIFEST_SCHEMA_VERSION,
        "artifact": "fixtures-root-manifest",
        "generated_at": GENERATED_AT,
        "generator": "src/generate.py",
        "generator_version": GENERATOR_VERSION,
        "seed": seed,
        "default_seed": DEFAULT_SEED,
        "fixture_count": len(ROOT_FIXTURE_ORDER),
        "fixture_order": list(ROOT_FIXTURE_ORDER),
        "weekly_fixtures": list(WEEKLY_LAYOUT),
        "scenario_fixtures": list(SCENARIO_LAYOUT),
        "batch_fixtures": list(BATCH_FIXTURES),
        "import_order": list(FIXTURE_IMPORT_ORDER),
        "fixtures": {n: entries[n] for n in ROOT_FIXTURE_ORDER},
        "totals": {
            "fixture_count": len(ROOT_FIXTURE_ORDER),
            "event_rows": total_rows,
            "parsed_rows": total_parsed,
            "big": {
                "event_rows": big["event_rows"],
                "distinct_tickets": big["distinct_tickets"],
                "distinct_ticket_keys": big["distinct_ticket_keys"],
                "event_type_counts": big["event_type_counts"],
                "weeks": big["weeks"],
                "materialized_weeks": big["materialized_weeks"],
                "full_week_count": big["full_week_count"],
                "partial_weeks": big["partial_weeks"],
                "per_week_rows": big["per_week_rows"],
                "per_week_new_tickets": big["per_week_new_tickets"],
                "csv_sha256": big["files"]["events.csv"]["sha256"],
                "csv_bytes": big["files"]["events.csv"]["bytes"],
            },
        },
        "self_check": {
            "all_passed": all(entries[n]["self_check"]["passed"] for n in ROOT_FIXTURE_ORDER),
            "fixture_count": len(ROOT_FIXTURE_ORDER),
            "passed_fixtures": [n for n in ROOT_FIXTURE_ORDER if entries[n]["self_check"]["passed"]],
            "failed_fixtures": [n for n in ROOT_FIXTURE_ORDER if not entries[n]["self_check"]["passed"]],
            "check_count": checks,
            "failed_count": failed,
        },
        "doc_ambiguities": [t for t, _ in DOC_AMBIGUITIES],
        "notes": [
            "本文件是 fixtures/ 的总清单：逐夹具规模、哈希、自检与导入顺序；每个夹具另有自己的 manifest.json（字段更全，含逐项 self_check.checks）。",
            "generated_at 固定为 2026-12-28T00:00:00+08:00，不取当前时间；events.csv 行序按 (occurred_at 瞬时, source, event_id) 升序，LF、UTF-8 无 BOM，因此重复生成字节一致。",
            "seed 只影响 big 的随机部分（随机工单/跨来源对/跨周重开/P2 边界样本）；其余夹具为固定手写数据，seed 仅作为调用参数记录。",
            "文件名不参与业务去重：事件去重键为 (source, event_id)，工单键为 (source, ticket_id)；big 内嵌 golden 全部 11 行与 late 的 1 行，便于顺序导入时按重复事件跳过。",
        ],
    }


def _build_root_manifest(entries: dict[str, dict[str, Any]], seed: int, readme_text: str) -> dict[str, Any]:
    core = _root_core(entries, seed)
    core["files"] = {
        "README.md": _file_info(readme_text),
        "MANIFEST.json": {"self": True, "note": "根总清单（本文件），不含自身哈希；其余文件哈希见 fixtures.*.files 与本文件 totals。"},
    }
    return core


def render_fixtures_readme(entries: dict[str, dict[str, Any]], seed: int = DEFAULT_SEED) -> str:
    """fixtures/README.md — overview, regeneration, import commands, fixed answers, rulings."""
    L: list[str] = []
    a = L.append
    core = _root_core(entries, seed)
    big = entries["big"]
    a("# Fixtures — 确定性合成数据夹具（service-ops-bi）")
    a("")
    a(f"> 本目录由 {BT}src/generate.py{BT} v{GENERATOR_VERSION} 自动生成（generated_at = {GENERATED_AT} 固定值；默认 seed = {DEFAULT_SEED}）；请勿手改 events.csv / manifest.json / expected.json / EXPECTED.md。口径变更请改生成器后重新生成。")
    a("")
    a(f"- 机器可读总清单：{BT}fixtures/MANIFEST.json{BT}（各文件 sha256/bytes、规模、自检、导入顺序）。")
    a(f"- 说明文档：{BT}docs/fixtures.md{BT}；每个夹具的可读预期：{BT}fixtures/<夹具>/EXPECTED.md{BT}（含逐周/逐站点/逐团队表与人工手算依据）。")
    a(f"- 离线测试：{BT}tests/test_offline_generate.py{BT}（unittest + 标准库，无数据库/网络依赖）。")
    a("")

    a("## 1. 夹具总览")
    a("")
    rows = []
    for n in ROOT_FIXTURE_ORDER:
        e = entries[n]
        rows.append((n, e["dir"], e["event_rows"], f"{e['week_count']}（完整 {e['full_week_count']}）", e["expected_result"], e["title"]))
    L.extend(_md_table(["夹具", "目录", "events.csv 行数", "物化周（完整）", "预期导入结果", "说明"], rows))
    a("")
    a(f"- 周夹具（默认导入 5 个）：{', '.join(WEEKLY_LAYOUT)}，位于 {BT}fixtures/<name>/{BT}，可用 {BT}python src/load.py --run-id <id> --fixture <name>{BT} 导入。")
    a(f"- 场景夹具：{', '.join(SCENARIO_LAYOUT)}，位于 {BT}fixtures/scenarios/<name>/{BT}；load.py 的 {BT}--fixture{BT} 只解析 fixtures/<name>/events.csv，场景夹具请用 {BT}--file fixtures/scenarios/<name>/events.csv{BT}。")
    a(f"- 批次拒绝夹具：{', '.join(BATCH_FIXTURES)}（预期整批 rejected/blocked，0 行入库；属于场景夹具，不随默认 5 个夹具导入）。")
    a(f"- 全部 10 个夹具合计 events.csv {core['totals']['event_rows']} 行（可独立解析 {core['totals']['parsed_rows']} 行）；big 一个夹具占 {big['event_rows']} 行。")
    a("")

    a("## 2. 如何再生成")
    a("")
    a(f"{BT3}powershell")
    a("# 生成全部 10 个夹具到 fixtures/（同时写 fixtures/MANIFEST.json、fixtures/README.md、docs/fixtures.md）")
    a("python src/generate.py --fixture all --out fixtures")
    a("")
    a("# 只生成一个夹具（默认写入 fixtures/<夹具相对目录>；--out 末段等于夹具名时直接写入该目录）")
    a("python src/generate.py --fixture golden")
    a("python src/generate.py --fixture big --seed 20260601")
    a("")
    a("# 列出夹具名/目录；运行离线测试")
    a("python src/generate.py --list")
    a("python -m unittest tests.test_offline_generate -v")
    a(BT3)
    a("")
    a("- 兼容参数：{BT}--profile{BT} 与 {BT}--fixture{BT} 等价（可重复）；{BT}--all{BT} 等价 {BT}--fixture all{BT}；缺省参数即生成全部到 fixtures/。".replace("{BT}", BT))
    a("- 确定性：行序按 (occurred_at 瞬时, source, event_id) 升序；CSV 为 UTF-8 无 BOM、LF、末尾换行；generated_at 固定；JSON 以 UTF-8 + 2 空格缩进 + 末尾换行写出。重复运行字节一致（见 tests/test_offline_generate.py 的哈希稳定性测试）。")
    a(f"- seed 只影响 big 的随机部分；换 seed 后 big 的行数/工单数/样本结构与哈希会变化（自检会按 seed 调整期望）。默认 seed={DEFAULT_SEED} 是本仓库交付夹具所用的值。")
    a("")

    a("## 3. 如何导入")
    a("")
    a(f"{BT3}powershell")
    a("# 0) 初始化数据库对象（只需一次；见 docs/runbook.md）")
    a("python src/migrate.py apply")
    a("")
    a("# 1) 默认 5 个周夹具（使用 --fixture）")
    a("python src/load.py --run-id 20260601-golden  --fixture golden")
    a("python src/load.py --run-id 20260601-late    --fixture late     # 必须在 golden 之后：late 只有 D 的 REPLY，单独导入会因 D 无 CREATE 被拒")
    a("python src/load.py --run-id 20260601-big     --fixture big      # 可独立导入；若已导 golden+late，内嵌的 12 行按重复事件跳过")
    a("python src/load.py --run-id 20260601-pending --fixture pending")
    a("python src/load.py --run-id 20260601-edge    --fixture edge")
    a("")
    a("# 2) 场景夹具（使用 --file；fixture_name 取父目录名）")
    a("python src/load.py --run-id sc-pending_only --file fixtures/scenarios/pending_only/events.csv")
    a("python src/load.py --run-id sc-boundary     --file fixtures/scenarios/boundary/events.csv")
    a("python src/load.py --run-id sc-custom_week  --file fixtures/scenarios/custom_week/events.csv")
    a("")
    a("# 3) 批次拒绝夹具：先导入 golden，再导入 conflict（预期整批 rejected，库内仍为 golden 状态）")
    a("python src/load.py --run-id sc-conflict --file fixtures/scenarios/conflict/events.csv")
    a("python src/load.py --run-id sc-bad_mixed --file fixtures/scenarios/bad_mixed/events.csv   # 预期整批 blocked，0 行入库")
    a(BT3)
    a("")
    a("- 导入批次结果（新增/重复/拒绝/阻断、reject_rows 的 row_no/error_code/message）以各夹具 expected.json 的 batches 与 EXPECTED.md 为准；row_no 是物理 CSV 行号（表头为第 1 行，数据行 i 对应 row_no=i+1）。")
    a("- 去重键是 (source, event_id)，工单键是 (source, ticket_id)；文件名不参与去重。")
    a("- conflict 单独导入（不经 golden）同样被拒（B 的首条事件是 REPLY）；canonical 验收场景是 golden 之后导入。big 独立导入与 golden+late 之后导入均为合法场景，见 big/expected.json 的 batches。")
    a("")

    a("## 4. 固定人工预期速览")
    a("")
    a("### 4.1 golden — 计划 §5 的 A–F（周 2026-06-01）")
    a("")
    L.extend(_md_table(["工单", "站点", "团队", "优先级", "事件", "预期结论"], GOLDEN_AF_DOC_ROWS))
    a("")
    a("- 周 2026-06-01：新增 4、期初 1、解决 2、重开 1、期末 4（A,C,D,E）、首响达标 1/3 = 33.33%（B 达标；C、D 计入分母未达标）、待定 1（E）、超时未响应 [A,D]；逐站点守恒：华东（期初 1+新增 2−解决 1+重开 0=期末 2）、华北（0+1−1+1=1）、华南（0+1−0+0=1）。")
    a("- 另注：周 2026-05-25 只有 A 新建（0/1=0.00%、超时 1、期末开放 1）；周 2026-06-08（部分周，period_end=2026-06-08 00:00，cutoff 由 F 的 CREATE 决定）只有 F 新建（期末开放 A,C,D,E,F；首响 0/0 显示“暂无到期样本”；待定 F；超时 [A,D]）。")
    a("")

    a("### 4.2 周夹具逐周摘要")
    a("")
    weekly_rows = []
    for n in ("golden", "late", "pending", "edge"):
        for r in entries[n]["weeks_summary"]:
            weekly_rows.append({"fixture": n, **r})
    L.extend(_weeks_summary_md(weekly_rows, include_fixture=True))
    a("")
    a("- late（在 golden 之后导入）：06-01 首响 1/3=33.33% → 2/3=66.67%（D 补 09:30 REPLY，30min 达标）；超时未响应 [A,D] → [A]；期末仍 4（A,C,D,E）、解决 2、重开 1、新增 4、期初 1 不变；06-08 部分周超时 [A,D] → [A]。")
    a("- pending：周 2025-12-01 只有 1 个物化周（部分周，period_end=2025-12-07 23:30=cutoff）：新增 2（PEND-01 23:00、PEND-02 23:30 创建，均 P2 无回复）、期末 2、首响分母 0 显示“暂无到期样本”（不是 100%）、待定 2、超时未响应 0；周 2025-12-08 无事件、不物化（空周）。")
    a("- edge：周 2026-09-07（完整）新增 6、期初 0、解决 4、重开 0、期末 2（helpdesk:T-1005、portal:T-1001）、首响 3/5=60.00%、待定 1（helpdesk:T-1005）、超时 [portal:T-1001（P1，133.0h）]；周 2026-09-14（部分，period_end=2026-09-14 00:00）期初 2、新增 0、解决 0、重开 1（helpdesk:T-1002）、期末 3、首响 0/0=暂无到期样本、待定 0、超时 [portal:T-1001 133.0h]；09-14 全数据集守恒 2+0−0+1=3（单张 T-1002 口径 0+0−0+1=1）。")
    a("")

    a("### 4.3 big — 8 个完整周 + 随机工单 + golden/late 内嵌")
    a("")
    a("- seed = " + str(big["seed"]) + "；events.csv " + str(big["event_rows"]) + " 行，sha256 = " + BT + big["files"]["events.csv"]["sha256"] + BT + f"（{big['files']['events.csv']['bytes']} bytes）；distinct ticket keys = {big['distinct_ticket_keys']}、distinct ticket_id = {big['distinct_tickets']}。")
    a("- 物化 9 周（8 完整周 2026-05-25..2026-07-13 + 1 部分周 2026-07-20，period_end=2026-07-20 00:00；cutoff 由手工边界单 BIG-BND-01 的 CREATE 决定）；随机工单只在 06-08..07-13 六周内创建；3 站点（华东/华南/华北）、3 团队（一组/二组/三组）、3 来源（helpdesk/email/portal）、P1/P2 混合。")
    a("")
    L.extend(_weeks_summary_md(big["weeks_summary"]))
    a("")
    a("- 05-25 周只有 golden A；06-01 周只有 golden A–F + late 的 D REPLY（数字与 late 一致）；06-08 周期初 4（A,C,D,E）、新增 = F + 随机新建，之后 6 个随机周连续结转；07-20 部分周：期初 = 07-13 期末、新增 1（BIG-BND-01）、待定 1、首响 0/0=暂无到期样本、超时清单与 07-13 相同。")
    a("- 构造样本：跨来源同号 60 对（120 个 key，email+portal / email+helpdesk / portal+helpdesk 各 30/15/15 对）；跨周重开 150 张；P2 恰 4h 24 张；P2 超 1s 24 张；P2 周日晚未回复 25 张（24 随机 + golden E）。完整校验见 fixtures/big/EXPECTED.md 与 expected.json 的 big_profile.engineered_samples。")
    a("")

    a("### 4.4 场景夹具要点")
    a("")
    for n in ("pending_only", "boundary", "custom_week", "conflict", "bad_mixed"):
        a(f"- **{n}**（{entries[n]['event_rows']} 行）：{SCENARIO_BRIEF[n]}")
    a("")
    cw_rows = [{"fixture": "custom_week", **r} for r in entries["custom_week"]["weeks_summary"]]
    bd_rows = [{"fixture": "boundary", **r} for r in entries["boundary"]["weeks_summary"]]
    L.extend(_weeks_summary_md(cw_rows + bd_rows + [{"fixture": "pending_only", **r} for r in entries["pending_only"]["weeks_summary"]], include_fixture=True))
    a("")

    a("## 5. 文件与校验")
    a("")
    a(f"- 每个夹具目录：{BT}events.csv{BT}（输入）、{BT}manifest.json{BT}（规模/哈希/自检）、{BT}expected.json{BT}（机器可读预期：weeks/per_site/per_team/state/batches/reject_rows）、{BT}EXPECTED.md{BT}（可读预期与人工手算依据）。")
    a(f"- 根部：{BT}fixtures/MANIFEST.json{BT}（总清单，含各文件 sha256/bytes）、{BT}fixtures/README.md{BT}（本文件，其 sha256 记录在 MANIFEST.json）。")
    a(f"- 自检：生成时对每个夹具独立运行 self_check（{core['self_check']['check_count']} 项检查，全部通过：{core['self_check']['all_passed']}）；生成器不 import 被测聚合代码（src/load.py / src/timeutil.py / sql/views）。")
    a(f"- 离线测试：{BT}python -m unittest tests.test_offline_generate -v{BT}（重复生成字节一致/哈希稳定、CSV 合同、状态机、big 规模、golden/late 内嵌一致、pending/edge 专项、expected 字段、manifest 与实际统计一致）。")
    a("")

    a("## 6. 口径与歧义（最合理解释）")
    a("")
    a("以下口径按计划 §4.1/§4.2/§5 与验收指令实现；每份 EXPECTED.md 末尾也逐条列出。")
    a("")
    for topic, text in DOC_AMBIGUITIES:
        a(f"- **{topic}**：{text}")
    a("")
    a("---")
    a("")
    a(f"文档结束；fixtures 总清单 v{MANIFEST_SCHEMA_VERSION}；生成器 v{GENERATOR_VERSION}（{GENERATED_AT}）。")
    return "\n".join(L) + "\n"


def render_docs_fixtures_md(entries: dict[str, dict[str, Any]], root_manifest: dict[str, Any]) -> str:
    """docs/fixtures.md — concise guide: seed, scale, regeneration, import, manual expectations."""
    L: list[str] = []
    a = L.append
    big = entries["big"]
    seed = root_manifest["seed"]
    a("# Fixtures 与合成数据生成器（src/generate.py）")
    a("")
    a(f"> 本文件由 {BT}python src/generate.py --fixture all{BT} 自动生成（生成器 v{GENERATOR_VERSION}；generated_at = {GENERATED_AT} 为固定值；默认 seed = {DEFAULT_SEED}）；请勿手改。完整清单见 {BT}fixtures/MANIFEST.json{BT}，逐夹具可读预期见 {BT}fixtures/<夹具>/EXPECTED.md{BT}。")
    a("")

    a("## 1. 种子与规模")
    a("")
    a(f"- 随机种子：{BT}seed = {seed}{BT}（默认 {DEFAULT_SEED}）。只影响 big 的随机工单/跨来源对/跨周重开/P2 边界样本；其余 9 个夹具是固定手写数据（seed 仅作调用参数记录）。重复生成字节一致（行序、LF、UTF-8 无 BOM、固定 generated_at 均确定）。")
    a(f"- big：{big['event_rows']} 行、{big['distinct_ticket_keys']} 个工单键（(source,ticket_id)）、{big['distinct_tickets']} 个 ticket_id；sha256 = {BT}{big['files']['events.csv']['sha256']}{BT}（{big['files']['events.csv']['bytes']} bytes）。")
    a(f"- big 物化周 = 9（8 个完整周 2026-05-25..2026-07-13 + 1 个部分周 2026-07-20，period_end = data_cutoff = 2026-07-20T00:00:00+08:00）；随机工单只在 2026-06-08..2026-07-13 六周内创建；站点 3 个（华东/华南/华北）、团队 3 个（一组/二组/三组）、来源 3 个（helpdesk/email/portal）、优先级 P1/P2 混合；含跨来源同号 60 对、跨周重开 150 张、P2 恰 4h 24 张、P2 超 1s 24 张、P2 周日晚未回复 25 张（含 golden E），并内嵌 golden 全部 11 行与 late 的 1 行。")
    a("- 其余夹具规模：golden 11 行 / 3 周；late 1 行（D 的迟到 REPLY）；pending 2 行 / 1 周；edge 15 行 / 2 周；场景 pending_only 1 行 / 1 周、boundary 2 行 / 2 周、custom_week 15 行 / 2 周、conflict 3 行（整批拒绝）、bad_mixed 18 行（整批阻断）。")
    a(f"- 合计 10 个夹具 events.csv {root_manifest['totals']['event_rows']} 行（big 占 {big['event_rows']} 行）。")
    a("")

    a("## 2. 如何再生成")
    a("")
    a(f"{BT3}powershell")
    a("python src/generate.py --fixture all --out fixtures   # 全部夹具 + fixtures/MANIFEST.json + fixtures/README.md + docs/fixtures.md")
    a("python src/generate.py --fixture big --seed 20260601  # 只生成 big（默认写入 fixtures/big/）")
    a("python src/generate.py --list                         # 列出夹具名/目录")
    a("python -m unittest tests.test_offline_generate -v     # 离线测试（<20s，无需数据库/网络）")
    a(BT3)
    a("")
    a(f"- 兼容 {BT}--profile{BT}（等价 {BT}--fixture{BT}）；{BT}--fixture{BT} 可重复；缺省 = 全部。单夹具 {BT}--out DIR{BT}：若 DIR 末段等于夹具名则直接写入 DIR，否则写入 DIR/<夹具相对目录>（例如 DIR/scenarios/conflict）。")
    a("- 生成器纯 Python 标准库；自检使用生成器内部的独立解析/合同校验/状态机重放/参考周聚合，不 import src/load.py、src/timeutil.py 或 sql/views。")
    a("")

    a("## 3. 如何导入")
    a("")
    a(f"{BT3}powershell")
    a("python src/migrate.py apply")
    a("# 周夹具：--fixture 只解析 fixtures/<name>/events.csv")
    a("python src/load.py --run-id 20260601-golden  --fixture golden")
    a("python src/load.py --run-id 20260601-late    --fixture late     # 需先导 golden（late 只有 D 的迟到 REPLY，单独导入被拒）")
    a("python src/load.py --run-id 20260601-big     --fixture big      # 独立可导；golden+late 已导时 12 行按重复跳过")
    a("python src/load.py --run-id 20260601-pending --fixture pending")
    a("python src/load.py --run-id 20260601-edge    --fixture edge")
    a("# 场景夹具：位于 fixtures/scenarios/<name>/，用 --file")
    a("python src/load.py --run-id sc-pending_only --file fixtures/scenarios/pending_only/events.csv")
    a("python src/load.py --run-id sc-boundary     --file fixtures/scenarios/boundary/events.csv")
    a("python src/load.py --run-id sc-custom_week  --file fixtures/scenarios/custom_week/events.csv")
    a("python src/load.py --run-id sc-conflict     --file fixtures/scenarios/conflict/events.csv     # golden 之后导入：整批 rejected，库不变")
    a("python src/load.py --run-id sc-bad_mixed    --file fixtures/scenarios/bad_mixed/events.csv    # 整批 blocked，0 行入库")
    a(BT3)
    a("")
    a("- 去重键 (source, event_id)；工单键 (source, ticket_id)；文件名不参与去重。")
    a("- 各批次的 input/new/duplicate/rejected/blocked 与 reject_rows（row_no=物理 CSV 行号，表头=1；data_row=数据行号）见 fixtures/<夹具>/expected.json 的 batches / batch_views 与 EXPECTED.md。")
    a("")

    a("## 4. 人工预期（速览）")
    a("")
    a("### 4.1 golden（周 2026-06-01）")
    a("")
    L.extend(_md_table(["工单", "站点", "团队", "优先级", "事件", "预期结论"], GOLDEN_AF_DOC_ROWS))
    a("")
    a("- 2026-06-01 周：新增 4（B,C,D,E）、期初 1（A）、解决 2（B,C）、重开 1（C）、期末 4（A,C,D,E）、首响 1/3=33.33%、待定 1（E）、超时未响应 [A,D]；逐站点守恒：华东 1+2−1+0=2、华北 0+1−1+1=1、华南 0+1−0+0=1。")
    a("- 2026-05-25 周只有 A 新建（0/1=0.00%、超时 1、期末 1）；2026-06-08 部分周（period_end=cutoff=06-08 00:00）只有 F 新建（期末 A,C,D,E,F；0/0=暂无到期样本；待定 F；超时 [A,D]）。")
    a("")
    a("### 4.2 周夹具与场景夹具逐周摘要")
    a("")
    rows = []
    for n in ("golden", "late", "pending", "edge", "pending_only", "boundary", "custom_week"):
        for r in entries[n]["weeks_summary"]:
            rows.append({"fixture": n, **r})
    L.extend(_weeks_summary_md(rows, include_fixture=True))
    a("")
    a("- late：补录后 06-01 首响 2/3=66.67%、超时 [A]（原 1/3=33.33%、[A,D]），期末仍 4（A,C,D,E）、解决 2、重开 1。")
    a("- pending：仅 2025-12-01 部分周（period_end=2025-12-07 23:30=cutoff），新增 2、期末 2、首响分母 0 显示“暂无到期样本”、待定 2、超时 0；2025-12-08 无事件不物化（空周）。")
    a("- edge：09-07 新增 6、解决 4、重开 0、期末 2、首响 3/5=60.00%、待定 1、超时 [portal:T-1001 133h]；09-14 期初 2+新增 0−解决 0+重开 1=期末 3（单张 T-1002 口径 0+0−0+1=1）、首响 0/0=暂无到期样本、待定 0、超时 [portal:T-1001 133h]。")
    for n in ("pending_only", "boundary", "custom_week", "conflict", "bad_mixed"):
        a(f"- **{n}**（{entries[n]['event_rows']} 行）：{SCENARIO_BRIEF[n]}")
    a("")

    a("### 4.3 big")
    a("")
    L.extend(_weeks_summary_md(big["weeks_summary"]))
    a("")
    a("- 05-25 周只有 A；06-01 周只有 golden A–F + late 的 D REPLY（= late 数字）；06-08 周期初 A,C,D,E、新增 F + 随机单；07-20 部分周期初=07-13 期末、新增 1（BIG-BND-01）、待定 1、首响 0/0=暂无到期样本、超时清单同 07-13。")
    a("- 逐周逐站点/逐团队守恒、跨来源/重开/P2 边界样本核验详见 fixtures/big/expected.json 与 fixtures/big/EXPECTED.md。")
    a("")

    a("## 5. 口径与歧义（最合理解释）")
    a("")
    for topic, text in DOC_AMBIGUITIES:
        a(f"- **{topic}**：{text}")
    a("")
    a("## 6. 自检与测试")
    a("")
    a(f"- 生成器 self_check：{root_manifest['self_check']['fixture_count']} 个夹具全部通过 = {root_manifest['self_check']['all_passed']}（共 {root_manifest['self_check']['check_count']} 项检查、失败 {root_manifest['self_check']['failed_count']}）；逐项见各 fixtures/<夹具>/manifest.json 的 self_check.checks。")
    a(f"- 独立离线测试：{BT}tests/test_offline_generate.py{BT}（unittest + 标准库）：重复生成字节一致/哈希稳定、CSV 表头/列数/时区偏移、event_id 唯一、状态机合法、big 周数/规模/3 站点/golden+late 内嵌一致、pending 仅 1 周、edge 专项、expected.json 字段齐全、manifest 统计与 events.csv 实际统计一致。")
    a(f"- 根清单：{BT}fixtures/MANIFEST.json{BT}（含各文件 sha256/bytes 与自检汇总）；可读总览：{BT}fixtures/README.md{BT}。")
    a("")
    a("---")
    a("")
    a(f"文档结束；生成器 v{GENERATOR_VERSION}（{GENERATED_AT}）。")
    return "\n".join(L) + "\n"


# ---------------------------------------------------------------------------
# Public generation API
# ---------------------------------------------------------------------------

def generate_profile(name: str, out_dir: str | Path | None = None, seed: int = DEFAULT_SEED) -> dict[str, Any]:
    """Generate one fixture (events.csv + expected.json + manifest.json + EXPECTED.md).

    out_dir semantics:
      * None -> DEFAULT_OUT_ROOT (fixtures/), writing to fixtures/<rel dir>.
      * A base root dir -> <out_dir>/<rel dir>  (rel dir = 'golden' or 'scenarios/conflict').
      * If out_dir's final component equals the fixture name (e.g. --out fixtures/golden),
        files are written directly into out_dir.

    Returns a summary dict: fixture, dir, files (paths), texts, manifest, expected,
    expected_md, self_check, seed.  Deterministic: same (name, seed) -> identical bytes.
    """
    if name not in ALL_FIXTURES:
        raise ValueError(f"unknown fixture: {name!r}; expected one of {', '.join(ALL_FIXTURES)}")
    out_root = Path(out_dir) if out_dir is not None else DEFAULT_OUT_ROOT
    rel_dir = _fixture_rel_dir(name)
    target = out_root if out_root.name == name else out_root / rel_dir
    target.mkdir(parents=True, exist_ok=True)

    csv_text = render_fixture_csv(name, seed)
    parse_errors: list[str] = []
    parsed, parse_errors = parse_csv_text(csv_text)
    validate_errors = validate_contract(parsed)
    expected = build_expected(name, parsed, csv_text, seed,
                              parse_errors=parse_errors, validate_errors=validate_errors)
    check = _self_check(name, csv_text, parsed, parse_errors, validate_errors, expected)
    expected_text = _dumps_json(expected)
    manifest = _build_manifest(name, csv_text, parsed, expected, check, seed, expected_text=expected_text)
    expected_md = render_expected_md(name, expected, manifest)
    manifest["files"]["EXPECTED.md"] = _file_info(expected_md)
    manifest_text = _dumps_json(manifest)

    files = {
        "events.csv": target / "events.csv",
        "expected.json": target / "expected.json",
        "EXPECTED.md": target / "EXPECTED.md",
        "manifest.json": target / "manifest.json",
    }
    _write_text(files["events.csv"], csv_text)
    _write_text(files["expected.json"], expected_text)
    _write_text(files["manifest.json"], manifest_text)
    _write_text(files["EXPECTED.md"], expected_md)

    return {
        "fixture": name,
        "dir": str(target),
        "rel_dir": rel_dir.as_posix(),
        "seed": seed,
        "files": {k: str(v) for k, v in files.items()},
        "texts": {
            "events.csv": csv_text,
            "expected.json": expected_text,
            "EXPECTED.md": expected_md,
            "manifest.json": manifest_text,
        },
        "manifest": manifest,
        "expected": expected,
        "expected_md": expected_md,
        "self_check": manifest["self_check"],
    }


def generate_all(out_root: str | Path | None = None, seed: int = DEFAULT_SEED) -> dict[str, Any]:
    """Generate all 10 fixtures plus root MANIFEST.json / README.md (and docs/fixtures.md for fixtures/)."""
    root = Path(out_root) if out_root is not None else DEFAULT_OUT_ROOT
    root.mkdir(parents=True, exist_ok=True)
    results: dict[str, dict[str, Any]] = {}
    for name in ROOT_FIXTURE_ORDER:
        results[name] = generate_profile(name, root, seed)
    entries = {name: _fixture_entry(name, results[name]) for name in ROOT_FIXTURE_ORDER}
    readme_text = render_fixtures_readme(entries, seed)
    root_manifest = _build_root_manifest(entries, seed, readme_text)
    readme_path = root / "README.md"
    root_manifest_path = root / "MANIFEST.json"
    _write_text(readme_path, readme_text)
    _write_text(root_manifest_path, _dumps_json(root_manifest))
    docs_written: str | None = None
    if root.resolve() == DEFAULT_OUT_ROOT.resolve():
        docs_path = REPO_ROOT / "docs" / "fixtures.md"
        docs_text = render_docs_fixtures_md(entries, root_manifest)
        _write_text(docs_path, docs_text)
        docs_written = str(docs_path)
    return {
        "out_root": str(root),
        "seed": seed,
        "fixtures": results,
        "root_manifest": root_manifest,
        "readme": str(readme_path),
        "manifest_path": str(root_manifest_path),
        "docs": docs_written,
    }


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="generate.py",
        description="service-ops-bi 确定性合成数据生成器（纯 Python 标准库）：生成周夹具/场景夹具、manifest、expected 与文档。",
    )
    p.add_argument("--fixture", "--profile", dest="fixtures", action="append", default=None, metavar="NAME|all",
                   help="夹具名或 all（可重复）；可选值：" + ", ".join(ROOT_FIXTURE_ORDER) + "；缺省 = all")
    p.add_argument("--all", action="store_true", help="生成全部夹具（等价 --fixture all）")
    p.add_argument("--out", default=None, metavar="DIR",
                   help="输出根目录（默认 fixtures/）；单夹具时写入 DIR/<夹具相对目录>，若 DIR 末段即夹具名则直接写入 DIR")
    p.add_argument("--seed", type=int, default=DEFAULT_SEED,
                   help=f"随机种子（只影响 big 的随机部分；默认 {DEFAULT_SEED}）")
    p.add_argument("--list", action="store_true", help="列出全部夹具名、所属层与目录后退出")
    p.add_argument("--quiet", action="store_true", help="只输出最终汇总（不逐夹具打印）")
    return p


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    if args.list:
        print("fixtures (10):")
        for n in ROOT_FIXTURE_ORDER:
            layer = "weekly" if n in WEEKLY_LAYOUT else "scenario"
            print(f"  {n:12s} {layer:8s} {fixture_rel_path(n)}")
        return 0
    names = list(args.fixtures or [])
    if args.all or not names or "all" in names:
        chosen = list(ROOT_FIXTURE_ORDER)
        do_all = True
    else:
        chosen = []
        for n in names:
            if n not in ALL_FIXTURES:
                parser.error(f"unknown fixture {n!r}; choose from: {', '.join(ALL_FIXTURES)}, all")
            if n not in chosen:
                chosen.append(n)
        do_all = False

    if do_all:
        result = generate_all(args.out, args.seed)
        rm = result["root_manifest"]
        if not args.quiet:
            for n in ROOT_FIXTURE_ORDER:
                res = result["fixtures"][n]
                sc = res["self_check"]
                print(f"  {n:12s} rows={res['manifest']['event_rows']:5d} weeks={res['manifest']['week_count']} "
                      f"self_check={'PASS' if sc['passed'] else 'FAIL'} ({sc['check_count']} checks) -> {res['files']['events.csv']}")
        print(f"generated {rm['fixture_count']} fixtures -> {Path(result['out_root']).resolve()}")
        print(f"  root manifest: {result['manifest_path']}")
        print(f"  readme:        {result['readme']}")
        if result.get("docs"):
            print(f"  docs:          {result['docs']}")
        print(f"  self_check:    {'PASS' if rm['self_check']['all_passed'] else 'FAIL'} "
              f"({rm['self_check']['check_count']} checks, {rm['self_check']['failed_count']} failed)")
        return 0 if rm["self_check"]["all_passed"] else 1

    results = []
    for n in chosen:
        res = generate_profile(n, args.out, args.seed)
        results.append(res)
        sc = res["self_check"]
        if not args.quiet:
            print(f"  {n:12s} rows={res['manifest']['event_rows']:5d} weeks={res['manifest']['week_count']} "
                  f"self_check={'PASS' if sc['passed'] else 'FAIL'} ({sc['check_count']} checks) -> {res['files']['events.csv']}")
    ok = all(r["self_check"]["passed"] for r in results)
    print(f"generated {len(results)} fixture(s) -> " + ", ".join(Path(r["dir"]).resolve().as_posix() for r in results))
    print(f"  self_check: {'PASS' if ok else 'FAIL'}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
