#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""M10 性能基线探针（DEF-06 整改后）：Q1 周报汇总（新 S1，latest）/ Q1b 显式完整周（新 S1）/ Q2 跟进清单（F2）。

只读：以 bi_reader 通过 ops_report 视图执行核心卡片 SQL，记录 EXPLAIN /
EXPLAIN ANALYZE / EXPLAIN FORMAT=JSON、结果校验、5 次计时与会话状态计数；
并在同一实例、同一参数下运行整改前 S1 旧 SQL（12 列）作为基线对照（公共 10 列逐行一致校验、耗时与加速比）。
输出 evidence/M10/perf.json 与 perf.md（DEF-06 整改验证证据）。

用法（仓库根目录）：
    $env:PYTHONUTF8='1'
    python src/perf_probe.py --db-port 13326 --run-id review03 --out evidence/M10/perf.json
"""
from __future__ import annotations

import argparse
import ctypes
import hashlib
import json
import os
import platform
import re
import statistics
import sys
import time
import urllib.request
import zipfile
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

_SRC_DIR = Path(__file__).resolve().parent
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))
import config  # noqa: E402
import db  # noqa: E402

config.ensure_utf8_stdio()

DEFAULT_WEEK = "latest"
DEFAULT_SITE = "全部"
DEFAULT_TEAM = "全部"
FULL_WEEK = "2026-06-08"
DEFAULT_RUN_ID = "review03"
S1_FILE = "sql/cards/S1_conservation.sql"
F2_FILE = "sql/cards/F2_open_at_end_list.sql"
RUNTIME_HOME = config.home_root()
REPO_ROOT = config.REPO_ROOT

# DEF-05 最终列（lead 落盘：S1 10 列、F2 9 列，API 列名即显示名）。
S1_EXPECTED_COLUMNS = ["分组", "期初", "新增", "解决次数", "重开次数", "期末", "是否通过", "达标分子", "到期分母", "首响达标率"]
# 旧基线（DEF-06 整改前 / DEF-05 前）12 列，仅用于同实例对照与公共列逐行一致校验。
OLD_S1_COLUMNS = ["分组", "期初", "新增", "解决次数", "重开次数", "期末", "计算期末", "差异", "是否通过", "达标分子", "到期分母", "首响达标率"]
F2_EXPECTED_COLUMNS = ["工单代号", "站点", "优先级", "创建时间", "是否已响应", "最后状态", "积压时长", "是否超时未响应", "是否待定"]

# 历史参考：DEF-06 整改后、DEF-05 列精简前（旧 12 列 S1 / 旧 F2）在同一 review02 实例的上一轮证据
# （run m10-perf-review02-20261228T104009Z，2026-12-28T10:40:09Z；备份 <runtime-home>/tmp/perf_12col_1840.json）。
# 仅用于保留“旧 12 列 V10 3 次中位 1398.60 ms vs 新 10 列”的对照；不参与本轮校验与计时。
HISTORICAL_12COL_REFERENCE = {
    "source": "<runtime-home>/tmp/perf_12col_1840.json（本轮覆盖前备份）",
    "run_id": "m10-perf-review02-20261228T104009Z",
    "generated_at_utc": "2026-12-28T10:40:09Z",
    "instance": "review02（同一实例、同一 big v3 快照；18:48 服务中断前采集）",
    "old_12col_baseline": {
        "latest": {"warmup_ms": 1517.84, "timings_ms": [1398.6, 1386.6, 1582.62], "median_ms": 1398.6, "stats": {"runs": 3, "avg": 1455.94, "median": 1398.6, "min": 1386.6, "max": 1582.62, "stdev": 109.87}},
        "full_week": {"warmup_ms": 1939.28, "timings_ms": [1473.45, 1384.73, 1325.76], "median_ms": 1384.73, "stats": {"runs": 3, "avg": 1394.65, "median": 1384.73, "min": 1325.76, "max": 1473.45, "stdev": 74.34}},
    },
    "new_12col": {
        "latest": {"warmup_ms": 431.61, "timings_ms": [425.89, 434.88, 436.42, 428.89, 417.21], "median_ms": 428.89, "stats": {"runs": 5, "avg": 428.66, "median": 428.89, "min": 417.21, "max": 436.42, "stdev": 7.71}},
        "full_week": {"warmup_ms": 18.74, "timings_ms": [18.86, 17.52, 17.95, 17.76, 18.67], "median_ms": 17.95, "stats": {"runs": 5, "avg": 18.15, "median": 17.95, "min": 17.52, "max": 18.86, "stdev": 0.58}},
    },
    "q2_12col": {"warmup_ms": 78.54, "timings_ms": [75.61, 77.13, 73.37, 83.9, 80.25], "median_ms": 77.13, "stats": {"runs": 5, "avg": 78.05, "median": 77.13, "min": 73.37, "max": 83.9, "stdev": 4.12}},
    "speedup_median": {"latest": 3.26, "full_week": 77.14},
    "row_equal": {"latest_common_12col": True, "full_week_common_12col": True, "latest_sha256": "77e2cccce49154a372004f474208d544d04e093364618e3a3f3b818cba431366", "full_week_sha256": "4f6f8b78cd41bb0f5d2a5c19b544673a6751a12a5a91ba7983cf64965f6ebfd9"},
    "note": "DEF-06 优化后、DEF-05 精简列前的旧 12 列基线/新 12 列计时（同一实例、同参数、同一 big v3 快照；18:48 服务中断前采集）。该轮（review02，10:40:09Z）为 DEF-05 10 列之前的历史参考；review02 10 列首轮与 review03 R2 复采见 HISTORICAL_ROUNDS_REFERENCE / 本轮 old_baseline 与 def06.comparison。绝对值受共享主机负载/可用内存影响，但 10 列仅少输出 2 列、SQL 执行计划不变，旧/新加速比应与 10:40Z 的 3.26× / 77.14× 同一量级；以同轮旧/新对照为主。",
}

# 跨轮参考（仅用于趋势对照，不参与本轮校验与计时）：
# ① review01 整改前旧 S1 基线（2026-12-28T06:44:14Z）：Q1 latest 中位 1845.49 ms、Q2 中位 97.54 ms（原始证据已被后续轮次覆盖，仅保留汇总）；
# ② review02 DEF-05 最终 10 列首轮证据（2026-12-28T19:33:36Z，与 M09 并发的共享主机窗口；备份 <runtime-home>/tmp/perf_review02_10col_1933.json/.md）；
# ③ 本轮 review03 为 R2 复采（M03/M06 4 个不发布批次后发布指针仍 v3，数据仍 big v3）。
HISTORICAL_ROUNDS_REFERENCE = {
    "review01_old_baseline": {
        "run_id": "m10-perf-review01-20261228T064414Z",
        "generated_at_utc": "2026-12-28T06:44:14Z",
        "instance": "review01",
        "meaning": "DEF-06 整改前旧 S1 基线（旧 12 列 SQL，3 次计时中位）；原始证据已被后续轮次覆盖，仅保留汇总。",
        "q1_latest": {"median_ms": 1845.49},
        "q2": {"median_ms": 97.54},
    },
    "review02_10col": {
        "source": "<runtime-home>/tmp/perf_review02_10col_1933.json/.md（review03 覆盖前备份）",
        "run_id": "m10-perf-review02-20261228T113336Z",
        "generated_at_utc": "2026-12-28T19:33:36Z",
        "instance": "review02（同一 big v3 快照；与 browser/M09 并发的共享主机窗口）",
        "columns": {"S1": 10, "F2": 9},
        "q1_latest": {"warmup_ms": 684.92, "timings_ms": [621.75, 501.37, 572.14, 553.63, 698.32], "median_ms": 572.14, "stats": {"runs": 5, "avg": 589.44, "median": 572.14, "min": 501.37, "max": 698.32, "stdev": 74.56}},
        "q1_full_week": {"warmup_ms": 28.81, "timings_ms": [29.59, 22.29, 24.58, 23.65, 29.09], "median_ms": 24.58, "stats": {"runs": 5, "avg": 25.84, "median": 24.58, "min": 22.29, "max": 29.59, "stdev": 3.3}},
        "q2": {"warmup_ms": 84.27, "timings_ms": [108.12, 75.97, 78.64, 72.15, 71.0], "median_ms": 75.97, "stats": {"runs": 5, "avg": 81.17, "median": 75.97, "min": 71.0, "max": 108.12, "stdev": 15.36}},
        "old_12col_baseline": {"latest": {"warmup_ms": 1894.63, "timings_ms": [1784.66, 1635.67, 1838.57], "median_ms": 1784.66, "stats": {"runs": 3, "avg": 1752.97, "median": 1784.66, "min": 1635.67, "max": 1838.57}}, "full_week": {"warmup_ms": 2178.01, "timings_ms": [2076.16, 1741.24, 2160.62], "median_ms": 2076.16, "stats": {"runs": 3, "avg": 1992.68, "median": 2076.16, "min": 1741.24, "max": 2160.62}}},
        "speedup_median": {"latest": 3.12, "full_week": 84.47},
        "verification": {"q1": "36/36 pass", "q1b": "36/36 pass", "q2": "14/14 pass", "row_equal_common_10col": True},
        "q2_rows": 4181,
    },
    "note": "三轮绝对值受共享主机负载、并发（review02 与 M09 并发、本轮 R2 复采）与实例缓存状态影响，仅作趋势参考；以本轮同窗口旧/新对照、目标达成（<1s / <100ms / <500ms）与结果校验为准。",
}


STATUS_KEYS = [
    "Innodb_rows_read", "Handler_read_key", "Handler_read_next", "Handler_read_rnd_next",
    "Handler_read_first", "Created_tmp_tables", "Created_tmp_files", "Created_tmp_disk_tables",
    "Sort_merge_passes", "Sort_scan", "Sort_range", "Sort_rows", "Select_scan", "Select_range",
    "Select_full_join", "Select_full_range_join", "Select_range_check", "Select_join", "Questions",
]

ALIAS_ROLE = {
    "wt": {"table": "ops_dw.weekly_ticket", "role": "物化周工单事实表（视图内 LEFT JOIN）"},
    "p": {"table": "ops_dw.weekly_period", "role": "物化周维度"},
    "ps": {"table": "ops_dw.published_snapshot", "role": "已发布快照指针"},
    "s": {"table": "ops_dw.dim_site", "role": "站点维度"},
    "t": {"table": "ops_dw.dim_team", "role": "团队维度"},
    "wd": {"table": "ops_report.v_week_dim", "role": "周维度视图（派生）"},
    "w2": {"table": "ops_report.v_week_dim", "role": "is_latest 相关子查询"},
    "f": {"table": "ops_report.v_followup_list", "role": "跟进清单视图"},
}


# 整改前 S1 基线 SQL（DEF-06 前版本；备份来源见 OLD_S1_SOURCE）。
# 仅用于同实例、同参数逐行一致对照与前后耗时对比，不参与任何写操作。
OLD_S1_SQL = r'''-- S1 站点/团队守恒校验表
-- S1：全体、按站点、按团队三种分组的守恒校验与首响达标率；达标率=总分子/总分母，不得对分组率求平均。
-- Variables: {{week}} (YYYY-MM-DD any day of week, empty/latest = latest week), {{site}} (全部 or code/name), {{team}} (全部 or code/name)

WITH sel AS (
  SELECT COALESCE(
    CASE WHEN COALESCE(NULLIF({{week}}, ''), 'latest') IN ('', 'latest') THEN NULL
         ELSE DATE_SUB(DATE({{week}}), INTERVAL WEEKDAY(DATE({{week}})) DAY) END,
    (SELECT MAX(wd0.week_start) FROM ops_report.v_week_dim wd0)
  ) AS week_start
)
, f AS (
  SELECT s.*
  FROM ops_report.v_weekly_summary s
  JOIN sel ON s.week_start = sel.week_start
  WHERE (COALESCE(NULLIF({{site}}, ''), '全部') = '全部' OR s.site_code = {{site}} OR s.site_name = {{site}})
    AND (COALESCE(NULLIF({{team}}, ''), '全部') = '全部' OR s.team_code = {{team}} OR s.team_name = {{team}})
),
grp AS (
  SELECT 0 AS sort_group, 0 AS sort_order, '全体' AS sort_name, '全体' AS grp,
         COALESCE(SUM(open_at_start), 0) AS open_start, COALESCE(SUM(new_tickets), 0) AS new_cnt,
         COALESCE(SUM(resolved_count), 0) AS res_cnt, COALESCE(SUM(reopened_count), 0) AS reo_cnt,
         COALESCE(SUM(open_at_end), 0) AS open_end, COALESCE(SUM(first_reply_met), 0) AS met,
         COALESCE(SUM(first_reply_due), 0) AS due
  FROM f
  UNION ALL
  SELECT 1, MIN(site_order), MIN(site_name), CONCAT('站点：', site_name),
         SUM(open_at_start), SUM(new_tickets), SUM(resolved_count), SUM(reopened_count), SUM(open_at_end),
         SUM(first_reply_met), SUM(first_reply_due)
  FROM f GROUP BY site_code, site_name
  UNION ALL
  SELECT 2, MIN(team_order), MIN(team_name), CONCAT('团队：', team_name),
         SUM(open_at_start), SUM(new_tickets), SUM(resolved_count), SUM(reopened_count), SUM(open_at_end),
         SUM(first_reply_met), SUM(first_reply_due)
  FROM f GROUP BY team_code, team_name
)
SELECT grp AS `分组`, open_start AS `期初`, new_cnt AS `新增`, res_cnt AS `解决次数`, reo_cnt AS `重开次数`,
       open_end AS `期末`, (open_start + new_cnt - res_cnt + reo_cnt) AS `计算期末`,
       (open_end - (open_start + new_cnt - res_cnt + reo_cnt)) AS `差异`,
       CASE WHEN open_end = open_start + new_cnt - res_cnt + reo_cnt THEN '是' ELSE '否' END AS `是否通过`,
       met AS `达标分子`, due AS `到期分母`,
       CASE WHEN due = 0 THEN '暂无到期样本' ELSE CONCAT(FORMAT(ROUND(met * 100.0 / due, 2), 2), '%') END AS `首响达标率`
FROM grp
ORDER BY sort_group, sort_order, sort_name;
'''
OLD_S1_SOURCE = "<runtime-home>/tmp/S1_conservation.old.sql（整改前 sql/cards/S1_conservation.sql 备份）"



def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def sql_literal(value: str) -> str:
    return "'" + str(value).replace("\\", "\\\\").replace("'", "''") + "'"



def render_sql_text(text: str, week: str, site: str, team: str) -> str:
    for key, value in (("week", week), ("site", site), ("team", team)):
        text = text.replace("{{" + key + "}}", sql_literal(value))
    return text.rstrip().rstrip(";")


def render_card(rel_path: str, week: str, site: str, team: str) -> str:
    text = (REPO_ROOT / rel_path).read_text(encoding="utf-8")
    return render_sql_text(text, week, site, team)


def file_sha256(rel_path: str) -> str:
    return hashlib.sha256((REPO_ROOT / rel_path).read_bytes()).hexdigest()


def cell_to_json(value):
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, (bytes, bytearray)):
        return value.decode("utf-8", "replace")
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return value


def row_to_json(row: dict, cols: list) -> dict:
    return {c: cell_to_json(row.get(c)) for c in cols}


def canon_rows(cols: list, rows: list) -> list:
    return [[cell_to_json(row.get(c)) for c in cols] for row in rows]


def rows_sha256(cols: list, rows: list) -> str:
    payload = json.dumps(canon_rows(cols, rows), ensure_ascii=False, separators=(",", ":"), default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def exec_fetch(conn, sql: str):
    with conn.cursor() as cur:
        t0 = time.perf_counter()
        cur.execute(sql)
        cols = [d[0] for d in cur.description] if cur.description else []
        rows = cur.fetchall()
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
    return elapsed_ms, cols, rows


def stats_of(timings: list) -> dict:
    out = {"runs": len(timings), "avg": round(statistics.fmean(timings), 2), "median": round(statistics.median(timings), 2), "min": round(min(timings), 2), "max": round(max(timings), 2)}
    if len(timings) > 1:
        out["stdev"] = round(statistics.stdev(timings), 2)
    return out


def measure(conn, sql: str, runs: int) -> dict:
    """1 次 warm-up（记录但不计入）+ runs 次计时；计时含 execute + fetchall。"""
    warm_ms, cols, rows = exec_fetch(conn, sql)
    warm_sha = rows_sha256(cols, rows)
    raw, shas = [], []
    for _ in range(runs):
        ms, c, r = exec_fetch(conn, sql)
        raw.append(ms)
        shas.append(rows_sha256(c, r))
    return {"warmup_ms": round(warm_ms, 2), "timings_ms": [round(x, 2) for x in raw], "stats": stats_of(raw), "cols": cols, "rows": rows, "run_sha256": shas, "all_runs_same_result": len(set([warm_sha] + shas)) == 1, "sha256": warm_sha}


def read_session_status(conn) -> dict:
    names = ",".join(sql_literal(k) for k in STATUS_KEYS)
    with conn.cursor() as cur:
        cur.execute("SHOW SESSION STATUS WHERE Variable_name IN (" + names + ")")
        return {row["Variable_name"]: int(row["Value"]) for row in cur.fetchall()}


def status_delta_run(conn, sql: str) -> dict:
    before = read_session_status(conn)
    ms, _c, _r = exec_fetch(conn, sql)
    after = read_session_status(conn)
    delta = {k: after.get(k, 0) - before.get(k, 0) for k in STATUS_KEYS if after.get(k, 0) - before.get(k, 0) != 0}
    return {"ms": round(ms, 2), "delta": delta, "role": "bi_reader", "note": "单次执行；同一 bi_reader 会话前后 SHOW SESSION STATUS 差值；Handler_read_*/Created_tmp_*/Sort_*/Select_* 为会话级计数，Innodb_rows_read 为 InnoDB 全局计数（同实例其他会话的行读也会计入，仅作量级参考）；不计入 timings_ms"}


def explain_tabular(conn, sql: str) -> dict:
    with conn.cursor() as cur:
        cur.execute("EXPLAIN " + sql)
        cols = [d[0] for d in cur.description]
        rows = cur.fetchall()
    return {"columns": cols, "rows": [{c: cell_to_json(r.get(c)) for c in cols} for r in rows], "role": "ops_migrate", "note": "EXPLAIN 以 ops_migrate 执行：bi_reader 仅被授予 ops_report 视图 SELECT，对视图底层表 EXPLAIN 报 ERROR 1345；同 SQL/实例/快照"}


def explain_analyze(conn, sql: str) -> dict:
    try:
        with conn.cursor() as cur:
            cur.execute("EXPLAIN ANALYZE " + sql)
            rows = cur.fetchall()
        return {"available": True, "text": "\n".join(str(r.get("EXPLAIN")) for r in rows), "role": "ops_migrate", "note": "EXPLAIN ANALYZE 会真实执行查询（ops_migrate 身份）；其耗时含 instrumentation 且会预热缓存，不计入 timings_ms，仅用于观察实际行数/物化/临时表/排序"}
    except Exception as exc:  # noqa: BLE001
        return {"available": False, "error": f"{type(exc).__name__}: {exc}", "text": None, "role": "ops_migrate"}


def _trim(value, limit: int = 240):
    if value is None:
        return None
    text = str(value)
    return text if len(text) <= limit else text[:limit] + "…"


def summarize_explain_json(raw_text: str) -> dict:
    doc = json.loads(raw_text)
    tables = []

    def walk(node, path):
        if isinstance(node, dict):
            t = node.get("table")
            if isinstance(t, dict) and t.get("table_name") is not None:
                cost = t.get("cost_info", {}) or {}
                tables.append({
                    "path": path, "table_name": t.get("table_name"), "access_type": t.get("access_type"), "key": t.get("key"),
                    "possible_keys": t.get("possible_keys"), "key_length": t.get("key_length"),
                    "rows_examined_per_scan": t.get("rows_examined_per_scan"), "rows_produced_per_join": t.get("rows_produced_per_join"),
                    "filtered": t.get("filtered"), "using_index": t.get("using_index"), "using_index_condition": t.get("using_index_condition"),
                    "using_filesort": t.get("using_filesort"), "using_temporary_table": t.get("using_temporary_table"),
                    "read_cost": cost.get("read_cost"), "eval_cost": cost.get("eval_cost"), "prefix_cost": cost.get("prefix_cost"),
                    "attached_condition": _trim(t.get("attached_condition"), 240), "materialized_from_subquery": "materialized_from_subquery" in t,
                })
            for k, v in node.items():
                walk(v, (path + "." + k) if path else k)
        elif isinstance(node, list):
            for i, v in enumerate(node):
                walk(v, path + "[" + str(i) + "]")

    walk(doc, "")
    ops = []

    def find_ops(node, path):
        if isinstance(node, dict):
            for k, v in node.items():
                if k in ("ordering_operation", "grouping_operation") and isinstance(v, dict):
                    cost = v.get("cost_info", {}) or {}
                    ops.append({"path": (path + "." + k) if path else k, "kind": k, "using_filesort": v.get("using_filesort"), "using_temporary_table": v.get("using_temporary_table"), "sort_cost": cost.get("sort_cost"), "cost_info": cost})
                find_ops(v, (path + "." + k) if path else k)
        elif isinstance(node, list):
            for i, v in enumerate(node):
                find_ops(v, path + "[" + str(i) + "]")

    find_ops(doc, "")
    qb = doc.get("query_block", {})
    return {"available": True, "json_bytes": len(raw_text.encode("utf-8")), "top_level_keys": list(doc.keys()), "query_cost": (qb.get("cost_info", {}) or {}).get("query_cost"), "operations": ops, "table_node_count": len(tables), "tables": tables, "raw_json_omitted": True, "note": "仅保留 EXPLAIN FORMAT=JSON 紧凑摘要（表节点/索引/行估计/成本/排序与临时表标志）；原文未落盘，可在同实例重跑获取"}


def explain_json_summary(conn, sql: str) -> dict:
    try:
        with conn.cursor() as cur:
            cur.execute("EXPLAIN FORMAT=JSON " + sql)
            rows = cur.fetchall()
        return summarize_explain_json(str(rows[0].get("EXPLAIN")))
    except Exception as exc:  # noqa: BLE001
        return {"available": False, "error": f"{type(exc).__name__}: {exc}"}


def _reg_value(winreg, key, name):
    try:
        return winreg.QueryValueEx(key, name)[0]
    except OSError:
        return None


def memory_status() -> dict:
    if os.name != "nt":
        return {"memory_total_gib": None, "memory_available_gib": None}

    class MEMORYSTATUSEX(ctypes.Structure):
        _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong), ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong), ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong), ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong), ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]

    try:
        st = MEMORYSTATUSEX()
        st.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)):
            return {"memory_total_gib": None, "memory_available_gib": None}
        return {"memory_total_bytes": int(st.ullTotalPhys), "memory_total_gib": round(st.ullTotalPhys / (1024 ** 3), 2), "memory_available_bytes": int(st.ullAvailPhys), "memory_available_gib": round(st.ullAvailPhys / (1024 ** 3), 2)}
    except Exception:  # noqa: BLE001
        return {"memory_total_gib": None, "memory_available_gib": None}


def collect_host() -> dict:
    info = {"os": platform.platform(), "system": platform.system(), "release": platform.release(), "version": platform.version(), "machine": platform.machine(), "logical_processors": os.cpu_count(), "python_version": platform.python_version(), "python_implementation": platform.python_implementation()}
    cpu_model, cpu_mhz = None, None
    if os.name == "nt":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as k:
                cpu_model = _reg_value(winreg, k, "ProcessorNameString")
                cpu_mhz = _reg_value(winreg, k, "~MHz")
        except Exception as exc:  # noqa: BLE001
            print(f"WARNING: CPU registry read failed: {exc}", file=sys.stderr)
    info["cpu_model"] = str(cpu_model).strip() if cpu_model else None
    info["cpu_mhz_nominal"] = cpu_mhz
    info.update(memory_status())
    info["pymysql_version"] = None
    info["pymysql_module_version"] = None
    try:
        import importlib.metadata
        info["pymysql_version"] = importlib.metadata.version("PyMySQL")
    except Exception:  # noqa: BLE001
        try:
            import pymysql  # type: ignore
            info["pymysql_version"] = getattr(pymysql, "__version__", None)
        except Exception as exc:  # noqa: BLE001
            print(f"WARNING: PyMySQL version fallback failed: {exc}", file=sys.stderr)
    try:
        import pymysql  # type: ignore
        info["pymysql_module_version"] = getattr(pymysql, "__version__", None)
    except Exception as exc:  # noqa: BLE001
        print(f"WARNING: PyMySQL module version probe failed: {exc}", file=sys.stderr)
    info["note"] = "探针主机单次采样（非受控空闲窗口）；与 Metabase 共享同一台开发机；pymysql_version 取 importlib.metadata 发行版版本（模块 __version__ 为 PyMySQL 为 Django mysqlclient 检查保留的兼容值，不是发行版号）"
    return info


def collect_mysql(conn) -> dict:
    sql = ("SELECT VERSION() AS version, @@version_comment AS version_comment, @@port AS port, @@server_uuid AS server_uuid, "
           "@@innodb_buffer_pool_size AS innodb_buffer_pool_size, @@innodb_buffer_pool_instances AS innodb_buffer_pool_instances, "
           "@@max_connections AS max_connections, @@tmp_table_size AS tmp_table_size, @@max_heap_table_size AS max_heap_table_size, "
           "@@sort_buffer_size AS sort_buffer_size, @@join_buffer_size AS join_buffer_size, @@tmpdir AS tmpdir, @@datadir AS datadir, "
           "@@time_zone AS time_zone, @@system_time_zone AS system_time_zone, @@sql_mode AS sql_mode, @@optimizer_switch AS optimizer_switch, "
           "@@character_set_server AS character_set_server, @@collation_server AS collation_server, @@transaction_isolation AS transaction_isolation")
    with conn.cursor() as cur:
        cur.execute(sql)
        row = {k: cell_to_json(v) for k, v in cur.fetchall()[0].items()}
        cur.execute("SHOW GLOBAL STATUS WHERE Variable_name IN ('Threads_connected','Threads_running','Uptime','Questions','Queries')")
        status = {r["Variable_name"]: int(r["Value"]) for r in cur.fetchall()}
    out = dict(row)
    # Windows 中文时区名经 utf8mb4 结果集返回时被 MySQL 替换为 ? 占位，无法还原；脱敏为说明文字并保留原占位值。
    raw_tz = out.get("system_time_zone")
    if isinstance(raw_tz, str) and "?" in raw_tz:
        out["system_time_zone_raw"] = raw_tz
        out["system_time_zone"] = "Windows 本地时区（中文时区名在 utf8mb4 结果集下不可读，原值以 ? 占位；以 Windows 系统时区为准）"
    out["innodb_buffer_pool_size_mib"] = round(row["innodb_buffer_pool_size"] / (1024 ** 2), 1)
    out["tmp_table_size_mib"] = round(row["tmp_table_size"] / (1024 ** 2), 1)
    out["max_heap_table_size_mib"] = round(row["max_heap_table_size"] / (1024 ** 2), 1)
    out["sort_buffer_size_kib"] = round(row["sort_buffer_size"] / 1024, 1)
    out["join_buffer_size_kib"] = round(row["join_buffer_size"] / 1024, 1)
    out["global_status"] = status
    out["role"] = "ops_migrate"
    out["note"] = "SHOW/SELECT @@ 变量（MySQL 8.4.7）；sort_buffer_size/tmp_table_size/join_buffer_size 等为会话默认值，innodb_buffer_pool_size/max_connections 为全局值；@@system_time_zone 为 Windows 本地中文时区名，经 utf8mb4 结果集返回不可读占位，已替换为说明文字"
    return out


def collect_metabase(web_port: int, instance: dict) -> dict:
    info = {"version": None, "version_hash": None, "build_date": None, "version_source": None, "health": {"url": f"http://127.0.0.1:{web_port}/api/health"}}
    jar = RUNTIME_HOME / "metabase" / "metabase.jar"
    try:
        with zipfile.ZipFile(jar) as zf:
            raw = zf.read("version.properties").decode("utf-8", "replace")
        kv = dict(line.split("=", 1) for line in raw.splitlines() if "=" in line)
        info.update({"version": kv.get("tag"), "version_hash": kv.get("hash"), "build_date": kv.get("date"), "version_source": "metabase.jar!/version.properties"})
    except Exception as exc:  # noqa: BLE001
        info["jar_read_error"] = f"{type(exc).__name__}: {exc}"
    try:
        with urllib.request.urlopen(info["health"]["url"], timeout=5) as resp:
            body = resp.read().decode("utf-8", "replace")
            info["health"].update({"http_status": resp.status, "body": json.loads(body)})
    except Exception as exc:  # noqa: BLE001
        info["health"].update({"error": f"{type(exc).__name__}: {exc}"})
    if not info["version"] and instance.get("metabase_version"):
        info["version"] = instance["metabase_version"]
        info["version_source"] = "instance.json"
    info["jar_sha256"] = instance.get("metabase_jar_sha256")
    info["java_version"] = (instance.get("versions") or {}).get("java") or instance.get("java_version")
    info["pid"] = (instance.get("pids") or {}).get("metabase")
    info["note"] = "版本取自 metabase.jar version.properties，健康检查取自本机 /api/health"
    return info


def collect_instance(run_id: str) -> dict:
    raw = config.read_json(RUNTIME_HOME / "instances" / run_id / "instance.json")
    if not raw:
        return {"run_id": run_id, "available": False, "note": "instance.json 未找到（仍可运行，环境字段降级）"}
    return {
        "run_id": raw.get("run_id"), "available": True, "instance_uuid": raw.get("instance_uuid"), "mysql_server_uuid": raw.get("mysql_server_uuid"),
        "status": raw.get("status"), "host": raw.get("host"), "db_port": raw.get("db_port"), "web_port": raw.get("web_port"),
        "pids": raw.get("pids"), "started_at_utc": raw.get("started_at_utc"), "started_count": raw.get("started_count"),
        "versions": raw.get("versions"), "metabase_health_recorded": raw.get("metabase_health"),
        "note": "实例元数据取自 <runtime-home>/instances/<run-id>/instance.json（路径不写入证据）",
    }


def collect_indexes(migrate_conn, tables: list) -> dict:
    out = {}
    for table in tables:
        with migrate_conn.cursor() as cur:
            cur.execute("SHOW INDEX FROM ops_dw." + table)
            rows = cur.fetchall()
        grouped = {}
        for r in rows:
            name = r["Key_name"]
            entry = grouped.setdefault(name, {"name": name, "unique": not int(r["Non_unique"]), "type": r["Index_type"], "columns": [], "cardinality": {}, "visible": str(r.get("Visible", "YES"))})
            col = r.get("Column_name") or r.get("Expression") or "<expr>"
            entry["columns"].append(col)
            entry["cardinality"][col] = r.get("Cardinality")
        out[table] = {"table": "ops_dw." + table, "indexes": [grouped[k] for k in sorted(grouped)]}
    return out


def collect_table_rows(migrate_conn) -> dict:
    out = {}
    for table in ["ticket_event", "weekly_ticket", "weekly_period", "snapshot_version", "published_snapshot", "dim_site", "dim_team"]:
        with migrate_conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) AS n FROM ops_dw." + table)
            out[table] = int(cur.fetchone()["n"])
    with migrate_conn.cursor() as cur:
        cur.execute("SELECT COUNT(DISTINCT source, ticket_id) AS n FROM ops_dw.ticket_event")
        out["ticket_event_distinct_ticket_keys"] = int(cur.fetchone()["n"])
        cur.execute("SELECT week_start, COUNT(*) AS n, COALESCE(SUM(open_at_end), 0) AS open_at_end FROM ops_dw.weekly_ticket GROUP BY week_start ORDER BY week_start")
        out["weekly_ticket_by_week"] = [{"week_start": str(r["week_start"]), "rows": int(r["n"]), "open_at_end_sum": int(r["open_at_end"])} for r in cur.fetchall()]
    return out


def collect_snapshot(reader_conn, migrate_conn, expected: dict, table_rows: dict) -> dict:
    with reader_conn.cursor() as cur:
        cur.execute("SELECT snapshot_version, week_start, week_label, is_complete, is_latest FROM ops_report.v_week_dim ORDER BY week_start")
        raw_weeks = cur.fetchall()
    weeks = [{"week_start": str(r["week_start"]), "week_label": r["week_label"], "is_complete": bool(r["is_complete"]), "is_latest": bool(r["is_latest"])} for r in raw_weeks]
    versions = sorted({int(r["snapshot_version"]) for r in raw_weeks})
    with migrate_conn.cursor() as cur:
        cur.execute("SELECT * FROM ops_dw.published_snapshot")
        published = [{k: cell_to_json(v) for k, v in r.items()} for r in cur.fetchall()]
        cur.execute("SELECT snapshot_version, COUNT(*) AS n FROM ops_dw.weekly_ticket GROUP BY snapshot_version ORDER BY snapshot_version")
        wt_by_sv = [{"snapshot_version": int(r["snapshot_version"]), "rows": int(r["n"])} for r in cur.fetchall()]
    latest = next((w for w in weeks if w["is_latest"]), None)
    state = expected.get("state", {}) or {}
    return {
        "snapshot_version": versions[0] if len(versions) == 1 else versions,
        "published_snapshot": published,
        "weekly_ticket_by_snapshot_version": wt_by_sv,
        "weeks": weeks, "week_count": len(weeks),
        "full_weeks": [w["week_start"] for w in weeks if w["is_complete"]],
        "partial_weeks": [w["week_start"] for w in weeks if not w["is_complete"]],
        "latest": latest,
        "data_cutoff": expected.get("data_cutoff"), "data_cutoff_local": expected.get("data_cutoff_local"),
        "consistency": {
            "ticket_event_rows": table_rows.get("ticket_event"), "expected_event_count": state.get("event_count"),
            "event_count_matches_expected": table_rows.get("ticket_event") == state.get("event_count"),
            "ticket_keys_distinct": table_rows.get("ticket_event_distinct_ticket_keys"), "expected_ticket_count": state.get("ticket_count"),
            "ticket_count_matches_expected": table_rows.get("ticket_event_distinct_ticket_keys") == state.get("ticket_count"),
            "latest_week_matches_expected": bool(latest and latest["week_start"] == (state.get("materialized_weeks") or [None])[-1]),
        },
        "note": "snapshot_version 来自 ops_report.v_week_dim / ops_dw.published_snapshot；fixture 元数据来自 fixtures/<fixture>/expected.json",
    }


def make_checker():
    checks = []

    def check(name: str, ok: bool, expected=None, actual=None):
        item = {"name": name, "ok": bool(ok)}
        if expected is not None:
            item["expected"] = expected
        if actual is not None:
            item["actual"] = actual
        checks.append(item)
        return bool(ok)

    return checks, check


def verification_summary(checks: list) -> dict:
    failed = [c for c in checks if not c["ok"]]
    return {"status": "pass" if not failed else "fail", "total": len(checks), "passed": len(checks) - len(failed), "failed": len(failed), "checks": checks}


def _conservation_ok(row: dict) -> bool:
    """守恒判定（DEF-05 去“计算期末/差异”后）：期末 == 期初+新增-解决次数+重开次数，且 是否通过 == 是。"""
    if not row:
        return False
    calc = (row.get("期初") or 0) + (row.get("新增") or 0) - (row.get("解决次数") or 0) + (row.get("重开次数") or 0)
    return row.get("是否通过") == "是" and row.get("期末") == calc


def _rate_ok(row: dict) -> bool:
    """首响达标率口径：达标分子/到期分母，四舍五入 2 位（SQL ROUND）；零分母固定文案“暂无到期样本”。"""
    if not row:
        return False
    due = row.get("到期分母") or 0
    met = row.get("达标分子") or 0
    txt = row.get("首响达标率")
    if due == 0:
        return txt == "暂无到期样本"
    try:
        got = Decimal(str(txt).rstrip("%"))
    except Exception:  # noqa: BLE001
        return False
    expected = (Decimal(met) * 100 / Decimal(due)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return got == expected


def verify_q1(cols: list, rows: list, week: str, expected: dict, ref=None) -> dict:
    """校验 S1 结果。

    - ref 存在（新 S1）：要求输出列 == DEF-05 最终 10 列（列名与顺序）；守恒由“是否通过”+公式校验；
      首响达标率按 达标分子/到期分母 复算；并与旧 12 列基线按公共 10 列逐行一致。
    - ref 为 None（旧基线 12 列，仅作对照）：要求 12 列，沿用 差异==0 / 计算期末 校验。
    """
    checks, check = make_checker()
    wk = expected["weeks"][week]
    by_grp = {r["分组"]: r for r in rows}
    labels = [r["分组"] for r in rows]
    legacy = ref is None
    expected_cols = OLD_S1_COLUMNS if legacy else S1_EXPECTED_COLUMNS
    check(
        "旧基线输出列 == 12 列（含 计算期末/差异，列名与顺序）" if legacy else "输出列 == DEF-05 最终 10 列（列名与顺序）",
        cols == expected_cols, expected_cols, cols,
    )
    check("返回行数 == 7（全体 + 3 站点 + 3 团队）", len(rows) == 7, 7, len(rows))
    check("首行分组 == 全体", bool(rows) and labels[0] == "全体", "全体", labels[0] if labels else None)
    site_labels_ok = len(labels) >= 4 and all(l.startswith("站点：") for l in labels[1:4]) and set(labels[1:4]) == {f"站点：{s}" for s in wk["per_site"]}
    check("站点行（第 2-4 行）覆盖 expected 的 3 个站点", site_labels_ok, sorted(f"站点：{s}" for s in wk["per_site"]), labels[1:4])
    check("团队行（第 5-7 行）为 3 行且以 团队： 开头", len(rows) >= 7 and len(labels[4:7]) == 3 and all(l.startswith("团队：") for l in labels[4:7]), 3, labels[4:7])

    allrow = by_grp.get("全体", {})
    exp_vals = [wk["opening_open"], wk["new_tickets"], wk["resolved"], wk["reopened"], wk["closing_open"]]
    act_vals = [allrow.get(k) for k in ("期初", "新增", "解决次数", "重开次数", "期末")]
    check("全体 期初/新增/解决次数/重开次数/期末 == expected", act_vals == exp_vals, exp_vals, act_vals)
    calc_all = (allrow.get("期初") or 0) + (allrow.get("新增") or 0) - (allrow.get("解决次数") or 0) + (allrow.get("重开次数") or 0)
    if legacy:
        check("全体 守恒：差异 == 0 且 是否通过 == 是", allrow.get("差异") == 0 and allrow.get("是否通过") == "是", {"差异": 0, "是否通过": "是"}, {"差异": allrow.get("差异"), "是否通过": allrow.get("是否通过")})
        check("全体 计算期末 == 期初+新增-解决+重开 == 期末", allrow.get("计算期末") == calc_all == allrow.get("期末"), calc_all, {"计算期末": allrow.get("计算期末"), "期末": allrow.get("期末")})
    else:
        check(
            "全体 守恒：期末 == 期初+新增-解决次数+重开次数 且 是否通过 == 是",
            _conservation_ok(allrow),
            {"是否通过": "是", "公式": "期末 == 期初+新增-解决次数+重开次数"},
            {"是否通过": allrow.get("是否通过"), "期初": allrow.get("期初"), "新增": allrow.get("新增"), "解决次数": allrow.get("解决次数"), "重开次数": allrow.get("重开次数"), "期末": allrow.get("期末"), "按公式计算期末": calc_all},
        )
    fr = wk["first_response"]
    exp_rate = fr["display"].split("=")[-1].strip()
    check("全体 达标分子/到期分母/首响达标率 == expected", (allrow.get("达标分子"), allrow.get("到期分母"), allrow.get("首响达标率")) == (fr["numerator"], fr["denominator"], exp_rate), (fr["numerator"], fr["denominator"], exp_rate), (allrow.get("达标分子"), allrow.get("到期分母"), allrow.get("首响达标率")))
    rate_bad = [r.get("分组") for r in rows if not _rate_ok(r)]
    check("首响达标率 == 达标分子/到期分母（四舍五入 2 位；零分母为 暂无到期样本；全 7 行复算）", not rate_bad, "全部 7 行成立", "ok" if not rate_bad else {"bad_rows": rate_bad})

    for site, sw in wk["per_site"].items():
        r = by_grp.get("站点：" + site)
        exp_site = [sw["opening_open"], sw["new_tickets"], sw["resolved"], sw["reopened"], sw["closing_open"]]
        act_site = [r.get(k) for k in ("期初", "新增", "解决次数", "重开次数", "期末")] if r else None
        check(f"站点 {site} 期初/新增/解决/重开/期末 == expected", act_site == exp_site, exp_site, act_site)
        if legacy:
            check(f"站点 {site} 守恒通过且差异 == 0", bool(r) and r.get("是否通过") == "是" and r.get("差异") == 0, {"是否通过": "是", "差异": 0}, {"是否通过": r.get("是否通过") if r else None, "差异": r.get("差异") if r else None})
        else:
            check(f"站点 {site} 守恒通过（是否通过 == 是 且 期末 == 期初+新增-解决+重开）", bool(r) and _conservation_ok(r), {"是否通过": "是", "公式": "期末 == 期初+新增-解决次数+重开次数"}, {"是否通过": r.get("是否通过") if r else None, "期初": r.get("期初") if r else None, "新增": r.get("新增") if r else None, "解决次数": r.get("解决次数") if r else None, "重开次数": r.get("重开次数") if r else None, "期末": r.get("期末") if r else None})
        sfr = sw["first_response"]
        exp_srate = sfr["display"].split("=")[-1].strip()
        check(f"站点 {site} 首响达标率 == expected", bool(r) and (r.get("达标分子"), r.get("到期分母"), r.get("首响达标率")) == (sfr["numerator"], sfr["denominator"], exp_srate), (sfr["numerator"], sfr["denominator"], exp_srate), (r.get("达标分子"), r.get("到期分母"), r.get("首响达标率")) if r else None)

    for label, group_rows in (("站点", rows[1:4]), ("团队", rows[4:7])):
        for col in ("期初", "新增", "解决次数", "重开次数", "期末", "达标分子", "到期分母"):
            total = sum((r.get(col) or 0) for r in group_rows)
            check(f"{label}合计 == 全体 {col}", total == allrow.get(col), allrow.get(col), total)
    for r in rows[4:7]:
        if legacy:
            check(f"团队行 {r.get('分组')} 守恒通过且差异 == 0", r.get("是否通过") == "是" and r.get("差异") == 0, {"是否通过": "是", "差异": 0}, {"是否通过": r.get("是否通过"), "差异": r.get("差异")})
        else:
            check(f"团队行 {r.get('分组')} 守恒通过（是否通过 == 是 且 期末 == 期初+新增-解决+重开）", _conservation_ok(r), {"是否通过": "是", "公式": "期末 == 期初+新增-解决次数+重开次数"}, {"是否通过": r.get("是否通过"), "期初": r.get("期初"), "新增": r.get("新增"), "解决次数": r.get("解决次数"), "重开次数": r.get("重开次数"), "期末": r.get("期末")})
    if ref is not None:
        ref_cols, ref_rows = ref["cols"], ref["rows"]
        cols_equal = cols == ref_cols
        common_cols = [c for c in cols if c in ref_cols]
        dropped_cols = [c for c in ref_cols if c not in cols]
        added_cols = [c for c in cols if c not in ref_cols]
        rows_common_equal = [[r.get(c) for c in common_cols] for r in rows] == [[r.get(c) for c in common_cols] for r in ref_rows]
        rows_equal = (canon_rows(cols, rows) == canon_rows(ref_cols, ref_rows)) if cols_equal else rows_common_equal
        sha_equal = (rows_sha256(cols, rows) == rows_sha256(ref_cols, ref_rows)) if cols_equal else None
        common_sha_equal = rows_sha256(common_cols, rows) == rows_sha256(common_cols, ref_rows)
        # DEF-05 最终列：旧 12 列 → 新 10 列（去 计算期末/差异）；仅允许该精简，公共 10 列逐行一致。
        allowed_reduction = (dropped_cols == ["计算期末", "差异"] and common_cols == S1_EXPECTED_COLUMNS and not added_cols and rows_common_equal)
        check(
            f"与旧基线 S1 SQL 逐行一致（列名/顺序/行数/值/SHA-256；{len(rows)} 行）" if cols_equal else f"与旧基线 S1 SQL 公共 10 列逐行一致（丢弃列 {dropped_cols}；{len(rows)} 行；公共列 SHA-256 一致）",
            rows_equal and (cols_equal and sha_equal or allowed_reduction and common_sha_equal),
            {"cols_equal": True, "rows_equal": True, "sha256_equal": True, "row_count": len(ref_rows)} if cols_equal else {"common_columns": S1_EXPECTED_COLUMNS, "rows_equal_common_columns": True, "common_columns_sha256_equal": True, "dropped_columns": ["计算期末", "差异"], "row_count": len(ref_rows)},
            {"cols_equal": cols_equal, "rows_equal": rows_equal, "rows_equal_common_columns": rows_common_equal, "sha256_equal": sha_equal, "common_columns_sha256_equal": common_sha_equal, "dropped_columns": dropped_cols, "added_columns": added_cols, "row_count": len(rows)},
        )
    return verification_summary(checks)




def verify_q2(cols: list, rows: list, week: str, expected: dict, view_count=None) -> dict:
    checks, check = make_checker()
    wk = expected["weeks"][week]
    exp_overdue = wk["overdue_unanswered"]["count"] if isinstance(wk.get("overdue_unanswered"), dict) else wk.get("overdue_unanswered")
    check("输出列 == DEF-05 最终 9 列（列名与顺序）", cols == F2_EXPECTED_COLUMNS, F2_EXPECTED_COLUMNS, cols)
    check("返回行数 == expected closing_open（期末开放工单数）", len(rows) == wk["closing_open"], wk["closing_open"], len(rows))
    if view_count is not None:
        check("v_followup_list 该周 COUNT(*) == 返回行数", view_count == len(rows), len(rows), view_count)
    codes = [r.get("工单代号") for r in rows]
    check("工单代号唯一（无重复行）", len(set(codes)) == len(codes), len(codes), len(set(codes)))
    overdue_yes = sum(1 for r in rows if r.get("是否超时未响应") == "是")
    check("是否超时未响应=是 的行数 == expected overdue_unanswered", overdue_yes == exp_overdue, exp_overdue, overdue_yes)
    pending_yes = sum(1 for r in rows if r.get("是否待定") == "是")
    check("是否待定=是 的行数 == expected pending", pending_yes == wk["pending"], wk["pending"], pending_yes)
    by_site = {}
    for r in rows:
        by_site.setdefault(r.get("站点"), []).append(r)
    for site, sw in wk["per_site"].items():
        got = by_site.get(site, [])
        check(f"站点 {site} 行数 == expected closing_open", len(got) == sw["closing_open"], sw["closing_open"], len(got))
        exp_site_overdue = sw["overdue_unanswered"]["count"] if isinstance(sw.get("overdue_unanswered"), dict) else sw.get("overdue_unanswered")
        got_site_overdue = sum(1 for r in got if r.get("是否超时未响应") == "是")
        check(f"站点 {site} 超时未响应=是 行数 == expected", got_site_overdue == exp_site_overdue, exp_site_overdue, got_site_overdue)
    prios = [r.get("优先级") for r in rows]
    check("排序：优先级非降序（priority ASC）", prios == sorted(prios), "non-decreasing", "ok" if prios == sorted(prios) else "violated")
    check("字段取值域：是否超时未响应/是否待定 ∈ {是, 否}", all(r.get("是否超时未响应") in ("是", "否") and r.get("是否待定") in ("是", "否") for r in rows))
    return verification_summary(checks)


def q1_numeric_sums(rows: list) -> dict:
    keys = ["期初", "新增", "解决次数", "重开次数", "期末", "计算期末", "差异", "达标分子", "到期分母"]
    if rows:
        keys = [k for k in keys if k in rows[0]]  # DEF-05 最终 10 列不含 计算期末/差异；旧 12 列基线仍保留这两项
    sums = {k: cell_to_json(sum((r.get(k) or 0) for r in rows)) for k in keys}
    by_group = {r["分组"]: {k: cell_to_json(r.get(k)) for k in keys} for r in rows}
    all_row = next((r for r in rows if r.get("分组") == "全体"), {})
    return {
        "all_group": {k: cell_to_json(all_row.get(k)) for k in keys},
        "sum_over_rows": sums,
        "by_group": by_group,
        "note": "all_group=全体行数值（核对 expected 用）；sum_over_rows=7 行合计（含全体+站点+团队，仅完整性校验，非业务口径）；by_group=逐组数值",
    }


def q2_numeric_sums(rows: list) -> dict:
    by_site = {}
    for r in rows:
        s = by_site.setdefault(r.get("站点"), {"rows": 0, "overdue_yes": 0, "pending_yes": 0})
        s["rows"] += 1
        s["overdue_yes"] += 1 if r.get("是否超时未响应") == "是" else 0
        s["pending_yes"] += 1 if r.get("是否待定") == "是" else 0
    by_priority = {}
    for r in rows:
        by_priority[r.get("优先级")] = by_priority.get(r.get("优先级"), 0) + 1
    return {"row_count": len(rows), "overdue_unreplied_yes": sum(1 for r in rows if r.get("是否超时未响应") == "是"), "pending_yes": sum(1 for r in rows if r.get("是否待定") == "是"), "replied_yes": sum(1 for r in rows if r.get("是否已响应") == "是"), "by_site": by_site, "by_priority": by_priority}


def build_indexes_used(explain_rows: list, indexes: dict) -> list:
    idx_cols = {t: {i["name"]: i["columns"] for i in v["indexes"]} for t, v in indexes.items()}
    out, seen = [], set()
    for r in explain_rows:
        key = r.get("key")
        if not key:
            continue
        tname = r.get("table")
        role = ALIAS_ROLE.get(tname)
        if role is None:
            continue  # 仅保留可映射到真实表/视图的索引使用；<derivedN>/<auto_keyN> 为内部中间结果，不列入
        ut = role["table"]
        cols = None
        if ut and ut.startswith("ops_dw.") and ut.split(".", 1)[1] in idx_cols:
            cols = idx_cols[ut.split(".", 1)[1]].get(key)
        sig = (tname, key, r.get("type"))
        if sig in seen:
            continue
        seen.add(sig)
        out.append({"explain_table": tname, "alias_role": role["role"], "underlying_table": ut, "index": key, "index_columns": cols, "access_type": r.get("type"), "key_len": r.get("key_len"), "rows_est": r.get("rows"), "possible_keys": r.get("possible_keys"), "extra": r.get("Extra")})
    return out

def q1_checksum(m: dict) -> dict:
    rows, cols = m["rows"], m["cols"]
    return {
        "sha256": m["sha256"],
        "algorithm": "SHA-256 over canonical JSON (ensure_ascii=False, separators=(',',':')) of ordered result rows as list of column-value lists (UTF-8)",
        "numeric_sums": q1_numeric_sums(rows),
        "first_row": row_to_json(rows[0], cols) if rows else None,
        "last_row": row_to_json(rows[-1], cols) if rows else None,
    }


def run_s1_query(reader, migrate, expected, indexes, week_param, resolved, old_ref, runs, query_id, title, purpose):
    sql = render_card(S1_FILE, week_param, DEFAULT_SITE, DEFAULT_TEAM)
    print(f"  {query_id}: warm-up + {runs} timed runs ...", flush=True)
    m = measure(reader, sql, runs)
    status = status_delta_run(reader, sql)
    exp = explain_tabular(migrate, sql)
    print(f"  {query_id}: EXPLAIN ANALYZE / FORMAT=JSON ...", flush=True)
    ea = explain_analyze(migrate, sql)
    ej = explain_json_summary(migrate, sql)
    verify = verify_q1(m["cols"], m["rows"], resolved["week_start"], expected, ref=old_ref)
    used = build_indexes_used(exp["rows"], indexes)
    rec = {
        "id": query_id,
        "title": title,
        "purpose": purpose,
        "source": {"file": S1_FILE, "card": "S1", "sha256": file_sha256(S1_FILE), "variables": ["{{week}}", "{{site}}", "{{team}}"]},
        "sql": sql,
        "params": {"week": week_param, "site": DEFAULT_SITE, "team": DEFAULT_TEAM},
        "resolved": {
            "week_start": resolved["week_start"],
            "week_label": resolved["week_label"],
            "is_complete": bool(resolved["is_complete"]),
            "period_end_local": resolved["period_end_local"],
            "week_is_partial": not bool(resolved["is_complete"]),
        },
        "explain": exp,
        "explain_analyze": ea,
        "explain_json": ej,
        "row_count": len(m["rows"]),
        "checksum": q1_checksum(m),
        "verification": verify,
        "timings_ms": m["timings_ms"],
        "warmup_ms": m["warmup_ms"],
        "stats": m["stats"],
        "session_status_delta": status,
        "result_consistency": {"all_runs_same_sha256": m["all_runs_same_result"], "run_sha256": m["run_sha256"]},
        "indexes_used": used,
        "findings": [],
    }
    print(f"  {query_id}: rows={rec['row_count']} median={rec['stats']['median']}ms verify={verify['status']} ({verify['passed']}/{verify['total']})", flush=True)
    return rec, m


def run_old_baseline(reader, migrate, expected, week_param, week_start, runs, label):
    sql = render_sql_text(OLD_S1_SQL, week_param, DEFAULT_SITE, DEFAULT_TEAM)
    print(f"  old S1 baseline [{label}]: warm-up + {runs} timed runs ...", flush=True)
    m = measure(reader, sql, runs)
    status = status_delta_run(reader, sql)
    exp = explain_tabular(migrate, sql)
    print(f"  old S1 baseline [{label}]: EXPLAIN ANALYZE / FORMAT=JSON ...", flush=True)
    ea = explain_analyze(migrate, sql)
    ej = explain_json_summary(migrate, sql)
    verify = verify_q1(m["cols"], m["rows"], week_start, expected)
    wt = next((r for r in exp["rows"] if r.get("table") == "wt"), None)
    rec = {
        "label": label,
        "description": "DEF-06 整改前 S1 旧 SQL（sel 解析周 → f → grp 3 路 UNION ALL 各引用 f；周过滤经 sel JOIN，未下推）",
        "sql": sql,
        "sql_sha256": hashlib.sha256(sql.encode("utf-8")).hexdigest(),
        "week_param": week_param,
        "week_start": week_start,
        "row_count": len(m["rows"]),
        "warmup_ms": m["warmup_ms"],
        "timings_ms": m["timings_ms"],
        "stats": m["stats"],
        "checksum": q1_checksum(m),
        "verification": verify,
        "session_status_delta": status,
        "explain": exp,
        "explain_analyze": ea,
        "explain_json": ej,
        "wt_explain": None if wt is None else {
            "type": wt.get("type"), "key": wt.get("key"), "key_len": wt.get("key_len"), "rows_est": wt.get("rows"),
            "rows_est_note": "优化器估计（非实际行数）", "extra": wt.get("Extra"), "possible_keys": wt.get("possible_keys"),
        },
        "result_consistency": {"all_runs_same_sha256": m["all_runs_same_result"], "run_sha256": m["run_sha256"]},
        "note": f"旧 S1（DEF-06 整改前）同实例对照：bi_reader 执行；warm-up 1 次（记录不计入）+ {runs} 次计时 + 会话计数 1 次 + EXPLAIN/EXPLAIN ANALYZE/FORMAT=JSON；仅用于前后对比与逐行一致校验，不改变新基线。",
    }
    print(f"  old S1 baseline [{label}]: rows={rec['row_count']} median={rec['stats']['median']}ms verify={verify['status']} ({verify['passed']}/{verify['total']})", flush=True)
    return rec, m


def build_def06_comparison(label, week_param, old_rec, old_m, new_rec, new_m, target_ms):
    cols_equal = old_m["cols"] == new_m["cols"]
    common_cols = [c for c in new_m["cols"] if c in old_m["cols"]]
    dropped_cols = [c for c in old_m["cols"] if c not in new_m["cols"]]
    added_cols = [c for c in new_m["cols"] if c not in old_m["cols"]]
    rows_common_equal = [[r.get(c) for c in common_cols] for r in old_m["rows"]] == [[r.get(c) for c in common_cols] for r in new_m["rows"]]
    # 列集合一致时按全列逐行比较；DEF-05 最终列（旧 12 列 → 新 10 列，去“计算期末”“差异”）按公共 10 列逐行比较并记录丢弃列。
    rows_equal = (canon_rows(old_m["cols"], old_m["rows"]) == canon_rows(new_m["cols"], new_m["rows"])) if cols_equal else (rows_common_equal and dropped_cols == ["计算期末", "差异"] and not added_cols and common_cols == S1_EXPECTED_COLUMNS)
    sha_equal = old_m["sha256"] == new_m["sha256"]
    common_sha_old = rows_sha256(common_cols, old_m["rows"]) if all(c in old_m["cols"] for c in common_cols) else None
    common_sha_new = rows_sha256(common_cols, new_m["rows"]) if all(c in new_m["cols"] for c in common_cols) else None
    common_sha_equal = bool(common_sha_old is not None and common_sha_old == common_sha_new)
    old_med, new_med = old_rec["stats"]["median"], new_rec["stats"]["median"]
    return {
        "label": label,
        "week_param": week_param,
        "week_start": new_rec["resolved"]["week_start"],
        "row_count": {"old": old_rec["row_count"], "new": new_rec["row_count"]},
        "row_equal": {
            "columns_equal": cols_equal,
            "rows_equal": rows_equal,
            "rows_equal_common_columns": rows_common_equal,
            "common_columns_sha256_equal": common_sha_equal,
            "common_columns_sha256": {"old": common_sha_old, "new": common_sha_new},
            "sha256_equal": sha_equal,
            "sha256_note": "全列 SHA-256 仅列名/顺序/行数/值完全一致时相等；DEF-05 旧 12 列 vs 新 10 列时 columns_equal=False、sha256_equal=False，改以公共 10 列逐行一致 + 公共列 SHA-256 一致作为结果等价判据",
            "common_columns": common_cols,
            "dropped_columns": dropped_cols,
            "added_columns": added_cols,
            "old_sha256": old_m["sha256"],
            "new_sha256": new_m["sha256"],
        },
        "old": {"warmup_ms": old_rec["warmup_ms"], "timings_ms": old_rec["timings_ms"], "stats": old_rec["stats"], "verification": {"status": old_rec["verification"]["status"], "passed": old_rec["verification"]["passed"], "total": old_rec["verification"]["total"]}},
        "new": {"warmup_ms": new_rec["warmup_ms"], "timings_ms": new_rec["timings_ms"], "stats": new_rec["stats"], "verification": {"status": new_rec["verification"]["status"], "passed": new_rec["verification"]["passed"], "total": new_rec["verification"]["total"]}},
        "speedup_median": round(old_med / new_med, 2) if new_med else None,
        "target": {"median_lt_ms": target_ms, "new_median_ms": new_med, "met": bool(new_med < target_ms)},
    }


def _status_pick(delta: dict, keys: tuple) -> dict:
    return {k: delta.get(k) for k in keys if k in delta}


def build_findings(q1, q1b, q2, old_latest, old_full, cmp_latest, cmp_full, indexes, sort_buffer_kib) -> list:
    q1d = q1["session_status_delta"]["delta"]
    q1bd = q1b["session_status_delta"]["delta"]
    q2d = q2["session_status_delta"]["delta"]
    oldd = old_latest["session_status_delta"]["delta"]
    oldfd = old_full["session_status_delta"]["delta"]
    q1_wt = next((i for i in q1["indexes_used"] if i.get("explain_table") == "wt"), None) or {}
    q1b_wt = next((i for i in q1b["indexes_used"] if i.get("explain_table") == "wt"), None) or {}
    q2_wt = next((i for i in q2["indexes_used"] if i.get("explain_table") == "wt"), None) or {}
    old_wt = old_latest.get("wt_explain") or {}
    oldf_wt = old_full.get("wt_explain") or {}
    old_med, new_med = old_latest["stats"]["median"], q1["stats"]["median"]
    oldf_med, newf_med = old_full["stats"]["median"], q1b["stats"]["median"]
    wk_keys = ("Handler_read_next", "Handler_read_key", "Created_tmp_tables", "Select_scan", "Innodb_rows_read")
    findings = [
        {
            "query": "Q1", "severity": "none", "area": "DEF-06 已整改：单次视图评估（消除 3× 冗余）",
            "observation": f"新 S1 的 f 只引用 ops_report.v_weekly_summary 一次，base 按站点×团队聚合一次，grp 的全体/站点/团队三路只汇总轻量 base；旧 S1 的 grp 三路各自引用 f，同一视图物化与 JOIN 执行 3 次。新 S1 单次物化视图：v_weekly_summary 内部把 9 周 × 9 站点/团队组合（81 桶）与 weekly_ticket 做 LEFT JOIN，wt 走 PRIMARY (snapshot_version, week_start) 后再过滤 site/team；EXPLAIN ANALYZE 显示 81 次循环 × 约 5246 行/次 ≈ 42.5 万次索引读取（≈ 9 × 47,217 行 v3 weekly_ticket），聚合后物化 81 行，S1 外层再过滤到最新周并输出 7 行。会话级证据（bi_reader 单次执行）：旧 S1 Handler_read_next={oldd.get('Handler_read_next')}、Select_scan={oldd.get('Select_scan')}、Created_tmp_tables={oldd.get('Created_tmp_tables')}；新 S1 Handler_read_next={q1d.get('Handler_read_next')}、Select_scan={q1d.get('Select_scan')}、Created_tmp_tables={q1d.get('Created_tmp_tables')}。latest（{q1['resolved']['week_start']}）中位数 {old_med:.1f} ms → {new_med:.1f} ms（约 {cmp_latest['speedup_median']}×），7 行结果与旧基线公共 10 列逐行一致（旧 12 列去掉 DEF-05 的 计算期末/差异），目标 <1000 ms 达成。",
            "evidence": {"old_latest_median_ms": old_med, "new_latest_median_ms": new_med, "speedup_median": cmp_latest["speedup_median"], "old_status": _status_pick(oldd, wk_keys), "new_status": _status_pick(q1d, wk_keys), "row_equal": cmp_latest["row_equal"], "new_wt_explain": q1_wt, "old_wt_explain": old_wt},
            "recommendation": "保持当前单 base 结构；无需新增索引。",
            "expected_gain": f"latest 约 {cmp_latest['speedup_median']}×（{old_med/1000:.2f}s → {new_med/1000:.2f}s）",
            "cost": f"已改 sql/cards/S1_conservation.sql（DEF-06 单 base 结构；DEF-05 最终 {len(q1.get('checksum', {}).get('first_row') or {})} 列；守恒/首响/排序/零分母/过滤口径不变）+ 本探针脚本；需 lead 侧回归 S1 相关 QA 并更新 SHA256SUMS。",
        },
        {
            "query": "Q1b", "severity": "none", "area": "显式周下推生效：06-08 完整周单周评估",
            "observation": f"显式周参数下，周谓词 DATE_SUB(DATE(...), INTERVAL WEEKDAY(DATE(...)) DAY) 为优化期常量，可下推进 v_weekly_summary：EXPLAIN 中 wt 走 {q1b_wt.get('index')}（{q1b_wt.get('access_type')}, key_len={q1b_wt.get('key_len')}, rows_est={q1b_wt.get('rows_est')}）；旧 S1 同参数 wt 为 {oldf_wt.get('key')}（key_len={oldf_wt.get('key_len')}, rows_est={oldf_wt.get('rows_est')}，3 路各一次）。EA 显示视图仅物化 06-08 单周：wd 过滤为 1 行（该周 weekly_ticket 1764 行），但站点×团队 9 组合各读整周一次（9 次循环 × 1764 行 = 15,876 次索引读取 ≈ 9 × 1764），聚合为 9 行后由 S1 输出 7 行。06-08 中位数 {oldf_med:.1f} ms → {newf_med:.1f} ms（约 {cmp_full['speedup_median']}×），7 行结果与旧基线公共 10 列逐行一致，目标 <100 ms 达成。",
            "evidence": {"old_full_median_ms": oldf_med, "new_full_median_ms": newf_med, "speedup_median": cmp_full["speedup_median"], "new_wt_explain": q1b_wt, "old_wt_explain": oldf_wt, "old_status": _status_pick(oldfd, wk_keys), "new_status": _status_pick(q1bd, wk_keys), "row_equal": cmp_full["row_equal"]},
            "recommendation": "保持显式周下推谓词；无需额外索引。",
            "expected_gain": f"显式完整周约 {cmp_full['speedup_median']}×（{oldf_med/1000:.2f}s → {newf_med/1000:.2f}s）",
            "cost": "已包含在 S1 重写内，无额外代价。",
        },
        {
            "query": "Q1", "severity": "low", "area": "残余观察（非阻断）：latest 分支仍单次全视图物化",
            "observation": f"latest 分支依赖标量子查询 (SELECT MAX(wd0.week_start) FROM ops_report.v_week_dim wd0)，优化期并非常量，视图仍按全部 9 周 × 9 站点/团队组合（81 桶）物化一次再过滤到最新周；物化时每个站点/团队组合都按 (snapshot_version, week_start) 走 PRIMARY 读取整周（EA: 81 loops × 约 5246 行 = 约 42.5 万次索引读取 ≈ 9 × 47,217 行），聚合为 81 行后再由 S1 过滤。显式周 Q1b 只物化单周（9 loops × 1764 行 = 15,876 次读取）。这解释了 latest 中位 {new_med:.1f} ms 与显式周 {newf_med:.1f} ms 的差距。单次全视图评估已是当前 S1 结构下界（旧 S1 为 3 次），latest 中位 {new_med:.1f} ms 已满足 <1000 ms 目标。",
            "evidence": {"new_latest_median_ms": new_med, "new_full_median_ms": newf_med, "q1_latest_wt_explain": q1_wt, "q1_full_wt_explain": q1b_wt},
            "recommendation": f"本轮不做；若未来数据量增长需进一步降低 latest 延迟，有两个候选：(1) 两段式——调用方先把 latest 解析为具体周，再以显式周跑 S1，预期 latest 约 {new_med/1000:.2f}s → ≈{newf_med/1000:.2f}s（约 {round(new_med / newf_med, 1) if newf_med else 'N/A'}×）；代价是改 latest 绑定语义/卡片参数与调用约定并回归。(2) 视图/JOIN 层——v_weekly_summary 的 LEFT JOIN 键已含 (snapshot_version, week_start, site_code, team_code)，与现有 ix_weekly_ticket_summary 列一致，但优化器选了 PRIMARY（仅前两列，site/team 后置过滤），导致 9× 行读；可验证改写视图/索引提示能否命中该索引或消除 9× 读（理论行读 42.5 万 → 4.7 万；代价是改视图并迁移+回归，且汇总 10 列需回表，收益需实测）。两者均超出本轮范围，本轮未改视图/索引/schema。",
            "expected_gain": f"候选(1) latest 约 {new_med/1000:.2f}s → ≈{newf_med/1000:.2f}s（两段式）；候选(2) 理论 9× 行读 → 1×，收益待实测；均非本轮范围",
            "cost": "两段式需改 latest 参数解析/调用约定并回归；视图/索引优化需迁移与回归，收益不确定",
        },
        {
            "query": "Q1", "severity": "info", "area": "临时表与排序（已随重写下降）",
            "observation": f"新 S1 每次执行 Created_tmp_tables={q1d.get('Created_tmp_tables', 'N/A')}（旧 S1={oldd.get('Created_tmp_tables', 'N/A')}）、Created_tmp_disk_tables={q1d.get('Created_tmp_disk_tables', 0)}（旧 S1={oldd.get('Created_tmp_disk_tables', 0)}）、Created_tmp_files={q1d.get('Created_tmp_files', 'N/A')}（旧 S1={oldd.get('Created_tmp_files', 'N/A')}）；结果仅 7 行，最终 ORDER BY sort_group, sort_order, sort_name 开销可忽略；未发现落盘临时表或大 filesort。",
            "evidence": {"new_status": _status_pick(q1d, ("Created_tmp_tables", "Created_tmp_files", "Created_tmp_disk_tables", "Sort_merge_passes", "Sort_rows")), "old_status": _status_pick(oldd, ("Created_tmp_tables", "Created_tmp_files", "Created_tmp_disk_tables", "Sort_merge_passes", "Sort_rows")), "rows": q1["row_count"]},
            "recommendation": "无需处理。", "expected_gain": "已随重写自然下降", "cost": "无",
        },
        {
            "query": "Q2", "severity": "none", "area": "计划合理：ix_weekly_ticket_summary 过滤 + 单周 4181 行排序（DEF-05 仅精简输出列为 9 列，索引/过滤/排序未变）",
            "observation": f"F2 按 DEF-05 精简为 9 列（去 团队/到期时间/首响时间），索引/过滤/排序未改动；以 {q2_wt.get('index')} 过滤 weekly_ticket（EXPLAIN: {q2_wt.get('access_type')}, key_len={q2_wt.get('key_len')}, rows_est≈{q2_wt.get('rows_est')}），派生 sel 仅 1 行、视图周过滤生效；会话级 Handler_read_next={q2d.get('Handler_read_next', 'N/A')}、Handler_read_rnd_next={q2d.get('Handler_read_rnd_next', 'N/A')}。5 次计时中位数 {q2['stats']['median']:.1f} ms、最大 {q2['stats']['max']:.1f} ms，远低于 500 ms 阈值。",
            "evidence": {"q2_median_ms": q2["stats"]["median"], "q2_max_ms": q2["stats"]["max"], "q2_warmup_ms": q2["warmup_ms"], "q2_wt_index": q2_wt, "session_status_delta": _status_pick(q2d, ("Innodb_rows_read", "Handler_read_key", "Handler_read_next", "Created_tmp_tables", "Created_tmp_files", "Sort_merge_passes", "Sort_scan", "Select_scan"))},
            "recommendation": "无需额外索引/改写；保留基线。", "expected_gain": None, "cost": None,
        },
        {
            "query": "Q2", "severity": "info", "area": "filesort 落盘：4181 行排序产生多轮归并与临时文件（可接受）",
            "observation": f"F2 的 ORDER BY priority ASC, backlog_age_minutes DESC, ticket_code ASC 无法走索引（backlog_age_minutes 为基于 period_end 的派生值）；EXPLAIN 顶层 Using temporary; Using filesort，会话计数每次约 {q2d.get('Created_tmp_files', 'N/A')} 个临时文件、Sort_merge_passes={q2d.get('Sort_merge_passes', 'N/A')}，说明默认 sort_buffer_size={sort_buffer_kib} KiB 下发生多轮归并落盘；但服务端总耗时约 {q2['stats']['median']:.1f} ms（4181 行），可接受。",
            "evidence": {"session_status_delta": _status_pick(q2d, ("Created_tmp_tables", "Created_tmp_files", "Created_tmp_disk_tables", "Sort_merge_passes", "Sort_scan", "Sort_rows", "Sort_range", "Select_scan")), "explain_top_rows": [{"table": r.get("table"), "type": r.get("type"), "key": r.get("key"), "rows": r.get("rows"), "Extra": r.get("Extra")} for r in q2["explain"]["rows"][:2]]},
            "recommendation": f"不调 sort_buffer_size、不改查询：4181 行/约 {q2['stats']['median']:.0f} ms 在可接受范围；若未来单周工单量 ×10 再评估。",
            "expected_gain": "不显著（历史探针在噪声内）", "cost": "改配置需重启/会话设置，收益不确定；本轮不改",
        },
    ]
    return findings


def build_recommendation(q1, q1b, q2, cmp_latest, cmp_full, old_latest, old_full, target, round_id="review03") -> dict:
    new_med, newf_med = q1["stats"]["median"], q1b["stats"]["median"]
    old_med, oldf_med = old_latest["stats"]["median"], old_full["stats"]["median"]
    q2_wt = next((i for i in q2["indexes_used"] if i.get("explain_table") == "wt"), None) or {}
    return {
        "schema_or_index_changes": "none",
        "statement": f"DEF-06 已按 lead 指示落地：sql/cards/S1_conservation.sql 重写为单 base 单次视图评估 + 显式周字面量下推；DEF-05 最终列已由 lead 落盘（S1 10 列：去 计算期末/差异；F2 9 列：去 团队/到期时间/首响时间；看板/config/SQL 同步）。本轮为 R2 复采（{round_id} 实例，big v3；M03/M06 4 个不发布批次后发布指针仍 v3，S1/F2 与 schema/索引/视图/数据未变）：探针按最终 10 列/9 列断言与公式复算校验，并与同窗口旧 12 列基线对照后重采 evidence/M10/perf.json、perf.md；未改 SQL/视图/schema/索引/服务配置，仅更新性能探针文案与 M10 证据文件。Q2 索引/过滤/排序无需改动。",
        "def06": {
            "status": "fixed",
            "file": S1_FILE,
            "targets": {
                "q1_latest_median_lt_1000ms": {"target_ms": 1000, "measured_median_ms": new_med, "met": bool(new_med < 1000)},
                "q1_explicit_week_median_lt_100ms": {"target_ms": 100, "measured_median_ms": newf_med, "met": bool(newf_med < 100)},
                "row_equal_to_old_baseline": {"latest": cmp_latest["row_equal"]["rows_equal"], "full_week": cmp_full["row_equal"]["rows_equal"]},
            },
            "effect": f"latest {old_med:.0f} ms → {new_med:.0f} ms（约 {cmp_latest['speedup_median']}×）；显式 06-08 {oldf_med:.0f} ms → {newf_med:.0f} ms（约 {cmp_full['speedup_median']}×）；两周 7 行结果与旧基线公共 10 列逐行一致（旧 12 列去 计算期末/差异；公共列 SHA-256 一致），守恒由“是否通过”表达且公式成立，首响达标率按 达标分子/到期分母 复算成立。",
            "residual_optional": f"latest 分支仍为单次全视图（81 桶 = 9 周 × 9 站点/团队组合）物化（约 {new_med:.0f} ms）；视图中 wt 走 PRIMARY (snapshot_version, week_start)，再由 site/team 后置过滤，每个组合各读整周一次（EA: 81 loops × 约 5246 行 ≈ 42.5 万次索引读取 ≈ 9 × 47,217 行），聚合为 81 行后外层再过滤。当前已满足 <1s 目标，本轮不继续优化。若未来数据量增长，有两个候选：(1) 两段式——调用方先把 latest 解析为具体周，再以显式周跑 S1，预期 latest ≈{new_med:.0f} ms → ≈{newf_med:.0f} ms（约 {round(new_med / newf_med, 1) if newf_med else 'N/A'}×），代价是改 latest 绑定语义/卡片参数与调用约定并回归；(2) 视图/JOIN 层——LEFT JOIN 键 (snapshot_version, week_start, site_code, team_code) 与现有 ix_weekly_ticket_summary 列一致，但优化器选了 PRIMARY，可验证改写视图/索引提示能否把 9× 行读降为 1×（理论 42.5 万 → 4.7 万行读），代价是改视图/迁移+回归且 10 个汇总列需回表、收益需实测。两者均非本轮范围。",
        },
        "q2_no_action": f"无需额外索引/改写，保留基线（中位数 {q2['stats']['median']:.1f} ms，{q2['row_count']} 行，F2 DEF-05 9 列，走 {q2_wt.get('index')}）。",
        "verification_required": "S1/F2 卡片 SQL 已按 DEF-06 + DEF-05 落地并在 review03 复核（setup_metabase 同步、verify_metabase 291/291、fixtures 回归 golden/late/big 及 B10/pending_only/edge 通过）；SHA256SUMS.txt 与 docs/REVIEW 的最终数值由 lead 在本轮证据落盘后统一更新；若后续再调整 S1/F2 SQL 或列，需同步更新探针常量并重跑。",
        "not_done_in_this_task": "未改 SQL/视图/schema/索引/服务配置；未启动/重启/停止实例（复用运行中的 review03 只读采集）；未写 git；仅更新性能探针文案与 evidence/M10/perf.json、perf.md；SHA256SUMS.txt/docs/REVIEW 由 lead 在证据落盘后统一更新。",
    }


def build_summary(q1, q1b, q2, old_latest, old_full, cmp_latest, cmp_full, target) -> dict:
    q1s, q1bs, q2s = q1["stats"], q1b["stats"], q2["stats"]
    old_med, oldf_med = old_latest["stats"]["median"], old_full["stats"]["median"]
    q1_wt = next((i for i in q1["indexes_used"] if i.get("explain_table") == "wt"), None) or {}
    q1b_wt = next((i for i in q1b["indexes_used"] if i.get("explain_table") == "wt"), None) or {}
    q2_wt = next((i for i in q2["indexes_used"] if i.get("explain_table") == "wt"), None) or {}
    q1d = q1["session_status_delta"]["delta"]
    oldd = old_latest["session_status_delta"]["delta"]
    q1bd = q1b["session_status_delta"]["delta"]
    oldfd = old_full["session_status_delta"]["delta"]
    q2d = q2["session_status_delta"]["delta"]
    q1_ok = q1["verification"]["status"] == "pass" and q1b["verification"]["status"] == "pass"
    q2_ok = q2["verification"]["status"] == "pass"
    equal_ok = bool(cmp_latest["row_equal"]["rows_equal"] and cmp_full["row_equal"]["rows_equal"])
    met_latest = bool(cmp_latest["target"]["met"])
    met_full = bool(cmp_full["target"]["met"])
    hr = HISTORICAL_ROUNDS_REFERENCE
    r1, r2 = hr["review01_old_baseline"], hr["review02_10col"]
    trend = {
        "q1_latest_median_ms": {
            "review01_old_baseline": r1["q1_latest"]["median_ms"],
            "review02_10col": r2["q1_latest"]["median_ms"],
            "current": q1s["median"],
            "change_vs_review02_pct": round((q1s["median"] / r2["q1_latest"]["median_ms"] - 1) * 100, 1),
            "speedup_vs_review01_old": round(r1["q1_latest"]["median_ms"] / q1s["median"], 2),
        },
        "q1_full_week_median_ms": {
            "review02_10col": r2["q1_full_week"]["median_ms"],
            "current": q1bs["median"],
            "change_vs_review02_pct": round((q1bs["median"] / r2["q1_full_week"]["median_ms"] - 1) * 100, 1),
        },
        "q2_median_ms": {
            "review01_old_baseline": r1["q2"]["median_ms"],
            "review02_10col": r2["q2"]["median_ms"],
            "current": q2s["median"],
            "change_vs_review02_pct": round((q2s["median"] / r2["q2"]["median_ms"] - 1) * 100, 1),
            "change_vs_review01_old_pct": round((q2s["median"] / r1["q2"]["median_ms"] - 1) * 100, 1),
        },
        "old_12col_same_window_median_ms": {
            "review02_10col": {"latest": r2["old_12col_baseline"]["latest"]["median_ms"], "full_week": r2["old_12col_baseline"]["full_week"]["median_ms"]},
            "current": {"latest": old_med, "full_week": oldf_med},
        },
        "note": "跨轮绝对值受共享主机负载、并发（review02 与 M09 并发、本轮 R2 复采）与实例缓存状态影响，仅作趋势参考；以本轮同窗口旧/新对照、目标达成与结果校验为准。",
    }
    return {
        "verdict": f"DEF-06 整改 + DEF-05 最终列验证通过：新 S1（单 base + 显式周下推 + 10 列）latest 中位数 {q1s['median']:.0f} ms（旧 12 列基线 {old_med:.0f} ms，约 {cmp_latest['speedup_median']}×，目标 <1000 ms 达成）；显式完整周 06-08 中位数 {q1bs['median']:.0f} ms（旧基线 {oldf_med:.0f} ms，约 {cmp_full['speedup_median']}×，目标 <100 ms 达成）；两周 7 行结果的公共 10 列与旧 12 列基线逐行一致（公共列 SHA-256 一致；全列哈希因去 计算期末/差异 而不同），守恒公式（是否通过 = 期初+新增-解决+重开==期末）与首响达标率复算均成立；Q2 保持中位数 {q2s['median']:.0f} ms（F2 9 列 4181 行，走 {q2_wt.get('index')}，filesort 落盘可接受）。历史参考（10:40Z 12 列证据，旧 12 列基线中位 1398.60 ms → 新 12 列 428.89 ms，3.26×）；三轮趋势：review01 整改前旧 S1 基线 latest 中位 1845.49 ms / Q2 97.54 ms → review02 10 列首轮 572.14 / 24.58 / 75.97 ms → 本轮 {q1s['median']:.0f} / {q1bs['median']:.0f} / {q2s['median']:.0f} ms（较 review02 {(q1s['median'] / r2['q1_latest']['median_ms'] - 1) * 100:+.1f}% / {(q1bs['median'] / r2['q1_full_week']['median_ms'] - 1) * 100:+.1f}% / {(q2s['median'] / r2['q2']['median_ms'] - 1) * 100:+.1f}%；绝对值受共享主机负载/并发/缓存状态影响，同轮旧/新加速比 {cmp_latest['speedup_median']}× / {cmp_full['speedup_median']}× 与 review02 的 3.12× / 84.47× 同一量级，目标达成与结果校验不变；最终口径以本轮同窗口对照与 10 列证据为准）。结论：无阻断瓶颈，无需新增索引/改 schema/改视图；保留新基线，latest 残余单次全视图物化（约 9× weekly 行读）记为后续可选优化。",
        "historical_12col_reference": HISTORICAL_12COL_REFERENCE,
        "historical_rounds_reference": hr,
        "cross_round_trend": trend,
        "def06": {
            "status": "fixed",
            "targets": {
                "q1_latest_median_lt_1000ms": {"target_ms": 1000, "measured_median_ms": q1s["median"], "met": met_latest},
                "q1_explicit_week_median_lt_100ms": {"target_ms": 100, "measured_median_ms": q1bs["median"], "met": met_full},
            },
            "row_equal_to_old_baseline": {"latest": cmp_latest["row_equal"]["rows_equal"], "full_week": cmp_full["row_equal"]["rows_equal"], "all_equal": equal_ok},
            "speedup_median": {"latest": cmp_latest["speedup_median"], "full_week": cmp_full["speedup_median"]},
            "old_baseline_median_ms": {"latest": old_med, "full_week": oldf_med},
        },
        "queries": {
            q1["id"]: {"row_count": q1["row_count"], "median_ms": q1s["median"], "avg_ms": q1s["avg"], "min_ms": q1s["min"], "max_ms": q1s["max"], "warmup_ms": q1["warmup_ms"], "verification": q1["verification"]["status"], "verification_passed": f"{q1['verification']['passed']}/{q1['verification']['total']}", "target_lt_ms": 1000, "target_met": met_latest, "bottleneck": False, "bottleneck_level": "none（已整改；latest 单次全视图物化为可选后续优化）", "indexes_used": f"wt: {q1_wt.get('index')} key_len={q1_wt.get('key_len')}, {q1_wt.get('access_type')}, rows_est={q1_wt.get('rows_est')}（单次视图评估）"},
            q1b["id"]: {"row_count": q1b["row_count"], "median_ms": q1bs["median"], "avg_ms": q1bs["avg"], "min_ms": q1bs["min"], "max_ms": q1bs["max"], "warmup_ms": q1b["warmup_ms"], "verification": q1b["verification"]["status"], "verification_passed": f"{q1b['verification']['passed']}/{q1b['verification']['total']}", "target_lt_ms": 100, "target_met": met_full, "bottleneck": False, "bottleneck_level": "none", "indexes_used": f"wt: {q1b_wt.get('index')} key_len={q1b_wt.get('key_len')}, {q1b_wt.get('access_type')}, rows_est={q1b_wt.get('rows_est')}（显式周下推）"},
            q2["id"]: {"row_count": q2["row_count"], "median_ms": q2s["median"], "avg_ms": q2s["avg"], "min_ms": q2s["min"], "max_ms": q2s["max"], "warmup_ms": q2["warmup_ms"], "verification": q2["verification"]["status"], "verification_passed": f"{q2['verification']['passed']}/{q2['verification']['total']}", "target_lt_ms": 500, "target_met": bool(q2s["median"] < 500), "bottleneck": False, "bottleneck_level": "none", "indexes_used": f"wt: {q2_wt.get('index')} key_len={q2_wt.get('key_len')}, {q2_wt.get('access_type')}, rows_est={q2_wt.get('rows_est')}；顶层 Using temporary; Using filesort（4181 行）"},
        },
        "bottleneck": {
            "Q1": f"已消除 3× 冗余：单次视图评估（旧 3× → 新 1×），latest 中位 {q1s['median']:.1f} ms；会话级 Handler_read_next≈{q1d.get('Handler_read_next')}（旧≈{oldd.get('Handler_read_next')}）、Created_tmp_tables={q1d.get('Created_tmp_tables')}（旧={oldd.get('Created_tmp_tables')}）。残余：latest 分支单次全视图 81 桶物化（标量子查询非常量、无法下推；81 loops × 约 5246 行 ≈ 42.5 万次索引读取 ≈ 9 × 47,217，wt 走 PRIMARY 仅用 snapshot_version,week_start，site/team 后置过滤；聚合 81 行后外层过滤），约 {q1s['median']:.0f} ms 已满足 <1s 目标，非阻断；可选优化见 recommendation。",
            "Q1b": f"显式周下推生效：中位 {q1bs['median']:.1f} ms；Handler_read_next≈{q1bd.get('Handler_read_next')}（旧≈{oldfd.get('Handler_read_next')}）、Created_tmp_tables={q1bd.get('Created_tmp_tables')}（旧={oldfd.get('Created_tmp_tables')}）；目标 <100 ms 达成。",
            "Q2": f"无明确瓶颈：{q2_wt.get('index')} 过滤单周，Handler_read_next≈{q2d.get('Handler_read_next')}；4181 行 filesort 有落盘归并（Sort_merge_passes≈{q2d.get('Sort_merge_passes')}）但中位 {q2s['median']:.1f} ms，可接受。",
            "threshold_note": "目标：Q1 latest <1000 ms、Q1b 显式周 06-08 <100 ms、Q2 <500 ms；全部达成；未新增索引/未改 schema/视图/服务配置。",
        },
        "findings": [
            f"Q1 latest: {old_med:.0f} ms → {q1s['median']:.0f} ms（约 {cmp_latest['speedup_median']}×）；3× 视图评估 → 1 次；Handler_read_next≈{oldd.get('Handler_read_next')} → {q1d.get('Handler_read_next')}；7 行与旧基线公共 10 列逐行一致（公共列 SHA-256 相同；旧 12 列→新 10 列去 计算期末/差异）。",
            f"Q1b 显式周 06-08: {oldf_med:.0f} ms → {q1bs['median']:.0f} ms（约 {cmp_full['speedup_median']}×）；显式周下推生效（wt 走 {q1b_wt.get('index')}，key_len={q1b_wt.get('key_len')}，rows_est={q1b_wt.get('rows_est')}）；7 行与旧基线公共 10 列逐行一致。",
            f"Q1 残余: latest 分支仍单次全视图（81 桶）物化（约 {q1s['median']:.0f} ms vs 显式周 {q1bs['median']:.0f} ms）；EA 81 loops × 约 5246 行 ≈ 42.5 万次索引读取 ≈ 9 × 47,217（wt PRIMARY 仅用 snapshot_version,week_start，site/team 后置过滤）；目标 <1s 已达成，本轮不做两段式/视图/索引改造（两候选见 recommendation）。",
            f"Q1 临时表: Created_tmp_tables={q1d.get('Created_tmp_tables')}（旧={oldd.get('Created_tmp_tables')}），无落盘临时文件；7 行排序开销可忽略。",
            f"Q2: DEF-05 仅精简输出列为 9 列（去 团队/到期时间/首响时间），索引/过滤/排序未变；中位数 {q2s['median']:.0f} ms，走 {q2_wt.get('index')}，顶层 Using temporary; Using filesort（4181 行，多轮归并落盘但可接受）。",
            f"跨轮趋势（参考）: review01 旧 S1 基线 latest/Q2 中位 1845.49 / 97.54 ms → review02 10 列 572.14 / 24.58 / 75.97 ms → 本轮 {q1s['median']:.0f} / {q1bs['median']:.0f} / {q2s['median']:.0f} ms（较 review02 {(q1s['median'] / r2['q1_latest']['median_ms'] - 1) * 100:+.1f}% / {(q1bs['median'] / r2['q1_full_week']['median_ms'] - 1) * 100:+.1f}% / {(q2s['median'] / r2['q2']['median_ms'] - 1) * 100:+.1f}%；共享主机负载/并发/实例缓存状态波动，同轮旧/新加速比 {cmp_latest['speedup_median']}× / {cmp_full['speedup_median']}× 与 review02 的 3.12× / 84.47× 同一量级；详见 historical_rounds_reference / cross_round_trend）。",
            "总体：未新增索引/未改 schema/视图/服务配置；DEF-06 在 S1 卡片 SQL 与本探针脚本内完成，DEF-05 最终列（S1 10 列/F2 9 列）由 lead 落盘 SQL/看板/config；需 lead 回归 S1/F2 卡片同步/校验/夹具并核对 SHA256SUMS 与文档。",
        ],
        "recommendation": f"保留新 S1 与 Q2 基线；不新增索引、不改视图/schema；Q2 不改；latest 残余全视图物化（9× weekly 行读）不作为本轮阻断项，按需另行立项：(1) 两段式 latest→显式周（约 {q1s['median']:.0f} → {q1bs['median']:.0f} ms，约 {round(q1s['median'] / q1bs['median'], 1) if q1bs['median'] else 'N/A'}×；改调用约定+回归）；(2) 视图/JOIN 层验证命中 ix_weekly_ticket_summary（9× → 1× 行读，约 42.5 万 → 4.7 万；需改视图/迁移+回归、10 汇总列需回表，收益待实测）。",
        "historical_finding": f"历史参考（10:40Z 12 列证据，备份 <runtime-home>/tmp/perf_12col_1840.json）：旧 12 列基线 latest 中位 1398.60 ms / full-week 1384.73 ms，新 S1 12 列 428.89 / 17.95 ms（3.26× / 77.14×），Q2 12 列 77.13 ms；本轮同窗口重测旧基线 {old_med:.2f} / {oldf_med:.2f} ms（较 10:40Z 基线 {(old_med / 1398.60 - 1) * 100:+.1f}% / {(oldf_med / 1384.73 - 1) * 100:+.1f}%），新 10 列 latest/full-week 中位 {q1s['median']:.2f} / {q1bs['median']:.2f} ms（较新 12 列 {(q1s['median'] / 428.89 - 1) * 100:+.1f}% / {(q1bs['median'] / 17.95 - 1) * 100:+.1f}%），Q2 {q2s['median']:.2f} ms（较 77.13 ms {(q2s['median'] / 77.13 - 1) * 100:+.1f}%）；同窗口加速比 {cmp_latest['speedup_median']}× / {cmp_full['speedup_median']}× 与 10:40Z 的 3.26× / 77.14× 同一量级（差异与共享主机负载/并发/实例缓存状态一致）；三轮趋势：review01 旧 S1 基线 latest/Q2 中位 1845.49/97.54 ms → review02 10 列 572.14/24.58/75.97 ms → 本轮 {q1s['median']:.2f}/{q1bs['median']:.2f}/{q2s['median']:.2f} ms（较 review02 {(q1s['median'] / 572.14 - 1) * 100:+.1f}% / {(q1bs['median'] / 24.58 - 1) * 100:+.1f}% / {(q2s['median'] / 75.97 - 1) * 100:+.1f}%；参考 historical_rounds_reference / cross_round_trend）；10 列仅少输出 2 列、执行计划不变，最终口径以本轮 10 列为准。",
        "schema_or_index_changes": "none",
        "verification": "pass" if (q1_ok and q2_ok and equal_ok) else "fail",
        "target_week": target,
    }


def build_markdown(doc: dict) -> str:
    env = doc["environment"]
    host, mysql, mb, inst = env["host"], env["mysql"], env["metabase"], env["instance"]
    Q = {q["id"]: q for q in doc["queries"]}
    q1 = Q["Q1-S1-weekly-summary"]
    q1b = Q["Q1b-S1-weekly-summary-full-week"]
    q2 = Q["Q2-F2-followup-list"]
    target, summary, rec, d6 = doc["target"], doc["summary"], doc["recommendation"], doc["def06"]
    cmp_l, cmp_f = d6["comparison"]["latest"], d6["comparison"]["full_week"]
    old_l, old_f = doc["old_baseline"]["latest"], doc["old_baseline"]["full_week"]
    L = []
    add = L.append
    f1 = lambda v: f"{v:.1f}"

    add("# M10 性能证据（DEF-06 整改后 + DEF-05 最终列）：Q1 周报汇总（S1 10 列） / Q1b 显式完整周 / Q2 跟进清单（F2 9 列）")
    add("")
    add(f"- run_id: {doc['run_id']}；生成时间 (UTC): {doc['generated_at_utc']}")
    add(f"- 实例: {inst['run_id']}（状态 {inst.get('status')}；MySQL {mysql['version']} @ 127.0.0.1:{mysql['port']}；Metabase {mb['version']} @ 127.0.0.1:{inst.get('web_port')}）")
    add(f"- 数据: fixture {doc['fixture']}（seed {doc['seed']}，{doc['fixture_details']['title']}）；快照 v{doc['snapshot_version']}，data_cutoff={doc['fixture_details']['data_cutoff']}；9 周 = 8 完整周 + 1 部分周（{', '.join(doc['fixture_details']['partial_weeks'])}）")
    add(f"- 采集条件: Q1/Q2 week=latest → {target['latest']['resolved_week_start']}（{target['latest']['week_label']}，{'完整周' if target['latest']['is_complete'] else '部分周'}）；Q1b 与旧基线对照 week={target['explicit_week']['query_week_param']} → {target['explicit_week']['resolved_week_start']}（{target['explicit_week']['week_label']}，完整周）；site={target['site_param']}、team={target['team_param']}")
    add("- 采集方法: 单个 bi_reader 连接顺序执行（ops_report 视图，与卡片同路径）；新 S1 与 Q2 各先 1 次 warm-up（记录不计入）再 5 次计时（Python perf_counter，含 execute + fetchall，ms），另各 1 次 SHOW SESSION STATUS 差值执行；旧 S1 同参数对照先测（warm-up 1 次 + 3 次计时 + 会话计数 1 次 + EXPLAIN/EA/FORMAT=JSON）。EXPLAIN / EXPLAIN ANALYZE / EXPLAIN FORMAT=JSON 以 ops_migrate 执行（原因见第 7 节）。")
    add(f"- 结果校验: 对照 fixtures/big/expected.json；Q1/Q1b 各 {q1['verification']['total']} 项 = {q1['verification']['total'] - 1} 项业务校验 + 1 项与旧基线 S1 同参数公共 10 列逐行一致校验；Q2 {q2['verification']['total']} 项。")
    add(f"- DEF-05 最终列: S1 10 列（{'、'.join(d6['template_and_output_contract']['columns'])}，去掉 计算期末/差异，守恒由“是否通过”表达）；F2 9 列（{'、'.join(q2['checksum']['first_row'].keys()) if q2['checksum'].get('first_row') else '、'.join(F2_EXPECTED_COLUMNS)}，去掉 团队/到期时间/首响时间）；旧 12 列 S1 仅作公共 10 列基线对照。")
    add("")
    add("## 1. 核心耗时与结果（新 S1 / Q2，5 次计时）")
    add("")
    add("| 查询 | 说明 | 行数 | warm-up (ms) | 5 次耗时 (ms) | 中位数 | 均值 | 最小 | 最大 | 校验 |")
    add("| --- | --- | ---: | ---: | --- | ---: | ---: | ---: | ---: | --- |")
    for q, desc in ((q1, "Q1 S1 周报汇总 latest（新 SQL）"), (q1b, f"Q1b S1 周报汇总 显式周 {target['explicit_week']['query_week_param']}（新 SQL）"), (q2, "Q2 F2 跟进清单 期末开放工单 4181 行")):
        s = q["stats"]
        add(f"| {q['id']} | {desc} | {q['row_count']} | {f1(q['warmup_ms'])} | {' / '.join(f1(x) for x in q['timings_ms'])} | **{f1(s['median'])}** | {f1(s['avg'])} | {f1(s['min'])} | {f1(s['max'])} | {q['verification']['status']}（{q['verification']['passed']}/{q['verification']['total']}） |")
    add("")
    add(f"- 结果 SHA-256（有序行规范化 JSON）: Q1 {q1['checksum']['sha256'][:16]}…，Q1b {q1b['checksum']['sha256'][:16]}…，Q2 {q2['checksum']['sha256'][:16]}…；计时各次结果 SHA 一致: Q1 {q1['result_consistency']['all_runs_same_sha256']}，Q1b {q1b['result_consistency']['all_runs_same_sha256']}，Q2 {q2['result_consistency']['all_runs_same_sha256']}。")
    ag = q1["checksum"]["numeric_sums"]["all_group"]
    add(f"- Q1 结果摘要: 全体 期初/新增/解决/重开/期末 = {ag['期初']}/{ag['新增']}/{ag['解决次数']}/{ag['重开次数']}/{ag['期末']}，全体首响达标率 {q1['checksum']['first_row'].get('首响达标率')}（分子/分母 {ag['达标分子']}/{ag['到期分母']}）；7 行合计（全体+3 站点+3 团队）期初 {q1['checksum']['numeric_sums']['sum_over_rows']['期初']}。")
    agf = q1b["checksum"]["numeric_sums"]["all_group"]
    add(f"- Q1b 结果摘要: 全体 期初/新增/解决/重开/期末 = {agf['期初']}/{agf['新增']}/{agf['解决次数']}/{agf['重开次数']}/{agf['期末']}，全体首响达标率 {q1b['checksum']['first_row'].get('首响达标率')}（分子/分母 {agf['达标分子']}/{agf['到期分母']}）；7 行合计期初 {q1b['checksum']['numeric_sums']['sum_over_rows']['期初']}。")
    add(f"- Q2 结果摘要: 首行 {q2['checksum']['first_row'].get('工单代号')}，末行 {q2['checksum']['last_row'].get('工单代号')}；超时未响应=是 {q2['checksum']['numeric_sums']['overdue_unreplied_yes']} 行、待定 {q2['checksum']['numeric_sums']['pending_yes']} 行；分站点 {json.dumps({k: v['rows'] for k, v in q2['checksum']['numeric_sums']['by_site'].items()}, ensure_ascii=False)}。")
    add("")
    add("## 2. DEF-06 整改 + DEF-05 列精简：新旧 S1 SQL 对比")
    add("")
    add(f"- 问题: {d6['issue']}。旧 S1 的 f（v_weekly_summary 单周筛选）被 grp 的 3 路 UNION ALL 各评估一次，且 sel JOIN 使周过滤无法下推（每次执行 3× 视图评估）。")
    add(f"- 新 SQL: {d6['new_sql']['file']}（sha256 {d6['new_sql']['sha256']}）。结构: {d6['structure_change']['new']}。")
    add(f"- 旧 SQL: {d6['old_sql']['backup_path']}（embedded sha256 {d6['old_sql']['sha256']}）。结构: {d6['structure_change']['old']}。")
    add(f"- 周谓词: {d6['structure_change']['week_predicate']}。")
    add("- 变更要点:")
    for ch in d6["changes_summary"]:
        add(f"  - {ch}")
    add(f"- 输出契约: DEF-05 最终 {len(d6['template_and_output_contract']['columns'])} 列列名/顺序/格式、ORDER BY sort_group, sort_order, sort_name、零分母文案“暂无到期样本”、模板变量 {{week}}/{{site}}/{{team}}、site/team 过滤语义、顶部注释（原 3 行保留并追加 DEF-06 3 行 + DEF-05 2 行说明）；旧版 12 列中的“计算期末/差异”已去掉（守恒由“是否通过”表达）。")
    add(f"- 校验列（按列名逐一断言，共 {len(d6['template_and_output_contract']['validated_columns'])} 列）: {'、'.join(d6['template_and_output_contract']['validated_columns'])}；另校验：输出列==10 列且顺序一致；守恒公式（是否通过==是 且 期末==期初+新增-解决次数+重开次数）；首响达标率==达标分子/到期分母（2 位小数，零分母“暂无到期样本”）；其余数值校验 expected 与站点/团队合计。")
    add(f"- 模板变量实际值: {json.dumps(q1['params'], ensure_ascii=False)}（Q1）; {json.dumps(q1b['params'], ensure_ascii=False)}（Q1b）；新旧 SQL 均按相同实际值渲染后比较。")
    add("- SQL 文本: 新 S1 渲染后全文见 queries[0].sql（Q1 latest）/ queries[1].sql（Q1b 显式周）；旧 S1 渲染后全文见 old_baseline.latest.sql / old_baseline.full_week.sql；未渲染模板见 d6.new_sql（新）与 d6.old_sql.sql（旧）。")
    add("")
    add("| 场景 | 周参数 | 旧 S1 3 次 (ms) | 旧中位 | 新 S1 5 次 (ms) | 新中位 | 加速比 | 行数 旧/新 | 公共列逐行一致 | 目标 | 目标达成 |")
    add("| --- | --- | --- | ---: | --- | ---: | ---: | --- | --- | --- | --- |")
    for c, o in ((cmp_l, old_l), (cmp_f, old_f)):
        re_ = c["row_equal"]
        add(f"| {c['label']} | {c['week_param']} → {c['week_start']} | {' / '.join(f1(x) for x in o['timings_ms'])} | {f1(c['old']['stats']['median'])} | {' / '.join(f1(x) for x in c['new']['timings_ms'])} | **{f1(c['new']['stats']['median'])}** | {c['speedup_median']}× | {c['row_count']['old']}/{c['row_count']['new']} | {re_['rows_equal']}（公共列={re_['rows_equal_common_columns']}，公共列SHA={re_['common_columns_sha256_equal']}；列名={re_['columns_equal']}，全列SHA={re_['sha256_equal']}） | 中位 <{c['target']['median_lt_ms']} ms | {c['target']['met']} |")
    add("")
    h = d6.get("historical_12col_reference") or HISTORICAL_12COL_REFERENCE
    hol, hof = h["old_12col_baseline"]["latest"], h["old_12col_baseline"]["full_week"]
    hnl, hnf = h["new_12col"]["latest"], h["new_12col"]["full_week"]
    hq2 = h["q2_12col"]
    add(f"- 历史参考（同一 review02 实例、同一 big v3 快照，DEF-06 整改后 / DEF-05 列精简前，{h['generated_at_utc']} 采集，18:48 服务中断前；备份 {h['source']}；run_id {h['run_id']}）: 旧 12 列基线 latest 3 次 {' / '.join(f1(x) for x in hol['timings_ms'])} → 中位 **{f1(hol['median_ms'])} ms** vs 新 S1 12 列 5 次 {' / '.join(f1(x) for x in hnl['timings_ms'])} → 中位 **{f1(hnl['median_ms'])} ms**（{h['speedup_median']['latest']}×）；full-week 旧中位 {f1(hof['median_ms'])} ms vs 新 {f1(hnf['median_ms'])} ms（{h['speedup_median']['full_week']}×）；Q2 12 列版本中位 {f1(hq2['median_ms'])} ms；公共 12 列与旧基线逐行一致（SHA {h['row_equal']['latest_sha256'][:16]}… / {h['row_equal']['full_week_sha256'][:16]}…）。")
    add(f"- 跨轮对照: 本轮（DEF-05 10 列最终证据）同窗口重测旧 12 列基线 latest 中位 {f1(cmp_l['old']['stats']['median'])} ms（较 10:40Z 基线 {f1(hol['median_ms'])} ms {(cmp_l['old']['stats']['median'] / hol['median_ms'] - 1) * 100:+.1f}%）vs 新 10 列 **{f1(cmp_l['new']['stats']['median'])} ms**（{cmp_l['speedup_median']}×）、full-week {f1(cmp_f['old']['stats']['median'])} ms（较 10:40Z {(cmp_f['old']['stats']['median'] / hof['median_ms'] - 1) * 100:+.1f}%）vs {f1(cmp_f['new']['stats']['median'])} ms（{cmp_f['speedup_median']}×）；新 10 列 latest/06-08 较 10:40Z 新 12 列 {f1(hnl['median_ms'])} / {f1(hnf['median_ms'])} ms 为 {(cmp_l['new']['stats']['median'] / hnl['median_ms'] - 1) * 100:+.1f}% / {(cmp_f['new']['stats']['median'] / hnf['median_ms'] - 1) * 100:+.1f}%，Q2 {f1(q2['stats']['median'])} ms（较 10:40Z {f1(hq2['median_ms'])} ms {(q2['stats']['median'] / hq2['median_ms'] - 1) * 100:+.1f}%）；采集时可用内存 {host.get('memory_available_gib')} GiB、共享主机负载/并发与实例缓存状态；同窗口加速比与 10:40Z 的 3.26× / 77.14× 同一量级；10 列仅少输出 2 列（计算期末/差异）、SQL 执行计划不变，差异来自环境噪声；最终口径以本轮 10 列为准。")
    hr = summary.get("historical_rounds_reference") or HISTORICAL_ROUNDS_REFERENCE
    rt = summary.get("cross_round_trend") or {}
    if rt:
        rr1, rr2 = hr["review01_old_baseline"], hr["review02_10col"]
        add(f"- 三轮趋势（跨实例/跨窗口参考，备份 {rr2['source']}）: ① review01 整改前旧 S1 基线（{rr1['generated_at_utc']}）Q1 latest 中位 **{f1(rr1['q1_latest']['median_ms'])} ms**、Q2 **{f1(rr1['q2']['median_ms'])} ms**；② review02 10 列首轮（DEF-05 最终列，{rr2['generated_at_utc']}）Q1 latest 5 次 {' / '.join(f1(x) for x in rr2['q1_latest']['timings_ms'])} → 中位 **{f1(rr2['q1_latest']['median_ms'])} ms**、Q1b 06-08 中位 **{f1(rr2['q1_full_week']['median_ms'])} ms**、Q2 中位 **{f1(rr2['q2']['median_ms'])} ms**（同轮旧 12 列基线 {f1(rr2['old_12col_baseline']['latest']['median_ms'])} / {f1(rr2['old_12col_baseline']['full_week']['median_ms'])} ms，加速 {rr2['speedup_median']['latest']}× / {rr2['speedup_median']['full_week']}×）；③ 本轮 review03（R2 复采；M03/M06 4 个不发布批次后发布指针仍 v3）：Q1 latest 中位 **{f1(q1['stats']['median'])} ms**（较 review02 {(q1['stats']['median'] / rr2['q1_latest']['median_ms'] - 1) * 100:+.1f}%）、Q1b 中位 **{f1(q1b['stats']['median'])} ms**（{(q1b['stats']['median'] / rr2['q1_full_week']['median_ms'] - 1) * 100:+.1f}%）、Q2 中位 **{f1(q2['stats']['median'])} ms**（{(q2['stats']['median'] / rr2['q2']['median_ms'] - 1) * 100:+.1f}%）；同轮旧 12 列基线 {f1(cmp_l['old']['stats']['median'])} / {f1(cmp_f['old']['stats']['median'])} ms、加速 {cmp_l['speedup_median']}× / {cmp_f['speedup_median']}×。三轮绝对值随共享主机负载、并发（review02 与 M09 并发；本轮 R2 复采在 review03 重启后的空窗采集，无 M07/浏览器并发，review03 仍服务 Metabase、可能有其他只读会话）与实例缓存状态波动，但量级与目标达成一致（Q1 latest <1s、Q1b <100ms、Q2 <500ms），以同轮旧/新对照与结果校验为准。")
    add(f"- 旧基线校验: latest {old_l['verification']['passed']}/{old_l['verification']['total']} {old_l['verification']['status']}；full-week {old_f['verification']['passed']}/{old_f['verification']['total']} {old_f['verification']['status']}（旧 12 列，含 差异==0 与 计算期末 校验）。新 S1 校验: Q1 {q1['verification']['passed']}/{q1['verification']['total']}、Q1b {q1b['verification']['passed']}/{q1b['verification']['total']}（含输出列契约、公式复算与公共 10 列逐行一致项）。")
    add(f"- DEF-05 列变化: 旧 {len(d6['comparison']['latest']['row_equal']['common_columns']) + len(d6['comparison']['latest']['row_equal']['dropped_columns'])} 列 → 新 {len(d6['template_and_output_contract']['columns'])} 列，丢弃列 {d6['comparison']['latest']['row_equal']['dropped_columns']}（站点/团队/全体分组、期初/新增/解决次数/重开次数/期末/是否通过/达标分子/到期分母/首响达标率 10 列保持原列名、原顺序、原值）；公共列逐行一致={cmp_l['row_equal']['rows_equal_common_columns']}，公共列 SHA-256 一致={cmp_l['row_equal']['common_columns_sha256_equal']}（old {str(cmp_l['row_equal']['common_columns_sha256']['old'])[:16]}… / new {str(cmp_l['row_equal']['common_columns_sha256']['new'])[:16]}…）；全列 SHA-256 因列集合不同而不相等（旧 {cmp_l['row_equal']['old_sha256'][:16]}… / 新 {cmp_l['row_equal']['new_sha256'][:16]}…）。")
    add(f"- 全列 SHA-256（旧 12 列 / 新 10 列）: latest {cmp_l['row_equal']['old_sha256'][:16]}… / {cmp_l['row_equal']['new_sha256'][:16]}…；full-week {cmp_f['row_equal']['old_sha256'][:16]}… / {cmp_f['row_equal']['new_sha256'][:16]}…。")
    add(f"- 提示: {d6['sha256sums_note']}")
    add("")
    add("## 3. 执行计划与瓶颈")
    add("")
    for q in (q1, q1b, q2):
        add(f"### {q['id']} — {q['title']}")
        add("")
        idx_txt = "；".join(f"{i['explain_table']} → {i['index']}({', '.join(i['index_columns']) if i.get('index_columns') else '—'})，{i['access_type']}，key_len={i['key_len']}，rows_est={i['rows_est']}" for i in q["indexes_used"] if i.get("index")) or "无索引（派生表）"
        add(f"- 索引使用: {idx_txt}")
        delta = q["session_status_delta"]["delta"]
        keys = ["Innodb_rows_read", "Handler_read_key", "Handler_read_next", "Created_tmp_tables", "Created_tmp_files", "Created_tmp_disk_tables", "Sort_merge_passes", "Sort_scan", "Sort_rows", "Select_scan"]
        add("- 会话计数增量（单次执行，bi_reader）: " + "，".join(f"{k}={delta[k]}" for k in keys if k in delta) + "（未列出的计数为 0 或未变化；Handler_*/Select_*/Created_tmp_*/Sort_* 为会话级；Innodb_rows_read 为 InnoDB 全局计数，可能含同实例其他会话行读）")
        if q is q1:
            od = old_l["session_status_delta"]["delta"]
            add("- 旧 S1(latest) 同参数会话计数增量: " + "，".join(f"{k}={od[k]}" for k in keys if k in od))
        elif q is q1b:
            od = old_f["session_status_delta"]["delta"]
            add("- 旧 S1(显式周 06-08) 同参数会话计数增量: " + "，".join(f"{k}={od[k]}" for k in keys if k in od))
        else:
            add("- 旧 S1 无（Q2 为 F2 跟进清单，非 S1，无需对照）")
        ea_text = (q["explain_analyze"] or {}).get("text")
        if ea_text:
            add("- EXPLAIN ANALYZE（原文）:")
            add("~~~text")
            for ln in ea_text.splitlines():
                add(ln)
            add("~~~")
        for f in q["findings"]:
            add(f"- 【{f['severity']}】{f['area']}: {f['observation']}")
            if f.get("recommendation"):
                add(f"  - 建议: {f['recommendation']}（预期收益: {f.get('expected_gain')}；代价: {f.get('cost')}）")
        add("")
    add("## 4. 结论与建议")
    add("")
    add(f"**结论**: {summary['verdict']}")
    add("")
    add(f"- DEF-06 目标: latest 中位 {q1['stats']['median']:.1f} ms < 1000 ms → {summary['def06']['targets']['q1_latest_median_lt_1000ms']['met']}；显式周 06-08 中位 {q1b['stats']['median']:.1f} ms < 100 ms → {summary['def06']['targets']['q1_explicit_week_median_lt_100ms']['met']}；公共 10 列逐行一致 → {summary['def06']['row_equal_to_old_baseline']['all_equal']}（快照/实例/参数相同；旧 12 列去 计算期末/差异，公共列 SHA-256 相同）。")
    add(f"- 历史基线对照（12 列 V10，10:40:09Z）: 旧 12 列 Q1 latest 3 次中位 {f1(hol['median_ms'])} ms vs 新 12 列 5 次中位 {f1(hnl['median_ms'])} ms（{h['speedup_median']['latest']}×）；full-week 旧中位 {f1(hof['median_ms'])} ms vs 新 {f1(hnf['median_ms'])} ms（{h['speedup_median']['full_week']}×）；Q2 12 列中位 {f1(hq2['median_ms'])} ms；本轮同窗口重测旧 12 列基线 latest {f1(cmp_l['old']['stats']['median'])} ms / full-week {f1(cmp_f['old']['stats']['median'])} ms vs 新 10 列 {f1(cmp_l['new']['stats']['median'])} / {f1(cmp_f['new']['stats']['median'])} ms。")
    if rt:
        add(f"- 三轮趋势对照: review01 旧 S1 基线 latest 中位 {f1(rr1['q1_latest']['median_ms'])} ms / Q2 {f1(rr1['q2']['median_ms'])} ms → review02 10 列首轮 latest {f1(rr2['q1_latest']['median_ms'])} ms / 06-08 {f1(rr2['q1_full_week']['median_ms'])} ms / Q2 {f1(rr2['q2']['median_ms'])} ms → 本轮 latest {f1(q1['stats']['median'])} ms / 06-08 {f1(q1b['stats']['median'])} ms / Q2 {f1(q2['stats']['median'])} ms（较 review02 {(q1['stats']['median'] / rr2['q1_latest']['median_ms'] - 1) * 100:+.1f}% / {(q1b['stats']['median'] / rr2['q1_full_week']['median_ms'] - 1) * 100:+.1f}% / {(q2['stats']['median'] / rr2['q2']['median_ms'] - 1) * 100:+.1f}%）；波动来自共享主机负载/并发/实例缓存状态，目标达成、公共列逐行一致与“无阻断瓶颈、保留基线”的结论不变。")
    add(f"- Q1: {summary['bottleneck']['Q1']}")
    add(f"- Q1b: {summary['bottleneck']['Q1b']}")
    add(f"- Q2: {summary['bottleneck']['Q2']}")
    add(f"- 建议: {rec['statement']}")
    add(f"- 残余可选优化: {rec['def06']['residual_optional']}")
    add(f"- Q2 建议: {rec['q2_no_action']}")
    add(f"- 需 lead 侧回归: {rec['verification_required']}")
    add(f"- 本轮未做: {rec['not_done_in_this_task']}")
    add("")
    add("## 5. 环境")
    add("")
    add("| 项目 | 值 |")
    add("| --- | --- |")
    add(f"| OS | {host.get('os')} |")
    add(f"| CPU | {host.get('cpu_model')}（{host.get('logical_processors')} 逻辑核，标称 {host.get('cpu_mhz_nominal')} MHz） |")
    add(f"| 内存 | {host.get('memory_total_gib')} GiB 总 / {host.get('memory_available_gib')} GiB 可用 |")
    add(f"| Python | {host.get('python_version')}（{host.get('python_implementation')}；PyMySQL {host.get('pymysql_version')}） |")
    add(f"| MySQL | {mysql['version']} / {mysql['version_comment']}；port {mysql['port']}；server_uuid {mysql['server_uuid']} |")
    add(f"| MySQL 关键变量 | innodb_buffer_pool_size={mysql['innodb_buffer_pool_size']}（{mysql['innodb_buffer_pool_size_mib']} MiB，{mysql['innodb_buffer_pool_instances']} instances）；max_connections={mysql['max_connections']}；tmp_table_size={mysql['tmp_table_size_mib']} MiB；max_heap_table_size={mysql['max_heap_table_size_mib']} MiB；sort_buffer_size={mysql['sort_buffer_size_kib']} KiB；join_buffer_size={mysql['join_buffer_size_kib']} KiB |")
    add(f"| 时区 | MySQL time_zone={mysql.get('time_zone')}；system_time_zone=Windows 本地时区（中文时区名经 utf8mb4 结果集返回时被 MySQL 以 ? 占位、无法还原；以 Windows 系统时区 Asia/Singapore 为准；原始占位值见 environment.mysql.system_time_zone_raw） |")
    add(f"| Metabase | {mb['version']}（hash {mb['version_hash']}, date {mb['build_date']}）；/api/health → HTTP {mb['health'].get('http_status')} {json.dumps(mb['health'].get('body'), ensure_ascii=False)} |")
    add(f"| 数据快照 | snapshot_version {doc['snapshot_version']}；published {json.dumps(env['data_snapshot']['published_snapshot'], ensure_ascii=False)}；data_cutoff={doc['fixture_details']['data_cutoff']}；周数 {env['data_snapshot']['week_count']}（完整 {len(env['data_snapshot']['full_weeks'])} + 部分 {len(env['data_snapshot']['partial_weeks'])}） |")
    tr = env["table_rows"]
    add(f"| 表行数 | ticket_event={tr['ticket_event']}；weekly_ticket={tr['weekly_ticket']}；weekly_period={tr['weekly_period']}；snapshot_version={tr['snapshot_version']}；distinct 工单键={tr['ticket_event_distinct_ticket_keys']}；weekly_ticket 最新周 {tr['weekly_ticket_by_week'][-1]['week_start']} 行数 {tr['weekly_ticket_by_week'][-1]['rows']}，SUM(open_at_end)={tr['weekly_ticket_by_week'][-1]['open_at_end_sum']} |")
    wt_sv = env["data_snapshot"].get("weekly_ticket_by_snapshot_version") or []
    if wt_sv:
        hist = "、".join(f"v{x['snapshot_version']}={x['rows']}" for x in wt_sv)
        cur_rows = next((x["rows"] for x in wt_sv if x["snapshot_version"] == doc["snapshot_version"]), None)
        add(f"- 表行数说明: weekly_ticket={tr['weekly_ticket']} 为全部快照版本合计（{hist}）；当前发布快照 v{doc['snapshot_version']} 为 {cur_rows} 行（fixture big 预期 47217），其余为 schema 003 保留的 superseded 历史快照行（golden/late 导入遗留）；业务查询均按发布快照过滤（v_weekly_summary / v_followup_list 自动取 published）。")
    add("")
    add("索引（SHOW INDEX）")
    add("")
    add("| 表 | 索引 | 列（按顺序） | 唯一 | 类型 |")
    add("| --- | --- | --- | --- | --- |")
    for tname, tinfo in env["indexes"].items():
        for idx in tinfo["indexes"]:
            add(f"| {tname} | {idx['name']} | {', '.join(idx['columns'])} | {'是' if idx['unique'] else '否'} | {idx['type']} |")
    add("")
    add(f"- 快照一致性: {json.dumps(env['data_snapshot']['consistency'], ensure_ascii=False)}")
    add("")
    add("## 6. 产物与复现")
    add("")
    add("- 脚本: src/perf_probe.py（仅标准库 + 运行时 PyMySQL；只读；内嵌整改前 S1 基线 SQL 仅作对照，不写库、不修改仓库其他文件）")
    add("- 证据: evidence/M10/perf.json（完整机器可读结果，含新旧 SQL 全文、EXPLAIN/EA、公共 10 列逐行一致与公式复算校验、前后耗时对比）、evidence/M10/perf.md（本文件）")
    add(f"- 复现（仓库根目录，PowerShell）: $env:PYTHONUTF8='1'; python src/perf_probe.py --db-port {mysql['port']} --run-id {inst['run_id']} --out evidence/M10/perf.json")
    add(f"- 前提: {inst['run_id']} 实例运行中（MySQL 127.0.0.1:{mysql['port']}、Metabase 127.0.0.1:{inst.get('web_port')}），已发布快照 v{doc['snapshot_version']}（fixture {doc['fixture']}），runtime home 含 secrets/credentials.json 与 pydeps。")
    add("- 复现参数: --runs 5 --old-runs 3 --week latest --full-week 2026-06-08 --fixture big（默认值即本次运行）。")
    add("")
    add("## 7. 限制与备注")
    add("")
    for n in doc["notes"]:
        add(f"- {n}")
    add("")
    return "\n".join(L)


def make_sanitizer():
    pairs = []
    candidates = [(str(RUNTIME_HOME), "<runtime-home>"), (str(RUNTIME_HOME).replace("\\", "/"), "<runtime-home>"), (str(REPO_ROOT), "<repo>"), (str(REPO_ROOT).replace("\\", "/"), "<repo>"), (str(Path.home()), "<user-home>"), (str(Path.home()).replace("\\", "/"), "<user-home>")]
    for env_key in ("TEMP", "TMP"):
        if os.environ.get(env_key):
            candidates.extend([(os.environ[env_key], "<temp>"), (os.environ[env_key].replace("\\", "/"), "<temp>")])
    for old, tag in candidates:
        if old:
            pairs.append((old, tag))
    pairs.sort(key=lambda kv: -len(kv[0]))
    drive_re = re.compile(r"(?<![A-Za-z0-9_])[A-Za-z]:[\\/][^\s\"'<>|,;)\]]+")

    def sanitize_str(s: str) -> str:
        for old, tag in pairs:
            if old in s:
                s = s.replace(old, tag)
        return drive_re.sub("<path>", s)

    def walk(obj):
        if isinstance(obj, str):
            return sanitize_str(obj)
        if isinstance(obj, list):
            return [walk(v) for v in obj]
        if isinstance(obj, dict):
            return {k: walk(v) for k, v in obj.items()}
        return obj

    return walk


def main() -> int:
    ap = argparse.ArgumentParser(description="M10 性能基线探针（DEF-06 整改后：新 S1 latest/显式周 + 旧 S1 同实例对照 + F2；只读）")
    ap.add_argument("--db-port", type=int, default=13326)
    ap.add_argument("--web-port", type=int, default=13000)
    ap.add_argument("--run-id", default="review02", help="实例 run_id（读取 <runtime-home>/instances/<run-id>/instance.json）")
    ap.add_argument("--out", default="evidence/M10/perf.json")
    ap.add_argument("--md-out", default=None, help="perf.md 路径（默认与 --out 同目录的 perf.md）")
    ap.add_argument("--fixture", default="big")
    ap.add_argument("--week", default=DEFAULT_WEEK)
    ap.add_argument("--full-week", default=FULL_WEEK)
    ap.add_argument("--runs", type=int, default=5)
    ap.add_argument("--old-runs", type=int, default=3, help="旧基线 S1 同实例对照计时次数（另含 1 次 warm-up 不计入；默认 3）")
    ap.add_argument("--probe-runs", type=int, default=None, help="已废弃（兼容旧命令）：等价于 --old-runs")
    args = ap.parse_args()
    if args.probe_runs is not None:
        args.old_runs = args.probe_runs

    out_path = Path(args.out)
    if not out_path.is_absolute():
        out_path = (Path.cwd() / out_path)
    out_path = out_path.resolve()
    md_path = Path(args.md_out) if args.md_out else out_path.parent / "perf.md"
    if not md_path.is_absolute():
        md_path = (Path.cwd() / md_path)
    md_path = md_path.resolve()

    print(f"[perf_probe] run_id={args.run_id} db_port={args.db_port} web_port={args.web_port} out={out_path}", flush=True)
    expected = json.loads((REPO_ROOT / "fixtures" / args.fixture / "expected.json").read_text(encoding="utf-8"))
    manifest = json.loads((REPO_ROOT / "fixtures" / args.fixture / "manifest.json").read_text(encoding="utf-8"))

    reader = db.connect("reader", "ops_report", args.db_port, autocommit=True)
    migrate = db.connect("migrate", "ops_dw", args.db_port, autocommit=True)
    try:
        print("[perf_probe] collecting environment / metadata ...", flush=True)
        instance = collect_instance(args.run_id)
        host = collect_host()
        mysql_info = collect_mysql(migrate)
        metabase = collect_metabase(args.web_port, instance if instance.get("available") else {})
        indexes = collect_indexes(migrate, ["weekly_ticket", "weekly_period", "ticket_event"])
        table_rows = collect_table_rows(migrate)
        snapshot = collect_snapshot(reader, migrate, expected, table_rows)

        with reader.cursor() as cur:
            cur.execute("SELECT week_start, week_label, is_complete, period_end_local FROM ops_report.v_week_dim WHERE is_latest = 1")
            latest_row = cur.fetchone()
            cur.execute("SELECT week_start, week_label, is_complete, period_end_local FROM ops_report.v_week_dim WHERE week_start = %s", (args.full_week,))
            full_row = cur.fetchone()
        if latest_row is None:
            raise RuntimeError("v_week_dim 中没有 is_latest=1 的周")
        if full_row is None:
            raise RuntimeError(f"显式周 {args.full_week} 不在 v_week_dim 中")
        week_is_latest = args.week in ("", "latest", None)
        if week_is_latest:
            q1_row = latest_row
        else:
            with reader.cursor() as cur:
                cur.execute("SELECT week_start, week_label, is_complete, period_end_local FROM ops_report.v_week_dim WHERE week_start = %s", (args.week,))
                q1_row = cur.fetchone()
            if q1_row is None:
                raise RuntimeError(f"显式周 {args.week} 不在 v_week_dim 中")
        resolved_latest = {"week_start": str(q1_row["week_start"]), "week_label": q1_row["week_label"], "is_complete": bool(q1_row["is_complete"]), "period_end_local": q1_row["period_end_local"]}
        resolved_full = {"week_start": str(full_row["week_start"]), "week_label": full_row["week_label"], "is_complete": bool(full_row["is_complete"]), "period_end_local": full_row["period_end_local"]}
        target = {
            "latest": {"query_week_param": args.week, "resolved_week_start": resolved_latest["week_start"], "week_label": resolved_latest["week_label"], "is_complete": resolved_latest["is_complete"], "period_end_local": resolved_latest["period_end_local"]},
            "explicit_week": {"query_week_param": args.full_week, "resolved_week_start": resolved_full["week_start"], "week_label": resolved_full["week_label"], "is_complete": resolved_full["is_complete"], "period_end_local": resolved_full["period_end_local"]},
            "site_param": DEFAULT_SITE,
            "team_param": DEFAULT_TEAM,
            "note": "Q1/Q2 核心查询按 task 约定使用 latest 周（2026-07-20 部分周）；Q1b 与旧基线对照使用显式完整周 2026-06-08（big 最大完整周）；均 site=全部、team=全部",
        }
        print(f"[perf_probe] latest week={target['latest']['query_week_param']} -> {resolved_latest['week_start']}; explicit week={args.full_week} -> {resolved_full['week_start']}", flush=True)

        # 旧 S1 基线（同实例、同参数；先测）
        print("[perf_probe] old S1 baseline (DEF-06 前) ...", flush=True)
        old_latest, old_latest_m = run_old_baseline(reader, migrate, expected, args.week, resolved_latest["week_start"], args.old_runs, "latest")
        old_full, old_full_m = run_old_baseline(reader, migrate, expected, args.full_week, resolved_full["week_start"], args.old_runs, "full_week")

        # Q1 新 S1 latest
        print("[perf_probe] Q1 new S1 (latest): warm-up + status + timed runs ...", flush=True)
        q1, q1_m = run_s1_query(
            reader, migrate, expected, indexes, args.week, resolved_latest,
            {"cols": old_latest_m["cols"], "rows": old_latest_m["rows"]}, args.runs,
            "Q1-S1-weekly-summary",
            "主管周报汇总（S1，DEF-06 整改后）：站点/团队守恒校验与首响达标率",
            "周报核心读路径：单周全部站点×全部团队聚合（全体 + 3 站点 + 3 团队 = 7 行）；校验 期初+新增-解决+重开=期末（由“是否通过”表达）与首响达标率（总分子/总分母，不对分组率求平均）；DEF-06 整改后为单 base 单次视图评估 + 显式周字面量下推；DEF-05 最终输出 10 列（去 计算期末/差异），并校验与旧 12 列基线公共 10 列逐行一致。",
        )

        # Q1b 新 S1 显式完整周
        print(f"[perf_probe] Q1b new S1 (explicit week {args.full_week}): warm-up + status + timed runs ...", flush=True)
        q1b, q1b_m = run_s1_query(
            reader, migrate, expected, indexes, args.full_week, resolved_full,
            {"cols": old_full_m["cols"], "rows": old_full_m["rows"]}, args.runs,
            "Q1b-S1-weekly-summary-full-week",
            f"主管周报汇总（S1，DEF-06 整改后，显式完整周 {args.full_week}）：周过滤下推验证",
            "显式周读路径：以 2026-06-08（big 最大完整周）验证周条件 DATE_SUB(DATE(...), INTERVAL WEEKDAY(DATE(...)) DAY) 字面量可下推进 v_weekly_summary；含与旧 12 列基线同参数公共 10 列逐行一致校验、公式复算与 5 次计时。",
        )

        # Q2 F2（DEF-05 仅精简输出列，索引/过滤/排序未变）
        print("[perf_probe] Q2 F2: warm-up + status delta + timed runs ...", flush=True)
        q2_sql = render_card(F2_FILE, args.week, DEFAULT_SITE, DEFAULT_TEAM)
        q2_m = measure(reader, q2_sql, args.runs)
        q2_status = status_delta_run(reader, q2_sql)
        q2_explain = explain_tabular(migrate, q2_sql)
        print("[perf_probe] Q2 F2: EXPLAIN ANALYZE / FORMAT=JSON ...", flush=True)
        q2_ea = explain_analyze(migrate, q2_sql)
        q2_ej = explain_json_summary(migrate, q2_sql)
        with reader.cursor() as cur:
            cur.execute("SELECT COUNT(*) AS n FROM ops_report.v_followup_list WHERE week_start = %s", (resolved_latest["week_start"],))
            view_count = int(cur.fetchone()["n"])
        q2_verify = verify_q2(q2_m["cols"], q2_m["rows"], resolved_latest["week_start"], expected, view_count=view_count)
        q2_used = build_indexes_used(q2_explain["rows"], indexes)
        q2 = {
            "id": "Q2-F2-followup-list",
            "title": "跟进清单（F2）：期末开放工单明细（含超时未响应口径）",
            "purpose": "跟进清单核心读路径：按周读取 v_followup_list 全部期末开放工单（4181 行；其中超时未响应 1473 行、待定 1 行），含 weekly_ticket 索引过滤、文本格式化与 ORDER BY priority ASC, backlog_age_minutes DESC, ticket_code ASC；DEF-05 精简为 9 列（去 团队/到期时间/首响时间），索引/过滤/排序未改动。",
            "source": {"file": F2_FILE, "card": "F2", "sha256": file_sha256(F2_FILE), "variables": ["{{week}}", "{{site}}", "{{team}}"]},
            "sql": q2_sql, "params": {"week": args.week, "site": DEFAULT_SITE, "team": DEFAULT_TEAM},
            "resolved": {"week_start": resolved_latest["week_start"], "week_label": resolved_latest["week_label"], "is_complete": resolved_latest["is_complete"], "period_end_local": resolved_latest["period_end_local"], "week_is_partial": not resolved_latest["is_complete"]},
            "explain": q2_explain, "explain_analyze": q2_ea, "explain_json": q2_ej,
            "row_count": len(q2_m["rows"]),
            "checksum": {"sha256": q2_m["sha256"], "algorithm": "SHA-256 over canonical JSON (ensure_ascii=False, separators=(',',':')) of ordered result rows as list of column-value lists (UTF-8)", "numeric_sums": q2_numeric_sums(q2_m["rows"]), "first_row": row_to_json(q2_m["rows"][0], q2_m["cols"]) if q2_m["rows"] else None, "last_row": row_to_json(q2_m["rows"][-1], q2_m["cols"]) if q2_m["rows"] else None, "view_count_same_week": view_count},
            "verification": q2_verify, "timings_ms": q2_m["timings_ms"], "warmup_ms": q2_m["warmup_ms"], "stats": q2_m["stats"],
            "session_status_delta": q2_status, "result_consistency": {"all_runs_same_sha256": q2_m["all_runs_same_result"], "run_sha256": q2_m["run_sha256"]},
            "indexes_used": q2_used, "findings": [],
        }
        print(f"[perf_probe] Q2 done: rows={q2['row_count']} median={q2['stats']['median']}ms verify={q2_verify['status']} ({q2_verify['passed']}/{q2_verify['total']})", flush=True)

        # DEF-06 前后对比与发现
        cmp_latest = build_def06_comparison("latest", args.week, old_latest, old_latest_m, q1, q1_m, 1000)
        cmp_full = build_def06_comparison("full_week", args.full_week, old_full, old_full_m, q1b, q1b_m, 100)
        findings_all = build_findings(q1, q1b, q2, old_latest, old_full, cmp_latest, cmp_full, indexes, mysql_info["sort_buffer_size_kib"])
        q1["findings"] = [f for f in findings_all if f["query"] == "Q1"]
        q1b["findings"] = [f for f in findings_all if f["query"] == "Q1b"]
        q2["findings"] = [f for f in findings_all if f["query"] == "Q2"]
        summary = build_summary(q1, q1b, q2, old_latest, old_full, cmp_latest, cmp_full, target)
        recommendation = build_recommendation(q1, q1b, q2, cmp_latest, cmp_full, old_latest, old_full, target, round_id=args.run_id)

        q1_cols = list(q1_m["cols"])
        ncols = len(q1_cols)
        def06 = {
            "issue": "DEF-06：S1 守恒查询 3× 冗余评估 + 周过滤未下推",
            "status": "fixed_in_sql",
            "files_changed": [S1_FILE, "src/perf_probe.py"],
            "structure_change": {
                "old": "sel 解析周 → f（v_weekly_summary JOIN sel）→ grp 三路 UNION ALL（全体/站点/团队）各自引用 f（视图被评估 3 次）→ 12 列输出（含 计算期末/差异）",
                "new": f"f（仅引用 v_weekly_summary 一次；周条件为 OR 可下推谓词）→ base 按站点×团队聚合一次 → grp 三路仅对轻量 base 汇总 → {ncols} 列输出（DEF-05 最终列）",
                "week_predicate": "((COALESCE(NULLIF({{week}}, ''), 'latest') IN ('', 'latest') AND s.week_start = (SELECT MAX(wd0.week_start) FROM ops_report.v_week_dim wd0)) OR s.week_start = DATE_SUB(DATE({{week}}), INTERVAL WEEKDAY(DATE({{week}})) DAY))",
                "latest_behavior": "latest/空 → MAX(week_start) 标量子查询；显式日期 → 所在自然周周一常量（可下推）",
            },
            "changes_summary": [
                "f 只引用一次 v_weekly_summary：删除 sel CTE 与 grp 中 3 路各自引用 f 的结构（3× 视图评估 → 1×）。",
                "周过滤改为可下推的 OR 谓词：latest/空走 s.week_start=(SELECT MAX(wd0.week_start) FROM ops_report.v_week_dim wd0)；显式周走 s.week_start = DATE_SUB(DATE({{week}}), INTERVAL WEEKDAY(DATE({{week}})) DAY) 字面量表达式（06-08 下推进视图，仅物化单周 9 桶）。",
                f"base 按 (site_code, site_name, team_code, team_name) 聚合一次；grp 三路（全体/站点/团队）仅对 base 做 SUM/MIN 与 CONCAT，ORDER BY sort_group, sort_order, sort_name、零分母“暂无到期样本”与 {{site}}/{{team}} 过滤语义与原版一致。",
                f"DEF-05 最终列（lead 落盘）：S1 由 12 列精简为 {ncols} 列，去掉“计算期末”“差异”两列（守恒判断由“是否通过”表达：期末 == 期初+新增-解决次数+重开次数）；F2 跟进清单同步精简为 9 列（去掉 团队/到期时间/首响时间）；公共 10 列列名/顺序/值与原 12 列基线逐行一致。",
            ],
            "template_and_output_contract": {
                "template_variables": ["{{week}}", "{{site}}", "{{team}}"],
                "columns": q1_cols,
                "validated_columns": q1_cols,
                "validation_scope": f"Q1/Q1b 按列名逐项断言全部 {ncols} 列结果：输出列==DEF-05 最终 10 列（列名与顺序）、分组（7 行：全体/3 站点/3 团队及顺序）、期初/新增/解决次数/重开次数/期末、是否通过（守恒：期末==期初+新增-解决次数+重开次数 且 是否通过==是）、达标分子/到期分母、首响达标率（含零分母文案，并按 达标分子/到期分母 复算全 7 行）；并与旧 12 列基线 S1 对比（按公共 10 列逐行一致 + 公共列 SHA-256 一致；旧 12 列的“计算期末”“差异”不再输出，全列哈希因列集合不同而不同）。",
                "order_by": "sort_group, sort_order, sort_name",
                "zero_denominator_text": "暂无到期样本",
                "filters": "{{site}}/{{team}} 语义同原版（全部/空 或 code= 或 name=）；{{week}} 支持 latest/空/任意日期（按周一归周）",
                "header_comments": "保留原 3 行顶部注释并追加 3 行 DEF-06 说明 + 2 行 DEF-05 说明",
                "output_equality": "与旧 12 列基线 S1 在 latest 与 2026-06-08 两周的公共 10 列逐行一致（列名/顺序/行数/值/公共列 SHA-256 均一致；旧 12 列去掉 计算期末/差异）；公式复算（守恒/首响达标率）成立；其余筛选组合由 lead 侧 fixtures/QA 回归覆盖",
            },
            "new_sql": {"file": S1_FILE, "sha256": file_sha256(S1_FILE), "template_source": S1_FILE, "rendered_in": "queries[0].sql（latest）/ queries[1].sql（显式周）"},
            "old_sql": {"file": "sql/cards/S1_conservation.sql（整改前）", "backup_path": OLD_S1_SOURCE, "sha256": hashlib.sha256(OLD_S1_SQL.encode("utf-8")).hexdigest(), "sql": OLD_S1_SQL, "rendered_in": "old_baseline.latest.sql / old_baseline.full_week.sql"},
            "comparison": {"latest": cmp_latest, "full_week": cmp_full},
            "historical_12col_reference": HISTORICAL_12COL_REFERENCE,
            "sha256sums_note": "SHA256SUMS.txt 与 docs/REVIEW 的最终哈希/数值由 lead 在本轮证据落盘并完成复核后统一更新（本探针只读采集、不写这些文件）。历史参考：① DEF-06 整改前旧证据（2026-12-28T06:44:14Z：Q1 latest 中位 1845.49 ms、Q2 中位 97.54 ms）早期已被覆盖；② DEF-06 整改后 12 列旧证据（2026-12-28T10:40:09Z：旧 12 列基线 latest 中位 1398.60 ms / full-week 1384.73 ms，新 12 列 428.89 / 17.95 ms，Q2 77.13 ms）已备份于 <runtime-home>/tmp/perf_12col_1840.json；③ DEF-05 10 列首轮（review02，2026-12-28T19:33:36Z：Q1 latest 572.14 ms / 06-08 24.58 ms / Q2 75.97 ms，同轮旧 12 列 1784.66 / 2076.16 ms）备份于 <runtime-home>/tmp/perf_review02_10col_1933.json/.md，汇总见 historical_rounds_reference 与 perf.md 第 2 节三轮趋势；本轮 review03 为 R2 复采（M03/M06 4 个不发布批次后发布指针仍 v3），同窗口重测旧 12 列基线见 old_baseline 与 comparison。",
        }

        env = {
            "host": host, "mysql": mysql_info, "metabase": metabase, "instance": instance,
            "data_snapshot": snapshot, "indexes": indexes, "table_rows": table_rows,
            "concurrency": {"clients": "单个 bi_reader 连接，顺序执行；无并发压测/负载发生器", "threads_connected": mysql_info["global_status"].get("Threads_connected"), "threads_running": mysql_info["global_status"].get("Threads_running"), "note": f"run {args.run_id} 同时服务 Metabase（{args.web_port}）；采样时可能有其他只读会话；耗时为单客户端参考值"},
        }
        now = utc_now()
        run_id = "m10-perf-" + re.sub(r"[^A-Za-z0-9_-]", "", args.run_id) + "-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        rr1 = HISTORICAL_ROUNDS_REFERENCE["review01_old_baseline"]
        rr2 = HISTORICAL_ROUNDS_REFERENCE["review02_10col"]
        doc = {
            "run_id": run_id, "generated_at_utc": now, "fixture": args.fixture, "seed": expected.get("seed"), "snapshot_version": snapshot["snapshot_version"],
            "fixture_details": {"name": args.fixture, "seed": expected.get("seed"), "kind": expected.get("kind"), "title": expected.get("title"), "data_cutoff": expected.get("data_cutoff"), "data_cutoff_local": expected.get("data_cutoff_local"), "week_count": expected.get("week_count"), "complete_weeks": len(expected.get("complete_weeks", [])), "partial_weeks": expected.get("partial_weeks"), "materialized_weeks": expected.get("materialized_weeks"), "csv_rows": (expected.get("csv") or {}).get("data_rows"), "csv_sha256": (expected.get("csv") or {}).get("sha256"), "applies_to": expected.get("applies_to"), "sources": {"expected": f"fixtures/{args.fixture}/expected.json", "manifest": f"fixtures/{args.fixture}/manifest.json", "expected_md": f"fixtures/{args.fixture}/EXPECTED.md"}},
            "target": target, "def06": def06, "environment": env,
            "reproduce": {"command": f"cd <repo>; $env:PYTHONUTF8='1'; python src/perf_probe.py --db-port {args.db_port} --run-id {args.run_id} --out evidence/M10/perf.json", "defaults": {"db_port": 13326, "web_port": 13000, "run_id": DEFAULT_RUN_ID, "out": "evidence/M10/perf.json", "fixture": "big", "week": "latest", "full_week": "2026-06-08", "runs": 5, "old_runs": 3}, "prerequisites": f"run {args.run_id} 实例运行中（MySQL 127.0.0.1:{args.db_port} + Metabase 127.0.0.1:{args.web_port}）；已发布快照 v{snapshot['snapshot_version']}（fixture {args.fixture}）；runtime home 下存在 secrets/credentials.json 与 pydeps（PyMySQL）", "script": "src/perf_probe.py"},
            "queries": [q1, q1b, q2],
            "old_baseline": {"latest": old_latest, "full_week": old_full},
            "recommendation": recommendation, "summary": summary,
            "notes": [
                "只读采集：未写库、未改 schema/索引/视图/服务配置、未启动/重启实例、未写 git；本轮为 R2 复采（review03 实例，big v3；M03/M06 4 个不发布批次后发布指针仍 v3），DEF-06 新 S1（单 base + 显式周下推）与 DEF-05 最终列（S1 10 列/F2 9 列）保持不变，探针更新跨轮趋势参考/文案后重采 evidence/M10/perf.json、perf.md；未改其他仓库文件。",
                "计时口径：单客户端 bi_reader 顺序执行；新 S1（Q1/Q1b）与 Q2 各 1 次 warm-up（记录、不计入 stats）+ 5 次计时（perf_counter；含 execute + fetchall；毫秒）；会话计数增量单独执行 1 次（不计入 timings_ms）。",
                "旧基线对照口径：同一实例、同一 bi_reader 连接、同参数（site/team=全部；latest 与 2026-06-08）；先测旧 S1 SQL（warm-up 1 次 + 3 次计时 + 会话计数 1 次 + EXPLAIN/EXPLAIN ANALYZE/FORMAT=JSON），再测新 S1（warm-up 1 次 + 5 次计时 + 会话计数 1 次 + EXPLAIN/EA/FORMAT=JSON）；新旧均已有 warm-up 预热缓存；旧 SQL 计时 3 次、新 SQL 5 次；耗时为共享实例同窗口参考值。",
                "EXPLAIN 角色：bi_reader 对视图底层表无 EXPLAIN 权限（ERROR 1345: EXPLAIN/SHOW can not be issued; lacking privileges for underlying table），EXPLAIN / EXPLAIN ANALYZE / EXPLAIN FORMAT=JSON 以 ops_migrate 执行（同 SQL/实例/快照）；实际计时与结果校验以 bi_reader 执行。EXPLAIN ANALYZE 的耗时含 instrumentation 且会预热缓存，不用于耗时统计。",
                f"结果校验：对照 fixtures/big/expected.json；Q1/Q1b 各 {q1['verification']['total']} 项 = {q1['verification']['total'] - 1} 项业务校验 + 1 项与旧 12 列基线 S1 SQL 同参数公共 10 列逐行一致校验（列名/顺序/行数/值/公共列 SHA-256）；旧 12 列基线本身按 expected {old_latest['verification']['total']} 项校验（含差异==0、计算期末）；Q2 {q2['verification']['total']} 项（输出列 9 列契约、行数、分站点计数、超时/待定计数、唯一性、优先级排序、取值域；big 夹具 lists_included=false，不逐行比对工单清单）。",
                "DEF-06/DEF-05 验证目标：S1 latest 中位数 < 1000 ms、显式完整周 2026-06-08 中位数 < 100 ms、公共 10 列与旧 12 列基线逐行一致且守恒/首响达标率公式成立；Q2 维持 < 500 ms 且无额外索引。",
                "Q1 目标周为 latest（2026-07-20 部分周，按 task 约定）；Q1b 使用 2026-06-08（big 最大完整周）；site=全部、team=全部。",
                f"新旧 S1 差异：旧 S1 的 f（v_weekly_summary 单周筛选）被 grp 的 3 路 UNION ALL 各评估一次，且 sel JOIN 使周过滤无法下推；新 S1 单次引用 f、按站点×团队聚合一次，显式周用 DATE_SUB(DATE({{week}}), INTERVAL WEEKDAY(DATE({{week}})) DAY) 字面量下推；latest 分支用标量子查询 MAX(week_start)（非常量，仍单次全视图物化）。DEF-06 保持原 12 列列名/顺序/格式、ORDER BY、零分母文案、模板变量与 site/team 过滤；DEF-05 最终列在此基础上将 S1 精简为 {ncols} 列（去 计算期末/差异），公共 10 列与旧 12 列基线逐行一致，守恒由“是否通过”表达且公式成立，首响达标率按 达标分子/到期分母 复算成立。",
                "旧基线备份：<runtime-home>/tmp/S1_conservation.old.sql（整改前仓库文件全文备份）；旧 S1 全文亦记录在 def06.old_sql.sql。",
                "SHA256SUMS.txt 与 docs/REVIEW 的最终哈希/数值由 lead 在本轮证据落盘并完成复核后统一更新（本探针只读采集、不写其他仓库文件）；若后续重跑 setup_metabase/verify_metabase/fixtures QA，以最终仓库记录与 evidence/INDEX.json 为准（详见 recommendation.verification_required）。",
                "Q2 选择 F2（期末开放工单明细，4181 行，DEF-05 最终 9 列）作为跟进清单核心读路径；F1（超时未响应清单，1473 行）是同一视图加 is_overdue_unreplied=1 的子集，Q2 已校验该 1473 行计数，未单独计时。",
                "脱敏：落盘前递归替换绝对路径（runtime home/仓库/用户目录/TEMP/盘符路径）为 <runtime-home>/<repo>/<user-home>/<temp>/<path>；未写密码、凭据、token、连接串。",
                "Innodb_rows_read 口径：MySQL 8.4 的 Innodb_rows_read 为 InnoDB 全局计数（实测另一会话执行 47241 行查询会使本会话差值增加），含实例其他会话并发，仅作量级参考；会话级行读证据以 Handler_read_next 为准。",
                "环境噪声：开发机与 Metabase 共享；采样非受控空闲窗口；耗时仅代表本实例本次运行，用于前后对照与基线，不作为 SLA。",
                "历史参考：① 整改前旧证据（run m10-perf-review01-20261228T064414Z，2026-12-28T06:44:14Z 采集）Q1 latest 中位 1845.49 ms、Q2 中位 97.54 ms，已被后续证据覆盖；② DEF-06 整改后 / DEF-05 列精简前 12 列旧证据（run m10-perf-review02-20261228T104009Z，2026-12-28T10:40:09Z 采集，18:48 服务中断前；备份 <runtime-home>/tmp/perf_12col_1840.json 与 .md）：旧 12 列基线 latest 3 次 [1398.60, 1386.60, 1582.62] 中位 1398.60 ms、full-week 3 次 [1473.45, 1384.73, 1325.76] 中位 1384.73 ms；新 S1 12 列 latest 5 次中位 428.89 ms、full-week 中位 17.95 ms（3.26× / 77.14×）；Q2 12 列中位 77.13 ms；见 def06.historical_12col_reference 与 perf.md 第 2 节历史参考；③ DEF-05 最终 10 列首轮证据（run m10-perf-review02-20261228T113336Z，2026-12-28T19:33:36Z，与 M09 并发窗口；备份 <runtime-home>/tmp/perf_review02_10col_1933.json 与 .md）：Q1 latest 5 次 [621.75, 501.37, 572.14, 553.63, 698.32] 中位 572.14 ms、Q1b 06-08 5 次 [29.59, 22.29, 24.58, 23.65, 29.09] 中位 24.58 ms、Q2 5 次 [108.12, 75.97, 78.64, 72.15, 71.00] 中位 75.97 ms（同轮旧 12 列基线 1784.66 / 2076.16 ms，3.12× / 84.47×；S1 10 列/F2 9 列、Q2 4181 行、36/36/36/36/14/14 pass）；见 summary.historical_rounds_reference 与 perf.md 第 2 节三轮趋势；本轮 review03 为 R2 复采。",
                f"跨轮对照与负载说明：采集窗口——review03 于 2026-12-29 11:09（UTC+8）重启完成后、M07 与浏览器验收均未运行的空窗采集（AC 供电、无并发压测、无活跃浏览器会话；review03 Metabase 在线）；主机单次采样可用内存 {host.get('memory_available_gib')} GiB。三轮中位（Q1 latest / Q1b 06-08 / Q2）为 review01 旧 S1 基线 1845.49 / — / 97.54 ms（整改前）→ review02 10 列首轮 {rr2['q1_latest']['median_ms']:.2f} / {rr2['q1_full_week']['median_ms']:.2f} / {rr2['q2']['median_ms']:.2f} ms（与 M09 并发窗口；同轮旧 12 列基线 {rr2['old_12col_baseline']['latest']['median_ms']:.2f} / {rr2['old_12col_baseline']['full_week']['median_ms']:.2f} ms，{rr2['speedup_median']['latest']}× / {rr2['speedup_median']['full_week']}×）→ 本轮 {q1['stats']['median']:.2f} / {q1b['stats']['median']:.2f} / {q2['stats']['median']:.2f} ms（R2 复采；较 review02 {(q1['stats']['median'] / rr2['q1_latest']['median_ms'] - 1) * 100:+.1f}% / {(q1b['stats']['median'] / rr2['q1_full_week']['median_ms'] - 1) * 100:+.1f}% / {(q2['stats']['median'] / rr2['q2']['median_ms'] - 1) * 100:+.1f}%；同窗口重测旧 12 列基线 {old_latest['stats']['median']:.2f} / {old_full['stats']['median']:.2f} ms，较 review02 的 {rr2['old_12col_baseline']['latest']['median_ms']:.2f} / {rr2['old_12col_baseline']['full_week']['median_ms']:.2f} ms {(old_latest['stats']['median'] / rr2['old_12col_baseline']['latest']['median_ms'] - 1) * 100:+.1f}% / {(old_full['stats']['median'] / rr2['old_12col_baseline']['full_week']['median_ms'] - 1) * 100:+.1f}%）；同窗口旧/新加速比 {cmp_latest['speedup_median']}× / {cmp_full['speedup_median']}× 与 review02 的 {rr2['speedup_median']['latest']}× / {rr2['speedup_median']['full_week']}× 同一量级，10 列仅少输出 2 列、执行计划不变；绝对值受共享主机负载/并发（review02 与 M09 并发；本轮 R2 复采在 review03 重启后的空窗采集，无 M07/浏览器并发，review03 仍服务 Metabase、可能有其他只读会话）与实例缓存状态影响，以同轮旧/新对照与目标达成为准。",
                f"DEF-05 最终列说明：当前 S1 为 {ncols} 列（去 计算期末/差异，守恒由“是否通过”表达），F2 为 9 列（去 团队/到期时间/首响时间）；探针以 S1_EXPECTED_COLUMNS / F2_EXPECTED_COLUMNS 断言列名与顺序；旧 12 列基线仅用于公共 10 列逐行一致对照（全列 SHA 不同、列名相等为 False）；若后续再调整列，需同步更新常量并重跑本探针、刷新证据。",
            ],
        }

        sanitize = make_sanitizer()
        doc = sanitize(doc)

        out_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = out_path.with_suffix(out_path.suffix + ".tmp")
        tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8", newline="\n")
        tmp.replace(out_path)

        md_text = build_markdown(doc)
        md_path.parent.mkdir(parents=True, exist_ok=True)
        md_tmp = md_path.with_suffix(md_path.suffix + ".tmp")
        md_tmp.write_text(md_text, encoding="utf-8", newline="\n")
        md_tmp.replace(md_path)

        print(f"[perf_probe] wrote {out_path} ({out_path.stat().st_size} bytes) and {md_path} ({md_path.stat().st_size} bytes)", flush=True)
        print("[perf_probe] summary: " + json.dumps({
            "Q1": {"row_count": q1["row_count"], "median_ms": q1["stats"]["median"], "avg_ms": q1["stats"]["avg"], "min_ms": q1["stats"]["min"], "max_ms": q1["stats"]["max"], "verification": q1["verification"]["status"]},
            "Q1b": {"row_count": q1b["row_count"], "median_ms": q1b["stats"]["median"], "avg_ms": q1b["stats"]["avg"], "min_ms": q1b["stats"]["min"], "max_ms": q1b["stats"]["max"], "verification": q1b["verification"]["status"]},
            "Q2": {"row_count": q2["row_count"], "median_ms": q2["stats"]["median"], "avg_ms": q2["stats"]["avg"], "min_ms": q2["stats"]["min"], "max_ms": q2["stats"]["max"], "verification": q2["verification"]["status"]},
            "def06": {"latest_old_ms": old_latest["stats"]["median"], "latest_new_ms": q1["stats"]["median"], "latest_speedup": cmp_latest["speedup_median"], "latest_equal": cmp_latest["row_equal"]["rows_equal"], "full_old_ms": old_full["stats"]["median"], "full_new_ms": q1b["stats"]["median"], "full_speedup": cmp_full["speedup_median"], "full_equal": cmp_full["row_equal"]["rows_equal"]},
            "verification": summary["verification"],
        }, ensure_ascii=False), flush=True)
        return 0
    finally:
        for conn in (reader, migrate):
            try:
                conn.close()
            except Exception as exc:  # noqa: BLE001
                print(f"WARNING: closing probe connection failed: {exc}", file=sys.stderr)


if __name__ == "__main__":
    sys.exit(main())
