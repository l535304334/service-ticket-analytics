"""Pure business rules for service-ops-bi: parsing, validation, state replay and weekly materialisation.

This module has no database or network access so every rule can be unit-tested
offline.  The loader (src/load.py) stages rows, calls plan_batch() and persists
the returned plan + materialisation inside one transaction.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any, Iterable, Sequence

import sys
from pathlib import Path

_SRC_DIR = Path(__file__).resolve().parent
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))
from timeutil import (
    TARGET_MINUTES,
    TimeParseError,
    beijing_week_start,
    due_at,
    format_beijing,
    local_text,
    parse_offset_datetime,
    week_bounds_utc,
    week_label,
)

HEADER = (
    "source", "event_id", "ticket_id", "site", "team",
    "priority", "event_type", "occurred_at", "ingested_at",
)
EVENT_TYPES = ("CREATE", "REPLY", "RESOLVE", "REOPEN")
PRIORITIES = ("P1", "P2")

# Batch statuses
OUTCOME_COMMIT = "committed"
OUTCOME_DUPLICATE = "duplicate"
OUTCOME_REJECTED = "rejected"

# row-level error codes
ERR_MALFORMED = "MALFORMED_ROW"
ERR_MISSING = "MISSING_FIELD"
ERR_SOURCE = "INVALID_SOURCE"
ERR_EVENT_ID = "INVALID_EVENT_ID"
ERR_TICKET_ID = "INVALID_TICKET_ID"
ERR_SITE = "INVALID_SITE"
ERR_TEAM = "INVALID_TEAM"
ERR_PRIORITY = "INVALID_PRIORITY"
ERR_EVENT_TYPE = "INVALID_EVENT_TYPE"
ERR_OCCURRED = "INVALID_OCCURRED_AT"
ERR_INGESTED = "INVALID_INGESTED_AT"
ERR_ORDER_TIME = "INGESTED_BEFORE_OCCURRED"
ERR_CONFLICT = "CONFLICT_KEY_CONTENT"
ERR_DUP_KEY = "DUPLICATE_KEY"
ERR_AMBIGUOUS = "AMBIGUOUS_ORDER"
ERR_MISSING_CREATE = "MISSING_CREATE"
ERR_DUP_CREATE = "DUPLICATE_CREATE"
ERR_TRANSITION = "INVALID_TRANSITION"
ERR_ATTRIBUTE = "ATTRIBUTE_CHANGE"
ERR_BLOCKED = "BLOCKED_BY_BATCH"
ERR_BATCH = "BATCH_REJECTED"
ERR_HEADER = "BAD_HEADER"
ERR_EMPTY = "EMPTY_BATCH"
ERR_ENCODING = "BAD_ENCODING"

STATUS_ACCEPTED = "accepted"
STATUS_DUPLICATE = "duplicate"
STATUS_REJECTED = "rejected"
STATUS_BLOCKED = "blocked"


class BatchContractError(RuntimeError):
    """Raised when a candidate history/materialisation fails reconciliation."""


@dataclass
class SourceRow:
    """One physical data row of an input CSV, with its staging result."""

    row_no: int                      # CSV file line number (header is line 1)
    raw: dict[str, str | None]       # raw column text keyed by HEADER
    parse_status: str = STATUS_ACCEPTED
    error_code: str | None = None
    error_field: str | None = None
    error_message: str | None = None
    event: dict[str, Any] | None = None   # normalised event for accepted/duplicate

    def reject(self, code: str, message: str, field: str | None = None) -> None:
        self.parse_status = STATUS_REJECTED
        self.error_code = code
        self.error_field = field
        self.error_message = message

    def block(self, message: str) -> None:
        self.parse_status = STATUS_BLOCKED
        self.error_code = ERR_BLOCKED
        self.error_field = None
        self.error_message = message


@dataclass
class BatchPlan:
    outcome: str = OUTCOME_COMMIT
    rows: list[SourceRow] = field(default_factory=list)
    input_rows: int = 0
    new_rows: int = 0
    duplicate_rows: int = 0
    rejected_rows: int = 0
    blocked_rows: int = 0
    error_code: str | None = None
    error_message: str | None = None
    reject_rows: list[dict[str, Any]] = field(default_factory=list)  # reject_row payload
    events: list[dict[str, Any]] = field(default_factory=list)       # merged candidate history (commit only)


def payload_sha256(ev: dict[str, Any]) -> str:
    """Hash canonical business fields; ingested_at and batch are excluded."""
    canonical = {
        "source": ev["source"],
        "event_id": ev["event_id"],
        "ticket_id": ev["ticket_id"],
        "site_code": ev["site_code"],
        "team_code": ev["team_code"],
        "priority": ev["priority"],
        "event_type": ev["event_type"],
        "occurred_at_utc": ev["occurred_at_utc"].strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
    }
    blob = json.dumps(canonical, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _s(value: str | None) -> str:
    return (value or "").strip()


_TOKEN_RE = None


def _token_ok(value: str, max_len: int) -> bool:
    global _TOKEN_RE
    if _TOKEN_RE is None:
        import re
        _TOKEN_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]*")
    return 0 < len(value) <= max_len and bool(_TOKEN_RE.fullmatch(value))


def decode_csv(data: bytes) -> tuple[str | None, str | None]:
    """Decode UTF-8 input; returns (text, batch_error)."""
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        return None, f"file is not valid UTF-8: {exc}"
    if not text.strip():
        return "", None
    return text, None


def parse_rows(text: str, site_map: dict[str, str], team_map: dict[str, str]) -> list[SourceRow]:
    """Phase 1: split the CSV text, validate fields and normalise each data row."""
    rows: list[SourceRow] = []
    reader = csv.reader(io.StringIO(text, newline=""))
    header: list[str] | None = None
    for parts in reader:
        line_no = reader.line_num
        if header is None:
            header = [p.strip().lstrip("\ufeff") for p in parts]
            if header != list(HEADER):
                expected = ", ".join(HEADER)
                actual = ", ".join(header)
                raise BatchContractError(
                    f"{ERR_HEADER}: expected header [{expected}], got [{actual}]"
                )
            continue
        if not parts or all(p == "" for p in parts):
            continue  # tolerate blank lines; row_no stays the physical CSV line number
        raw = {name: (parts[i] if i < len(parts) else None) for i, name in enumerate(HEADER)}
        row = SourceRow(row_no=line_no, raw=raw)
        rows.append(row)
        _validate_row(row, site_map, team_map)
    if header is None:
        raise BatchContractError(f"{ERR_HEADER}: file has no header row")
    return rows


def _validate_row(row: SourceRow, site_map: dict[str, str], team_map: dict[str, str]) -> None:
    raw = row.raw
    missing = [name for name in HEADER if raw.get(name) is None]
    if missing:
        row.reject(ERR_MALFORMED, f"expected {len(HEADER)} columns, got {len(HEADER) - len(missing)}; missing: {', '.join(missing)}")
        return
    vals = {name: _s(raw.get(name)) for name in HEADER}
    empty = [name for name in HEADER if not vals[name]]
    if empty:
        field = empty[0]
        row.reject(ERR_MISSING, f"empty required field: {field}", field)
        return
    if not _token_ok(vals["source"], 16):
        row.reject(ERR_SOURCE, f"invalid source: {vals['source']!r} (1-16 chars of letters/digits/_-. :)" .replace("_-.", "_-."), "source")
        return
    if not _token_ok(vals["event_id"], 64):
        row.reject(ERR_EVENT_ID, f"invalid event_id: {vals['event_id']!r}", "event_id")
        return
    if not _token_ok(vals["ticket_id"], 64):
        row.reject(ERR_TICKET_ID, f"invalid ticket_id: {vals['ticket_id']!r}", "ticket_id")
        return
    site_code = site_map.get(vals["site"])
    if not site_code:
        row.reject(ERR_SITE, f"unknown site: {vals['site']!r}; expected one of {sorted(site_map)}", "site")
        return
    team_code = team_map.get(vals["team"])
    if not team_code:
        row.reject(ERR_TEAM, f"unknown team: {vals['team']!r}; expected one of {sorted(team_map)}", "team")
        return
    if vals["priority"] not in PRIORITIES:
        row.reject(ERR_PRIORITY, f"unknown priority: {vals['priority']!r}; expected P1 or P2", "priority")
        return
    if vals["event_type"] not in EVENT_TYPES:
        row.reject(ERR_EVENT_TYPE, f"unknown event_type: {vals['event_type']!r}; expected one of {EVENT_TYPES}", "event_type")
        return
    try:
        occurred = parse_offset_datetime(vals["occurred_at"])
    except TimeParseError as exc:
        row.reject(ERR_OCCURRED, f"occurred_at: {exc}", "occurred_at")
        return
    try:
        ingested = parse_offset_datetime(vals["ingested_at"])
    except TimeParseError as exc:
        row.reject(ERR_INGESTED, f"ingested_at: {exc}", "ingested_at")
        return
    if ingested < occurred:
        row.reject(ERR_ORDER_TIME, f"ingested_at ({vals['ingested_at']}) is earlier than occurred_at ({vals['occurred_at']})", "ingested_at")
        return
    ev = {
        "source": vals["source"],
        "event_id": vals["event_id"],
        "ticket_id": vals["ticket_id"],
        "site_code": site_code,
        "site_name": vals["site"],
        "team_code": team_code,
        "team_name": vals["team"],
        "priority": vals["priority"],
        "event_type": vals["event_type"],
        "occurred_at_utc": occurred,
        "occurred_at_raw": vals["occurred_at"],
        "ingested_at_utc": ingested,
        "ingested_at_raw": vals["ingested_at"],
    }
    ev["payload_sha256"] = payload_sha256(ev)
    row.event = ev


def plan_batch(
    csv_bytes: bytes,
    existing_events: Sequence[dict[str, Any]],
    site_map: dict[str, str],
    team_map: dict[str, str],
) -> BatchPlan:
    """Validate a whole input file against committed history (all-or-nothing)."""
    plan = BatchPlan()
    text, decode_err = decode_csv(csv_bytes)
    if decode_err is not None:
        plan.outcome = OUTCOME_REJECTED
        plan.error_code = ERR_ENCODING
        plan.error_message = decode_err
        plan.reject_rows.append({"row_no": 0, "error_code": ERR_ENCODING, "field_name": "file", "message": decode_err})
        return plan
    if text == "":
        plan.outcome = OUTCOME_REJECTED
        plan.error_code = ERR_EMPTY
        plan.error_message = "file is empty"
        plan.reject_rows.append({"row_no": 0, "error_code": ERR_EMPTY, "field_name": "file", "message": "file is empty"})
        return plan
    try:
        rows = parse_rows(text, site_map, team_map)
    except BatchContractError as exc:
        plan.outcome = OUTCOME_REJECTED
        plan.error_code = ERR_HEADER
        plan.error_message = str(exc)
        plan.reject_rows.append({"row_no": 0, "error_code": ERR_HEADER, "field_name": "header", "message": str(exc)})
        return plan
    plan.rows = rows
    plan.input_rows = len(rows)
    if not rows:
        plan.outcome = OUTCOME_REJECTED
        plan.error_code = ERR_EMPTY
        plan.error_message = "file has a header but no data rows"
        plan.reject_rows.append({"row_no": 0, "error_code": ERR_EMPTY, "field_name": "file", "message": "no data rows"})
        return plan

    by_key = {(e["source"], e["event_id"]): e for e in existing_events}
    seen_in_batch: dict[tuple[str, str], SourceRow] = {}
    accepted: list[SourceRow] = []

    # Phase 2a: key/content identity against committed history and within the batch.
    for row in rows:
        if row.parse_status == STATUS_REJECTED:
            continue
        ev = row.event
        assert ev is not None
        key = (ev["source"], ev["event_id"])
        old = by_key.get(key)
        if old is not None:
            if old.get("payload_sha256") == ev["payload_sha256"]:
                row.parse_status = STATUS_DUPLICATE
                row.event = dict(ev)
                row.error_message = "same key and same canonical content as a committed event; skipped"
            else:
                row.reject(
                    ERR_CONFLICT,
                    f"event key {ev['source']}:{ev['event_id']} already exists with different content; overwriting is forbidden",
                )
            continue
        prior = seen_in_batch.get(key)
        if prior is not None:
            assert prior.event is not None
            if prior.event["payload_sha256"] == ev["payload_sha256"]:
                row.parse_status = STATUS_DUPLICATE
                row.error_message = f"same key and same content as CSV line {prior.row_no} in this batch; skipped"
            else:
                row.reject(
                    ERR_CONFLICT,
                    f"event key {ev['source']}:{ev['event_id']} appears twice in this batch (CSV lines {prior.row_no} and {row.row_no}) with different content",
                )
            continue
        seen_in_batch[key] = row
        accepted.append(row)

    # Phase 2b: replay the state machine on (committed history + accepted rows).
    if accepted:
        merged: list[dict[str, Any]] = [dict(e) for e in existing_events]
        for row in accepted:
            assert row.event is not None
            merged.append(dict(row.event))
        _replay_and_mark(merged, accepted)

    rejected = [r for r in rows if r.parse_status == STATUS_REJECTED]
    duplicates = [r for r in rows if r.parse_status == STATUS_DUPLICATE]
    still_accepted = [r for r in rows if r.parse_status == STATUS_ACCEPTED]
    plan.duplicate_rows = len(duplicates)

    if rejected:
        plan.outcome = OUTCOME_REJECTED
        for row in still_accepted:
            row.block(f"valid row withheld: the batch was rejected because of {len(rejected)} invalid row(s); nothing was published")
        plan.new_rows = 0
        plan.rejected_rows = len(rejected)
        plan.blocked_rows = len(still_accepted)
        plan.error_code = ERR_BATCH
        plan.error_message = (
            f"whole batch rejected: {len(rejected)} invalid/conflicting row(s), "
            f"{len(still_accepted)} valid row(s) blocked, {len(duplicates)} duplicate row(s); no events or version were published"
        )
        plan.reject_rows.append({
            "row_no": 0, "error_code": ERR_BATCH, "field_name": None,
            "message": plan.error_message,
        })
        for row in rows:
            if row.parse_status == STATUS_REJECTED:
                plan.reject_rows.append({
                    "row_no": row.row_no, "error_code": row.error_code,
                    "field_name": row.error_field, "message": row.error_message,
                })
            elif row.parse_status == STATUS_BLOCKED:
                plan.reject_rows.append({
                    "row_no": row.row_no, "error_code": row.error_code,
                    "field_name": None, "message": row.error_message,
                })
        return plan

    if not still_accepted:
        plan.outcome = OUTCOME_DUPLICATE
        plan.new_rows = 0
        plan.duplicate_rows = len(duplicates)
        plan.error_code = None
        plan.error_message = "all rows are duplicates of committed events; no new version published"
        return plan

    # Commit: candidate history = committed events + accepted rows.
    plan.outcome = OUTCOME_COMMIT
    plan.new_rows = len(still_accepted)
    plan.rejected_rows = 0
    plan.blocked_rows = 0
    plan.events = [dict(e) for e in existing_events] + [dict(r.event) for r in still_accepted if r.event is not None]
    return plan


_EVENT_RANK = {"CREATE": 0, "REPLY": 1, "RESOLVE": 2, "REOPEN": 3}


def _sort_events(events: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(events, key=lambda e: (e["occurred_at_utc"], _EVENT_RANK[e["event_type"]], e["event_id"]))


def _replay_and_mark(merged: list[dict[str, Any]], accepted: Sequence[SourceRow]) -> None:
    """Replay each touched ticket; reject accepted rows that violate the contract."""
    accepted_ids = {id(row.event) for row in accepted}
    row_by_event: dict[tuple[str, str], SourceRow] = {}
    for row in accepted:
        assert row.event is not None
        row_by_event[(row.event["source"], row.event["event_id"])] = row

    per_ticket: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for ev in merged:
        per_ticket.setdefault((ev["source"], ev["ticket_id"]), []).append(ev)

    touched = {(row.event["source"], row.event["ticket_id"]) for row in accepted if row.event is not None}
    for ticket_key in sorted(touched):
        evs = _sort_events(per_ticket[ticket_key])
        # Same-instant events on one ticket cannot be ordered deterministically.
        group: list[dict[str, Any]] = [evs[0]]
        groups: list[list[dict[str, Any]]] = []
        for ev in evs[1:]:
            if ev["occurred_at_utc"] == group[0]["occurred_at_utc"]:
                group.append(ev)
            else:
                groups.append(group)
                group = [ev]
        groups.append(group)
        bad_group_ids: set[int] = set()
        for grp in groups:
            if len(grp) > 1:
                new_in_group = [ev for ev in grp if (ev["source"], ev["event_id"]) in row_by_event]
                for ev in new_in_group:
                    row = row_by_event[(ev["source"], ev["event_id"])]
                    if row.parse_status == STATUS_ACCEPTED:
                        row.reject(
                            ERR_AMBIGUOUS,
                            f"ticket {ev['source']}:{ev['ticket_id']} has {len(grp)} events at {format_beijing(ev['occurred_at_utc'], '%Y-%m-%d %H:%M:%S')} (Asia/Shanghai); ordering is ambiguous",
                            "occurred_at",
                        )
                        bad_group_ids.add(id(ev))

        # Attribute + state replay over the ordered events.
        state: str | None = None
        create_attrs: tuple[str, str, str] | None = None
        for ev in evs:
            is_new_row = (ev["source"], ev["event_id"]) in row_by_event
            row = row_by_event.get((ev["source"], ev["event_id"]))
            if is_new_row and id(ev) in bad_group_ids:
                continue  # already rejected as ambiguous; do not apply
            err_code: str | None = None
            err_msg: str | None = None
            etype = ev["event_type"]
            if etype == "CREATE":
                if state is not None:
                    err_code = ERR_DUP_CREATE
                    err_msg = f"ticket {ev['source']}:{ev['ticket_id']} already has a CREATE event; a second CREATE is invalid"
                else:
                    state = "open"
                    create_attrs = (ev["site_code"], ev["team_code"], ev["priority"])
            else:
                if state is None:
                    err_code = ERR_MISSING_CREATE
                    err_msg = f"{etype} for ticket {ev['source']}:{ev['ticket_id']} without an earlier CREATE event"
                elif create_attrs is not None and (ev["site_code"], ev["team_code"], ev["priority"]) != create_attrs:
                    err_code = ERR_ATTRIBUTE
                    err_msg = (
                        f"ticket {ev['source']}:{ev['ticket_id']} attribute change is not allowed mid-ticket: "
                        f"got site={ev['site_code']}, team={ev['team_code']}, priority={ev['priority']}; "
                        f"CREATE fixed site={create_attrs[0]}, team={create_attrs[1]}, priority={create_attrs[2]}"
                    )
                elif etype == "REPLY":
                    if state != "open":
                        err_code = ERR_TRANSITION
                        err_msg = f"REPLY on ticket {ev['source']}:{ev['ticket_id']} while state={state}; REPLY requires an open ticket"
                elif etype == "RESOLVE":
                    if state != "open":
                        err_code = ERR_TRANSITION
                        err_msg = f"RESOLVE on ticket {ev['source']}:{ev['ticket_id']} while state={state}; RESOLVE requires an open ticket"
                elif etype == "REOPEN":
                    if state != "resolved":
                        err_code = ERR_TRANSITION
                        err_msg = f"REOPEN on ticket {ev['source']}:{ev['ticket_id']} while state={state}; REOPEN requires a resolved ticket"
            if err_code is not None:
                if is_new_row and row is not None:
                    if row.parse_status == STATUS_ACCEPTED:
                        row.reject(err_code, err_msg or err_code, "event_type" if err_code in (ERR_TRANSITION, ERR_MISSING_CREATE, ERR_DUP_CREATE) else None)
                    continue  # invalid new event is not applied
                raise BatchContractError(
                    f"committed history for ticket {ev['source']}:{ev['ticket_id']} is invalid: {err_msg}"
                )
            # Apply the transition.
            if etype == "RESOLVE":
                state = "resolved"
            elif etype == "REOPEN":
                state = "open"
            elif etype == "CREATE":
                state = "open"


# ---------------------------------------------------------------------------
# Weekly materialisation
# ---------------------------------------------------------------------------

def _state_at(events_sorted: Sequence[dict[str, Any]], boundary: datetime) -> str | None:
    """Ticket state after applying all events with occurred_at_utc < boundary."""
    state: str | None = None
    for ev in events_sorted:
        if ev["occurred_at_utc"] >= boundary:
            break
        t = ev["event_type"]
        if t in ("CREATE", "REOPEN"):
            state = "open"
        elif t == "RESOLVE":
            state = "resolved"
    return state


def materialize(events: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Build the weekly snapshot (weekly_period + weekly_ticket rows) for a candidate history.

    The data cutoff is MAX(occurred_at_utc).  Every Beijing week from the week of
    the earliest event to the week containing the cutoff is materialised; the
    cutoff week is partial with period_end = cutoff.
    """
    if not events:
        raise BatchContractError("cannot materialise an empty history")
    evs = [dict(e) for e in events]
    for e in evs:
        if not isinstance(e.get("occurred_at_utc"), datetime):
            raise BatchContractError(f"event {e.get('source')}:{e.get('event_id')} has no occurred_at_utc")
    cutoff = max(e["occurred_at_utc"] for e in evs)
    first_week = min(beijing_week_start(e["occurred_at_utc"]) for e in evs)
    last_week = beijing_week_start(cutoff)

    weeks: list[dict[str, Any]] = []
    w = first_week
    while w <= last_week:
        ws_utc, we_utc = week_bounds_utc(w)
        pe = min(we_utc, cutoff)
        weeks.append({
            "week_start": w,
            "week_start_utc": ws_utc,
            "week_end_utc": we_utc,
            "period_end_utc": pe,
            "is_complete": we_utc <= cutoff,
        })
        w = w + timedelta(days=7)

    per_ticket: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for e in evs:
        per_ticket.setdefault((e["source"], e["ticket_id"]), []).append(e)

    # Ticket metadata comes from its CREATE event.
    meta: dict[tuple[str, str], dict[str, Any]] = {}
    for key, items in per_ticket.items():
        ordered = _sort_events(items)
        creates = [e for e in ordered if e["event_type"] == "CREATE"]
        if len(creates) != 1:
            raise BatchContractError(f"ticket {key[0]}:{key[1]} must have exactly one CREATE event, got {len(creates)}")
        c = creates[0]
        meta[key] = {
            "source": key[0],
            "ticket_id": key[1],
            "site_code": c["site_code"],
            "team_code": c["team_code"],
            "priority": c["priority"],
            "created_at_utc": c["occurred_at_utc"],
            "due_at_utc": due_at(c["occurred_at_utc"], c["priority"]),
            "events": ordered,
        }

    rows: list[dict[str, Any]] = []
    for wk in weeks:
        ws_utc = wk["week_start_utc"]
        we_utc = wk["week_end_utc"]
        pe = wk["period_end_utc"]
        for key in sorted(per_ticket):
            m = meta[key]
            created = m["created_at_utc"]
            if not (created < we_utc):
                continue  # ticket does not exist yet by the end of this week
            ticket_events = m["events"]
            prefix = [e for e in ticket_events if e["occurred_at_utc"] < we_utc]
            in_week = [e for e in prefix if e["occurred_at_utc"] >= ws_utc]
            open_start = _state_at(ticket_events, ws_utc) == "open"
            open_end = _state_at(ticket_events, we_utc) == "open"
            replies = [e["occurred_at_utc"] for e in prefix if e["event_type"] == "REPLY"]
            first_reply = min(replies) if replies else None
            is_new = ws_utc <= created < we_utc
            due = m["due_at_utc"]
            is_due = is_new and (first_reply is not None or due <= pe)
            is_met = is_due and first_reply is not None and first_reply <= due
            is_pending = is_new and first_reply is None and due > pe
            is_overdue = open_end and first_reply is None and due <= pe
            backlog_age = None
            if open_end:
                backlog_age = max(0, int((pe - created).total_seconds() // 60))
            rows.append({
                "week_start": wk["week_start"],
                "source": m["source"],
                "ticket_id": m["ticket_id"],
                "site_code": m["site_code"],
                "team_code": m["team_code"],
                "priority": m["priority"],
                "created_at_utc": created,
                "due_at_utc": due,
                "first_reply_at_utc": first_reply,
                "last_status_at_end": "open" if open_end else "resolved",
                "is_new": 1 if is_new else 0,
                "is_reopened": 1 if any(e["event_type"] == "REOPEN" for e in prefix) else 0,
                "open_at_start": 1 if open_start else 0,
                "open_at_end": 1 if open_end else 0,
                "is_overdue_unreplied": 1 if is_overdue else 0,
                "is_first_reply_met": 1 if is_met else 0,
                "is_first_reply_due": 1 if is_due else 0,
                "is_first_reply_pending": 1 if is_pending else 0,
                "resolve_count_in_week": sum(1 for e in in_week if e["event_type"] == "RESOLVE"),
                "reopen_count_in_week": sum(1 for e in in_week if e["event_type"] == "REOPEN"),
                "backlog_age_minutes": backlog_age,
            })

    rows.sort(key=lambda r: (r["week_start"], r["site_code"], r["team_code"], r["source"], r["ticket_id"]))
    return {"cutoff_utc": cutoff, "weeks": weeks, "rows": rows}


def verify_materialization(mat: dict[str, Any]) -> list[str]:
    """Reconcile conservation, due/pending/overdue invariants and totals."""
    errors: list[str] = []
    rows = mat["rows"]
    for wk in mat["weeks"]:
        ws = wk["week_start"]
        wr = [r for r in rows if r["week_start"] == ws]
        op = sum(r["open_at_start"] for r in wr)
        new = sum(r["is_new"] for r in wr)
        res = sum(r["resolve_count_in_week"] for r in wr)
        reo = sum(r["reopen_count_in_week"] for r in wr)
        end = sum(r["open_at_end"] for r in wr)
        if op + new - res + reo != end:
            errors.append(f"{ws}: conservation broken: {op}+{new}-{res}+{reo} != {end}")
        for r in wr:
            if r["is_new"] and r["open_at_start"]:
                errors.append(f"{ws}: {r['source']}:{r['ticket_id']} is new but open_at_start=1")
            if r["is_first_reply_met"] and not r["is_first_reply_due"]:
                errors.append(f"{ws}: {r['source']}:{r['ticket_id']} met without due")
            if r["is_first_reply_pending"] and r["is_first_reply_due"]:
                errors.append(f"{ws}: {r['source']}:{r['ticket_id']} pending and due")
            if r["is_overdue_unreplied"] and not r["open_at_end"]:
                errors.append(f"{ws}: {r['source']}:{r['ticket_id']} overdue while not open")
            if r["is_overdue_unreplied"] and r["first_reply_at_utc"] is not None:
                errors.append(f"{ws}: {r['source']}:{r['ticket_id']} overdue but has reply")
            if r["is_overdue_unreplied"] and r["due_at_utc"] > wk["period_end_utc"]:
                errors.append(f"{ws}: {r['source']}:{r['ticket_id']} overdue before due")
            if r["is_new"] and r["first_reply_at_utc"] is not None and r["first_reply_at_utc"] <= r["due_at_utc"]:
                if not r["is_first_reply_met"]:
                    errors.append(f"{ws}: {r['source']}:{r['ticket_id']} replied in time but not met")
    return errors


# ---------------------------------------------------------------------------
# Reference aggregation (used by validate.py, tests and evidence)
# ---------------------------------------------------------------------------

def _rate(num: int, due: int) -> dict[str, Any]:
    if due == 0:
        return {"numerator": num, "denominator": due, "rate_percent": None, "display": "暂无到期样本"}
    rate = round(num * 100.0 / due, 2)
    return {"numerator": num, "denominator": due, "rate_percent": rate, "display": f"{rate:.2f}%"}


def _bucket() -> dict[str, Any]:
    return {
        "open_at_start": 0, "new_tickets": 0, "resolved_count": 0, "reopened_count": 0,
        "open_at_end": 0, "first_reply_met": 0, "first_reply_due": 0,
        "first_reply_pending": 0, "overdue_unreplied": 0, "reopened_tickets": 0,
        "new_tickets_list": [], "resolved_list": [], "reopened_list": [],
        "closing_open_tickets": [], "pending_tickets": [], "overdue_tickets": [],
        "met_tickets": [], "due_tickets": [],
    }


def aggregate(mat: dict[str, Any], site_map: dict[str, str] | None = None, team_map: dict[str, str] | None = None) -> dict[str, Any]:
    """Aggregate materialised rows into the same shape the SQL views expose."""
    site_names = {v: k for k, v in (site_map or {}).items()}
    team_names = {v: k for k, v in (team_map or {}).items()}
    tickets: dict[tuple[str, str], dict[int, list[dict[str, Any]]]] = {}
    out_weeks: list[dict[str, Any]] = []
    for wk in mat["weeks"]:
        ws = wk["week_start"]
        wr = [r for r in mat["rows"] if r["week_start"] == ws]
        total = _bucket()
        by_site: dict[str, dict[str, Any]] = {}
        by_team: dict[str, dict[str, Any]] = {}
        by_pair: dict[tuple[str, str], dict[str, Any]] = {}
        for r in wr:
            code = f"{r['source']}:{r['ticket_id']}"
            for b in (total, by_site.setdefault(r["site_code"], _bucket()),
                      by_team.setdefault(r["team_code"], _bucket()),
                      by_pair.setdefault((r["site_code"], r["team_code"]), _bucket())):
                b["open_at_start"] += r["open_at_start"]
                b["new_tickets"] += r["is_new"]
                b["resolved_count"] += r["resolve_count_in_week"]
                b["reopened_count"] += r["reopen_count_in_week"]
                b["open_at_end"] += r["open_at_end"]
                b["first_reply_met"] += r["is_first_reply_met"]
                b["first_reply_due"] += r["is_first_reply_due"]
                b["first_reply_pending"] += r["is_first_reply_pending"]
                b["overdue_unreplied"] += r["is_overdue_unreplied"]
                b["reopened_tickets"] += r["is_reopened"]
                if r["is_new"]:
                    b["new_tickets_list"].append(code)
                if r["resolve_count_in_week"]:
                    b["resolved_list"].extend([code] * r["resolve_count_in_week"])
                if r["reopen_count_in_week"]:
                    b["reopened_list"].extend([code] * r["reopen_count_in_week"])
                if r["open_at_end"]:
                    b["closing_open_tickets"].append(code)
                if r["is_first_reply_pending"]:
                    b["pending_tickets"].append(code)
                if r["is_overdue_unreplied"]:
                    b["overdue_tickets"].append(code)
                if r["is_first_reply_met"]:
                    b["met_tickets"].append(code)
                if r["is_first_reply_due"]:
                    b["due_tickets"].append(code)
        for b in [total, *by_site.values(), *by_team.values(), *by_pair.values()]:
            b["first_reply_rate"] = _rate(b["first_reply_met"], b["first_reply_due"])
            b["conservation_diff"] = b["open_at_end"] - (b["open_at_start"] + b["new_tickets"] - b["resolved_count"] + b["reopened_count"])
            for k in ("new_tickets_list", "resolved_list", "reopened_list", "closing_open_tickets",
                      "pending_tickets", "overdue_tickets", "met_tickets", "due_tickets"):
                b[k] = sorted(b[k])
        for k in list(by_site):
            by_site[k]["site_name"] = site_names.get(k, k)
        for k in list(by_team):
            by_team[k]["team_name"] = team_names.get(k, k)
        out_weeks.append({
            "week_start": ws.isoformat(),
            "week_start_utc": wk["week_start_utc"],
            "week_end_utc": wk["week_end_utc"],
            "period_end_utc": wk["period_end_utc"],
            "period_end_local": local_text(wk["period_end_utc"]),
            "week_label": week_label(ws),
            "is_complete": wk["is_complete"],
            "totals": total,
            "per_site": by_site,
            "per_team": by_team,
            "per_site_team": {f"{s}|{t}": v for (s, t), v in sorted(by_pair.items())},
        })
    return {
        "cutoff_utc": mat["cutoff_utc"],
        "cutoff_local": local_text(mat["cutoff_utc"]),
        "week_count": len(out_weeks),
        "ticket_count": len({(r["source"], r["ticket_id"]) for r in mat["rows"]}),
        "weeks": out_weeks,
    }


def week_index(agg: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {w["week_start"]: w for w in agg["weeks"]}


def _ticket_key(row: dict[str, Any]) -> tuple[str, str]:
    return (row["source"], row["ticket_id"])


def _ticket_events_map(mat: dict[str, Any]) -> dict[tuple[str, str], list[dict[str, Any]]]:
    return {}
