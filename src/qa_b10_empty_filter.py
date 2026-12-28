"""B10 empty-state QA: a filter value that matches nothing (nonexistent site/team) must render empty state.

Runs every saved card on both dashboards ("主管周报", "跟进清单") against a running instance with
admin API calls and checks that: all cards complete without error; K1/K2/K7/K8 = 0; K6 shows the
zero-denominator text; S1 shows one all-zero row; T1 shows 8 weeks of zeros; T2 shows 8 NULL rates;
F0 shows all zeros and F1-F6 return no rows; F7 (publish log) is unaffected by filters.
Read-only: no data, card or dashboard is modified.

Usage:
    python src/qa_b10_empty_filter.py --run-id review01 --web-port 13000
    (report defaults to <home>/evidence/m05-b10-filter-empty.json; use --out to override)
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path

_SRC_DIR = Path(__file__).resolve().parent
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))
import config
from mb_client import MB, rows_of

SCENARIOS = [
    ("nonexistent_team", "latest", "全部", "不存在的团队"),
    ("nonexistent_site", "latest", "不存在的站点", "全部"),
]
EMPTY_TEXT = "暂无到期样本"


def _tag_ids(mb: MB, card_id: int) -> dict[str, str]:
    card = mb.get_card(card_id)
    dq = card.get("dataset_query") or {}
    tags = ((dq.get("stages") or [{}])[0]).get("template-tags") or []
    if isinstance(tags, dict):
        return {k: (v or {}).get("id") for k, v in tags.items()}
    return {t.get("name"): t.get("id") for t in tags}


def _params(tags: dict[str, str], week: str, site: str, team: str) -> list[dict]:
    return [
        {"type": "category", "target": ["variable", ["template-tag", k]], "value": v, "id": tags.get(k, k)}
        for k, v in (("week", week), ("site", site), ("team", team))
    ]


def _run_card(mb: MB, card_id: int, tags: dict[str, str], week: str, site: str, team: str) -> dict:
    r = mb.run_card(card_id, _params(tags, week, site, team))
    rr = rows_of(r) if isinstance(r, dict) else []
    return {
        "card_id": card_id,
        "status": r.get("status") if isinstance(r, dict) else None,
        "row_count": len(rr),
        "rows_head": rr[:8],
        "error": (r.get("error") or None) if isinstance(r, dict) else str(r),
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="B10 empty-state QA for nonexistent site/team filter values")
    ap.add_argument("--run-id", required=True)
    ap.add_argument("--web-port", type=int, default=13000)
    ap.add_argument("--base-url", default="")
    ap.add_argument("--out", default="")
    args = ap.parse_args(argv)
    home = config.home_root()
    admin = config.read_json(home / "secrets" / "metabase_admin.json")
    if not admin or not admin.get("password"):
        print("[b10] missing <home>/secrets/metabase_admin.json", file=sys.stderr)
        return 1
    base = args.base_url or f"http://127.0.0.1:{args.web_port}"
    out_path = Path(args.out) if args.out else home / "evidence" / "m05-b10-filter-empty.json"
    mb = MB(base)
    mb.login(admin["email"], admin["password"])
    coll = mb.find_collection("运营验收")
    if not coll:
        print("[b10] collection 运营验收 not found", file=sys.stderr)
        return 1
    cards = {c["name"]: c["id"] for c in mb.collection_items(coll["id"], models=("card",), limit=300)}
    dashes = {d["name"]: d["id"] for d in mb.collection_items(coll["id"], models=("dashboard",), limit=50)}
    if "主管周报" not in dashes or "跟进清单" not in dashes:
        print(f"[b10] dashboards missing: {sorted(dashes)}", file=sys.stderr)
        return 1
    weekly = mb.get_dashboard(dashes["主管周报"])
    followup = mb.get_dashboard(dashes["跟进清单"])

    def ids_of(dash: dict) -> dict[str, int]:
        out: dict[str, int] = {}
        for dc in dash.get("dashcards", []):
            c = dc.get("card") or {}
            if c.get("name"):
                out[c["name"]] = c["id"]
        return out

    wk = ids_of(weekly)
    fw = ids_of(followup)
    tag_cache: dict[int, dict[str, str]] = {}
    out = {
        "checked_at_utc": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "run_id": args.run_id,
        "web_port": args.web_port,
        "base_url": base,
        "dashboards": dashes,
        "purpose": "B10 nonexistent site/team filter returns empty state without error (read-only)",
        "scenarios": [],
    }
    ok = True
    for label, w, s, t in SCENARIOS:
        snap = {"scenario": label, "params": {"week": w, "site": s, "team": t}, "cards": {}, "checks": []}
        for name, cid in sorted(wk.items()) + sorted(fw.items()):
            tags = tag_cache.setdefault(cid, _tag_ids(mb, cid))
            snap["cards"][name] = _run_card(mb, cid, tags, w, s, t)

        def row0(name: str):
            rr = (snap["cards"].get(name) or {}).get("rows_head") or []
            return rr[0] if rr else None

        def rows(name: str) -> int:
            return (snap["cards"].get(name) or {}).get("row_count") or 0

        bad = [k for k, c in snap["cards"].items() if c.get("status") != "completed" or c.get("error")]
        k1, k2, k6, k7, k8 = (row0(n) for n in ("K1 本周新增", "K2 期初积压", "K6 首响达标率", "K7 待定工单数", "K8 超时未响应数"))
        s1 = row0("S1 站点/团队守恒校验表")
        t1 = (snap["cards"].get("T1 最近八周新增与积压趋势") or {}).get("rows_head") or []
        t2 = (snap["cards"].get("T2 最近八周首响达标率趋势") or {}).get("rows_head") or []
        f0 = row0("F0 清单摘要")
        f7_rows = rows("F7 发布与版本记录")
        checks = [
            ("all cards completed without error", len(bad) == 0, f"bad={bad!r}"),
            ("K1 new tickets = 0", k1 is not None and k1[0] == 0, f"row={k1!r}"),
            ("K2 opening backlog = 0", k2 is not None and k2[0] == 0, f"row={k2!r}"),
            ("K6 shows zero-denominator text", k6 is not None and k6[0] == EMPTY_TEXT, f"row={k6!r}"),
            ("K7 pending = 0", k7 is not None and k7[0] == 0, f"row={k7!r}"),
            ("K8 overdue = 0", k8 is not None and k8[0] == 0, f"row={k8!r}"),
            # DEF-05 final 10 columns: 分组,期初,新增,解决次数,重开次数,期末,是否通过,达标分子,到期分母,首响达标率
            ("S1 one all-zero row with zero-denominator text", s1 is not None and len(s1) == 10 and s1[0] == "全体" and all(v == 0 for v in s1[1:6]) and s1[6] == "是" and s1[7] == 0 and s1[8] == 0 and s1[9] == EMPTY_TEXT, f"row={s1!r}"),
            ("T1 eight weeks of zeros", len(t1) == 8 and all(len(r) == 3 and r[1] == 0 and r[2] == 0 for r in t1), f"rows={t1!r}"),
            ("T2 eight NULL rates", len(t2) == 8 and all(len(r) == 2 and r[1] is None for r in t2), f"rows={t2!r}"),
            ("F0 strip all zeros", f0 is not None and len(f0) == 7 and all(v == 0 for v in f0), f"row={f0!r}"),
            ("F1 overdue list empty", rows("F1 超时未响应清单") == 0, f"rows={rows('F1 超时未响应清单')}"),
            ("F2 open list empty", rows("F2 期末开放工单") == 0, f"rows={rows('F2 期末开放工单')}"),
            ("F3 weekly new empty", rows("F3 本周新增明细") == 0, f"rows={rows('F3 本周新增明细')}"),
            ("F4 resolve/reopen events empty", rows("F4 本周解决与重开明细") == 0, f"rows={rows('F4 本周解决与重开明细')}"),
            ("F5 opening list empty", rows("F5 期初结转明细") == 0, f"rows={rows('F5 期初结转明细')}"),
            ("F6 pending list empty", rows("F6 待定工单（未到期）") == 0, f"rows={rows('F6 待定工单（未到期）')}"),
            ("F7 publish log unaffected (rows > 0)", f7_rows > 0, f"rows={f7_rows}"),
        ]
        for nm, passed, detail in checks:
            snap["checks"].append({"name": nm, "ok": bool(passed), "detail": detail})
            if not passed:
                ok = False
        out["scenarios"].append(snap)
    out["ok"] = ok
    out["total"] = sum(len(s["checks"]) for s in out["scenarios"])
    out["failed"] = sum(1 for s in out["scenarios"] for c in s["checks"] if not c["ok"])
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[b10] wrote {out_path} ok={ok} total={out['total']} failed={out['failed']}")
    for snap in out["scenarios"]:
        bad = [c["name"] for c in snap["checks"] if not c["ok"]]
        print(f"  {snap['scenario']}: {'PASS' if not bad else 'FAIL'} ({len(snap['checks'])} checks)" + (f" bad={bad}" if bad else ""))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
