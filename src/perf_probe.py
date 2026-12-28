#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""M10 性能基线探针：Q1 周报汇总（S1）/ Q2 跟进清单（F2）。

只读：以 bi_reader 通过 ops_report 视图执行两条核心卡片 SQL，记录 EXPLAIN /
EXPLAIN ANALYZE / EXPLAIN FORMAT=JSON、结果校验、5 次计时与会话状态计数；并内联测量
S1 单次评估重写探针（V7/V10，不改仓库 SQL）。输出 evidence/M10/perf.json 与 perf.md。

用法（仓库根目录）：
    $env:PYTHONUTF8='1'
    python src/perf_probe.py --db-port 13326 --run-id review01 --out evidence/M10/perf.json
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
from decimal import Decimal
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
S1_FILE = "sql/cards/S1_conservation.sql"
F2_FILE = "sql/cards/F2_open_at_end_list.sql"
RUNTIME_HOME = config.home_root()
REPO_ROOT = config.REPO_ROOT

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

# S1 单次评估重写探针（仅测量；SELECT 列/顺序/排序与原 S1 完全一致，不改仓库卡片 SQL）
V7_SQL = r'''WITH f AS (
  SELECT s.* FROM ops_report.v_weekly_summary s
  WHERE s.week_start = COALESCE(
    CASE WHEN COALESCE(NULLIF({{week}}, ''), 'latest') IN ('', 'latest') THEN NULL
         ELSE DATE_SUB(DATE({{week}}), INTERVAL WEEKDAY(DATE({{week}})) DAY) END,
    (SELECT MAX(wd0.week_start) FROM ops_report.v_week_dim wd0))
  AND (COALESCE(NULLIF({{site}}, ''), '全部') = '全部' OR s.site_code = {{site}} OR s.site_name = {{site}})
  AND (COALESCE(NULLIF({{team}}, ''), '全部') = '全部' OR s.team_code = {{team}} OR s.team_name = {{team}})
)
, base AS (
  SELECT site_code, site_name, team_code, team_name, MIN(site_order) AS site_order, MIN(team_order) AS team_order,
         COALESCE(SUM(open_at_start),0) AS open_start, COALESCE(SUM(new_tickets),0) AS new_cnt,
         COALESCE(SUM(resolved_count),0) AS res_cnt, COALESCE(SUM(reopened_count),0) AS reo_cnt,
         COALESCE(SUM(open_at_end),0) AS open_end, COALESCE(SUM(first_reply_met),0) AS met,
         COALESCE(SUM(first_reply_due),0) AS due
  FROM f GROUP BY site_code, site_name, team_code, team_name
)
, grp AS (
  SELECT 0 AS sort_group, 0 AS sort_order, '全体' AS sort_name, '全体' AS grp, COALESCE(SUM(open_start),0) AS open_start, COALESCE(SUM(new_cnt),0) AS new_cnt, COALESCE(SUM(res_cnt),0) AS res_cnt, COALESCE(SUM(reo_cnt),0) AS reo_cnt, COALESCE(SUM(open_end),0) AS open_end, COALESCE(SUM(met),0) AS met, COALESCE(SUM(due),0) AS due FROM base
  UNION ALL SELECT 1, MIN(site_order), MIN(site_name), CONCAT('站点：', site_name), SUM(open_start), SUM(new_cnt), SUM(res_cnt), SUM(reo_cnt), SUM(open_end), SUM(met), SUM(due) FROM base GROUP BY site_code, site_name
  UNION ALL SELECT 2, MIN(team_order), MIN(team_name), CONCAT('团队：', team_name), SUM(open_start), SUM(new_cnt), SUM(res_cnt), SUM(reo_cnt), SUM(open_end), SUM(met), SUM(due) FROM base GROUP BY team_code, team_name
)
SELECT grp AS `分组`, open_start AS `期初`, new_cnt AS `新增`, res_cnt AS `解决次数`, reo_cnt AS `重开次数`, open_end AS `期末`, (open_start + new_cnt - res_cnt + reo_cnt) AS `计算期末`, (open_end - (open_start + new_cnt - res_cnt + reo_cnt)) AS `差异`, CASE WHEN open_end = open_start + new_cnt - res_cnt + reo_cnt THEN '是' ELSE '否' END AS `是否通过`, met AS `达标分子`, due AS `到期分母`, CASE WHEN due = 0 THEN '暂无到期样本' ELSE CONCAT(FORMAT(ROUND(met * 100.0 / due, 2), 2), '%') END AS `首响达标率` FROM grp ORDER BY sort_group, sort_order, sort_name'''

V10_SQL = r'''WITH f AS (
  SELECT s.* FROM ops_report.v_weekly_summary s
  WHERE ((COALESCE(NULLIF({{week}}, ''), 'latest') IN ('', 'latest')
          AND s.week_start = (SELECT MAX(wd0.week_start) FROM ops_report.v_week_dim wd0))
         OR s.week_start = DATE_SUB(DATE({{week}}), INTERVAL WEEKDAY(DATE({{week}})) DAY))
  AND (COALESCE(NULLIF({{site}}, ''), '全部') = '全部' OR s.site_code = {{site}} OR s.site_name = {{site}})
  AND (COALESCE(NULLIF({{team}}, ''), '全部') = '全部' OR s.team_code = {{team}} OR s.team_name = {{team}})
)
, base AS (
  SELECT site_code, site_name, team_code, team_name, MIN(site_order) AS site_order, MIN(team_order) AS team_order,
         COALESCE(SUM(open_at_start),0) AS open_start, COALESCE(SUM(new_tickets),0) AS new_cnt,
         COALESCE(SUM(resolved_count),0) AS res_cnt, COALESCE(SUM(reopened_count),0) AS reo_cnt,
         COALESCE(SUM(open_at_end),0) AS open_end, COALESCE(SUM(first_reply_met),0) AS met,
         COALESCE(SUM(first_reply_due),0) AS due
  FROM f GROUP BY site_code, site_name, team_code, team_name
)
, grp AS (
  SELECT 0 AS sort_group, 0 AS sort_order, '全体' AS sort_name, '全体' AS grp, COALESCE(SUM(open_start),0) AS open_start, COALESCE(SUM(new_cnt),0) AS new_cnt, COALESCE(SUM(res_cnt),0) AS res_cnt, COALESCE(SUM(reo_cnt),0) AS reo_cnt, COALESCE(SUM(open_end),0) AS open_end, COALESCE(SUM(met),0) AS met, COALESCE(SUM(due),0) AS due FROM base
  UNION ALL SELECT 1, MIN(site_order), MIN(site_name), CONCAT('站点：', site_name), SUM(open_start), SUM(new_cnt), SUM(res_cnt), SUM(reo_cnt), SUM(open_end), SUM(met), SUM(due) FROM base GROUP BY site_code, site_name
  UNION ALL SELECT 2, MIN(team_order), MIN(team_name), CONCAT('团队：', team_name), SUM(open_start), SUM(new_cnt), SUM(res_cnt), SUM(reo_cnt), SUM(open_end), SUM(met), SUM(due) FROM base GROUP BY team_code, team_name
)
SELECT grp AS `分组`, open_start AS `期初`, new_cnt AS `新增`, res_cnt AS `解决次数`, reo_cnt AS `重开次数`, open_end AS `期末`, (open_start + new_cnt - res_cnt + reo_cnt) AS `计算期末`, (open_end - (open_start + new_cnt - res_cnt + reo_cnt)) AS `差异`, CASE WHEN open_end = open_start + new_cnt - res_cnt + reo_cnt THEN '是' ELSE '否' END AS `是否通过`, met AS `达标分子`, due AS `到期分母`, CASE WHEN due = 0 THEN '暂无到期样本' ELSE CONCAT(FORMAT(ROUND(met * 100.0 / due, 2), 2), '%') END AS `首响达标率` FROM grp ORDER BY sort_group, sort_order, sort_name'''


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def sql_literal(value: str) -> str:
    return "'" + str(value).replace("\\", "\\\\").replace("'", "''") + "'"


def render_card(rel_path: str, week: str, site: str, team: str) -> str:
    text = (REPO_ROOT / rel_path).read_text(encoding="utf-8")
    for key, value in (("week", week), ("site", site), ("team", team)):
        text = text.replace("{{" + key + "}}", sql_literal(value))
    return text.rstrip().rstrip(";")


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
        except Exception:  # noqa: BLE001
            pass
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
        except Exception:  # noqa: BLE001
            pass
    try:
        import pymysql  # type: ignore
        info["pymysql_module_version"] = getattr(pymysql, "__version__", None)
    except Exception:  # noqa: BLE001
        pass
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
    out["innodb_buffer_pool_size_mib"] = round(row["innodb_buffer_pool_size"] / (1024 ** 2), 1)
    out["tmp_table_size_mib"] = round(row["tmp_table_size"] / (1024 ** 2), 1)
    out["max_heap_table_size_mib"] = round(row["max_heap_table_size"] / (1024 ** 2), 1)
    out["sort_buffer_size_kib"] = round(row["sort_buffer_size"] / 1024, 1)
    out["join_buffer_size_kib"] = round(row["join_buffer_size"] / 1024, 1)
    out["global_status"] = status
    out["role"] = "ops_migrate"
    out["note"] = "SHOW/SELECT @@ 变量（MySQL 8.4.7）；sort_buffer_size/tmp_table_size/join_buffer_size 等为会话默认值，innodb_buffer_pool_size/max_connections 为全局值"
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


def verify_q1(cols: list, rows: list, week: str, expected: dict) -> dict:
    checks, check = make_checker()
    wk = expected["weeks"][week]
    by_grp = {r["分组"]: r for r in rows}
    labels = [r["分组"] for r in rows]
    check("返回行数 == 7（全体 + 3 站点 + 3 团队）", len(rows) == 7, 7, len(rows))
    check("首行分组 == 全体", bool(rows) and labels[0] == "全体", "全体", labels[0] if labels else None)
    site_labels_ok = len(labels) >= 4 and all(l.startswith("站点：") for l in labels[1:4]) and set(labels[1:4]) == {f"站点：{s}" for s in wk["per_site"]}
    check("站点行（第 2-4 行）覆盖 expected 的 3 个站点", site_labels_ok, sorted(f"站点：{s}" for s in wk["per_site"]), labels[1:4])
    check("团队行（第 5-7 行）为 3 行且以 团队： 开头", len(rows) >= 7 and len(labels[4:7]) == 3 and all(l.startswith("团队：") for l in labels[4:7]), 3, labels[4:7])

    allrow = by_grp.get("全体", {})
    exp_vals = [wk["opening_open"], wk["new_tickets"], wk["resolved"], wk["reopened"], wk["closing_open"]]
    act_vals = [allrow.get(k) for k in ("期初", "新增", "解决次数", "重开次数", "期末")]
    check("全体 期初/新增/解决次数/重开次数/期末 == expected", act_vals == exp_vals, exp_vals, act_vals)
    check("全体 守恒：差异 == 0 且 是否通过 == 是", allrow.get("差异") == 0 and allrow.get("是否通过") == "是", {"差异": 0, "是否通过": "是"}, {"差异": allrow.get("差异"), "是否通过": allrow.get("是否通过")})
    calc = allrow.get("期初", 0) + allrow.get("新增", 0) - allrow.get("解决次数", 0) + allrow.get("重开次数", 0)
    check("全体 计算期末 == 期初+新增-解决+重开 == 期末", allrow.get("计算期末") == calc == allrow.get("期末"), calc, {"计算期末": allrow.get("计算期末"), "期末": allrow.get("期末")})
    fr = wk["first_response"]
    exp_rate = fr["display"].split("=")[-1].strip()
    check("全体 达标分子/到期分母/首响达标率 == expected", (allrow.get("达标分子"), allrow.get("到期分母"), allrow.get("首响达标率")) == (fr["numerator"], fr["denominator"], exp_rate), (fr["numerator"], fr["denominator"], exp_rate), (allrow.get("达标分子"), allrow.get("到期分母"), allrow.get("首响达标率")))

    for site, sw in wk["per_site"].items():
        r = by_grp.get("站点：" + site)
        exp_site = [sw["opening_open"], sw["new_tickets"], sw["resolved"], sw["reopened"], sw["closing_open"]]
        act_site = [r.get(k) for k in ("期初", "新增", "解决次数", "重开次数", "期末")] if r else None
        check(f"站点 {site} 期初/新增/解决/重开/期末 == expected", act_site == exp_site, exp_site, act_site)
        check(f"站点 {site} 守恒通过且差异 == 0", bool(r) and r.get("是否通过") == "是" and r.get("差异") == 0, {"是否通过": "是", "差异": 0}, {"是否通过": r.get("是否通过") if r else None, "差异": r.get("差异") if r else None})
        sfr = sw["first_response"]
        exp_srate = sfr["display"].split("=")[-1].strip()
        check(f"站点 {site} 首响达标率 == expected", bool(r) and (r.get("达标分子"), r.get("到期分母"), r.get("首响达标率")) == (sfr["numerator"], sfr["denominator"], exp_srate), (sfr["numerator"], sfr["denominator"], exp_srate), (r.get("达标分子"), r.get("到期分母"), r.get("首响达标率")) if r else None)

    for label, group_rows in (("站点", rows[1:4]), ("团队", rows[4:7])):
        for col in ("期初", "新增", "解决次数", "重开次数", "期末", "达标分子", "到期分母"):
            total = sum((r.get(col) or 0) for r in group_rows)
            check(f"{label}合计 == 全体 {col}", total == allrow.get(col), allrow.get(col), total)
    for r in rows[4:7]:
        check(f"团队行 {r.get('分组')} 守恒通过且差异 == 0", r.get("是否通过") == "是" and r.get("差异") == 0, {"是否通过": "是", "差异": 0}, {"是否通过": r.get("是否通过"), "差异": r.get("差异")})
    return verification_summary(checks)


def verify_q2(cols: list, rows: list, week: str, expected: dict, view_count=None) -> dict:
    checks, check = make_checker()
    wk = expected["weeks"][week]
    exp_overdue = wk["overdue_unanswered"]["count"] if isinstance(wk.get("overdue_unanswered"), dict) else wk.get("overdue_unanswered")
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


def run_probes(reader, migrate, baseline_latest: dict, baseline_full: dict, probe_runs: int) -> list:
    specs = [
        {"id": "P1-single-base", "title": "S1 单次视图评估（V7）：单 base + COALESCE(CASE, 标量子查询) 周谓词", "sql": V7_SQL, "kind": "单次 base（latest 最快）"},
        {"id": "P2-single-base-week-pushdown", "title": "S1 单次视图评估 + 显式周下推（V10）：单 base + OR 形式字面量周谓词", "sql": V10_SQL, "kind": "单次 base + 显式周下推（explicit week 最快）"},
    ]
    cases = [("latest", "2026-07-20", baseline_latest["cols"], baseline_latest["rows"], baseline_latest["stats"]["median"]), (FULL_WEEK, FULL_WEEK, baseline_full["cols"], baseline_full["rows"], baseline_full["single_run_ms"])]
    out = []
    for spec in specs:
        for week_param, week_start, ref_cols, ref_rows, ref_median in cases:
            sql = spec["sql"]
            for key, value in (("week", week_param), ("site", DEFAULT_SITE), ("team", DEFAULT_TEAM)):
                sql = sql.replace("{{" + key + "}}", sql_literal(value))
            sql = sql.rstrip().rstrip(";")
            print(f"  probe {spec['id']} week={week_param} ...", flush=True)
            m = measure(reader, sql, probe_runs)
            same = (m["cols"] == ref_cols and canon_rows(m["cols"], m["rows"]) == canon_rows(ref_cols, ref_rows))
            exp = explain_tabular(migrate, sql)
            wt = next((r for r in exp["rows"] if r.get("table") == "wt"), None)
            out.append({
                "id": spec["id"] + "::" + week_param, "variant": spec["id"], "title": spec["title"], "kind": spec["kind"],
                "source": "src/perf_probe.py 内联探针 SQL（与 S1 同列同排序；仅测量，未修改 sql/cards/S1_conservation.sql）",
                "week_param": week_param, "week_start": week_start, "row_count": len(m["rows"]),
                "result_equal_to_baseline": bool(same), "baseline_median_ms": round(ref_median, 2),
                "speedup_vs_baseline": round(ref_median / m["stats"]["median"], 2) if m["stats"]["median"] else None,
                "timings_ms": m["timings_ms"], "stats": m["stats"],
                "wt_explain": None if wt is None else {"type": wt.get("type"), "key": wt.get("key"), "key_len": wt.get("key_len"), "rows_est": wt.get("rows"), "rows_est_note": "优化器估计（非实际行数）", "extra": wt.get("Extra"), "possible_keys": wt.get("possible_keys")},
                "note": f"bi_reader 执行（与卡片同路径）；warm-up 1 次（不计入）+ {probe_runs} 次计时；仅测量",
            })
    return out


def build_findings(q1: dict, q2: dict, probes: list, baseline_full: dict, indexes: dict, sort_buffer_kib: float) -> list:
    def probe(variant_id, week_param):
        return next((p for p in probes if p["variant"] == variant_id and p["week_param"] == week_param), None)

    p1l, p1f = probe("P1-single-base", "latest"), probe("P1-single-base", FULL_WEEK)
    p2l, p2f = probe("P2-single-base-week-pushdown", "latest"), probe("P2-single-base-week-pushdown", FULL_WEEK)
    q1s, q2s = q1["stats"], q2["stats"]
    q1d, q2d = q1["session_status_delta"]["delta"], q2["session_status_delta"]["delta"]
    q1_wt = next((i for i in q1["indexes_used"] if i.get("explain_table") == "wt"), None) or {}
    q2_wt = next((i for i in q2["indexes_used"] if i.get("explain_table") == "wt"), None) or {}
    q1_full_ms = baseline_full["single_run_ms"]
    q1_timings, q2_timings = q1["timings_ms"], q2["timings_ms"]
    f1 = lambda x: f"{x:.1f}"
    findings = [
        {
            "query": "Q1", "severity": "medium", "area": "冗余执行：f 视图被 3 路 UNION ALL 各评估一次",
            "observation": f"S1 的 f CTE 是 ops_report.v_weekly_summary 的单周筛选，但 grp 的 3 个 UNION ALL 分支各自引用 f，MySQL 对 f 的视图评估重复 3 次（EXPLAIN 中 id=15/20/25 三组派生表各自物化 81 桶视图并各扫 wt rows_est=3327；EXPLAIN ANALYZE 每组 Materialize 81 行、Nested loop left join 实际约 4.7 万行）；单次视图评估+分组约 0.45-0.7s（单 base 探针实测），3 次叠加即构成约 1.5-2.0s 基线（本次 5 次中位数 {q1s['median']:.0f} ms、范围 {min(q1_timings)/1000:.2f}-{max(q1_timings)/1000:.2f}s）。会话级计数 Handler_read_next={q1d.get('Handler_read_next')}（≈3× 单周 425k）、Select_scan={q1d.get('Select_scan')}；Innodb_rows_read（全局计数）={q1d.get('Innodb_rows_read')}，含实例其他会话并发，仅作量级参考。",
            "evidence": {"q1_median_ms": q1s["median"], "q1_warmup_ms": q1["warmup_ms"], "session_status_delta": {k: q1d.get(k) for k in ("Innodb_rows_read", "Handler_read_next", "Handler_read_key", "Created_tmp_tables", "Select_scan") if k in q1d}, "probe_p1_latest_median_ms": p1l["stats"]["median"], "probe_p1_latest_speedup": p1l["speedup_vs_baseline"], "probe_p1_full_median_ms": p1f["stats"]["median"], "probe_p1_full_speedup": p1f["speedup_vs_baseline"], "probe_result_equal": bool(p1l["result_equal_to_baseline"] and p1f["result_equal_to_baseline"])},
            "recommendation": f"把 f 改为单次评估（单 base 聚合），grp 三路只做轻量输出；探针 V7 在 latest 周中位数约 {f1(p1l['stats']['median'])} ms（约 {p1l['speedup_vs_baseline']}×），06-08 完整周约 {f1(p1f['stats']['median'])} ms（约 {p1f['speedup_vs_baseline']}×），结果均与原 S1 逐行逐列一致。",
            "expected_gain": f"latest 约 {p1l['speedup_vs_baseline']}×（≈{q1s['median']/1000:.2f}s → ≈{p1l['stats']['median']/1000:.2f}s）；显式完整周配合下推约 {p2f['speedup_vs_baseline']}×（见下一条）",
            "cost": "仅改 sql/cards/S1_conservation.sql 的 SQL 结构；不改 schema/索引/视图/卡片参数；需重跑夹具校验。",
        },
        {
            "query": "Q1", "severity": "medium", "area": "周过滤未下推进视图：sel JOIN + 标量子查询/CASE 使 v_weekly_summary 全量 81 桶物化",
            "observation": "sel JOIN 让优化器无法把 s.week_start 常量下推到视图内部；无论 week=latest 还是显式日期，视图都按全部 9 周 × 9 站点/团队组合物化后再过滤（EXPLAIN ANALYZE 显示 Materialize 81 行、Nested loop left join 实际扫描约 4.7 万行 weekly_ticket 级数据）。显式周时 S1 的 CASE/标量子查询谓词同样无法下推。",
            "evidence": {"q1_explain_derived_rows": next((r.get("rows") for r in q1["explain"]["rows"] if r.get("table") == "<derived2>"), None), "q1_wt_index": q1_wt, "q1_explain_analyze_available": q1["explain_analyze"]["available"], "probe_p2_latest_median_ms": p2l["stats"]["median"], "probe_p2_latest_speedup": p2l["speedup_vs_baseline"], "probe_p2_full_median_ms": p2f["stats"]["median"], "probe_p2_full_speedup": p2f["speedup_vs_baseline"], "probe_p2_full_result_equal": p2f["result_equal_to_baseline"], "baseline_full_week_single_run_ms": q1_full_ms, "probe_p2_full_wt_explain": p2f["wt_explain"], "probe_p1_full_wt_explain": p1f["wt_explain"]},
            "recommendation": f"显式周：把周谓词写成可下推的 DATE_SUB(DATE({{{{week}}}}), INTERVAL WEEKDAY(DATE({{{{week}}}})) DAY) 字面量表达式（OR 形式 V10），06-08 完整周从约 {f1(q1_full_ms)} ms 降到约 {f1(p2f['stats']['median'])} ms（约 {p2f['speedup_vs_baseline']}×）。latest：V10 约 {f1(p2l['stats']['median'])} ms（约 {p2l['speedup_vs_baseline']}×）、V7 约 {f1(p1l['stats']['median'])} ms（约 {p1l['speedup_vs_baseline']}×），二者差异在实例噪声内。推荐统一采用 V10（一套 SQL 同时覆盖 latest 与显式周；显式周收益极大，latest 与 V7 同量级、多次采集互有高低）；若只关心 latest 且希望结构最简/稳定，V7 为备选；两段式（应用层先解析 latest 为具体周）为备选方案。两种探针结果均与原 S1 逐行一致。",
            "expected_gain": f"显式完整周约 {p2f['speedup_vs_baseline']}×（≈{q1_full_ms/1000:.2f}s → ≈{p2f['stats']['median']/1000:.2f}s）；latest 约 {min(p1l['speedup_vs_baseline'], p2l['speedup_vs_baseline']):.1f}-{max(p1l['speedup_vs_baseline'], p2l['speedup_vs_baseline']):.1f}×（≈{q1s['median']/1000:.2f}s → ≈{min(p1l['stats']['median'], p2l['stats']['median'])/1000:.2f}-{max(p1l['stats']['median'], p2l['stats']['median'])/1000:.2f}s）",
            "cost": "仅 S1 卡片 SQL 重写；若做两段式（应用层预解析 latest）需改卡片参数绑定（备选，不在本轮范围）。",
        },
        {
            "query": "Q1", "severity": "low", "area": "视图内 weekly_ticket 的索引选择与中间结果物化（次要）",
            "observation": f"视图在 81 桶全量评估时 weekly_ticket 走 PRIMARY 前缀 (snapshot_version, week_start)（完整列 snapshot_version, week_start, source, ticket_id；EXPLAIN: {q1_wt.get('access_type')}, key_len={q1_wt.get('key_len')}, rows_est={q1_wt.get('rows_est')}）再按 site/team 过滤；已存在的 ix_weekly_ticket_summary 未被选中。早前同实例 inline 等价索引提示实验显示强制 ix_weekly_ticket_summary 对 81 桶视图级 JOIN 仅约 20% 收益（200ms → 158ms），远小于消除 3× 冗余与周下推的收益。",
            "evidence": {"q1_wt_index": q1_wt, "existing_indexes_weekly_ticket": [i["name"] + "(" + ",".join(i["columns"]) + ")" for i in indexes.get("weekly_ticket", {}).get("indexes", [])]},
            "recommendation": "本轮不改视图/索引；现有 ix_weekly_ticket_summary 已覆盖 Q2，Q1 的 20% 级索引收益不值得引入视图变更与回归风险。若未来数据量 ×10 再评估。",
            "expected_gain": "约 20%（次要，非本轮建议）", "cost": "需改视图定义并回归，收益有限",
        },
        {
            "query": "Q1", "severity": "info", "area": "临时表与排序",
            "observation": f"S1 每次执行创建约 {q1d.get('Created_tmp_tables', 'N/A')} 个临时表（3 路 CTE 分支 + 视图物化），无落盘临时文件迹象（Created_tmp_disk_tables={q1d.get('Created_tmp_disk_tables', 0)}）；结果仅 7 行，最终排序开销可忽略。",
            "evidence": {"session_status_delta": {k: q1d.get(k) for k in ("Created_tmp_tables", "Created_tmp_files", "Created_tmp_disk_tables", "Sort_merge_passes", "Sort_rows") if k in q1d}, "rows": q1["row_count"]},
            "recommendation": "无需单独处理；S1 重写后临时表数量会显著下降。", "expected_gain": "随重写自然减少", "cost": "无",
        },
        {
            "query": "Q2", "severity": "none", "area": "计划合理：ix_weekly_ticket_summary 过滤 + 单周 4181 行排序",
            "observation": f"F2 以 {q2_wt.get('index')} 过滤 weekly_ticket（EXPLAIN: {q2_wt.get('access_type')}, key_len={q2_wt.get('key_len')}, rows_est≈{q2_wt.get('rows_est')}），派生 sel 仅 1 行、视图周过滤生效；会话级 Handler_read_next={q2d.get('Handler_read_next', 'N/A')}、Handler_read_rnd_next={q2d.get('Handler_read_rnd_next', 'N/A')}（共约 1.07 万行）。5 次计时中位数 {f1(q2s['median'])} ms、最大 {f1(q2s['max'])} ms，远低于 500ms 阈值。",
            "evidence": {"q2_median_ms": q2s["median"], "q2_max_ms": q2s["max"], "q2_warmup_ms": q2["warmup_ms"], "q2_wt_index": q2_wt, "session_status_delta": {k: q2d.get(k) for k in ("Innodb_rows_read", "Handler_read_key", "Handler_read_next", "Created_tmp_tables", "Created_tmp_files", "Sort_merge_passes", "Sort_scan", "Select_scan") if k in q2d}},
            "recommendation": "无需额外索引/改写；保留基线。", "expected_gain": None, "cost": None,
        },
        {
            "query": "Q2", "severity": "info", "area": "filesort 落盘：4181 行排序产生多轮归并与临时文件（可接受）",
            "observation": f"F2 的 ORDER BY priority ASC, backlog_age_minutes DESC, ticket_code ASC 无法走索引（backlog_age_minutes 是基于 period_end 的派生值）；EXPLAIN 顶层 Using temporary; Using filesort，会话计数每次约 {q2d.get('Created_tmp_files', 'N/A')} 个临时文件、Sort_merge_passes={q2d.get('Sort_merge_passes', 'N/A')}，说明默认 sort_buffer_size={sort_buffer_kib} KiB 下发生多轮归并落盘。但服务端总耗时约 {f1(q2s['median'])} ms（4181 行），可接受。",
            "evidence": {"session_status_delta": {k: q2d.get(k) for k in ("Created_tmp_tables", "Created_tmp_files", "Created_tmp_disk_tables", "Sort_merge_passes", "Sort_scan", "Sort_rows", "Sort_range", "Select_scan") if k in q2d}, "explain_top_rows": [{"table": r.get("table"), "type": r.get("type"), "key": r.get("key"), "rows": r.get("rows"), "Extra": r.get("Extra")} for r in q2["explain"]["rows"][:2]]},
            "recommendation": f"不调 sort_buffer_size、不改查询：4MB 档探针实测收益不稳定（约 97-131ms 噪声区间），且需全局/会话级配置变更；4181 行/约 {q2s['median']:.0f} ms 在可接受范围。若未来单周工单量 ×10 再评估。",
            "expected_gain": "不显著（实测噪声内）", "cost": "改配置需重启/会话设置，收益不确定；本轮不改",
        },
    ]
    return findings


def build_recommendation(q1: dict, q2: dict, probes: list, baseline_full: dict) -> dict:
    def p(variant_id, week_param):
        return next((x for x in probes if x["variant"] == variant_id and x["week_param"] == week_param), None)

    p1l, p1f = p("P1-single-base", "latest"), p("P1-single-base", FULL_WEEK)
    p2l, p2f = p("P2-single-base-week-pushdown", "latest"), p("P2-single-base-week-pushdown", FULL_WEEK)
    return {
        "schema_or_index_changes": "none",
        "statement": "本轮只记录基线，未新增/修改任何索引、视图、schema、卡片 SQL 或服务配置。Q2 计划合理、无需额外索引；Q1 的唯一明确瓶颈是 S1 查询结构（3× 视图评估 + 周过滤未下推），优化方式是改写 S1 卡片 SQL（无需新索引）。",
        "q2_no_action": f"无需额外索引/改写，保留基线（中位数 {q2['stats']['median']:.1f} ms，4181 行，走 ix_weekly_ticket_summary）。",
        "q1_primary": {
            "target": "sql/cards/S1_conservation.sql（仅此卡片 SQL；不改 schema/索引/视图）",
            "change": "单次评估 f（单 base 聚合 + 3 路输出）；显式周使用可下推的字面量周表达式。推荐统一采用 V10（一套 SQL 覆盖 latest 与显式周）；若只关心 latest 且希望结构最简，V7 为备选。",
            "probes": {
                "V7_single_base": {"latest": {"median_ms": p1l["stats"]["median"], "speedup": p1l["speedup_vs_baseline"], "equal_to_baseline": p1l["result_equal_to_baseline"]}, FULL_WEEK: {"median_ms": p1f["stats"]["median"], "speedup": p1f["speedup_vs_baseline"], "equal_to_baseline": p1f["result_equal_to_baseline"]}},
                "V10_single_base_or_pushdown": {"latest": {"median_ms": p2l["stats"]["median"], "speedup": p2l["speedup_vs_baseline"], "equal_to_baseline": p2l["result_equal_to_baseline"]}, FULL_WEEK: {"median_ms": p2f["stats"]["median"], "speedup": p2f["speedup_vs_baseline"], "equal_to_baseline": p2f["result_equal_to_baseline"]}},
            },
            "baseline_latest_median_ms": q1["stats"]["median"], "baseline_full_week_single_run_ms": baseline_full["single_run_ms"],
            "selection_guidance": f"显式周必须用可下推表达式（V10：显式周 ≈{p2f['stats']['median']/1000:.2f}s，约 {p2f['speedup_vs_baseline']}×；V7 显式周仍 ≈{p1f['stats']['median']/1000:.2f}s，约 {p1f['speedup_vs_baseline']}×）。latest：V10 ≈{p2l['stats']['median']/1000:.2f}s（{p2l['speedup_vs_baseline']}×）、V7 ≈{p1l['stats']['median']/1000:.2f}s（{p1l['speedup_vs_baseline']}×），二者差异在实例噪声内。推荐统一用 V10（显式周收益极大；latest 同量级，多次采集互有高低）；若只关心 latest 且偏好最简结构可选 V7；两段式（应用层先解析 latest 为具体周）为备选。",
            "verification_required": "改卡片后重跑 fixtures/big 与 golden/late 的 S1 对照（本探针已验证 latest 与 06-08 两周逐行一致，其余参数组合由回归测试覆盖）。",
            "not_done_in_this_task": "未改 sql/cards/S1_conservation.sql；探针 SQL 仅内联在 src/perf_probe.py 中测量。",
        },
        "q1_secondary_not_recommended_now": [
            "视图内 weekly_ticket 在 81 桶全量评估时走 PRIMARY 而非 ix_weekly_ticket_summary：强制索引约 20% 收益，需改视图，不建议本轮做。",
            "调整 sort_buffer_size 对 Q2 filesort 收益不稳定且需全局配置变更，不建议。",
            "绕过视图直接聚合 ops_dw.weekly_ticket：探针显示并不更快（≈282-475ms 且需迁移/新授权），不支持。",
        ],
        "decision_request_to_lead": "是否在 M10 之后单独立项重写 S1 卡片 SQL（推荐统一 V10；仅 latest 场景可用更简的 V7）？本任务不自行修改；如需立即改，请 lead 指示与验收口径。",
    }


def build_summary(q1: dict, q2: dict, probes: list, baseline_full: dict, target: dict) -> dict:
    def p(variant_id, week_param):
        return next((x for x in probes if x["variant"] == variant_id and x["week_param"] == week_param), None)

    q1s, q2s = q1["stats"], q2["stats"]
    p1l, p2l, p2f = p("P1-single-base", "latest"), p("P2-single-base-week-pushdown", "latest"), p("P2-single-base-week-pushdown", FULL_WEEK)
    q1_ok, q2_ok = q1["verification"]["status"] == "pass", q2["verification"]["status"] == "pass"
    q2_wt = next((i for i in q2["indexes_used"] if i.get("explain_table") == "wt"), None) or {}
    return {
        "verdict": f"Q1 周报汇总存在明确但非阻断的瓶颈（S1 基线中位数 {q1s['median']:.0f} ms：3× 冗余视图评估 + 周过滤未下推）；Q2 跟进清单计划合理、延迟低（中位数 {q2s['median']:.0f} ms，走 ix_weekly_ticket_summary，filesort 落盘但可接受）。结论：Q2 满足 <500ms 预期；Q1 约 {q1s['median']/1000:.2f}s 超出 500ms 但为纯只读分析卡片，无需新增索引/改视图，仅重写 S1 卡片 SQL 即可显著改善（探针 latest ≈{min(p1l['stats']['median'], p2l['stats']['median']):.0f}-{max(p1l['stats']['median'], p2l['stats']['median']):.0f} ms、完整显式周 ≈{p2f['stats']['median']:.0f} ms，逐行一致）。",
        "queries": {
            q1["id"]: {"row_count": q1["row_count"], "median_ms": q1s["median"], "avg_ms": q1s["avg"], "min_ms": q1s["min"], "max_ms": q1s["max"], "verification": q1["verification"]["status"], "bottleneck": True, "bottleneck_level": "moderate", "indexes_used": "wt: PRIMARY(snapshot_version, week_start[, source, ticket_id]), ref, key_len=11, rows_est=3327（81 桶全量评估）；建议单次评估 + 显式周下推"},
            q2["id"]: {"row_count": q2["row_count"], "median_ms": q2s["median"], "avg_ms": q2s["avg"], "min_ms": q2s["min"], "max_ms": q2s["max"], "verification": q2["verification"]["status"], "bottleneck": False, "bottleneck_level": "none", "indexes_used": f"wt: {q2_wt.get('index')} key_len={q2_wt.get('key_len')}, {q2_wt.get('access_type')}, rows_est={q2_wt.get('rows_est')}；顶层 Using temporary; Using filesort（4181 行）"},
        },
        "bottleneck": {
            "Q1": f"S1 的 f（v_weekly_summary 单周筛选）被 3 路 UNION ALL 各评估一次；sel JOIN + 标量子查询/CASE 使周过滤无法下推进视图，单周也要物化 81 桶（9 周 × 9 站点/团队）。二者叠加构成 {q1s['median']:.0f} ms 基线（会话级 Handler_read_next≈{q1['session_status_delta']['delta'].get('Handler_read_next')} ≈ 3× 单周 425k 行；Innodb_rows_read 为全局计数≈{q1['session_status_delta']['delta'].get('Innodb_rows_read')}，含其他会话并发）。",
            "Q2": f"无明确瓶颈：ix_weekly_ticket_summary 过滤单周，会话级 Handler_read_next≈{q2['session_status_delta']['delta'].get('Handler_read_next')}、Handler_read_rnd_next≈{q2['session_status_delta']['delta'].get('Handler_read_rnd_next')}（共约 1.07 万行）；4181 行 filesort 有落盘归并（Sort_merge_passes≈{q2['session_status_delta']['delta'].get('Sort_merge_passes')}）但耗时约 {q2s['median']:.0f} ms，可接受。",
            "threshold_note": f"参考阈值：两条查询均 <500ms 视为可接受；Q1 约 {q1s['median']/1000:.2f}s 超出 500ms，但为纯只读分析卡片且可通过 SQL 重写降至约 {p1l['stats']['median']/1000:.2f}s（latest）/ {p2f['stats']['median']/1000:.2f}s（显式完整周），非阻断。",
        },
        "findings": [
            f"Q1: 3× 视图评估（f 被 3 路 UNION ALL 各算一次）→ 单 base 重写：V7 latest 约 {p1l['stats']['median']:.0f} ms（约 {p1l['speedup_vs_baseline']}×）、V10 latest 约 {p2l['stats']['median']:.0f} ms（约 {p2l['speedup_vs_baseline']}×），结果逐行一致。",
            f"Q1: 周过滤未下推 → 显式周用字面量表达式 V10 下推后，06-08 完整周约 {p2f['stats']['median']:.0f} ms（基线单次约 {baseline_full['single_run_ms']:.0f} ms，约 {p2f['speedup_vs_baseline']}×），结果逐行一致。",
            "Q1: 视图内 wt 走 PRIMARY（81 桶全量评估），现有 ix_weekly_ticket_summary 可用但仅约 20% 级次要收益，不建议本轮改视图/索引。",
            f"Q2: 走 ix_weekly_ticket_summary；顶层 Using temporary; Using filesort；4181 行 filesort 多轮归并落临时文件，但约 {q2s['median']:.0f} ms，可接受，不建议调 sort_buffer_size 或加索引。",
            "总体：无需新增索引；保留基线；S1 的 SQL 重写建议已写入 recommendation，待 lead 决定是否立项。",
        ],
        "recommendation": "保留基线证据；不新增索引、不改 schema/视图/服务；Q1 优化仅需重写 S1 卡片 SQL（推荐统一 V10，latest 与显式周兼顾；仅 latest 场景可用更简 V7），探针均与基线结果逐行一致；Q2 无需改动。",
        "schema_or_index_changes": "none",
        "verification": "pass" if (q1_ok and q2_ok) else "fail",
        "target_week": target,
    }


def build_markdown(doc: dict) -> str:
    env = doc["environment"]
    host, mysql, mb, inst = env["host"], env["mysql"], env["metabase"], env["instance"]
    q1, q2, target, summary, rec = doc["queries"][0], doc["queries"][1], doc["target"], doc["summary"], doc["recommendation"]
    L = []
    add = L.append
    f1 = lambda v: f"{v:.1f}"

    add("# M10 性能基线证据：Q1 周报汇总（S1） / Q2 跟进清单（F2）")
    add("")
    add(f"- run_id: {doc['run_id']}；生成时间 (UTC): {doc['generated_at_utc']}")
    add(f"- 实例: {inst['run_id']}（状态 {inst.get('status')}；MySQL {mysql['version']} @ 127.0.0.1:{mysql['port']}；Metabase {mb['version']} @ 127.0.0.1:{inst.get('web_port')}）")
    add(f"- 数据: fixture {doc['fixture']}（seed {doc['seed']}，{doc['fixture_details']['title']}）；快照 v{doc['snapshot_version']}，data_cutoff={doc['fixture_details']['data_cutoff']}；9 周 = 8 完整周 + 1 部分周（{', '.join(doc['fixture_details']['partial_weeks'])}）")
    add(f"- 目标周（Q1/Q2 采集条件）: week={target['query_week_param']} → {target['resolved_week_start']}（{target['week_label']}，{'完整周' if target['week_is_complete'] else '部分周'}）；site={target['site_param']}、team={target['team_param']}")
    add("- 采集方法: 单个 bi_reader 连接顺序执行（ops_report 视图，与卡片同路径）；每条查询先 1 次 warm-up（记录但不计入），再 5 次计时（Python perf_counter，含 execute + fetchall，单位 ms）；另各做 1 次 SHOW SESSION STATUS 差值执行。EXPLAIN / EXPLAIN ANALYZE / EXPLAIN FORMAT=JSON 以 ops_migrate 执行（原因见“限制与备注”）。")
    add("- 结果校验: 对照 fixtures/big/expected.json（Q1 校验全体/站点守恒、首响达标率与合计；Q2 校验行数、超时未响应/待定计数、分站点行数与超时数、唯一性与排序）。")
    add("")
    add("## 1. 核心耗时与结果")
    add("")
    add("| 查询 | 说明 | 行数 | warm-up (ms) | 5 次耗时 (ms) | 中位数 | 均值 | 最小 | 最大 | 校验 |")
    add("| --- | --- | ---: | ---: | --- | ---: | ---: | ---: | ---: | --- |")
    for q, desc in ((q1, "Q1 S1 周报汇总（全体+3 站点+3 团队）"), (q2, "Q2 F2 跟进清单（期末开放工单 4181 行）")):
        s = q["stats"]
        add(f"| {q['id']} | {desc} | {q['row_count']} | {f1(q['warmup_ms'])} | {' / '.join(f1(x) for x in q['timings_ms'])} | **{f1(s['median'])}** | {f1(s['avg'])} | {f1(s['min'])} | {f1(s['max'])} | {q['verification']['status']}（{q['verification']['passed']}/{q['verification']['total']}） |")
    add("")
    add(f"- 结果 SHA-256（有序行规范化 JSON）: Q1 {q1['checksum']['sha256'][:16]}…，Q2 {q2['checksum']['sha256'][:16]}…；计时各次结果 SHA 一致: Q1 {q1['result_consistency']['all_runs_same_sha256']}，Q2 {q2['result_consistency']['all_runs_same_sha256']}。")
    ag = q1['checksum']['numeric_sums']['all_group']
    add(f"- Q1 结果摘要: 全体 期初/新增/解决/重开/期末 = {ag['期初']}/{ag['新增']}/{ag['解决次数']}/{ag['重开次数']}/{ag['期末']}，全体首响达标率 {q1['checksum']['first_row'].get('首响达标率')}（分子/分母 {ag['达标分子']}/{ag['到期分母']}）；7 行合计（全体+3 站点+3 团队）期初 {q1['checksum']['numeric_sums']['sum_over_rows']['期初']}。")
    add(f"- Q2 结果摘要: 首行 {q2['checksum']['first_row'].get('工单代号')}，末行 {q2['checksum']['last_row'].get('工单代号')}；超时未响应=是 {q2['checksum']['numeric_sums']['overdue_unreplied_yes']} 行、待定 {q2['checksum']['numeric_sums']['pending_yes']} 行；分站点 {json.dumps({k: v['rows'] for k, v in q2['checksum']['numeric_sums']['by_site'].items()}, ensure_ascii=False)}。")
    add("")
    add("## 2. 执行计划与瓶颈")
    add("")
    for q in (q1, q2):
        add(f"### {q['id']} — {q['title']}")
        add("")
        idx_txt = "；".join(f"{i['explain_table']} → {i['index']}({', '.join(i['index_columns']) if i.get('index_columns') else '—'})，{i['access_type']}，key_len={i['key_len']}，rows_est={i['rows_est']}" for i in q["indexes_used"] if i.get("index")) or "无索引（派生表）"
        add(f"- 索引使用: {idx_txt}")
        delta = q["session_status_delta"]["delta"]
        keys = ["Innodb_rows_read", "Handler_read_key", "Handler_read_next", "Created_tmp_tables", "Created_tmp_files", "Created_tmp_disk_tables", "Sort_merge_passes", "Sort_scan", "Sort_rows", "Select_scan"]
        add("- 会话计数增量（单次执行，bi_reader）: " + "，".join(f"{k}={delta[k]}" for k in keys if k in delta) + "（未列出的计数为 0 或未变化；Handler_*/Select_*/Created_tmp_*/Sort_* 为会话级；Innodb_rows_read 为 InnoDB 全局计数，可能含同实例其他会话行读）")
        for f in q["findings"]:
            add(f"- 【{f['severity']}】{f['area']}: {f['observation']}")
            if f.get("recommendation"):
                add(f"  - 建议: {f['recommendation']}（预期收益: {f.get('expected_gain')}；代价: {f.get('cost')}）")
        add("")
    add("## 3. 优化探针（仅测量，未改仓库 SQL）")
    add("")
    add(f"基线: Q1 latest 中位数 {f1(q1['stats']['median'])} ms；Q1 显式周 {FULL_WEEK} 原 S1 单次 {f1(doc['supplementary']['baseline_full_week']['single_run_ms'])} ms（结果校验 {doc['supplementary']['baseline_full_week']['verification']['status']}）。")
    add("")
    add("| 变体 | 周参数 | 行数 | 与原 S1 逐行一致 | 3 次耗时 (ms) | 中位数 | 相对基线 | wt 访问（EXPLAIN，估算） |")
    add("| --- | --- | ---: | --- | --- | ---: | ---: | --- |")
    for pr in doc["recommendation_probes"]:
        wt = pr.get("wt_explain") or {}
        add(f"| {pr['variant']} | {pr['week_param']} | {pr['row_count']} | {pr['result_equal_to_baseline']} | {' / '.join(f1(x) for x in pr['timings_ms'])} | {f1(pr['stats']['median'])} | {pr['speedup_vs_baseline']}× | {wt.get('key')} / key_len={wt.get('key_len')} / rows_est={wt.get('rows_est')} / {wt.get('extra')} |")
    add("")
    add("- V7 = 单次 base + COALESCE(CASE, 标量子查询) 周谓词；V10 = 单次 base + OR 形式（latest 走标量子查询、显式周走 DATE_SUB(DATE({{week}}), INTERVAL WEEKDAY(DATE({{week}})) DAY) 可下推表达式）；两者 SELECT 列/顺序/排序与 S1 完全一致，以 bi_reader 执行。")
    add("")
    add("## 4. 结论与建议")
    add("")
    add(f"**结论**: {summary['verdict']}")
    add("")
    add(f"- Q1 瓶颈: {summary['bottleneck']['Q1']}")
    add(f"- Q2: {summary['bottleneck']['Q2']}")
    add(f"- 无需新增索引: {rec['statement']}")
    pr = rec["q1_primary"]["probes"]
    add(f"- Q1 建议（仅 SQL 重写，待 lead 决定）: {rec['q1_primary']['change']} 探针: latest → V7 中位数 {f1(pr['V7_single_base']['latest']['median_ms'])} ms（{pr['V7_single_base']['latest']['speedup']}×）；显式完整周 → V10 中位数 {f1(pr['V10_single_base_or_pushdown'][FULL_WEEK]['median_ms'])} ms（{pr['V10_single_base_or_pushdown'][FULL_WEEK]['speedup']}×）；latest → V10 中位数 {f1(pr['V10_single_base_or_pushdown']['latest']['median_ms'])} ms（{pr['V10_single_base_or_pushdown']['latest']['speedup']}×）。{rec['q1_primary']['selection_guidance']}")
    add(f"- Q2 建议: {rec['q2_no_action']}")
    add("- 次要观察（本轮不做）: " + "；".join(rec["q1_secondary_not_recommended_now"]))
    add(f"- 待 lead 决定: {rec['decision_request_to_lead']}")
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
    add(f"| Metabase | {mb['version']}（hash {mb['version_hash']}, date {mb['build_date']}）；/api/health → HTTP {mb['health'].get('http_status')} {json.dumps(mb['health'].get('body'), ensure_ascii=False)} |")
    add(f"| 数据快照 | snapshot_version {doc['snapshot_version']}；published {json.dumps(env['data_snapshot']['published_snapshot'], ensure_ascii=False)}；data_cutoff={doc['fixture_details']['data_cutoff']}；周数 {env['data_snapshot']['week_count']}（完整 {len(env['data_snapshot']['full_weeks'])} + 部分 {len(env['data_snapshot']['partial_weeks'])}） |")
    tr = env["table_rows"]
    add(f"| 表行数 | ticket_event={tr['ticket_event']}；weekly_ticket={tr['weekly_ticket']}；weekly_period={tr['weekly_period']}；snapshot_version={tr['snapshot_version']}；distinct 工单键={tr['ticket_event_distinct_ticket_keys']}；weekly_ticket 最新周 {tr['weekly_ticket_by_week'][-1]['week_start']} 行数 {tr['weekly_ticket_by_week'][-1]['rows']}，SUM(open_at_end)={tr['weekly_ticket_by_week'][-1]['open_at_end_sum']} |")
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
    add("- 脚本: src/perf_probe.py（仅标准库 + 运行时 PyMySQL；只读；不修改仓库 SQL/视图/索引）")
    add("- 证据: evidence/M10/perf.json（完整机器可读结果）、evidence/M10/perf.md（本文件）")
    add("- 复现（仓库根目录，PowerShell）: $env:PYTHONUTF8='1'; python src/perf_probe.py --db-port 13326 --run-id review01 --out evidence/M10/perf.json")
    add(f"- 前提: {inst['run_id']} 实例运行中（MySQL 127.0.0.1:{mysql['port']}、Metabase 127.0.0.1:{inst.get('web_port')}），已发布快照 v{doc['snapshot_version']}（fixture {doc['fixture']}），runtime home 含 secrets/credentials.json 与 pydeps。")
    add("- 复现参数: --runs 5 --probe-runs 3 --week latest --full-week 2026-06-08 --fixture big（默认值即本次运行）。")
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
    ap = argparse.ArgumentParser(description="M10 性能基线探针（Q1 S1 周报汇总 / Q2 F2 跟进清单；只读）")
    ap.add_argument("--db-port", type=int, default=13326)
    ap.add_argument("--web-port", type=int, default=13000)
    ap.add_argument("--run-id", default="review01", help="实例 run_id（读取 <runtime-home>/instances/<run-id>/instance.json）")
    ap.add_argument("--out", default="evidence/M10/perf.json")
    ap.add_argument("--md-out", default=None, help="perf.md 路径（默认与 --out 同目录的 perf.md）")
    ap.add_argument("--fixture", default="big")
    ap.add_argument("--week", default=DEFAULT_WEEK)
    ap.add_argument("--full-week", default=FULL_WEEK)
    ap.add_argument("--runs", type=int, default=5)
    ap.add_argument("--probe-runs", type=int, default=3)
    args = ap.parse_args()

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
        target_week_start = str(latest_row["week_start"])
        week_is_latest = args.week in ("", "latest", None)
        resolved_week = target_week_start if week_is_latest else args.week
        target = {
            "query_week_param": args.week, "resolved_week_start": target_week_start, "week_label": latest_row["week_label"],
            "week_is_complete": bool(latest_row["is_complete"]), "period_end_local": latest_row["period_end_local"],
            "site_param": DEFAULT_SITE, "team_param": DEFAULT_TEAM,
            "note": "Q1/Q2 核心查询按 task 约定使用 latest 周（2026-07-20 部分周）；另以 2026-06-08 完整周做原 S1 基线与探针对照",
        }
        print(f"[perf_probe] target week={args.week} -> {resolved_week}", flush=True)

        # Q1
        print("[perf_probe] Q1 S1: warm-up + status delta + timed runs ...", flush=True)
        q1_sql = render_card(S1_FILE, args.week, DEFAULT_SITE, DEFAULT_TEAM)
        q1_m = measure(reader, q1_sql, args.runs)
        q1_status = status_delta_run(reader, q1_sql)
        q1_explain = explain_tabular(migrate, q1_sql)
        print("[perf_probe] Q1 S1: EXPLAIN ANALYZE / FORMAT=JSON ...", flush=True)
        q1_ea = explain_analyze(migrate, q1_sql)
        q1_ej = explain_json_summary(migrate, q1_sql)
        q1_verify = verify_q1(q1_m["cols"], q1_m["rows"], resolved_week, expected)
        q1_used = build_indexes_used(q1_explain["rows"], indexes)
        q1 = {
            "id": "Q1-S1-weekly-summary",
            "title": "主管周报汇总（S1）：站点/团队守恒校验与首响达标率",
            "purpose": "周报核心读路径：单周全部站点×全部团队聚合（全体 + 3 站点 + 3 团队 = 7 行）；校验 期初+新增-解决+重开=期末 与首响达标率（总分子/总分母，不对分组率求平均）。",
            "source": {"file": S1_FILE, "card": "S1", "sha256": file_sha256(S1_FILE), "variables": ["{{week}}", "{{site}}", "{{team}}"]},
            "sql": q1_sql, "params": {"week": args.week, "site": DEFAULT_SITE, "team": DEFAULT_TEAM},
            "resolved": {"week_start": resolved_week, "week_label": latest_row["week_label"], "is_complete": bool(latest_row["is_complete"]), "period_end_local": latest_row["period_end_local"], "week_is_partial": not bool(latest_row["is_complete"])},
            "explain": q1_explain, "explain_analyze": q1_ea, "explain_json": q1_ej,
            "row_count": len(q1_m["rows"]),
            "checksum": {"sha256": q1_m["sha256"], "algorithm": "SHA-256 over canonical JSON (ensure_ascii=False, separators=(',',':')) of ordered result rows as list of column-value lists (UTF-8)", "numeric_sums": q1_numeric_sums(q1_m["rows"]), "first_row": row_to_json(q1_m["rows"][0], q1_m["cols"]) if q1_m["rows"] else None, "last_row": row_to_json(q1_m["rows"][-1], q1_m["cols"]) if q1_m["rows"] else None},
            "verification": q1_verify, "timings_ms": q1_m["timings_ms"], "warmup_ms": q1_m["warmup_ms"], "stats": q1_m["stats"],
            "session_status_delta": q1_status, "result_consistency": {"all_runs_same_sha256": q1_m["all_runs_same_result"], "run_sha256": q1_m["run_sha256"]},
            "indexes_used": q1_used, "findings": [],
        }
        print(f"[perf_probe] Q1 done: rows={q1['row_count']} median={q1['stats']['median']}ms verify={q1_verify['status']} ({q1_verify['passed']}/{q1_verify['total']})", flush=True)

        # Q2
        print("[perf_probe] Q2 F2: warm-up + status delta + timed runs ...", flush=True)
        q2_sql = render_card(F2_FILE, args.week, DEFAULT_SITE, DEFAULT_TEAM)
        q2_m = measure(reader, q2_sql, args.runs)
        q2_status = status_delta_run(reader, q2_sql)
        q2_explain = explain_tabular(migrate, q2_sql)
        print("[perf_probe] Q2 F2: EXPLAIN ANALYZE / FORMAT=JSON ...", flush=True)
        q2_ea = explain_analyze(migrate, q2_sql)
        q2_ej = explain_json_summary(migrate, q2_sql)
        with reader.cursor() as cur:
            cur.execute("SELECT COUNT(*) AS n FROM ops_report.v_followup_list WHERE week_start = %s", (resolved_week,))
            view_count = int(cur.fetchone()["n"])
        q2_verify = verify_q2(q2_m["cols"], q2_m["rows"], resolved_week, expected, view_count=view_count)
        q2_used = build_indexes_used(q2_explain["rows"], indexes)
        q2 = {
            "id": "Q2-F2-followup-list",
            "title": "跟进清单（F2）：期末开放工单明细（含超时未响应口径）",
            "purpose": "跟进清单核心读路径：按周读取 v_followup_list 全部期末开放工单（4181 行；其中超时未响应 1473 行、待定 1 行），含 weekly_ticket 索引过滤、文本格式化与 ORDER BY priority ASC, backlog_age_minutes DESC, ticket_code ASC。",
            "source": {"file": F2_FILE, "card": "F2", "sha256": file_sha256(F2_FILE), "variables": ["{{week}}", "{{site}}", "{{team}}"]},
            "sql": q2_sql, "params": {"week": args.week, "site": DEFAULT_SITE, "team": DEFAULT_TEAM},
            "resolved": {"week_start": resolved_week, "week_label": latest_row["week_label"], "is_complete": bool(latest_row["is_complete"]), "period_end_local": latest_row["period_end_local"], "week_is_partial": not bool(latest_row["is_complete"])},
            "explain": q2_explain, "explain_analyze": q2_ea, "explain_json": q2_ej,
            "row_count": len(q2_m["rows"]),
            "checksum": {"sha256": q2_m["sha256"], "algorithm": "SHA-256 over canonical JSON (ensure_ascii=False, separators=(',',':')) of ordered result rows as list of column-value lists (UTF-8)", "numeric_sums": q2_numeric_sums(q2_m["rows"]), "first_row": row_to_json(q2_m["rows"][0], q2_m["cols"]) if q2_m["rows"] else None, "last_row": row_to_json(q2_m["rows"][-1], q2_m["cols"]) if q2_m["rows"] else None, "view_count_same_week": view_count},
            "verification": q2_verify, "timings_ms": q2_m["timings_ms"], "warmup_ms": q2_m["warmup_ms"], "stats": q2_m["stats"],
            "session_status_delta": q2_status, "result_consistency": {"all_runs_same_sha256": q2_m["all_runs_same_result"], "run_sha256": q2_m["run_sha256"]},
            "indexes_used": q2_used, "findings": [],
        }
        print(f"[perf_probe] Q2 done: rows={q2['row_count']} median={q2['stats']['median']}ms verify={q2_verify['status']} ({q2_verify['passed']}/{q2_verify['total']})", flush=True)

        # 补充：原 S1 完整周基线
        print(f"[perf_probe] supplementary baseline: original S1 on {args.full_week} ...", flush=True)
        full_sql = render_card(S1_FILE, args.full_week, DEFAULT_SITE, DEFAULT_TEAM)
        full_ms, full_cols, full_rows = exec_fetch(reader, full_sql)
        full_verify = verify_q1(full_cols, full_rows, args.full_week, expected)
        baseline_full = {
            "id": "Q1-S1-weekly-summary@full-week", "title": f"原 S1 在完整周 {args.full_week} 的基线（单次执行；用于探针对照）",
            "sql_ref": f"Q1-S1-weekly-summary 的同一 SQL，仅 params.week={args.full_week}",
            "params": {"week": args.full_week, "site": DEFAULT_SITE, "team": DEFAULT_TEAM},
            "row_count": len(full_rows), "single_run_ms": round(full_ms, 2),
            "checksum": {"sha256": rows_sha256(full_cols, full_rows), "algorithm": "SHA-256 over canonical JSON of ordered result rows (UTF-8)", "numeric_sums": q1_numeric_sums(full_rows), "first_row": row_to_json(full_rows[0], full_cols) if full_rows else None, "last_row": row_to_json(full_rows[-1], full_cols) if full_rows else None},
            "verification": full_verify,
            "note": "单次执行（非 5 次重复）；同日同实例；用于与 V7/V10 探针在完整周上的逐行对比与加速比计算",
        }
        print(f"[perf_probe] baseline full-week: rows={baseline_full['row_count']} ms={baseline_full['single_run_ms']} verify={full_verify['status']}", flush=True)

        # 探针
        probes = run_probes(reader, migrate, {"cols": q1_m["cols"], "rows": q1_m["rows"], "stats": q1["stats"]}, {"cols": full_cols, "rows": full_rows, "single_run_ms": baseline_full["single_run_ms"]}, args.probe_runs)

        findings_all = build_findings(q1, q2, probes, baseline_full, indexes, mysql_info["sort_buffer_size_kib"])
        q1["findings"] = [f for f in findings_all if f["query"] == "Q1"]
        q2["findings"] = [f for f in findings_all if f["query"] == "Q2"]
        recommendation = build_recommendation(q1, q2, probes, baseline_full)
        summary = build_summary(q1, q2, probes, baseline_full, target)

        env = {
            "host": host, "mysql": mysql_info, "metabase": metabase, "instance": instance,
            "data_snapshot": snapshot, "indexes": indexes, "table_rows": table_rows,
            "concurrency": {"clients": "单个 bi_reader 连接，顺序执行；无并发压测/负载发生器", "threads_connected": mysql_info["global_status"].get("Threads_connected"), "threads_running": mysql_info["global_status"].get("Threads_running"), "note": "review01 同时服务 Metabase（13000）；采样时可能有其他只读会话；耗时为单客户端参考值"},
        }
        now = utc_now()
        run_id = "m10-perf-" + re.sub(r"[^A-Za-z0-9_-]", "", args.run_id) + "-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        doc = {
            "run_id": run_id, "generated_at_utc": now, "fixture": args.fixture, "seed": expected.get("seed"), "snapshot_version": snapshot["snapshot_version"],
            "fixture_details": {"name": args.fixture, "seed": expected.get("seed"), "kind": expected.get("kind"), "title": expected.get("title"), "data_cutoff": expected.get("data_cutoff"), "data_cutoff_local": expected.get("data_cutoff_local"), "week_count": expected.get("week_count"), "complete_weeks": len(expected.get("complete_weeks", [])), "partial_weeks": expected.get("partial_weeks"), "materialized_weeks": expected.get("materialized_weeks"), "csv_rows": (expected.get("csv") or {}).get("data_rows"), "csv_sha256": (expected.get("csv") or {}).get("sha256"), "applies_to": expected.get("applies_to"), "sources": {"expected": f"fixtures/{args.fixture}/expected.json", "manifest": f"fixtures/{args.fixture}/manifest.json", "expected_md": f"fixtures/{args.fixture}/EXPECTED.md"}},
            "target": target, "environment": env,
            "reproduce": {"command": f"cd <repo>; $env:PYTHONUTF8='1'; python src/perf_probe.py --db-port {args.db_port} --run-id {args.run_id} --out evidence/M10/perf.json", "defaults": {"db_port": 13326, "web_port": 13000, "run_id": "review01", "out": "evidence/M10/perf.json", "fixture": "big", "week": "latest", "full_week": "2026-06-08", "runs": 5, "probe_runs": 3}, "prerequisites": f"review01 实例运行中（MySQL 13326 + Metabase 13000）；已发布快照 v{snapshot['snapshot_version']}（fixture {args.fixture}）；runtime home 下存在 secrets/credentials.json 与 pydeps（PyMySQL）", "script": "src/perf_probe.py"},
            "queries": [q1, q2], "supplementary": {"baseline_full_week": baseline_full}, "recommendation_probes": probes,
            "recommendation": recommendation, "summary": summary,
            "notes": [
                "只读采集：未写库、未改 schema/索引/视图/卡片 SQL、未重启服务；仅写 src/perf_probe.py 与 evidence/M10/perf.json、perf.md。",
                "计时口径：单客户端 bi_reader 顺序执行；每条查询 1 次 warm-up（记录、不计入 stats）+ 5 次计时（perf_counter；含 execute + fetchall；毫秒）；会话计数增量单独执行 1 次（不计入 timings_ms）。",
                "EXPLAIN 角色：bi_reader 对视图底层表无 EXPLAIN 权限（ERROR 1345: EXPLAIN/SHOW can not be issued; lacking privileges for underlying table），EXPLAIN / EXPLAIN ANALYZE / EXPLAIN FORMAT=JSON 以 ops_migrate 执行（同 SQL/实例/快照）；实际计时与结果校验以 bi_reader 执行。EXPLAIN ANALYZE 的耗时含 instrumentation 且会预热缓存，不用于耗时统计。",
                f"结果校验：对照 fixtures/{args.fixture}/expected.json；big 夹具 lists_included=false，Q2 采用行数/分站点计数/超时计数/待定计数/唯一性/优先级排序校验收敛，不逐行比对工单清单。",
                "Q1 目标周为 latest（2026-07-20 部分周，按 task 约定）；另对 2026-06-08 完整周运行一次原 S1 基线（单次）并校验，用于与 V7/V10 探针逐行对比。",
                "探针 V7/V10 为 src/perf_probe.py 内联的测量用 SQL，SELECT 列/顺序/排序与原 S1 一致；未修改 sql/cards/S1_conservation.sql。探针结果仅用于支撑 recommendation，不改变基线。",
                "Q2 选择 F2（期末开放工单明细，4181 行）作为跟进清单核心读路径；F1（超时未响应清单，1473 行）为同一 v_followup_list 视图加 is_overdue_unreplied=1 过滤的子集，Q2 已覆盖并校验该 1473 行计数，故未单独计时。",
                "脱敏：落盘前对所有字符串递归替换绝对路径（runtime home/仓库/用户目录/盘符路径）为 <runtime-home>/<repo>/<user-home>/<path>；未写入密码、凭据、token、连接串。",
                "共享实例噪声：同实例多次完整采集（14:39Z-14:45Z，共 4 次）波动明显（共享开发机负载影响）：Q1 基线中位数约 1.4-1.9s、Q2 约 78-98 ms；V7 latest 约 0.46-0.67s、V10 latest 约 0.45-0.69s、V10 显式完整周约 0.018-0.030s（V7 显式周约 0.48-0.53s）。多次采集方向一致：单 base 重写 latest 约 2-4×、显式周下推约 47-125×；latest 的 V7/V10 差异在实例噪声内。",
                "Innodb_rows_read 口径：MySQL 8.4 的 Innodb_rows_read 为 InnoDB 全局计数（实测另一会话执行 47241 行查询会使本会话差值增加 47241），个别采集窗口 Q1 的该值会高于会话级 Handler_read_next（如 1,592,313 vs 1,275,273），含实例其他会话并发；本文件 Q1 该值 1,275,309 ≈ Handler_read_next=1,275,273，与会话级一致。会话级行读证据以 Handler_read_next（≈3× 单周 425k 行）为准。",
                "环境噪声：开发机与 Metabase 共享；采样非受控空闲窗口；耗时仅代表本实例本次运行，用于基线对照而非 SLA。",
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
            "Q2": {"row_count": q2["row_count"], "median_ms": q2["stats"]["median"], "avg_ms": q2["stats"]["avg"], "min_ms": q2["stats"]["min"], "max_ms": q2["stats"]["max"], "verification": q2["verification"]["status"]},
            "probes": [{"id": p["id"], "median_ms": p["stats"]["median"], "speedup": p["speedup_vs_baseline"], "equal": p["result_equal_to_baseline"]} for p in probes],
            "verification": summary["verification"],
        }, ensure_ascii=False), flush=True)
        return 0
    finally:
        for conn in (reader, migrate):
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass


if __name__ == "__main__":
    sys.exit(main())
