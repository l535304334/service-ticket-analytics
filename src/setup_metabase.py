"""First-run / rebuild setup of the Metabase instance for service-ops-bi.

Performs, through Metabase's own HTTP API only (never by writing the app DB directly):
  1. wait for /api/health; create the synthetic admin through /api/setup if needed;
  2. harden settings: site name, Asia/Shanghai, zh locale, no tracking/public sharing/embedding/email;
  3. create the '运营验收' collection;
  4. add the MySQL data source '服务工单运营分析（ops_report 只读）' (bi_reader) and wait for sync;
  5. create/update every report card from sql/cards/*.sql with filter template tags + viz settings;
  6. rebuild the two dashboards with week/site/team filters anchored to every card;
  7. create the two access roles (groups + synthetic users) and apply collection/data permissions.
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import secrets
import string
import sys
import time
import uuid
from pathlib import Path

_SRC_DIR = Path(__file__).resolve().parent
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))
import config
import db
from mb_client import MB, MBError


def now_iso():
    return _dt.datetime.now(_dt.timezone.utc).replace(microsecond=0).isoformat()


def load_cards_config():
    raw = config.read_json(config.repo_path() / "config" / "cards.json")
    return raw


def load_admin(home, site_name):
    path = home / "secrets" / "metabase_admin.json"
    if path.exists():
        data = config.read_json(path)
    else:
        data = {
            "email": "admin@service-ops.local",
            "password": "MbAdmin!" + "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(20)),
            "first_name": "运营",
            "last_name": "管理员",
            "site_name": site_name,
        }
        config.write_json(path, data)
    data.setdefault("site_name", site_name)
    return data


def bootstrap_admin(mb, admin, settings):
    """Login, or create the synthetic admin through /api/setup on a fresh instance."""
    try:
        mb.login(admin["email"], admin["password"])
        return {"action": "login", "email": admin["email"]}
    except MBError as exc:
        if exc.status not in (401, 403):
            raise
    props = mb.session_properties()
    token = props.get("setup-token") if isinstance(props, dict) else None
    if not token:
        raise RuntimeError(
            "Metabase is already initialized but admin login failed; "
            "refusing to touch the app DB directly. Check secrets/metabase_admin.json."
        )
    mb.setup(
        token,
        {
            "first_name": admin["first_name"],
            "last_name": admin["last_name"],
            "email": admin["email"],
            "password": admin["password"],
            "site_name": admin.get("site_name") or settings["metabase"]["site_name"],
        },
        {
            "site_name": admin.get("site_name") or settings["metabase"]["site_name"],
            "site_locale": "zh",
            "allow_tracking": False,
        },
    )
    mb.login(admin["email"], admin["password"])
    return {"action": "setup", "email": admin["email"]}


def _env_strings(value):
    if isinstance(value, bool):
        return {str(value).lower(), "true" if value else "false"}
    if value is None:
        return {"", "null"}
    return {str(value)}


def _setting_equivalent(key, desired, actual):
    """Metabase normalises some settings on read-back (empty strings as null,
    and OSS feature switches such as enable-embedding-* always read back null)."""
    if actual == desired:
        return True
    if key == "email-smtp-host":
        return (actual in (None, "")) == (desired in (None, ""))
    if key.startswith("enable-embedding") or key == "enable-embedding":
        return actual in (None, False) and desired is False
    return False


def configure_settings(mb, settings, web_port, admin, home=None, run_id=None):
    site_name = settings["metabase"]["site_name"]
    desired = {
        "site-name": site_name,
        "site-url": f"http://127.0.0.1:{web_port}",
        "admin-email": admin["email"],
        "report-timezone": settings["metabase"].get("timezone", "Asia/Shanghai"),
        "site-locale": "zh",
        "anon-tracking-enabled": False,
        "enable-public-sharing": False,
        "email-smtp-host": "",
        "start-of-week": "monday",
        # The follow-up lists and the large big-fixture weekly lists exceed the
        # Metabase default 2000-row cap; raise the native-query limits so the
        # dashboard tables show the complete list (max 10000 rows in the fixture).
        "unaggregated-query-row-limit": 10000,
        "aggregated-query-row-limit": 10000,
    }
    current = mb.list_settings() or []
    keys = {s.get("key"): s for s in current if isinstance(s, dict)}
    applied, skipped, failed, env_managed = {}, [], {}, {}
    # all embedding / sharing switches that exist in this version are forced off;
    # keys ending with "?" are read-only feature flags and cannot be written.
    for key in list(keys):
        if key.endswith("?"):
            continue
        if key.startswith("enable-embedding") or key in ("enable-public-sharing", "enable-embedding"):
            desired.setdefault(key, False)
    # env-managed settings are configured by runtime.py (MB_SITE_URL, MB_ANON_TRACKING_ENABLED ...)
    launch_env = {}
    if home is not None and run_id:
        env_path = Path(home) / "instances" / run_id / "metabase" / "env.json"
        if env_path.exists():
            try:
                raw = json.loads(env_path.read_text(encoding="utf-8"))
                launch_env = raw.get("env") or {}
            except Exception:
                launch_env = {}
    for key, value in desired.items():
        if key not in keys:
            skipped.append(key)
            continue
        meta = keys[key]
        if meta.get("is_env_setting"):
            env_name = meta.get("env_name")
            env_val = launch_env.get(env_name)
            if env_val is None:
                env_val = os.environ.get(env_name) if env_name else None
            ok = env_val is not None and bool(_env_strings(value) & _env_strings(env_val))
            env_managed[key] = {"env_name": env_name, "desired": value, "actual_env": env_val, "verified": ok}
            continue
        try:
            mb.put_setting(key, value)
            applied[key] = value
        except MBError as exc:
            failed[key] = str(exc)
    # verify by reading back
    readback = {s.get("key"): s for s in (mb.list_settings() or []) if isinstance(s, dict)}
    after = {k: readback.get(k, {}).get("value") for k in applied}
    verified = {k: _setting_equivalent(k, v, after.get(k)) for k, v in applied.items()}
    # env-managed settings must also show up as env-driven on read-back
    for key, info in env_managed.items():
        rb = readback.get(key) or {}
        info["readback_is_env_setting"] = bool(rb.get("is_env_setting"))
        info["verified"] = bool(info["verified"] and info["readback_is_env_setting"])
    env_set = {k: v for k, v in env_managed.items()}
    return {"applied": applied, "skipped": skipped, "failed": failed, "verified": verified, "after": after,
            "env_managed": env_set}


def ensure_collection(mb, cfg, report):
    name = "运营验收"
    existing = mb.find_collection(name)
    if existing:
        report["collection"] = {"id": existing["id"], "name": name, "action": "reused"}
        return existing["id"]
    created = mb.create_collection(name, description="服务工单运营分析验收集合：主管周报与跟进清单（看板/卡片/定时同步）。", color="#509EE3")
    cid = created.get("id") if isinstance(created, dict) else None
    if cid is None:
        raise RuntimeError(f"collection create returned unexpected payload: {created!r}")
    report["collection"] = {"id": cid, "name": name, "action": "created"}
    return cid


def ensure_database(mb, settings, creds, db_port, report):
    name = "服务工单运营分析（ops_report 只读）"
    db_name = settings["databases"]["report"]
    details = {
        "host": settings["host"],
        "port": int(db_port),
        "dbname": db_name,
        "user": "bi_reader",
        "password": creds["bi_reader"],
        "ssl": False,
        "additional-options": "allowPublicKeyRetrieval=true",
    }
    schedules = {
        "metadata_sync": {"schedule_day": None, "schedule_frame": None, "schedule_hours": None, "schedule_minutes": 60, "schedule_type": "hourly"},
        "cache_field_values": {"schedule_day": None, "schedule_frame": None, "schedule_hours": 0, "schedule_minutes": 0, "schedule_type": "daily"},
    }
    body = {
        "name": name,
        "engine": "mysql",
        "details": details,
        "is_full_sync": True,
        "is_on_demand": False,
        "schedules": schedules,
    }
    dbs = mb.list_databases() or []
    existing = next((d for d in dbs if d.get("name") == name), None)
    if existing:
        db_id = existing["id"]
        mb.update_database(db_id, body)
        action = "updated"
    else:
        try:
            created = mb.create_database(body)
        except MBError:
            body["details"]["port"] = str(db_port)
            created = mb.create_database(body)
        db_id = created["id"]
        action = "created"
    # trigger metadata sync and wait
    try:
        mb.sync_database(db_id)
    except MBError as exc:
        report.setdefault("warnings", []).append(f"sync trigger: {exc}")
    deadline = time.time() + 150
    state = None
    while time.time() < deadline:
        info = mb.get_database(db_id)
        state = info.get("initial_sync_status") if isinstance(info, dict) else None
        if state in ("complete", "done"):
            break
        time.sleep(3)
    # count synced tables for the report
    tables = []
    try:
        info = mb.get_database(db_id)
        tables = info.get("tables") or []
    except MBError as exc:
        print(f"WARNING: could not read synced table list for database {db_id}: {exc}", file=sys.stderr)
    report["database"] = {
        "id": db_id,
        "name": name,
        "dbname": db_name,
        "user": "bi_reader",
        "port": int(db_port),
        "action": action,
        "initial_sync_status": state,
        "synced_tables": sorted(t.get("name") for t in tables if isinstance(t, dict)),
    }
    return db_id


def build_tags(card_cfg, filters):
    tags = {}
    for key in card_cfg["params"]:
        f = next((x for x in filters if x["key"] == key), None)
        if not f:
            raise RuntimeError(f"card {card_cfg['key']} references unknown filter {key}")
        tags[key] = {
            "id": str(uuid.uuid4()),
            "name": key,
            "display-name": {
                "week": "周（YYYY-MM-DD，空/latest=最近一周）",
                "site": "站点",
                "team": "团队",
            }.get(key, key),
            "type": "text",
            "required": False,
            "default": f["default"],
        }
    return tags


def ensure_cards(mb, cfg, coll_id, db_id, report):
    items = mb.collection_items(coll_id, models=("card",))
    by_name = {it["name"]: it for it in items if it.get("model") == "card" and it.get("name")}
    cards = {}
    details = []
    for card_cfg in cfg["cards"]:
        sql_path = config.repo_path() / card_cfg["file"]
        sql = sql_path.read_text(encoding="utf-8")
        tags = build_tags(card_cfg, cfg["filters"])
        body = {
            "name": card_cfg["name"],
            "description": card_cfg.get("description", ""),
            "collection_id": coll_id,
            "display": card_cfg["display"],
            "visualization_settings": card_cfg.get("visualization_settings", {}),
            "dataset_query": {
                "database": db_id,
                "type": "native",
                "native": {"query": sql, "template-tags": tags},
            },
            "type": "question",
        }
        existing = by_name.get(card_cfg["name"])
        if existing:
            card_id = existing["id"]
            mb.update_card(card_id, body)
            action = "updated"
        else:
            created = mb.create_card(body)
            card_id = created["id"]
            action = "created"
        cards[card_cfg["key"]] = card_id
        details.append({"key": card_cfg["key"], "id": card_id, "name": card_cfg["name"], "action": action, "display": card_cfg["display"]})
    report["cards"] = details
    return cards


def build_param_filters(cfg):
    params = []
    for idx, f in enumerate(cfg["filters"]):
        p = {
            "id": str(uuid.uuid4()),
            "name": f["name"],
            "slug": f["key"],
            "type": f.get("type", "category"),
            "sectionId": "string",
            "default": f["default"],
            "position": idx,
        }
        if f.get("values"):
            p["values_source_type"] = "static-list"
            p["values_source_config"] = {"values": f["values"]}
        params.append(p)
    return params


def _click_behavior(source_params, target_params, target_dash_id):
    """Click behavior: open the target dashboard passing week/site/team filters."""
    mapping = {}
    for key in ("week", "site", "team"):
        src = source_params.get(key)
        tgt = target_params.get(key)
        if not src or not tgt:
            continue
        mapping[tgt["id"]] = {
            "source": {"type": "parameter", "id": src["id"], "name": src["name"]},
            "target": {"type": "parameter", "id": tgt["id"], "name": tgt["name"]},
            "id": tgt["id"],
            "type": tgt["type"],
        }
    return {
        "type": "link",
        "linkType": "dashboard",
        "targetId": target_dash_id,
        "parameterMapping": mapping,
    }


def ensure_dashboards(mb, cfg, coll_id, cards, report):
    items = mb.collection_items(coll_id, models=("dashboard",))
    existing = {it["name"]: it for it in items if it.get("model") == "dashboard" and it.get("name")}
    filters = cfg["filters"]
    created = {}
    for dash_cfg in cfg["dashboards"]:
        # rebuild from scratch for deterministic filter ids / layout
        old = existing.get(dash_cfg["name"])
        if old:
            mb.delete_dashboard(old["id"])
        dash = mb.create_dashboard({
            "name": dash_cfg["name"],
            "description": dash_cfg.get("description", ""),
            "collection_id": coll_id,
            "parameters": [],
        })
        dash_id = dash["id"]
        params = build_param_filters(cfg)
        param_by_key = {f["key"]: p for f, p in zip(filters, params)}
        dashcards = []
        for i, item in enumerate(dash_cfg["cards"]):
            card_cfg = next(c for c in cfg["cards"] if c["key"] == item["ref"])
            mappings = []
            for key in card_cfg["params"]:
                mappings.append({
                    "parameter_id": param_by_key[key]["id"],
                    "card_id": cards[item["ref"]],
                    "target": ["variable", ["template-tag", key]],
                })
            dashcards.append({
                "id": -(i + 1),
                "card_id": cards[item["ref"]],
                "row": item["row"],
                "col": item["col"],
                "size_x": item["size_x"],
                "size_y": item["size_y"],
                "parameter_mappings": mappings,
                "visualization_settings": {},
            })
        mb.update_dashboard(dash_id, {"parameters": params, "dashcards": dashcards})
        back = mb.get_dashboard(dash_id)
        created[dash_cfg["key"]] = {
            "cfg": dash_cfg,
            "id": dash_id,
            "back": back,
            "params_by_slug": {p["slug"]: p for p in back.get("parameters", [])},
        }
    # second pass: cross-dashboard links (summary -> follow-up list with the same filters)
    links = {}
    for key, entry in created.items():
        dash_cfg = entry["cfg"]
        targets = sorted({item.get("link_to") for item in dash_cfg["cards"] if item.get("link_to")})
        if not targets:
            continue
        link_map = {}
        payload = []
        target_by_ref = {}
        for target_key in targets:
            tgt = created.get(target_key)
            if not tgt:
                raise RuntimeError(f"dashboard {dash_cfg['key']} links to unknown dashboard {target_key}")
            link_map[target_key] = _click_behavior(entry["params_by_slug"], tgt["params_by_slug"], tgt["id"])
        for item in dash_cfg["cards"]:
            target_key = item.get("link_to")
            if not target_key:
                continue
            target_by_ref[(cards[item["ref"]], item["row"], item["col"])] = target_key
        for dc in entry["back"].get("dashcards", []):
            use_ref = None
            for ref, item in ((it["ref"], it) for it in dash_cfg["cards"]):
                if cards.get(ref) == dc.get("card_id") and item["row"] == dc.get("row") and item["col"] == dc.get("col"):
                    use_ref = item
                    break
            vs = dict(dc.get("visualization_settings") or {})
            if use_ref and use_ref.get("link_to"):
                vs["click_behavior"] = link_map[use_ref["link_to"]]
            payload.append({
                "id": dc["id"],
                "card_id": dc.get("card_id"),
                "row": dc["row"],
                "col": dc["col"],
                "size_x": dc["size_x"],
                "size_y": dc["size_y"],
                "parameter_mappings": dc.get("parameter_mappings") or [],
                "visualization_settings": vs,
            })
        mb.update_dashboard(entry["id"], {"dashcards": payload})
        entry["back"] = mb.get_dashboard(entry["id"])
        links[dash_cfg["key"]] = {
            tgt_key: {
                "target_dashboard": created[tgt_key]["id"],
                "target_name": created[tgt_key]["cfg"]["name"],
                "cards": sorted(it["ref"] for it in dash_cfg["cards"] if it.get("link_to") == tgt_key),
                "filters": sorted(f["key"] for f in filters),
            }
            for tgt_key in targets
        }
    result = []
    for key, entry in created.items():
        dash_cfg = entry["cfg"]
        back = entry["back"]
        link_targets = links.get(key, {})
        linked_cards = sorted(it["ref"] for it in dash_cfg["cards"] if it.get("link_to"))
        result.append({
            "key": dash_cfg["key"],
            "id": entry["id"],
            "name": dash_cfg["name"],
            "url": f"/dashboard/{entry['id']}",
            "parameters": [(p["slug"], p["type"], p.get("default")) for p in back.get("parameters", [])],
            "parameter_ids": {p["slug"]: p["id"] for p in back.get("parameters", [])},
            "dashcard_count": len(back.get("dashcards", [])),
            "mapping_count": sum(len(dc.get("parameter_mappings", [])) for dc in back.get("dashcards", [])),
            "card_ids": sorted(dc.get("card_id") for dc in back.get("dashcards", []) if dc.get("card_id")),
            "expected_card_ids": sorted(cards[it["ref"]] for it in dash_cfg["cards"]),
            "links": link_targets,
            "linked_cards": linked_cards,
            "click_behavior_dashcards": sum(1 for dc in back.get("dashcards", []) if (dc.get("visualization_settings") or {}).get("click_behavior")),
        })
    report["dashboards"] = result


def main(argv=None):
    ap = argparse.ArgumentParser(description="Set up Metabase for service-ops-bi")
    ap.add_argument("--run-id", default="manual")
    ap.add_argument("--web-port", type=int, default=None)
    ap.add_argument("--db-port", type=int, default=None)
    ap.add_argument("--report", default=None)
    ap.add_argument("--timeout", type=int, default=180)
    ap.add_argument("--skip-access", action="store_true")
    args = ap.parse_args(argv)

    repo = config.repo_path()
    home = config.home_root()
    settings = db.settings(home)
    creds = db.load_credentials(home)
    web_port = args.web_port or settings["default_web_port"]
    db_port = args.db_port or settings["default_db_port"]
    cfg = load_cards_config()
    admin = load_admin(home, settings["metabase"]["site_name"])
    report = {"run_id": args.run_id, "started_at": now_iso(), "web_port": web_port, "db_port": db_port, "base_url": f"http://127.0.0.1:{web_port}"}

    mb = MB(report["base_url"])
    health = mb.wait_health(total_timeout=args.timeout)
    report["health"] = health
    report["admin"] = bootstrap_admin(mb, admin, settings)
    report["settings"] = configure_settings(mb, settings, web_port, admin, home=home, run_id=args.run_id)
    coll_id = ensure_collection(mb, cfg, report)
    db_id = ensure_database(mb, settings, creds, db_port, report)
    cards = ensure_cards(mb, cfg, coll_id, db_id, report)
    ensure_dashboards(mb, cfg, coll_id, cards, report)
    report["access"] = {"skipped": True}
    if not args.skip_access:
        import setup_access
        report["access"] = setup_access.apply_access(mb, settings, report["database"]["id"], coll_id, home)
    report["finished_at"] = now_iso()
    report["ok"] = True
    out = Path(args.report) if args.report else (home / "logs" / f"setup-metabase-{args.run_id}.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    # concise stdout
    summary = {
        "ok": True,
        "collection": report["collection"],
        "database": {k: report["database"][k] for k in ("id", "name", "initial_sync_status", "synced_tables")},
        "cards": len(report["cards"]),
        "dashboards": [{k: d[k] for k in ("key", "id", "name", "url", "parameters", "dashcard_count", "mapping_count")} for d in report["dashboards"]],
        "settings_failed": report["settings"]["failed"],
        "settings_unverified": [k for k, v in report["settings"]["verified"].items() if not v] + [k for k, v in report["settings"]["env_managed"].items() if not v["verified"]],
        "access": report["access"],
        "report": str(out),
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
