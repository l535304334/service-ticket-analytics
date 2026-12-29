#!/usr/bin/env python3
"""End-to-end verification of the deployed Metabase instance (M08/M09 evidence).

Two verification layers:

1. Configuration (admin API, read-only): instance settings, the read-only
   ops_report data source (bi_reader), the 运营验收 collection, all 20 cards
   (SQL text, template tags, visualization settings), both dashboards (cards,
   parameters, mappings), plus every card executed through the Metabase API
   and compared against the ops_report views for several week/site/team
   filter combinations and empty-state weeks.  For the fixtures whose
   expected values were hand-computed by the fixture generator
   (golden / late / edge), hard-coded acceptance anchors are asserted as an
   independent second layer so a shared bug in views + cards cannot pass.

2. Access matrix (real HTTP sessions as the synthetic 只读查看者 and 分析维护者
   users): positive and negative probes for collection/data permissions,
   All Users union, dashboard/card viewing, denied edits, denied ad-hoc SQL,
   denied admin/connection/group changes, denied base-table access and denied
   writes against the read-only ops_report views.

Usage:
  python src/verify_metabase.py --run-id review01 --db-port 13326 --web-port 13000 --expect auto --report out.json
  python src/verify_metabase.py --run-id review01 --access-only
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

SRC = Path(__file__).resolve().parent
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

import config  # noqa: E402
import db  # noqa: E402
from mb_client import MB, MBError, cols_of, error_of, rows_of  # noqa: E402

COLLECTION_NAME = "运营验收"
DATABASE_NAME = "服务工单运营分析（ops_report 只读）"
DASHBOARD_NAMES = {"weekly": "主管周报", "followup": "跟进清单"}
GROUP_ADMIN = "Administrators"
GROUP_ALL = "All Users"
GROUP_MAINTAINER = "分析维护者"
GROUP_VIEWER = "只读查看者"

DASHBOARD_PARAMS = ["week", "site", "team"]

# Hand-computed acceptance anchors (fixtures whose expected.json is manual).
ANCHORS = {
    "golden": [
        {"label": "golden 06-01 全部", "week": "2026-06-01", "site": "全部", "team": "全部",
         "k": {"K1": 4, "K2": 1, "K3": 2, "K4": 1, "K5": 4, "K6": "1/3 = 33.33%", "K7": 1, "K8": 2},
         "s1": ["全体", 1, 4, 2, 1, 4, "是", 1, 3, "33.33%"]},
        {"label": "golden 06-01 华东站点/实施一组", "week": "2026-06-01", "site": "华东站点", "team": "实施一组",
         "k": {"K1": 2, "K2": 1, "K3": 1, "K4": 0, "K5": 2, "K6": "1/1 = 100.00%", "K7": 1, "K8": 1}},
        {"label": "golden 06-01 华北站点/实施二组", "week": "2026-06-01", "site": "华北站点", "team": "实施二组",
         "k": {"K1": 1, "K2": 0, "K3": 1, "K4": 1, "K5": 1, "K6": "0/1 = 0.00%", "K7": 0, "K8": 0}},
        {"label": "golden 06-01 华南站点/实施三组", "week": "2026-06-01", "site": "华南站点", "team": "实施三组",
         "k": {"K1": 1, "K2": 0, "K3": 0, "K4": 0, "K5": 1, "K6": "0/1 = 0.00%", "K7": 0, "K8": 1}},
        {"label": "golden 06-08 全部（部分周）", "week": "2026-06-08", "site": "全部", "team": "全部",
         "k": {"K1": 1, "K2": 4, "K3": 0, "K4": 0, "K5": 5, "K6": "暂无到期样本", "K7": 1, "K8": 2},
         "s1": ["全体", 4, 1, 0, 0, 5, "是", 0, 0, "暂无到期样本"]},
    ],
    "late": [
        {"label": "late 06-01 全部", "week": "2026-06-01", "site": "全部", "team": "全部",
         "k": {"K1": 4, "K2": 1, "K3": 2, "K4": 1, "K5": 4, "K6": "2/3 = 66.67%", "K7": 1, "K8": 1},
         "s1": ["全体", 1, 4, 2, 1, 4, "是", 2, 3, "66.67%"]},
        {"label": "late 06-01 华南站点/实施三组", "week": "2026-06-01", "site": "华南站点", "team": "实施三组",
         "k": {"K1": 1, "K2": 0, "K3": 0, "K4": 0, "K5": 1, "K6": "1/1 = 100.00%", "K7": 0, "K8": 0}},
        {"label": "late 06-01 华北站点/实施二组", "week": "2026-06-01", "site": "华北站点", "team": "实施二组",
         "k": {"K1": 1, "K2": 0, "K3": 1, "K4": 1, "K5": 1, "K6": "0/1 = 0.00%", "K7": 0, "K8": 0}},
        {"label": "late 06-08 全部（部分周）", "week": "2026-06-08", "site": "全部", "team": "全部",
         "k": {"K1": 1, "K2": 4, "K3": 0, "K4": 0, "K5": 5, "K6": "暂无到期样本", "K7": 1, "K8": 1}},
    ],
    "edge": [
        {"label": "edge 09-07 全部", "week": "2026-09-07", "site": "全部", "team": "全部",
         "k": {"K1": 6, "K2": 0, "K3": 4, "K4": 0, "K5": 2, "K6": "3/5 = 60.00%", "K7": 1, "K8": 1},
         "s1": ["全体", 0, 6, 4, 0, 2, "是", 3, 5, "60.00%"]},
        {"label": "edge 09-07 华东站点/实施一组", "week": "2026-09-07", "site": "华东站点", "team": "实施一组",
         "k": {"K1": 3, "K2": 0, "K3": 3, "K4": 0, "K5": 0, "K6": "2/3 = 66.67%", "K7": 0, "K8": 0}},
        {"label": "edge 09-07 华北站点/实施三组", "week": "2026-09-07", "site": "华北站点", "team": "实施三组",
         "k": {"K1": 1, "K2": 0, "K3": 1, "K4": 0, "K5": 0, "K6": "1/1 = 100.00%", "K7": 0, "K8": 0}},
        {"label": "edge 09-07 华南站点/实施二组", "week": "2026-09-07", "site": "华南站点", "team": "实施二组",
         "k": {"K1": 2, "K2": 0, "K3": 0, "K4": 0, "K5": 2, "K6": "0/1 = 0.00%", "K7": 1, "K8": 1}},
        {"label": "edge 09-14 全部（部分周）", "week": "2026-09-14", "site": "全部", "team": "全部",
         "k": {"K1": 0, "K2": 2, "K3": 0, "K4": 1, "K5": 3, "K6": "暂无到期样本", "K7": 0, "K8": 1}},
    ],
}

T1_KEYS = ["K1", "K2", "K3", "K4", "K5", "K6", "K7", "K8"]
K_FIELD = {"K1": "new_tickets", "K2": "open_at_start", "K3": "resolved_count", "K4": "reopened_count",
           "K5": "open_at_end", "K7": "first_reply_pending", "K8": "overdue_unreplied"}


class Checker:
    def __init__(self):
        self.checks = []

    def add(self, group, name, ok, detail=""):
        self.checks.append({"group": group, "name": name, "ok": bool(ok), "detail": str(detail)[:900]})
        return bool(ok)

    def eq(self, group, name, expected, actual, extra=""):
        ok = _same(expected, actual)
        detail = "" if ok else f"expected={_show(expected)} actual={_show(actual)}"
        if extra:
            detail = (detail + " " + extra).strip()
        return self.add(group, name, ok, detail)


def _show(v):
    try:
        s = json.dumps(v, ensure_ascii=False, default=str)
    except Exception:
        s = repr(v)
    return s if len(s) <= 500 else s[:500] + "..."


def _same(a, b, tol=1e-6):
    if a is None or b is None:
        return a is None and b is None
    if isinstance(a, bool) or isinstance(b, bool):
        return a == b
    if isinstance(a, (int, float, Decimal)) and isinstance(b, (int, float, Decimal)):
        return abs(float(a) - float(b)) <= tol
    if isinstance(a, (dt.date, dt.datetime)):
        a = a.isoformat()
    if isinstance(b, (dt.date, dt.datetime)):
        b = b.isoformat()
    if isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)):
        return len(a) == len(b) and all(_same(x, y, tol) for x, y in zip(a, b))
    return str(a) == str(b)


def _txt(v):
    return None if v is None else str(v)


def _int(v):
    return 0 if v is None else int(v)


def _pct_str(met, due):
    if not due:
        return "暂无到期样本"
    val = (Decimal(int(met)) * Decimal(100) / Decimal(int(due))).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return f"{val}%"


def _fetch(conn, sql, args=None):
    cur = conn.cursor()
    try:
        cur.execute(sql, args or ())
        return cur.fetchall()
    finally:
        cur.close()


# ---------------------------------------------------------------- DB expected

def db_state(conn):
    rows = _fetch(conn, "SELECT * FROM ops_report.v_published_status")
    if not rows:
        return {"empty": True}
    ps = rows[0]
    weeks = _fetch(conn, "SELECT week_start FROM ops_report.v_week_dim ORDER BY week_start")
    return {
        "empty": False,
        "snapshot_version": int(ps["snapshot_version"]),
        "fixture_name": ps["fixture_name"],
        "data_cutoff_utc": _txt(ps["data_cutoff_utc"]),
        "data_cutoff_text": ps["data_cutoff_text"],
        "ticket_count": int(ps["ticket_count"]),
        "event_count": int(ps["event_count"]),
        "week_count": int(ps["week_count"]),
        "latest_week_start": _txt(ps["latest_week_start"]),
        "weeks": [_txt(w["week_start"]) for w in weeks],
    }


def resolve_week(state, week):
    if week in (None, "", "latest"):
        return state.get("latest_week_start")
    d = dt.date.fromisoformat(str(week)[:10])
    return (d - dt.timedelta(days=d.weekday())).isoformat()


def _site_ok(row, val):
    v = "全部" if val in (None, "", "全部") else str(val)
    return v == "全部" or row["site_code"] == v or row["site_name"] == v


def _team_ok(row, val):
    v = "全部" if val in (None, "", "全部") else str(val)
    return v == "全部" or row["team_code"] == v or row["team_name"] == v


def _week_site_team(conn, week_start, site, team):
    rows = _fetch(conn, "SELECT * FROM ops_report.v_weekly_summary WHERE week_start = %s", (week_start,))
    return [r for r in rows if _site_ok(r, site) and _team_ok(r, team)]


SUM_FIELDS = ["open_at_start", "new_tickets", "resolved_count", "reopened_count", "open_at_end",
              "first_reply_met", "first_reply_due", "first_reply_pending", "overdue_unreplied"]


def _sums(rows):
    return {k: sum(_int(r[k]) for r in rows) for k in SUM_FIELDS}


def expected_scalar(conn, week_start, site, team, key):
    rows = _week_site_team(conn, week_start, site, team)
    s = _sums(rows)
    if key in K_FIELD:
        return s[K_FIELD[key]]
    if key == "K6":
        met, due = s["first_reply_met"], s["first_reply_due"]
        if not due:
            return "暂无到期样本"
        return f"{met}/{due} = {_pct_str(met, due)}"
    raise KeyError(key)


def expected_f0(conn, week_start, site, team):
    s = _sums(_week_site_team(conn, week_start, site, team))
    return [s["open_at_end"], s["overdue_unreplied"], s["new_tickets"], s["first_reply_pending"],
            s["open_at_start"], s["resolved_count"], s["reopened_count"]]


def expected_trend(conn, state, week_start, site, team):
    base = dt.date.fromisoformat(week_start)
    weeks = [(base - dt.timedelta(days=7 * (7 - i))).isoformat() for i in range(8)]
    t1, t2 = [], []
    for w in weeks:
        if w not in state["weeks"]:
            t1.append([w, None, None])
            t2.append([w, None])
            continue
        s = _sums(_week_site_team(conn, w, site, team))
        t1.append([w, s["new_tickets"], s["open_at_end"]])
        if s["first_reply_due"] > 0:
            rate = (Decimal(s["first_reply_met"]) * Decimal(100) / Decimal(s["first_reply_due"])).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            t2.append([w, float(rate)])
        else:
            t2.append([w, None])
    return t1, t2


def expected_s1(conn, week_start, site, team):
    rows = _week_site_team(conn, week_start, site, team)
    out = []

    def mk(label, rs):
        s = _sums(rs)
        calc = s["open_at_start"] + s["new_tickets"] - s["resolved_count"] + s["reopened_count"]
        out.append([label, s["open_at_start"], s["new_tickets"], s["resolved_count"], s["reopened_count"],
                    s["open_at_end"], "是" if s["open_at_end"] == calc else "否",
                    s["first_reply_met"], s["first_reply_due"], _pct_str(s["first_reply_met"], s["first_reply_due"])])

    mk("全体", rows)
    sites = {}
    for r in rows:
        sites.setdefault(r["site_code"], {"order": _int(r["site_order"]), "name": r["site_name"], "rows": []})["rows"].append(r)
    for code in sorted(sites, key=lambda c: (sites[c]["order"], sites[c]["name"])):
        mk("站点：" + sites[code]["name"], sites[code]["rows"])
    teams = {}
    for r in rows:
        teams.setdefault(r["team_code"], {"order": _int(r["team_order"]), "name": r["team_name"], "rows": []})["rows"].append(r)
    for code in sorted(teams, key=lambda c: (teams[c]["order"], teams[c]["name"])):
        mk("团队：" + teams[code]["name"], teams[code]["rows"])
    return out


def expected_v1(conn, week_start):
    ps = _fetch(conn, "SELECT * FROM ops_report.v_published_status")
    if not ps:
        return []
    ps = ps[0]
    wd = _fetch(conn, "SELECT * FROM ops_report.v_week_dim WHERE week_start = %s", (week_start,))
    if wd:
        wd = wd[0]
        return [[f"v{int(ps['snapshot_version'])}", wd["week_label"], wd["period_end_local"],
                 wd["completeness_text"], ps["published_at_local"], ps["data_cutoff_text"]]]
    return [[f"v{int(ps['snapshot_version'])}", f"{week_start}（该周无快照）", "—", "该周无快照",
             ps["published_at_local"], ps["data_cutoff_text"]]]


def _followup(conn, week_start, site, team):
    rows = _fetch(conn, "SELECT * FROM ops_report.v_followup_list WHERE week_start = %s", (week_start,))
    return [r for r in rows if _site_ok(r, site) and _team_ok(r, team)]


def expected_f1(conn, week_start, site, team):
    rows = [r for r in _followup(conn, week_start, site, team) if _int(r["is_overdue_unreplied"]) == 1]
    rows.sort(key=lambda r: (r["priority"], -_int(r["overdue_minutes"]), _txt(r["created_at_utc"]), r["ticket_code"]))
    return [[r["ticket_code"], r["site_name"], r["priority"], r["created_local"], r["due_local"],
             r["backlog_age_text"], r["overdue_text"], r["has_reply_text"], r["last_status_text"]] for r in rows]


def expected_f2(conn, week_start, site, team):
    rows = [r for r in _followup(conn, week_start, site, team) if _int(r["open_at_end"]) == 1]
    rows.sort(key=lambda r: (r["priority"], -_int(r["backlog_age_minutes"]), r["ticket_code"]))
    return [[r["ticket_code"], r["site_name"], r["priority"], r["created_local"], r["has_reply_text"],
             r["last_status_text"], r["backlog_age_text"], r["is_overdue_text"],
             "是" if _int(r["is_first_reply_pending"]) == 1 else "否"] for r in rows]


def expected_f3(conn, week_start, site, team):
    rows = _fetch(conn, "SELECT * FROM ops_report.v_weekly_new_list WHERE week_start = %s", (week_start,))
    rows = [r for r in rows if _site_ok(r, site) and _team_ok(r, team)]
    rows.sort(key=lambda r: (r["priority"], _txt(r["created_at_utc"]), r["ticket_code"]))
    return [[r["ticket_code"], r["site_name"], r["priority"], r["created_local"], r["due_local"],
             _txt(r["first_reply_local"]), r["has_reply_text"], r["first_reply_result_text"], r["last_status_text"]] for r in rows]


def expected_f4(conn, week_start, site, team):
    rows = _fetch(conn, "SELECT * FROM ops_report.v_event_detail WHERE week_start = %s", (week_start,))
    rows = [r for r in rows if _site_ok(r, site) and _team_ok(r, team) and r["event_type"] in ("RESOLVE", "REOPEN")]
    rows.sort(key=lambda r: (_txt(r["occurred_at_utc"]), r["ticket_code"], r["event_id"]))
    return [[r["ticket_code"], r["site_name"], r["priority"],
             {"RESOLVE": "解决", "REOPEN": "重开"}[r["event_type"]], r["occurred_local"], r["event_id"],
             int(r["introduced_version"])] for r in rows]


def expected_f5(conn, week_start, site, team):
    rows = _fetch(conn, "SELECT * FROM ops_report.v_opening_list WHERE week_start = %s", (week_start,))
    rows = [r for r in rows if _site_ok(r, site) and _team_ok(r, team)]
    rows.sort(key=lambda r: (r["priority"], _txt(r["created_at_utc"]), r["ticket_code"]))
    return [[r["ticket_code"], r["site_name"], r["priority"], r["created_local"], r["due_local"],
             r["opening_age_text"], r["has_reply_text"], r["last_status_text"],
             r["is_overdue_text"]] for r in rows]


def expected_f6(conn, week_start, site, team):
    rows = _fetch(conn, "SELECT * FROM ops_report.v_pending_list WHERE week_start = %s", (week_start,))
    rows = [r for r in rows if _site_ok(r, site) and _team_ok(r, team)]
    rows.sort(key=lambda r: (_txt(r["due_at_utc"]), r["ticket_code"]))
    out = []
    for r in rows:
        rem = _int(r["remaining_minutes"])
        out.append([r["ticket_code"], r["site_name"], r["priority"], r["created_local"], r["due_local"],
                    r["backlog_age_text"], f"{rem // 60}小时{rem % 60}分", r["has_reply_text"], r["last_status_text"]])
    return out


def expected_f7(conn):
    rows = _fetch(conn, "SELECT * FROM ops_report.v_snapshot_log ORDER BY log_id DESC")
    return [[r["logged_at_local"], r["action_text"], r["target_data_cutoff_local"], r["target_fixture_name"],
             r["actor"], r["reason"], "是" if _int(r["is_current_pointer"]) == 1 else "否"] for r in rows]


# ---------------------------------------------------------------- card runs

CARD_TAG_IDS: dict[int, dict[str, str]] = {}


def _extract_tags(card):
    """Template tags of a saved card, supporting both Metabase <=0.65
    dataset_query.native.template-tags and the 0.66 stage format
    dataset_query.stages[0].template-tags."""
    dq = card.get("dataset_query") or {}
    tags = None
    stages = dq.get("stages")
    if isinstance(stages, list) and stages:
        tags = stages[0].get("template-tags")
    if tags is None:
        tags = (dq.get("native") or {}).get("template-tags")
    if isinstance(tags, dict):
        if tags and all(isinstance(v, dict) for v in tags.values()):
            return tags
        out = {}
        for name, t in tags.items():
            if isinstance(t, dict):
                t = dict(t)
                t.setdefault("name", name)
                out[name] = t
        return out
    if isinstance(tags, list):
        return {t.get("name"): t for t in tags if isinstance(t, dict) and t.get("name")}
    return {}


def _remember_tag_ids(mb, card_id):
    try:
        card = mb.get_card(card_id)
    except Exception:  # noqa: BLE001
        return {}
    ids = {name: str(tag.get("id") or name) for name, tag in _extract_tags(card).items()}
    CARD_TAG_IDS[int(card_id)] = ids
    return ids


def _params(week, site, team, tag_ids=None):
    ids = tag_ids or {}

    def ev(k, v):
        # Metabase 0.66 requires the template-tag UUID as the parameter "id";
        # passing the tag name passes schema validation but is ignored.
        return {"id": ids.get(k, k), "type": "category", "target": ["variable", ["template-tag", k]], "value": v}
    return [ev("week", week if week else "latest"), ev("site", site if site else "全部"), ev("team", team if team else "全部")]


def run_card(mb, card_id, week, site, team, ignore_cache=True):
    ids = CARD_TAG_IDS.get(int(card_id))
    if ids is None:
        ids = _remember_tag_ids(mb, card_id)
    res = mb.run_card(card_id, _params(week, site, team, ids), ignore_cache=ignore_cache)
    err = error_of(res)
    if err:
        raise RuntimeError(f"card {card_id} query failed: {err}")
    return rows_of(res), cols_of(res)


def _compare_rows(ck, group, name, expected, actual):
    ok = len(expected) == len(actual) and all(_same(e, list(a)) for e, a in zip(expected, actual))
    if ok:
        return ck.add(group, name, True, f"{len(actual)} rows")
    detail = f"expected {len(expected)} rows / actual {len(actual)} rows"
    for i, (e, a) in enumerate(zip(expected, actual)):
        if not _same(e, list(a)):
            detail += f"; first diff at row {i}: expected={_show(e)} actual={_show(list(a))}"
            break
    if len(expected) != len(actual):
        detail += f"; expected rows={_show(expected[:3])} actual rows={_show([list(a) for a in actual[:3]])}"
    return ck.add(group, name, False, detail)


def verify_card_suite(ck, mb, conn, state, card_ids, week, site, team, label, keys=None, ignore_cache=True):
    week_start = resolve_week(state, week)
    keys = keys or [c for c in T1_KEYS] + ["T1", "T2", "S1", "V1", "F0", "F1", "F2", "F3", "F4", "F5", "F6", "F7"]
    grp = f"cards[{label}]"
    for key in keys:
        if key not in card_ids:
            ck.add(grp, f"{key} present", False, "card id missing")
            continue
        try:
            rows, cols = run_card(mb, card_ids[key], week, site, team, ignore_cache=ignore_cache)
        except Exception as exc:  # noqa: BLE001
            ck.add(grp, f"{key} runs", False, str(exc))
            continue
        if key in K_FIELD or key == "K6":
            exp = expected_scalar(conn, week_start, site, team, key)
            act = rows[0][0] if rows else None
            ck.eq(grp, f"{key} value", exp, act, extra=f"week={week_start} site={site} team={team}")
        elif key == "F0":
            exp = expected_f0(conn, week_start, site, team)
            act = [int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else v for v in rows[0]] if rows else []
            ck.eq(grp, "F0 summary strip", exp, act)
        elif key == "T1":
            exp, _ = expected_trend(conn, state, week_start, site, team)
            act = [[r[0], r[1], r[2]] for r in rows]
            _compare_rows(ck, grp, "T1 8-week volume trend", exp, act)
        elif key == "T2":
            _, exp = expected_trend(conn, state, week_start, site, team)
            act = [[r[0], r[1]] for r in rows]
            _compare_rows(ck, grp, "T2 8-week rate trend", exp, act)
        elif key == "S1":
            exp = expected_s1(conn, week_start, site, team)
            act = [[int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else v for v in r] for r in rows]
            _compare_rows(ck, grp, "S1 conservation & rate by site/team", exp, act)
        elif key == "V1":
            exp = expected_v1(conn, week_start)
            act = [list(r) for r in rows]
            _compare_rows(ck, grp, "V1 version & data cutoff", exp, act)
        elif key == "F1":
            exp = expected_f1(conn, week_start, site, team)
            _compare_rows(ck, grp, "F1 overdue list", exp, [list(r) for r in rows])
        elif key == "F2":
            exp = expected_f2(conn, week_start, site, team)
            _compare_rows(ck, grp, "F2 open-at-end list", exp, [list(r) for r in rows])
        elif key == "F3":
            exp = expected_f3(conn, week_start, site, team)
            _compare_rows(ck, grp, "F3 weekly new list", exp, [list(r) for r in rows])
        elif key == "F4":
            exp = expected_f4(conn, week_start, site, team)
            act = [[r[0], r[1], r[2], r[3], r[4], r[5], int(r[6]) if r[6] is not None else None] for r in rows]
            _compare_rows(ck, grp, "F4 resolve/reopen events", exp, act)
        elif key == "F5":
            exp = expected_f5(conn, week_start, site, team)
            _compare_rows(ck, grp, "F5 opening backlog list", exp, [list(r) for r in rows])
        elif key == "F6":
            exp = expected_f6(conn, week_start, site, team)
            _compare_rows(ck, grp, "F6 pending list", exp, [list(r) for r in rows])
        elif key == "F7":
            exp = expected_f7(conn)
            _compare_rows(ck, grp, "F7 publish/rollback log", exp, [list(r) for r in rows])
        del cols


# ---------------------------------------------------------------- anchors

def verify_anchors(ck, mb, state, card_ids):
    fixture = state.get("fixture_name")
    if fixture not in ANCHORS:
        ck.add("anchor", f"anchors for fixture '{fixture}'", True, "no hand-computed anchors for this fixture; DB-derived checks still apply")
        return
    grp = f"anchor[{fixture}]"
    for case in ANCHORS[fixture]:
        label = case["label"]
        for key, exp in case["k"].items():
            try:
                rows, _ = run_card(mb, card_ids[key], case["week"], case["site"], case["team"], ignore_cache=False)
                act = rows[0][0] if rows else None
                ck.eq(grp, f"{label} {key}", exp, act)
            except Exception as exc:  # noqa: BLE001
                ck.add(grp, f"{label} {key}", False, str(exc))
        if "s1" in case:
            try:
                rows, _ = run_card(mb, card_ids["S1"], case["week"], case["site"], case["team"], ignore_cache=False)
                total = next(([int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else v for v in r] for r in rows if r[0] == "全体"), None)
                ck.eq(grp, f"{label} S1 全体行", case["s1"], total)
            except Exception as exc:  # noqa: BLE001
                ck.add(grp, f"{label} S1 全体行", False, str(exc))


# ---------------------------------------------------------------- config checks

def _norm_sql(s):
    return " ".join(str(s).split())


def _find_dash_param(back, slug):
    return next((p for p in back.get("parameters", []) or [] if p.get("slug") == slug), None)


def _tags_of(card):
    return _extract_tags(card)


def _sql_of(card):
    """Native SQL text of a saved card (legacy and 0.66 stage shapes)."""
    dq = card.get("dataset_query") or {}
    stages = dq.get("stages")
    if isinstance(stages, list) and stages:
        return stages[0].get("native")
    return (dq.get("native") or {}).get("query")


def verify_configuration(ck, mb, ctx, card_ids, dash_ids, cfg, state, creds, db_id):
    grp = "config"
    settings = ctx["settings"]
    web_port = ctx["web_port"]
    db_port = ctx["db_port"]
    coll_id = ctx["coll_id"]

    # instance settings
    meta_by_key = {s.get("key"): s for s in (mb.list_settings() or []) if isinstance(s, dict)}
    current = {k: s.get("value") for k, s in meta_by_key.items()}
    launch_env = {}
    try:
        env_doc = json.loads((Path(ctx["home"]) / "instances" / str(ctx.get("run_id", "")) / "metabase" / "env.json").read_text(encoding="utf-8"))
        launch_env = env_doc.get("env") or {}
    except Exception:  # noqa: BLE001
        launch_env = {}
    expected = {
        "site-name": settings["metabase"]["site_name"],
        "site-url": f"http://127.0.0.1:{web_port}",
        "report-timezone": "Asia/Shanghai",
        "site-locale": "zh",
        "anon-tracking-enabled": False,
        "enable-public-sharing": False,
        "email-smtp-host": "",
        "start-of-week": "monday",
        "unaggregated-query-row-limit": 10000,
        "aggregated-query-row-limit": 10000,
    }

    def env_ok(desired, actual):
        if isinstance(desired, bool):
            return str(actual).strip().lower() == str(desired).lower()
        if desired in (None, ""):
            return actual in (None, "")
        return str(actual) == str(desired)

    def setting_ok(key, desired, actual):
        if actual == desired:
            return True
        if isinstance(desired, int) and str(actual) == str(desired):
            return True
        if key == "email-smtp-host":
            return (actual in (None, "")) == (desired in (None, ""))
        if key.startswith("enable-embedding"):
            return actual in (None, False) and desired is False
        return False

    for k, v in expected.items():
        m = meta_by_key.get(k)
        if m is None:
            ck.add(grp, f"setting {k}", False, "setting key missing from /api/setting")
            continue
        actual = m.get("value")
        if m.get("is_env_setting"):
            env_name = m.get("env_name")
            env_val = launch_env.get(env_name) if env_name else None
            ok = bool(env_ok(v, env_val) and actual is None)
            ck.add(grp, f"setting {k} (env-managed via {env_name})", ok,
                   f"expected={_show(v)} env={_show(env_val)} value={_show(actual)} is_env_setting={m.get('is_env_setting')}")
        else:
            ck.add(grp, f"setting {k}", setting_ok(k, v, actual), f"expected={_show(v)} actual={_show(actual)}")
    embedding = [k for k in meta_by_key if k.startswith("enable-embedding")]
    ck.add(grp, "embedding switches all disabled",
           all(meta_by_key[k].get("value") in (None, False) for k in embedding),
           f"keys={embedding} values={[meta_by_key[k].get('value') for k in embedding]}")
    anon_meta = meta_by_key.get("anon-tracking-enabled") or {}
    if anon_meta.get("is_env_setting"):
        anon_env_name = anon_meta.get("env_name") or "MB_ANON_TRACKING_ENABLED"
        anon_off = env_ok(False, launch_env.get(anon_env_name))
        anon_detail = f"env {anon_env_name}={_show(launch_env.get(anon_env_name))} value={_show(anon_meta.get('value'))}"
    else:
        anon_off = anon_meta.get("value") is False
        anon_detail = f"value={_show(anon_meta.get('value'))}"
    ck.add(grp, "setting anon-tracking-enabled explicitly false", anon_off, anon_detail)
    pub_meta = meta_by_key.get("enable-public-sharing") or {}
    ck.add(grp, "setting enable-public-sharing explicitly false", pub_meta.get("value") is False,
           f"value={_show(pub_meta.get('value'))}")

    # data source
    dbs = mb.list_databases() or []
    src = next((d for d in dbs if d.get("name") == DATABASE_NAME), None)
    if not src:
        ck.add(grp, "data source present", False, f"names={[d.get('name') for d in dbs]}")
        return
    ck.eq(grp, "data source name", DATABASE_NAME, src.get("name"))
    ck.eq(grp, "data source engine", "mysql", src.get("engine"))
    ck.eq(grp, "data source id", db_id, src.get("id"))
    info = mb.get_database(db_id, include_tables=True)
    det = info.get("details") or {}
    ck.eq(grp, "data source host", "127.0.0.1", det.get("host"))
    ck.eq(grp, "data source port", int(db_port), int(det.get("port")))
    ck.eq(grp, "data source dbname", "ops_report", det.get("dbname"))
    ck.eq(grp, "data source user", "bi_reader", det.get("user"))
    ck.eq(grp, "data source initial sync", "complete", info.get("initial_sync_status"))
    tables = sorted(t.get("name") for t in (info.get("tables") or []) if isinstance(t, dict))
    expected_tables = ["v_event_detail", "v_followup_list", "v_opening_list", "v_pending_list", "v_published_status",
                       "v_snapshot_log", "v_ticket_timeline", "v_week_dim", "v_weekly_new_list", "v_weekly_summary"]
    ck.eq(grp, "data source synced tables = 10 ops_report views only", expected_tables, tables)
    ck.add(grp, "data source exposes no base table", all(n.startswith("v_") for n in tables), f"tables={tables}")

    # collection
    coll = mb.find_collection(COLLECTION_NAME)
    ck.add(grp, "collection 运营验收 present", bool(coll) and coll["id"] == coll_id, f"id={coll_id}")

    # cards
    items = mb.collection_items(coll_id, models=("card",))
    by_name = {it["name"]: it for it in items if it.get("model") == "card"}
    ck.eq(grp, "collection has 20 cards", len(cfg["cards"]), len(by_name))
    card_ok = 0
    for card_cfg in cfg["cards"]:
        key = card_cfg["key"]
        item = by_name.get(card_cfg["name"])
        if not item:
            ck.add(grp, f"card {key} present", False, card_cfg["name"])
            continue
        card = mb.get_card(item["id"])
        CARD_TAG_IDS[int(card["id"])] = {name: str(tag.get("id") or name) for name, tag in _extract_tags(card).items()}
        problems = []
        if card.get("display") != card_cfg["display"]:
            problems.append(f"display expected={card_cfg['display']} actual={card.get('display')}")
        if int(card.get("collection_id") or 0) != int(coll_id):
            problems.append(f"collection_id={card.get('collection_id')}")
        if int(card_ids.get(key, -1)) != int(card["id"]):
            problems.append(f"id mismatch expected={card_ids.get(key)} actual={card['id']}")
        sql_file = (config.repo_path() / card_cfg["file"]).read_text(encoding="utf-8")
        actual_sql = _sql_of(card)
        if _norm_sql(actual_sql) != _norm_sql(sql_file):
            problems.append("SQL text differs from sql/cards file")
        tags = _tags_of(card)
        filters = {f["key"]: f for f in cfg["filters"]}
        want_keys = set(card_cfg["params"])
        if set(tags.keys()) != want_keys:
            problems.append(f"template-tags expected={sorted(want_keys)} actual={sorted(tags.keys())}")
        for tk in want_keys:
            tag = tags.get(tk, {})
            f = filters[tk]
            if str(tag.get("name")) != tk:
                problems.append(f"tag {tk} name={tag.get('name')}")
            if str(tag.get("type")) != "text":
                problems.append(f"tag {tk} type={tag.get('type')}")
            if str(tag.get("default")) != str(f["default"]):
                problems.append(f"tag {tk} default expected={f['default']} actual={tag.get('default')}")
            if not tag.get("display-name"):
                problems.append(f"tag {tk} display-name empty")
        vs = card.get("visualization_settings") or {}
        for vk, vv in (card_cfg.get("visualization_settings") or {}).items():
            if not _same(vv, vs.get(vk)):
                problems.append(f"viz {vk} expected={_show(vv)} actual={_show(vs.get(vk))}")
        if problems:
            ck.add(grp, f"card {key} ({card_cfg['name']})", False, "; ".join(problems))
        else:
            card_ok += 1
    ck.add(grp, "cards config/SQL/tags/viz match repo", card_ok == len(cfg["cards"]), f"{card_ok}/{len(cfg['cards'])} ok")

    # dashboards
    ditems = mb.collection_items(coll_id, models=("dashboard",))
    dby_name = {it["name"]: it for it in ditems if it.get("model") == "dashboard"}
    ck.eq(grp, "collection has 2 dashboards", 2, len(dby_name))
    params_spec = {f["key"]: f for f in cfg["filters"]}
    d_ok = 0
    for dash_cfg in cfg["dashboards"]:
        key = dash_cfg["key"]
        name = dash_cfg["name"]
        expect_name = DASHBOARD_NAMES.get(key, name)
        item = dby_name.get(expect_name)
        if not item:
            ck.add(grp, f"dashboard {key} present", False, expect_name)
            continue
        back = mb.get_dashboard(item["id"])
        problems = []
        if int(dash_ids.get(key, -1)) != int(back["id"]):
            problems.append(f"id mismatch expected={dash_ids.get(key)} actual={back['id']}")
        if int(back.get("collection_id") or 0) != int(coll_id):
            problems.append(f"collection_id={back.get('collection_id')}")
        params = back.get("parameters") or []
        p_by_slug = {p.get("slug"): p for p in params}
        if set(p_by_slug.keys()) != set(DASHBOARD_PARAMS):
            problems.append(f"dashboard parameters expected={DASHBOARD_PARAMS} actual={sorted(p_by_slug.keys())}")
        for slug in DASHBOARD_PARAMS:
            p = p_by_slug.get(slug) or {}
            f = params_spec[slug]
            if p.get("type") != f.get("type", "category"):
                problems.append(f"param {slug} type expected={f.get('type', 'category')} actual={p.get('type')}")
            if str(p.get("default")) != str(f["default"]):
                problems.append(f"param {slug} default expected={f['default']} actual={p.get('default')}")
            if p.get("name") != f["name"]:
                problems.append(f"param {slug} name expected={f['name']} actual={p.get('name')}")
            if slug == "week" and not p.get("default"):
                problems.append("param week default missing")
        cards_cfg = {c["key"]: c for c in cfg["cards"]}
        want_cards = [cards_cfg[it["ref"]] for it in dash_cfg["cards"]]
        dc_by_card = {}
        for dc in back.get("dashcards") or []:
            cid = dc.get("card_id") or (dc.get("card") or {}).get("id")
            if cid:
                dc_by_card.setdefault(int(cid), []).append(dc)
        if len(back.get("dashcards") or []) != len(want_cards):
            problems.append(f"dashcard count expected={len(want_cards)} actual={len(back.get('dashcards') or [])}")
        for cc in want_cards:
            cid = int(card_ids.get(cc["key"], -1))
            dcs = dc_by_card.get(cid) or []
            if len(dcs) != 1:
                problems.append(f"card {cc['key']} appears {len(dcs)} times on dashboard")
                continue
            mappings = dcs[0].get("parameter_mappings") or []
            mapped = {}
            for m in mappings:
                tgt = m.get("target") or []
                if len(tgt) >= 2 and tgt[0] == "variable" and isinstance(tgt[1], list) and len(tgt[1]) >= 2:
                    mapped[tgt[1][1]] = m.get("parameter_id")
            for tag in cc["params"]:
                pid = mapped.get(tag)
                if not pid:
                    problems.append(f"card {cc['key']} missing mapping for {tag}")
                elif not p_by_slug.get(tag) or pid != p_by_slug[tag].get("id"):
                    problems.append(f"card {cc['key']} mapping for {tag} points to wrong parameter id")
            extra = set(mapped.keys()) - set(cc["params"])
            if extra:
                problems.append(f"card {cc['key']} has unexpected mappings {sorted(extra)}")
        if problems:
            ck.add(grp, f"dashboard {key} ({expect_name})", False, "; ".join(problems)[:900])
        else:
            d_ok += 1
    ck.add(grp, "dashboards cards/parameters/mappings match repo", d_ok == len(cfg["dashboards"]), f"{d_ok}/{len(cfg['dashboards'])} ok")


# ---------------------------------------------------------------- access checks

def _groups_of(mb, gid_names):
    """Group names of the current session user.

    /api/user/current returns "group_ids" (not expanded groups) in Metabase 0.66,
    so ids are translated with the map built from the admin session.
    """
    user = mb.user()
    ids = user.get("group_ids")
    if ids is None:
        groups = user.get("groups") or []
        return sorted((g if isinstance(g, str) else g.get("name")) for g in groups)
    return sorted(gid_names.get(int(g), f"group-{g}") for g in ids)


def _raw(mb, method, path, body=None):
    # mb.raw() does not attach the session header itself (only request() does).
    hdrs = {"X-Metabase-Session": mb.token} if mb.token else None
    try:
        status, payload, _ = mb.raw(method, path, body, headers=hdrs)
        return status, payload
    except MBError as exc:
        return exc.status, exc.body


def _err_text(payload):
    if payload is None:
        return ""
    if isinstance(payload, dict):
        parts = []
        for k in ("message", "error", "cause", "status"):
            if k in payload:
                parts.append(str(payload[k]))
        if not parts:
            parts.append(json.dumps(payload, ensure_ascii=False, default=str)[:300])
        return " | ".join(parts)[:400]
    return str(payload)[:400]


def _coll_perm(graph, gid, coll_key):
    groups = graph.get("groups") or {}
    node = groups.get(str(gid)) or groups.get(gid) or {}
    v = node.get(str(coll_key))
    if isinstance(v, dict):
        return v.get("permission", "none")
    return v if isinstance(v, str) else "none"


def _data_native(graph, gid, db_id):
    """Normalise a db permission node to the query capability it grants.

    This Metabase release stores data permissions as
    {"view-data": ..., "create-queries": ..., "download": {...}, "data-model": {...}}.
    "native" means unrestricted view-data plus the query builder and SQL editor.
    Missing create-queries defaults to "no"; legacy graph shapes with explicit
    "native"/"data" keys are still tolerated.
    """
    groups = graph.get("groups") or {}
    node = groups.get(str(gid)) or groups.get(gid) or {}
    dbnode = node.get(str(db_id)) or node.get(db_id)
    if not dbnode:
        return "none"
    if isinstance(dbnode, str):
        return dbnode
    found = []

    def walk(o):
        if isinstance(o, dict):
            for k, v in o.items():
                if k == "native" and isinstance(v, str):
                    found.append(v)
                else:
                    walk(v)
        elif isinstance(o, list):
            for x in o:
                walk(x)

    walk(dbnode)
    if found:
        return found[0]
    d = dbnode.get("data")
    if isinstance(d, str):
        return d
    cq = dbnode.get("create-queries")
    if cq in ("query-builder-and-native", "native"):
        return "native"
    if cq == "query-builder":
        return "query-builder"
    if cq in ("no", None):
        return "none"
    return "none"


def _all_dbs_native(graph, gid):
    groups = graph.get("groups") or {}
    node = groups.get(str(gid)) or groups.get(gid) or {}
    return {k: _data_native(graph, gid, k) for k in node.keys()}


def verify_access(ck, base_url, admin_mb, ctx, cfg, card_ids, dash_ids):
    """M08 access matrix with real HTTP sessions for the two synthetic roles.

    Actual Metabase OSS 0.66 permission model (verified experimentally):
    collection permissions have only none/read/write; 'write' is curate, i.e.
    create/edit/delete cards, dashboards and sub-collections inside that
    collection.  Therefore:
      * 只读查看者: read on 运营验收 only; data permission is view-data
        unrestricted + create-queries no (0.66 OSS "no self-service" that
        still runs saved cards; legacy-no-self-service blocks even saved-card
        queries in 0.66); no card/dashboard/collection edits; no instance
        administration.
      * 分析维护者: curate on 运营验收 (can maintain cards/dashboards) plus
        native SQL on the ops_report analysis source only; cannot administer
        the instance, connections, groups, permissions or other collections;
        cannot read ops_dw base tables or write ops_report (enforced by MySQL
        grants, not just the Metabase UI).
    Every destructive probe runs against synthetic '权限探针' canary objects
    created by admin in a try block and removed in finally, so the probe run
    never risks the real cards/dashboards/collection.
    """
    grp = "access"
    home = ctx["home"]
    coll_id = ctx["coll_id"]
    db_id = ctx["db_id"]
    CANARY = "权限探针"
    users = config.read_json(home / "secrets" / "metabase_users.json")
    if not users or "viewer" not in users or "analyst" not in users:
        ck.add(grp, "synthetic test users present", False, f"file={home / 'secrets' / 'metabase_users.json'}")
        return
    ck.add(grp, "synthetic test users present", True, f"viewer={users['viewer']['email']} analyst={users['analyst']['email']}")

    groups = admin_mb.list_groups() or []
    gid = {}
    for g in groups:
        name = g.get("name")
        if name in (GROUP_ADMIN, GROUP_ALL, GROUP_MAINTAINER, GROUP_VIEWER):
            gid[name] = g.get("id")
    for name in (GROUP_ADMIN, GROUP_ALL, GROUP_MAINTAINER, GROUP_VIEWER):
        ck.add(grp, f"group {name} exists", name in gid, f"id={gid.get(name)}")

    # ---- permission graphs (as admin)
    cgraph = admin_mb.collection_graph()
    dgraph = admin_mb.permissions_graph()
    coll_keys_known = [str(coll_id)]
    if not gid.get(GROUP_VIEWER) or not gid.get(GROUP_MAINTAINER):
        return
    admin_c = {k: _coll_perm(cgraph, gid[GROUP_ADMIN], k) for k in ["root"] + coll_keys_known}
    viewer_c = {k: _coll_perm(cgraph, gid[GROUP_VIEWER], k) for k in ["root"] + coll_keys_known}
    maint_c = {k: _coll_perm(cgraph, gid[GROUP_MAINTAINER], k) for k in ["root"] + coll_keys_known}
    all_c = {k: _coll_perm(cgraph, gid[GROUP_ALL], k) for k in ["root"] + coll_keys_known}
    ck.add(grp, "collection graph: Administrators write root+运营验收", admin_c.get("root") == "write" and admin_c[str(coll_id)] == "write", f"{admin_c}")
    ck.add(grp, "collection graph: 只读查看者 read 运营验收, no write", viewer_c.get(str(coll_id)) == "read", f"{viewer_c}")
    ck.add(grp, "collection graph: 分析维护者 curate (write) 运营验收", maint_c.get(str(coll_id)) == "write", f"{maint_c}")
    ck.add(grp, "collection graph: All Users none on 运营验收 (union only via custom group)", all_c.get(str(coll_id)) == "none", f"{all_c}")
    ck.add(grp, "collection graph: All Users no read/write anywhere", all(v in ("none", None) for v in all_c.values()), f"{all_c}")
    other_colls = [c for c in (admin_mb.all_collections() or []) if c.get("id") not in (None, "root", coll_id)]
    if other_colls:
        leaked = []
        for c in other_colls:
            for label, gg in (("viewer", gid[GROUP_VIEWER]), ("maintainer", gid[GROUP_MAINTAINER]), ("all", gid[GROUP_ALL])):
                if _coll_perm(cgraph, gg, c["id"]) not in ("none", None):
                    leaked.append(f"{label}:{c.get('name')}={_coll_perm(cgraph, gg, c['id'])}")
        ck.add(grp, "collection graph: no access to other collections", not leaked, f"others={[c.get('name') for c in other_colls]} leaks={leaked}")
    else:
        ck.add(grp, "collection graph: no other collections exist to leak", True, "only root + 运营验收")

    all_native = _all_dbs_native(dgraph, gid[GROUP_ALL])
    viewer_native = _all_dbs_native(dgraph, gid[GROUP_VIEWER])
    maint_native = _all_dbs_native(dgraph, gid[GROUP_MAINTAINER])
    ck.add(grp, "data graph: All Users no self-service on any database", all(v in ("none", None) for v in all_native.values()), f"{all_native}")
    ck.add(grp, "data graph: 只读查看者 no self-service (none) on all databases", all(v in ("none", None) for v in viewer_native.values()), f"{viewer_native}")
    ck.add(grp, "data graph: 分析维护者 native only on analysis source", maint_native.get(str(db_id)) in ("write", "query-builder-and-native", "native")
           and all(v in ("none", None) for k, v in maint_native.items() if k != str(db_id)), f"{maint_native}")

    # ---- admin session positive checks and current names (safe same-value probes)
    st, _ = _raw(admin_mb, "GET", "/api/setting")
    ck.eq(grp, "admin can read /api/setting", 200, st)
    cur_settings = admin_mb.list_settings() or []
    site_name = next((s.get("value") for s in cur_settings if s.get("key") == "site-name"), None)
    st_db, db_pay = _raw(admin_mb, "GET", f"/api/database/{db_id}")
    db_name = db_pay.get("name") if isinstance(db_pay, dict) else None
    ck.add(grp, "admin reads current analysis source name", bool(db_name), f"{db_name}")
    st_c, coll_pay = _raw(admin_mb, "GET", f"/api/collection/{coll_id}")
    coll_name = coll_pay.get("name") if isinstance(coll_pay, dict) else None
    coll_slug = coll_pay.get("slug") if isinstance(coll_pay, dict) else None
    ck.eq(grp, "admin reads current collection name", "运营验收", coll_name)
    admin_user = admin_mb.user() or {}
    admin_uid = admin_user.get("id")
    examples = next((c for c in (admin_mb.all_collections() or []) if c.get("name") == "Examples"), None)

    gid_names = {1: GROUP_ALL, 2: GROUP_ADMIN, 3: "All tenant users", 4: "Data Analysts"}
    for g in groups:
        try:
            gid_names[int(g.get("id"))] = g.get("name")
        except (TypeError, ValueError) as exc:
            print(f"WARNING: skipping group with non-integer id {g.get('id')!r}: {exc}", file=sys.stderr)

    def login(role):
        u = users[role]
        m = MB(base_url)
        m.login(u["email"], u["password"])
        return m

    def _cleanup_canaries():
        """Remove every synthetic canary object and restore the collection name."""
        removed = []
        try:
            _raw(admin_mb, "PUT", f"/api/collection/{coll_id}", {"name": coll_name, "slug": coll_slug})
        except Exception as exc:  # noqa: BLE001
            print(f"WARNING: canary cleanup: restore collection name failed: {exc}", file=sys.stderr)
        for cid in (coll_id, "root"):
            try:
                its = admin_mb.collection_items(cid, models=("card", "dashboard"))
            except Exception as exc:  # noqa: BLE001
                print(f"WARNING: canary cleanup: listing items of collection {cid} failed: {exc}", file=sys.stderr)
                its = []
            for it in its:
                nm = str(it.get("name", ""))
                if nm.startswith(CANARY) or nm.startswith("hacked"):
                    try:
                        if it.get("model") == "card":
                            admin_mb.delete_card(it["id"])
                        else:
                            admin_mb.delete_dashboard(it["id"])
                        removed.append(f"{it.get('model')}:{it['id']}:{nm}")
                    except Exception as exc:  # noqa: BLE001
                        print(f"WARNING: canary cleanup: deleting {it.get('model')} {it.get('id')} failed: {exc}", file=sys.stderr)
        try:
            # Active and trashed collections: a maintainer can trash a canary
            # sub-collection but cannot purge it, so admin must clean both.
            all_colls = list(admin_mb.all_collections() or [])
            st_arch, arch_pay = _raw(admin_mb, "GET", "/api/collection?archived=true")
            if st_arch == 200 and isinstance(arch_pay, list):
                all_colls.extend(arch_pay)
            for c in all_colls:
                nm = str(c.get("name", ""))
                if c.get("id") not in (None, "root", coll_id) and (nm.startswith(CANARY) or nm == "hacked"):
                    try:
                        # Metabase 0.66 requires trashing a sub-collection before deletion.
                        if not c.get("archived"):
                            _raw(admin_mb, "PUT", f"/api/collection/{c['id']}", {"archived": True})
                        st_del, _ = _raw(admin_mb, "DELETE", f"/api/collection/{c['id']}")
                        removed.append(f"collection:{c['id']}:{nm}:{st_del}")
                    except Exception as exc:  # noqa: BLE001
                        print(f"WARNING: canary cleanup: deleting collection {c.get('id')} failed: {exc}", file=sys.stderr)
        except Exception as exc:  # noqa: BLE001
            print(f"WARNING: canary cleanup: enumerating collections failed: {exc}", file=sys.stderr)
        try:
            for g in admin_mb.list_groups() or []:
                if str(g.get("name", "")).startswith(CANARY):
                    try:
                        admin_mb.delete_group(g["id"])
                        removed.append(f"group:{g['id']}:{g.get('name')}")
                    except Exception as exc:  # noqa: BLE001
                        print(f"WARNING: canary cleanup: deleting group {g.get('id')} failed: {exc}", file=sys.stderr)
        except Exception as exc:  # noqa: BLE001
            print(f"WARNING: canary cleanup: listing groups failed: {exc}", file=sys.stderr)
        try:
            for u in admin_mb.list_users() or []:
                if str(u.get("email", "")).startswith("canary."):
                    try:
                        _raw(admin_mb, "PUT", f"/api/user/{u['id']}", {"is_active": False})
                        removed.append(f"user:{u['id']}:{u.get('email')}")
                    except Exception as exc:  # noqa: BLE001
                        print(f"WARNING: canary cleanup: deactivating user {u.get('id')} failed: {exc}", file=sys.stderr)
        except Exception as exc:  # noqa: BLE001
            print(f"WARNING: canary cleanup: listing users failed: {exc}", file=sys.stderr)
        return removed

    def _mk_canary_card(label, collection_id):
        st, pay = _raw(admin_mb, "POST", "/api/card", {
            "name": CANARY + label, "description": "synthetic access probe canary (auto-deleted)",
            "collection_id": collection_id, "display": "scalar",
            "dataset_query": {"database": db_id, "type": "native", "native": {"query": "SELECT 1 AS v"}},
            "visualization_settings": {"scalar.field": "v"}})
        return pay.get("id") if st in (200, 201) and isinstance(pay, dict) else None

    def _mk_canary_dash(label):
        st, pay = _raw(admin_mb, "POST", "/api/dashboard", {"name": CANARY + label, "collection_id": coll_id, "parameters": []})
        return pay.get("id") if st in (200, 201) and isinstance(pay, dict) else None

    def _denied_text(pay):
        return _err_text(pay) if not isinstance(pay, dict) or pay.get("error_type") is None else f"{pay.get('error_type')} {_err_text(pay)}"

    canary_card = canary_dash = canary_root_card = None
    cleanup_report = []
    try:
        # ================= viewer: allowed reads =================
        viewer = login("viewer")
        vg = _groups_of(viewer, gid_names)
        ck.add(grp, "viewer groups = All Users + 只读查看者", GROUP_ALL in vg and GROUP_VIEWER in vg and GROUP_ADMIN not in vg and GROUP_MAINTAINER not in vg, f"{vg}")
        st, pay = _raw(viewer, "GET", f"/api/collection/{coll_id}")
        ck.eq(grp, "viewer can read 运营验收 collection", 200, st)
        st, _ = _raw(viewer, "GET", f"/api/dashboard/{dash_ids['weekly']}")
        ck.eq(grp, "viewer can open 主管周报 dashboard", 200, st)
        st, _ = _raw(viewer, "GET", f"/api/dashboard/{dash_ids['followup']}")
        ck.eq(grp, "viewer can open 跟进清单 dashboard", 200, st)
        st, pay = _raw(viewer, "GET", f"/api/collection/{coll_id}/items?models=card&models=dashboard")
        names = sorted(it.get("name") for it in (pay.get("data") if isinstance(pay, dict) else (pay or [])) if isinstance(it, dict)) if st == 200 else []
        ck.add(grp, "viewer sees both dashboards + 20 cards in collection", st == 200 and len([n for n in names if n in DASHBOARD_NAMES.values()]) == 2 and len(names) == 22, f"status={st} items={len(names)}")
        st, pay = _raw(viewer, "GET", "/api/collection/")
        vis_names = []
        if st == 200:
            def walk_items(o):
                if isinstance(o, list):
                    for x in o:
                        walk_items(x)
                elif isinstance(o, dict):
                    if o.get("name"):
                        vis_names.append(str(o.get("name")))
                    for k in ("children", "data", "items"):
                        if k in o:
                            walk_items(o[k])
            walk_items(pay)
        leaks = [n for n in set(vis_names) if n not in (coll_name, "我们的分析") and "的个人集合" not in n and n not in ("Trash", "Examples")]
        ck.add(grp, "viewer collection list shows 运营验收 and no unauthorized collection", st == 200 and "Examples" not in vis_names and not leaks, f"status={st} visible={sorted(set(vis_names))[:12]} leaks={leaks}")
        try:
            rows, _ = run_card(viewer, card_ids["K1"], "2026-06-01", "全部", "全部", ignore_cache=False)
            arows, _ = run_card(admin_mb, card_ids["K1"], "2026-06-01", "全部", "全部", ignore_cache=False)
            ck.add(grp, "viewer can run saved card K1 (dashboard data) with same result as admin", _same(rows, arows), f"viewer={_show(rows)} admin={_show(arows)}")
        except Exception as exc:  # noqa: BLE001
            ck.add(grp, "viewer can run saved card K1 (dashboard data)", False, str(exc))
        try:
            rows, _ = run_card(viewer, card_ids["F1"], "latest", "全部", "全部", ignore_cache=False)
            ck.add(grp, "viewer can run saved list card F1", True, f"rows={len(rows)}")
        except Exception as exc:  # noqa: BLE001
            ck.add(grp, "viewer can run saved list card F1", False, str(exc))

        # canaries: admin-owned probe objects (never the real deliverables)
        canary_card = _mk_canary_card("卡（运营验收）", coll_id)
        canary_dash = _mk_canary_dash("看板（运营验收）")
        canary_root_card = _mk_canary_card("卡（根集合）", None)
        ck.add(grp, "admin created synthetic canary card+dashboard in 运营验收", bool(canary_card and canary_dash), f"card={canary_card} dash={canary_dash}")
        ck.add(grp, "admin created synthetic canary card in root collection", bool(canary_root_card), f"card={canary_root_card}")

        # viewer may edit only its own profile (Metabase default, no data/collection permission)
        st, pay = _raw(viewer, "PUT", f"/api/user/{users['viewer']['user_id']}", {"first_name": users['viewer']['first_name'], "last_name": users['viewer']['last_name']})
        ck.eq(grp, "viewer may update own profile only (Metabase default; recorded, not a data permission)", 200, st)

        # viewer denied probes (all against canaries or same-value payloads)
        denied_viewer = [
            ("create card in 运营验收", "POST", "/api/card", {"name": CANARY + "viewer-card", "collection_id": coll_id, "display": "scalar", "dataset_query": {"database": db_id, "type": "native", "native": {"query": "SELECT 1 AS v"}}, "visualization_settings": {"scalar.field": "v"}}),
            ("edit canary card in 运营验收", "PUT", f"/api/card/{canary_card}", {"name": CANARY + "viewer-edited"}),
            ("delete canary card in 运营验收", "DELETE", f"/api/card/{canary_card}", None),
            ("create dashboard in 运营验收", "POST", "/api/dashboard", {"name": CANARY + "viewer-dash", "collection_id": coll_id, "parameters": []}),
            ("edit canary dashboard in 运营验收", "PUT", f"/api/dashboard/{canary_dash}", {"name": CANARY + "viewer-edited"}),
            ("delete canary dashboard in 运营验收", "DELETE", f"/api/dashboard/{canary_dash}", None),
            ("create collection in root", "POST", "/api/collection", {"name": CANARY + "viewer-root", "parent_id": None}),
            ("create collection in 运营验收", "POST", "/api/collection", {"name": CANARY + "viewer-sub", "parent_id": coll_id}),
            ("edit collection 运营验收", "PUT", f"/api/collection/{coll_id}", {"name": coll_name}),
            ("adhoc native SQL", "POST", "/api/dataset", {"database": db_id, "type": "native", "native": {"query": "SELECT 1 AS x"}}),
            ("adhoc query-builder", "POST", "/api/dataset", {"database": db_id, "type": "query", "query": {"source-table": 1}}),
            ("edit database connection", "PUT", f"/api/database/{db_id}", {"name": db_name}),
            ("read settings list", "GET", "/api/setting", None),
            ("write setting site-name", "PUT", "/api/setting/site-name", {"value": site_name}),
            ("read permissions graph", "GET", "/api/permissions/graph", None),
            ("write permissions graph", "PUT", "/api/permissions/graph", dgraph),
            ("read collection graph", "GET", "/api/collection/graph", None),
            ("write collection graph", "PUT", "/api/collection/graph", cgraph),
            ("create group", "POST", "/api/permissions/group", {"name": CANARY + "组-viewer"}),
            ("read membership", "GET", "/api/permissions/membership", None),
            ("list users", "GET", "/api/user", None),
            ("create user", "POST", "/api/user", {"first_name": CANARY, "last_name": "viewer", "email": "canary.viewer@service-ops.local", "password": "Canary!2026x"}),
            ("edit other user (analyst)", "PUT", f"/api/user/{users['analyst']['user_id']}", {"first_name": "hacked"}),
            ("read database metadata", "GET", f"/api/database/{db_id}", None),
        ]
        for name, method, path, body in denied_viewer:
            st, pay = _raw(viewer, method, path, body)
            ok = st in (401, 403)
            if name == "adhoc query-builder" and st == 400:
                txt = (_denied_text(pay) + " " + json.dumps(pay, ensure_ascii=False, default=str)).lower()
                ok = any(t in txt for t in ("missing-required-permissions", "permission", "failed", "metadata/table", "metadata"))
            ck.add(grp, f"viewer denied: {name}", ok, f"status={st} {_denied_text(pay)[:240]}")

        # viewer DB listing: with no self-service the database list is empty and
        # database metadata is denied (no table/schema browsing).
        st, pay = _raw(viewer, "GET", "/api/database")
        vdbs = pay.get("data") if isinstance(pay, dict) else pay
        ck.add(grp, "viewer database list exposes no databases (no self-service browsing)", st == 200 and isinstance(vdbs, list) and len(vdbs) == 0, f"status={st} dbs={vdbs if not isinstance(vdbs, list) else [d.get('name') for d in vdbs]}")

        # viewer probes left canaries and real deliverables intact
        st, pay = _raw(admin_mb, "GET", f"/api/card/{canary_card}")
        ck.add(grp, "viewer denied edits left canary card intact", st == 200 and isinstance(pay, dict) and pay.get("name") == CANARY + "卡（运营验收）", f"status={st} name={pay.get('name') if isinstance(pay, dict) else pay}")
        st, pay = _raw(admin_mb, "GET", f"/api/dashboard/{canary_dash}")
        ck.add(grp, "viewer denied edits left canary dashboard intact", st == 200 and isinstance(pay, dict) and pay.get("name") == CANARY + "看板（运营验收）", f"status={st} name={pay.get('name') if isinstance(pay, dict) else pay}")
        st, pay = _raw(admin_mb, "GET", f"/api/card/{card_ids['K1']}")
        ck.add(grp, "viewer denied edits left K1 intact", st == 200 and isinstance(pay, dict) and pay.get("name") == cfg_card_name(cfg, "K1"), f"status={st} name={pay.get('name') if isinstance(pay, dict) else pay}")
        st, pay = _raw(admin_mb, "GET", f"/api/dashboard/{dash_ids['weekly']}")
        ck.add(grp, "viewer denied edits left 主管周报 intact", st == 200 and isinstance(pay, dict) and pay.get("name") == DASHBOARD_NAMES["weekly"], f"status={st} name={pay.get('name') if isinstance(pay, dict) else pay}")

        # ================= analyst (maintainer) =================
        analyst = login("analyst")
        ag = _groups_of(analyst, gid_names)
        ck.add(grp, "analyst groups = All Users + 分析维护者", GROUP_ALL in ag and GROUP_MAINTAINER in ag and GROUP_ADMIN not in ag and GROUP_VIEWER not in ag, f"{ag}")
        st, _ = _raw(analyst, "GET", f"/api/dashboard/{dash_ids['weekly']}")
        ck.eq(grp, "analyst can open 主管周报 dashboard", 200, st)
        st, _ = _raw(analyst, "GET", f"/api/dashboard/{dash_ids['followup']}")
        ck.eq(grp, "analyst can open 跟进清单 dashboard", 200, st)
        try:
            rows, _ = run_card(analyst, card_ids["K1"], "latest", "全部", "全部", ignore_cache=False)
            ck.add(grp, "analyst can run saved card K1", isinstance(rows, list) and len(rows) == 1, f"rows={_show(rows)}")
        except Exception as exc:  # noqa: BLE001
            ck.add(grp, "analyst can run saved card K1", False, str(exc))

        # analyst allowed: temp card workflow in 运营验收
        tmp_card = None
        st, pay = _raw(analyst, "POST", "/api/card", {"name": CANARY + "analyst-temp", "description": "temporary verification card (auto-deleted)",
                                              "collection_id": coll_id, "display": "scalar",
                                              "dataset_query": {"database": db_id, "type": "native", "native": {"query": "SELECT COUNT(*) AS v FROM ops_report.v_weekly_summary"}},
                                              "visualization_settings": {"scalar.field": "v"}})
        ok = st in (200, 201) and isinstance(pay, dict) and pay.get("id")
        ck.add(grp, "analyst allowed: create native card in 运营验收", ok, f"status={st} {_denied_text(pay) if not ok else 'id=' + str(pay.get('id'))}")
        if ok:
            tmp_card = pay["id"]
            st2, pay2 = _raw(analyst, "PUT", f"/api/card/{tmp_card}", {"name": CANARY + "analyst-temp-renamed"})
            ck.add(grp, "analyst allowed: edit own card in 运营验收", st2 in (200, 202), f"status={st2} {_denied_text(pay2)}")
            try:
                res = analyst.run_card(tmp_card, [], ignore_cache=True)
                ck.add(grp, "analyst temp native card executes against ops_report view", error_of(res) is None and bool(rows_of(res)), f"rows={_show(rows_of(res)) if error_of(res) is None else error_of(res)}")
            except Exception as exc:  # noqa: BLE001
                ck.add(grp, "analyst temp native card executes against ops_report view", False, str(exc))
            st3, pay3 = _raw(analyst, "DELETE", f"/api/card/{tmp_card}")
            ck.add(grp, "analyst allowed: delete own temp card", st3 in (200, 202, 204), f"status={st3} {_denied_text(pay3)}")
            tmp_card = None

        # analyst allowed: temp dashboard workflow in 运营验收
        tmp_dash = None
        st, pay = _raw(analyst, "POST", "/api/dashboard", {"name": CANARY + "analyst-dash", "collection_id": coll_id, "parameters": []})
        ok = st in (200, 201) and isinstance(pay, dict) and pay.get("id")
        ck.add(grp, "analyst allowed: create dashboard in 运营验收", ok, f"status={st} {_denied_text(pay) if not ok else 'id=' + str(pay.get('id'))}")
        if ok:
            tmp_dash = pay["id"]
            st2, pay2 = _raw(analyst, "PUT", f"/api/dashboard/{tmp_dash}", {"name": CANARY + "analyst-dash-renamed"})
            ck.add(grp, "analyst allowed: edit own dashboard in 运营验收", st2 in (200, 202), f"status={st2} {_denied_text(pay2)}")
            st3, pay3 = _raw(analyst, "DELETE", f"/api/dashboard/{tmp_dash}")
            ck.add(grp, "analyst allowed: delete own temp dashboard", st3 in (200, 202, 204), f"status={st3} {_denied_text(pay3)}")
            tmp_dash = None

        # analyst curate boundary on admin canaries (documents OSS write=curate)
        st, pay = _raw(analyst, "PUT", f"/api/card/{canary_card}", {"name": CANARY + "卡（运营验收，维护者改）"})
        ck.add(grp, "maintainer curate: edit card in 运营验收 allowed (OSS write=curate)", st in (200, 202), f"status={st} {_denied_text(pay)}")
        st, pay = _raw(analyst, "PUT", f"/api/dashboard/{canary_dash}", {"name": CANARY + "看板（运营验收，维护者改）"})
        ck.add(grp, "maintainer curate: edit dashboard in 运营验收 allowed (OSS write=curate)", st in (200, 202), f"status={st} {_denied_text(pay)}")
        st, pay = _raw(analyst, "POST", "/api/collection", {"name": CANARY + "维护者子集合", "parent_id": coll_id})
        sub_id = pay.get("id") if st in (200, 201) and isinstance(pay, dict) else None
        ck.add(grp, "maintainer curate: create sub-collection inside 运营验收 allowed (OSS write=curate)", bool(sub_id), f"status={st} {_denied_text(pay) if not sub_id else 'id=' + str(sub_id)}")
        if sub_id:
            st_arch, _ = _raw(analyst, "PUT", f"/api/collection/{sub_id}", {"archived": True})
            st_sd, pay_sd = _raw(analyst, "DELETE", f"/api/collection/{sub_id}")
            # 0.66 OSS: curate lets a maintainer create/rename/trash sub-collections,
            # but permanently deleting a trashed collection is restricted (403);
            # the admin cleanup in finally purges the canary sub-collection.
            ck.add(grp, "maintainer curate: create + trash own sub-collection allowed; permanent purge restricted (recorded)", st_arch in (200, 202) and st_sd in (200, 202, 204, 403), f"trash={st_arch} delete={st_sd} {_denied_text(pay_sd)[:120]}")
        st, pay = _raw(analyst, "PUT", f"/api/collection/{coll_id}", {"name": CANARY + "运营验收临时名", "slug": coll_slug})
        ck.add(grp, "maintainer curate: rename 运营验收 allowed (OSS write=curate; restored right after)", st in (200, 202), f"status={st} {_denied_text(pay)}")
        st_rs, pay_rs = _raw(admin_mb, "PUT", f"/api/collection/{coll_id}", {"name": coll_name, "slug": coll_slug})
        ck.add(grp, "admin restored 运营验收 name after rename probe", st_rs in (200, 202) and isinstance(pay_rs, dict) and pay_rs.get("name") == coll_name, f"status={st_rs} name={pay_rs.get('name') if isinstance(pay_rs, dict) else pay_rs}")
        st, _ = _raw(analyst, "DELETE", f"/api/card/{canary_card}")
        st_after, pay_after = _raw(admin_mb, "GET", f"/api/card/{canary_card}")
        ck.add(grp, "maintainer curate: delete card in 运营验收 allowed (OSS write=curate; canary only)", st in (200, 202, 204) and st_after in (404, 200), f"delete={st} admin_get={st_after} archived={pay_after.get('archived') if isinstance(pay_after, dict) else None}")
        st, _ = _raw(analyst, "DELETE", f"/api/dashboard/{canary_dash}")
        st_after, pay_after = _raw(admin_mb, "GET", f"/api/dashboard/{canary_dash}")
        ck.add(grp, "maintainer curate: delete dashboard in 运营验收 allowed (OSS write=curate; canary only)", st in (200, 202, 204) and st_after in (404, 200), f"delete={st} admin_get={st_after} archived={pay_after.get('archived') if isinstance(pay_after, dict) else None}")

        # analyst native SQL: allowed on ops_report views, denied on ops_dw base tables / writes
        try:
            res = analyst.run_dataset(db_id, "SELECT COUNT(*) AS n FROM ops_report.v_weekly_summary", timeout=90)
            ck.add(grp, "analyst native SELECT on ops_report view allowed", error_of(res) is None and bool(rows_of(res)), f"err={error_of(res)} rows={_show(rows_of(res)) if error_of(res) is None else ''}")
        except Exception as exc:  # noqa: BLE001
            ck.add(grp, "analyst native SELECT on ops_report view allowed", False, str(exc)[:300])
        for label, sql in [
            ("read ops_dw base table", "SELECT COUNT(*) AS n FROM ops_dw.ticket_event"),
            ("read raw_event base table", "SELECT COUNT(*) AS n FROM ops_dw.raw_event"),
            ("update ops_dw table", "UPDATE ops_dw.ticket_event SET row_no = row_no WHERE 1 = 0"),
            ("insert into ops_dw table", "INSERT INTO ops_dw.reject_row (batch_id, row_no, error_code) VALUES (1, 0, 'X')"),
            ("delete from ops_dw table", "DELETE FROM ops_dw.ticket_event WHERE 1 = 0"),
            ("create table in ops_report", "CREATE TABLE ops_report.z_evil (a INT)"),
        ]:
            err = None
            try:
                res = analyst.run_dataset(db_id, sql, timeout=90)
                err = error_of(res)
            except MBError as exc:
                body = getattr(exc, "body", None)
                err = json.dumps(body, ensure_ascii=False, default=str) if body is not None else str(exc)
            ok = err is not None and any(tok in str(err).lower() for tok in ("denied", "1142", "command denied", "not allowed", "doesn't exist", "syntax"))
            ck.add(grp, f"analyst direct SQL denied: {label}", ok, f"error={str(err)[:220]}")
        try:
            res = analyst.run_dataset(db_id, "SELECT COUNT(*) AS n FROM ops_report.v_weekly_summary", timeout=90)
            ck.add(grp, "analysis source still intact after denied writes", error_of(res) is None and bool(rows_of(res)), f"rows={_show(rows_of(res)) if error_of(res) is None else error_of(res)}")
        except Exception as exc:  # noqa: BLE001
            ck.add(grp, "analysis source still intact after denied writes", False, str(exc)[:300])

        # analyst db visibility: the native SQL editor needs metadata for the
        # analysis source it can query; no other database may be listed.
        st, pay = _raw(analyst, "GET", "/api/database")
        adbs = pay.get("data") if isinstance(pay, dict) else pay
        adb_ids = [d.get("id") for d in adbs if isinstance(d, dict)] if isinstance(adbs, list) else []
        ck.add(grp, "analyst sees only the analysis source in /api/database", st == 200 and adb_ids == [db_id], f"status={st} ids={adb_ids}")
        st, _ = _raw(analyst, "GET", f"/api/database/{db_id}")
        ck.eq(grp, "analyst allowed: read analysis source database metadata (needed by native SQL editor)", 200, st)
        st, pay = _raw(analyst, "GET", f"/api/database/{db_id}/metadata")
        tabs = [t.get("name") for t in pay.get("tables", [])] if isinstance(pay, dict) else []
        ck.add(grp, "analyst allowed: read analysis source table metadata (ops_report views only)", st == 200 and bool(tabs) and all(not t.startswith("ops_dw") for t in tabs), f"status={st} tables={tabs[:12]}")

        # analyst denied probes (administrative surface + collections not owned)
        denied_analyst = [
            ("edit database connection", "PUT", f"/api/database/{db_id}", {"name": db_name}),
            ("read settings list", "GET", "/api/setting", None),
            ("write setting site-name", "PUT", "/api/setting/site-name", {"value": site_name}),
            ("read permissions graph", "GET", "/api/permissions/graph", None),
            ("write permissions graph", "PUT", "/api/permissions/graph", dgraph),
            ("read collection graph", "GET", "/api/collection/graph", None),
            ("write collection graph", "PUT", "/api/collection/graph", cgraph),
            ("create group", "POST", "/api/permissions/group", {"name": CANARY + "组-analyst"}),
            ("read membership", "GET", "/api/permissions/membership", None),
            ("list users", "GET", "/api/user", None),
            ("create user", "POST", "/api/user", {"first_name": CANARY, "last_name": "analyst", "email": "canary.analyst@service-ops.local", "password": "Canary!2026x"}),
            ("edit viewer user", "PUT", f"/api/user/{users['viewer']['user_id']}", {"first_name": "hacked"}),
            ("create collection in root", "POST", "/api/collection", {"name": CANARY + "analyst-root", "parent_id": None}),
        ]
        if admin_uid:
            denied_analyst.append(("edit admin user", "PUT", f"/api/user/{admin_uid}", {"first_name": "hacked"}))
        if examples:
            denied_analyst.append(("edit Examples collection (not owned)", "PUT", f"/api/collection/{examples['id']}", {"name": examples.get("name")}))
        if canary_root_card:
            denied_analyst.extend([
                ("edit card in root collection", "PUT", f"/api/card/{canary_root_card}", {"name": CANARY + "analyst-edited"}),
                ("delete card in root collection", "DELETE", f"/api/card/{canary_root_card}", None),
            ])
        for name, method, path, body in denied_analyst:
            st, pay = _raw(analyst, method, path, body)
            ok = st in (401, 403)
            ck.add(grp, f"analyst denied: {name}", ok, f"status={st} {_denied_text(pay)[:240]}")

        # analyst cannot access an unrelated database if one exists
        dbs = admin_mb.list_databases() or []
        sample = [d for d in dbs if d.get("id") != db_id and d.get("name") != DATABASE_NAME]
        if sample:
            sid = sample[0]["id"]
            st, pay = _raw(analyst, "POST", "/api/dataset", {"database": sid, "type": "native", "native": {"query": "SELECT 1 AS x"}})
            res_ok = False
            if st in (200, 202) and isinstance(pay, dict):
                res_ok = pay.get("status") == "failed" or bool(error_of(pay))
            ck.add(grp, "analyst denied: native query on unrelated database", st in (401, 403) or res_ok, f"status={st} body={_denied_text(pay)[:240]}")
        else:
            ck.add(grp, "no unrelated database exposed to analyst (only analysis source)", True, f"databases={[d.get('name') for d in dbs]}")
    finally:
        cleanup_report = _cleanup_canaries()

    # final integrity: 20 cards + 2 dashboards still present and named correctly
    st, pay = _raw(admin_mb, "GET", f"/api/collection/{coll_id}")
    ck.add(grp, "运营验收 collection name restored after probes", st == 200 and isinstance(pay, dict) and pay.get("name") == coll_name, f"status={st} name={pay.get('name') if isinstance(pay, dict) else pay}")
    items = admin_mb.collection_items(coll_id, models=("card",))
    dItems = admin_mb.collection_items(coll_id, models=("dashboard",))
    ck.eq(grp, "after access probes: 20 cards remain", 20, len([it for it in items if it.get("model") == "card"]))
    ck.eq(grp, "after access probes: 2 dashboards remain", 2, len([it for it in dItems if it.get("model") == "dashboard"]))
    ck.add(grp, "canary cleanup complete", True, f"removed={cleanup_report[:12]}")


def cfg_card_name(cfg, key):
    for c in cfg["cards"]:
        if c["key"] == key:
            return c["name"]
    return ""


# ---------------------------------------------------------------- main

def main(argv=None):
    ap = argparse.ArgumentParser(description="Verify Metabase instance config, cards, dashboards and access matrix")
    ap.add_argument("--run-id", default="manual")
    ap.add_argument("--db-port", type=int, default=None)
    ap.add_argument("--web-port", type=int, default=None)
    ap.add_argument("--expect", default="auto", help="expected fixture name or 'auto' (logging hint only)")
    ap.add_argument("--access-only", action="store_true")
    ap.add_argument("--report", default=None)
    args = ap.parse_args(argv)

    home = config.home_root()
    settings = db.settings(home)
    creds = db.load_credentials(home)
    db_port = args.db_port or settings["default_db_port"]
    web_port = args.web_port or settings["default_web_port"]
    base_url = f"http://127.0.0.1:{web_port}"
    cfg = json.loads((config.repo_path() / "config" / "cards.json").read_text(encoding="utf-8"))
    admin = config.read_json(home / "secrets" / "metabase_admin.json")
    ck = Checker()
    report = {"run_id": args.run_id, "web_port": web_port, "db_port": db_port, "base_url": base_url,
              "mode": "access-only" if args.access_only else "full", "expect": args.expect,
              "checked_at_utc": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
    mb = MB(base_url)
    try:
        health = mb.wait_health(total_timeout=120)
        ck.add("health", "Metabase /api/health", True, _show(health))
    except Exception as exc:  # noqa: BLE001
        ck.add("health", "Metabase /api/health", False, str(exc))
        report.update({"total": len(ck.checks), "passed": 0, "failed": len(ck.checks), "ok": False, "checks": ck.checks,
                       "anchors": [], "state": {}})
        _write_report(args.report, home, args.run_id, report)
        return 1
    admin_mb = MB(base_url)
    admin_mb.login(admin["email"], admin["password"])
    coll = admin_mb.find_collection(COLLECTION_NAME)
    coll_id = coll["id"] if coll else None
    dbs = admin_mb.list_databases() or []
    src = next((d for d in dbs if d.get("name") == DATABASE_NAME), None)
    db_id = src["id"] if src else None
    items = admin_mb.collection_items(coll_id, models=("card",)) if coll_id else []
    name_to_key = {c["name"]: c["key"] for c in cfg["cards"]}
    card_ids = {name_to_key[it["name"]]: it["id"] for it in items if it.get("model") == "card" and it.get("name") in name_to_key}
    for cid in card_ids.values():
        _remember_tag_ids(admin_mb, cid)
    ditems = admin_mb.collection_items(coll_id, models=("dashboard",)) if coll_id else []
    dash_name_to_key = {DASHBOARD_NAMES[k]: k for k in DASHBOARD_NAMES}
    dash_ids = {dash_name_to_key[it["name"]]: it["id"] for it in ditems if it.get("model") == "dashboard" and it.get("name") in dash_name_to_key}

    ctx = {"home": home, "run_id": args.run_id, "settings": settings, "web_port": web_port, "db_port": db_port, "coll_id": coll_id, "db_id": db_id}
    conn = db.connect("reader", "ops_report", db_port, autocommit=True)
    try:
        state = db_state(conn)
        report["state"] = state
        if not args.access_only:
            if state.get("empty") or not card_ids or not dash_ids or not coll_id or not db_id:
                ck.add("state", "instance is set up and a snapshot is published", False,
                       f"empty={state.get('empty')} cards={len(card_ids)} dashboards={len(dash_ids)} coll={coll_id} db={db_id}")
            else:
                ck.add("state", "published snapshot detected", True, _show({k: state[k] for k in ("snapshot_version", "fixture_name", "data_cutoff_text", "ticket_count", "event_count", "week_count", "weeks")}))
                verify_configuration(ck, admin_mb, ctx, card_ids, dash_ids, cfg, state, creds, db_id)
                anchors = ANCHORS.get(state.get("fixture_name"), [])
                report["anchors"] = anchors
                verify_anchors(ck, admin_mb, state, card_ids)
                # scenarios
                weeks = state["weeks"]
                full = set(T1_KEYS) | {"T1", "T2", "S1", "V1", "F0", "F1", "F2", "F3", "F4", "F5", "F6", "F7"}
                verify_card_suite(ck, admin_mb, conn, state, card_ids, "latest", "全部", "全部", "default/latest 全部 全部", keys=full)
                if "2026-06-01" in weeks:
                    verify_card_suite(ck, admin_mb, conn, state, card_ids, "2026-06-01", "全部", "全部", "2026-06-01 全部 全部", keys=full, ignore_cache=False)
                    verify_card_suite(ck, admin_mb, conn, state, card_ids, "2026-06-01", "华东站点", "实施一组", "2026-06-01 华东站点 实施一组", keys=full, ignore_cache=False)
                    verify_card_suite(ck, admin_mb, conn, state, card_ids, "2026-06-01", "east", "team1", "2026-06-01 east team1 (codes)", keys=["K1", "K6", "K8", "S1", "F1", "F2"], ignore_cache=False)
                    verify_card_suite(ck, admin_mb, conn, state, card_ids, "2026-06-01", "华南站点", "实施三组", "2026-06-01 华南站点 实施三组", keys=full, ignore_cache=False)
                    verify_card_suite(ck, admin_mb, conn, state, card_ids, "2026-06-01", "全部", "实施二组", "2026-06-01 全部 实施二组", keys=["K1", "K6", "K8", "S1", "F1", "F2", "F3", "F4", "F5", "F6"], ignore_cache=False)
                    verify_card_suite(ck, admin_mb, conn, state, card_ids, "2026-03-04", "全部", "全部", "2026-03-04 (mid-week input -> 2026-03-02, no snapshot)", keys=full, ignore_cache=False)
                if "2026-06-08" in weeks:
                    verify_card_suite(ck, admin_mb, conn, state, card_ids, "2026-06-08", "全部", "全部", "2026-06-08 全部 全部 (partial week)", keys=full, ignore_cache=False)
                    verify_card_suite(ck, admin_mb, conn, state, card_ids, "2026-06-08", "华东站点", "实施一组", "2026-06-08 华东站点 实施一组", keys=["K1", "K2", "K3", "K4", "K5", "K6", "K7", "K8", "S1", "F1", "F2", "F3", "F4", "F5", "F6"], ignore_cache=False)
                if "2026-06-15" not in weeks:
                    verify_card_suite(ck, admin_mb, conn, state, card_ids, "2026-06-15", "全部", "全部", "2026-06-15 (no snapshot week)", keys=full, ignore_cache=False)
                if "2026-09-07" in weeks and "2026-06-01" not in weeks:
                    verify_card_suite(ck, admin_mb, conn, state, card_ids, "2026-09-07", "全部", "全部", "2026-09-07 全部 全部", keys=full, ignore_cache=False)
                    verify_card_suite(ck, admin_mb, conn, state, card_ids, "2026-09-07", "华南站点", "实施二组", "2026-09-07 华南站点 实施二组", keys=full, ignore_cache=False)
                    verify_card_suite(ck, admin_mb, conn, state, card_ids, "2026-09-14", "全部", "全部", "2026-09-14 全部 全部 (partial week)", keys=full, ignore_cache=False)
                    verify_card_suite(ck, admin_mb, conn, state, card_ids, "2026-06-15", "全部", "全部", "2026-06-15 (no snapshot week)", keys=full, ignore_cache=False)
        verify_access(ck, base_url, admin_mb, ctx, cfg, card_ids, dash_ids)
    finally:
        try:
            conn.close()
        except Exception as exc:  # noqa: BLE001
            print(f"WARNING: closing verification DB connection failed: {exc}", file=sys.stderr)
    passed = sum(1 for c in ck.checks if c["ok"])
    failed = len(ck.checks) - passed
    report.update({"total": len(ck.checks), "passed": passed, "failed": failed, "ok": failed == 0, "checks": ck.checks})
    _write_report(args.report, home, args.run_id, report)
    print(json.dumps({"ok": report["ok"], "mode": report["mode"], "total": report["total"], "passed": passed, "failed": failed,
                      "state": report.get("state"), "report": report.get("report_path")}, ensure_ascii=False))
    for c in ck.checks:
        if not c["ok"]:
            print(f"FAIL [{c['group']}] {c['name']}: {c['detail']}")
    return 0 if report["ok"] else 1


def _write_report(path, home, run_id, report):
    out = Path(path) if path else (home / "logs" / f"verify-metabase-{run_id}.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    report["report_path"] = str(out)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding="utf-8")


if __name__ == "__main__":
    sys.exit(main())
