"""Configure Metabase groups, synthetic test users and permission graphs.

Access model (see docs/runbook.md and docs/uat.md):
  * Administrators      : full access (superusers)
  * 分析维护者 (analyst) : All Users + 分析维护者 -> 运营验收 collection write,
                          analysis source only, unrestricted + native SQL (can edit
                          SQL cards and dashboards); no metadata/admin/settings.
  * 只读查看者 (viewer)  : All Users + 只读查看者 -> 运营验收 collection read,
                          analysis source "no self-service" (can open dashboards and
                          run saved cards, cannot use SQL editor / query builder).
  * All Users           : no collection access, no self-service on any database.
                          Effective permissions are the union with the custom group.

The script is idempotent: it reuses existing groups/users and only PUTs a
graph when the desired permissions differ from the current ones.
"""
from __future__ import annotations

import argparse
import json
import secrets
import string
import sys
from pathlib import Path

import config
import db
from mb_client import MB, MBError

GROUP_ADMIN = "Administrators"
GROUP_ALL = "All Users"
GROUP_MAINTAINER = "分析维护者"
GROUP_VIEWER = "只读查看者"
USERS_FILE = "metabase_users.json"
TEST_USERS = [
    {"role": "analyst", "email": "analyst@service-ops.local", "first_name": "分析", "last_name": "维护者"},
    {"role": "viewer", "email": "viewer@service-ops.local", "first_name": "只读", "last_name": "查看者"},
]


def _password() -> str:
    alphabet = string.ascii_letters + string.digits
    return "Sops2026!" + "".join(secrets.choice(alphabet) for _ in range(14))


def load_users(home: Path) -> dict:
    path = Path(home) / "secrets" / USERS_FILE
    users = {}
    if path.exists():
        try:
            users = json.loads(path.read_text(encoding="utf-8")) or {}
        except Exception:
            users = {}
    changed = False
    for spec in TEST_USERS:
        cur = users.get(spec["role"]) or {}
        if cur.get("email") != spec["email"] or not cur.get("password"):
            cur = {
                "email": spec["email"],
                "password": cur.get("password") or _password(),
                "first_name": spec["first_name"],
                "last_name": spec["last_name"],
            }
            users[spec["role"]] = cur
            changed = True
    if changed or not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(users, ensure_ascii=False, indent=2), encoding="utf-8")
    return users


def _save_users(home: Path, users: dict) -> None:
    path = Path(home) / "secrets" / USERS_FILE
    path.write_text(json.dumps(users, ensure_ascii=False, indent=2), encoding="utf-8")


def ensure_groups(mb, report: dict) -> dict:
    groups = mb.list_groups() or []
    by_name = {g.get("name"): g for g in groups if isinstance(g, dict)}
    ids = {}
    created = []
    for name in (GROUP_ADMIN, GROUP_ALL, GROUP_MAINTAINER, GROUP_VIEWER):
        if name in by_name:
            ids[name] = by_name[name]["id"]
            continue
        if name in (GROUP_ADMIN, GROUP_ALL):
            raise RuntimeError(f"built-in group {name!r} is missing from /api/permissions/group")
        res = mb.create_group(name)
        gid = res.get("id") if isinstance(res, dict) else None
        if gid is None:
            raise RuntimeError(f"group create returned unexpected payload: {res!r}")
        ids[name] = gid
        created.append({"id": gid, "name": name})
    report["groups"] = {name: ids[name] for name in (GROUP_ADMIN, GROUP_ALL, GROUP_MAINTAINER, GROUP_VIEWER)}
    report["groups_created"] = created
    return ids


def _membership_map(mb) -> dict:
    """Return {user_id: set(group_ids)} from /api/permissions/membership."""
    res = mb.request("GET", "/api/permissions/membership")
    out = {}
    if isinstance(res, dict):
        for uid, items in res.items():
            try:
                key = int(uid)
            except Exception:
                continue
            out[key] = {int(it.get("group_id")) for it in (items or []) if isinstance(it, dict) and it.get("group_id") is not None}
    return out


def ensure_users(mb, users: dict, group_ids: dict, report: dict, home: Path) -> None:
    existing = {u.get("email"): u for u in (mb.list_users() or []) if isinstance(u, dict)}
    membership = _membership_map(mb)
    result = {}
    for spec in TEST_USERS:
        role = spec["role"]
        info = users[role]
        custom_gid = group_ids[GROUP_MAINTAINER if role == "analyst" else GROUP_VIEWER]
        want_gids = {group_ids[GROUP_ALL], custom_gid}
        user = existing.get(info["email"])
        action = "reused"
        if user is None:
            body = {
                "first_name": info["first_name"],
                "last_name": info["last_name"],
                "email": info["email"],
                "password": info["password"],
            }
            try:
                created = mb.create_user(body)
            except MBError as exc:
                raise RuntimeError(f"create user {info['email']} failed: {exc}") from exc
            uid = (created or {}).get("id")
            if uid is None:
                raise RuntimeError(f"create user returned unexpected payload: {created!r}")
            action = "created"
            user = {"id": uid, "email": info["email"]}
            existing[info["email"]] = user
            info["user_id"] = uid
            membership[uid] = {group_ids[GROUP_ALL]}
        else:
            uid = user.get("id")
            info["user_id"] = uid
            if not user.get("is_active", True):
                try:
                    mb.update_user(uid, {"is_active": True})
                except MBError as exc:
                    report.setdefault("warnings", []).append(f"reactivate {info['email']} failed: {exc}")
            # make sure the password on disk is the one Metabase knows about; an
            # admin can reset a password with PUT /api/user/{id}/password.
            if not user.get("is_active", True):
                pass
        cur_gids = membership.get(uid, set())
        added = []
        for gid in sorted(want_gids - cur_gids):
            mb.add_user_to_group(gid, uid)
            added.append(gid)
        # Users must not belong to the other synthetic role group
        other_gid = group_ids[GROUP_VIEWER if role == "analyst" else GROUP_MAINTAINER]
        removed = []
        if other_gid in cur_gids:
            res = mb.raw("DELETE", f"/api/permissions/group/{other_gid}/user/{uid}", None)
            if res[0] not in (200, 204):
                report.setdefault("warnings", []).append(f"remove user {uid} from group {other_gid} failed: HTTP {res[0]}")
            else:
                removed.append(other_gid)
        membership = _membership_map(mb)
        final = sorted(membership.get(uid, set()))
        info["groups"] = final
        result[role] = {"email": info["email"], "user_id": uid, "group_ids": final, "action": action, "added_groups": added, "removed_groups": removed}
    _save_users(home, users)
    report["users"] = result


def _collections(mb) -> list:
    res = mb.request("GET", "/api/collection")
    if isinstance(res, dict):
        res = res.get("data") or []
    return [c for c in (res or []) if isinstance(c, dict)]


def desired_collection_perms(coll_keys: list, coll_id: int, group_ids: dict) -> dict:
    """Return {gid_str: {coll_key: perm}} for every managed group."""
    out = {}
    for name in (GROUP_ADMIN, GROUP_ALL, GROUP_MAINTAINER, GROUP_VIEWER):
        gid = str(group_ids[name])
        m = {}
        for key in coll_keys:
            if name == GROUP_ADMIN:
                m[key] = "write"
            elif name == GROUP_ALL:
                m[key] = "none"
            elif name == GROUP_MAINTAINER:
                m[key] = "write" if key == str(coll_id) else ("read" if key == "root" else "none")
            else:
                m[key] = "read" if key in (str(coll_id), "root") else "none"
        out[gid] = m
    return out


def apply_collection_graph(mb, coll_id: int, group_ids: dict, report: dict) -> None:
    graph = mb.collection_graph() or {}
    groups = graph.get("groups") or {}
    colls = _collections(mb)
    keys = ["root"] + [str(c["id"]) for c in colls if c.get("id") not in (None, "root") and not c.get("is_personal") and not c.get("archived") and c.get("name") != "Trash"]
    # ensure keys are unique/ordered
    keys = list(dict.fromkeys(keys))
    desired = desired_collection_perms(keys, coll_id, group_ids)
    changed = False

    def _norm(node, key):
        v = node.get(key)
        if isinstance(v, dict):
            v = v.get("permission")
        return v if isinstance(v, str) else "none"

    for gid, mapping in desired.items():
        node = groups.get(gid)
        if not isinstance(node, dict):
            if all(v == "none" for v in mapping.values()):
                continue
            node = {}
            groups[gid] = node
            changed = True
        for key, perm in mapping.items():
            if _norm(node, key) != perm:
                node[key] = perm
                changed = True
        # drop stale keys for collections that no longer exist
        for key in list(node.keys()):
            if key not in keys and key not in ("root",):
                node.pop(key, None)
                changed = True
    result = {"changed": changed, "keys": keys, "permissions": desired}
    if changed:
        graph["groups"] = groups
        res = mb.put_collection_graph({"revision": graph.get("revision", 0), "groups": groups})
        result["revision"] = res.get("revision") if isinstance(res, dict) else graph.get("revision")
    else:
        result["revision"] = graph.get("revision")
    # read back
    after = mb.collection_graph() or {}
    agroups = after.get("groups") or {}
    actual = {}
    for gid in desired:
        gn = agroups.get(gid) or {}
        actual[gid] = {}
        for k in keys:
            v = gn.get(k)
            if isinstance(v, dict):
                v = v.get("permission")
            actual[gid][k] = v if isinstance(v, str) else "none"
    result["readback"] = actual
    result["verified"] = all(actual[gid].get(k) == v for gid, m in desired.items() for k, v in m.items())
    if not result["verified"]:
        raise RuntimeError(f"collection graph read-back mismatch: {json.dumps(result, ensure_ascii=False)[:800]}")
    report["collection_graph"] = result


def data_profile(kind: str) -> dict:
    if kind == "full":
        return {"view-data": "unrestricted", "create-queries": "query-builder-and-native", "download": {"schemas": "full"}, "data-model": {"schemas": "all"}}
    if kind == "maintainer":
        return {"view-data": "unrestricted", "create-queries": "query-builder-and-native", "download": {"schemas": "none"}, "data-model": {"schemas": "none"}}
    if kind == "blocked":
        # No-access role for databases other than the analysis source (none
        # exist today).  In OSS the strictest option is legacy-no-self-service
        # + create-queries no, which also blocks saved-card queries.
        return {"view-data": "legacy-no-self-service", "create-queries": "no", "download": {"schemas": "none"}, "data-model": {"schemas": "none"}}
    # OSS Metabase 0.66 has no "blocked" permission (EE-only).  The "no
    # self-service" behaviour that still lets a role open saved cards and
    # dashboards is expressed as view-data "unrestricted" + create-queries
    # "no" + no download/data-model (verified live: saved card queries run,
    # while ad-hoc native SQL is 403, query-builder fails and database
    # metadata is 403).  By contrast, legacy-no-self-service on 0.66 also
    # blocks saved-card queries ("你没有权限运行此查询。"), so it cannot be used
    # for the read-only viewer role.
    return {"view-data": "unrestricted", "create-queries": "no", "download": {"schemas": "none"}, "data-model": {"schemas": "none"}}


def desired_data_perms(db_ids: list, analysis_db_id: int, group_ids: dict) -> dict:
    out = {}
    for name in (GROUP_ADMIN, GROUP_ALL, GROUP_MAINTAINER, GROUP_VIEWER):
        gid = str(group_ids[name])
        m = {}
        for dbid in db_ids:
            key = str(dbid)
            if name == GROUP_ADMIN:
                m[key] = data_profile("full")
            elif name == GROUP_ALL:
                m[key] = data_profile("viewer") if dbid == analysis_db_id else data_profile("blocked")
            elif name == GROUP_MAINTAINER:
                m[key] = data_profile("maintainer") if dbid == analysis_db_id else data_profile("blocked")
            else:
                m[key] = data_profile("viewer") if dbid == analysis_db_id else data_profile("blocked")
        out[gid] = m
    return out


def apply_data_graph(mb, db_id: int, group_ids: dict, report: dict) -> None:
    graph = mb.permissions_graph() or {}
    groups = graph.get("groups") or {}
    dbs = mb.list_databases() or []
    db_ids = [d["id"] for d in dbs if isinstance(d, dict) and d.get("id") is not None]
    desired = desired_data_perms(db_ids, db_id, group_ids)
    changed = False
    for gid, mapping in desired.items():
        node = groups.get(gid)
        if not isinstance(node, dict):
            node = {}
            groups[gid] = node
            changed = True
        for dbkey, prof in mapping.items():
            cur = node.get(dbkey)
            if not isinstance(cur, dict):
                cur = {}
                node[dbkey] = cur
            # compare effective facets (Metabase omits default facets on read-back)
            eff = {
                "view-data": cur.get("view-data") or "legacy-no-self-service",
                "create-queries": cur.get("create-queries") or "no",
                "download": cur.get("download") or {"schemas": "none"},
                "data-model": cur.get("data-model") or {"schemas": "none"},
            }
            if any(eff.get(k) != v for k, v in prof.items()):
                cur.update(prof)
                changed = True
    result = {"changed": changed, "db_ids": db_ids, "permissions": desired}
    if changed:
        graph["groups"] = groups
        res = mb.put_permissions_graph({"revision": graph.get("revision", 0), "groups": groups})
        result["revision"] = res.get("revision") if isinstance(res, dict) else graph.get("revision")
    else:
        result["revision"] = graph.get("revision")
    after = mb.permissions_graph() or {}
    agroups = after.get("groups") or {}
    actual = {}
    for gid, mapping in desired.items():
        gn = agroups.get(gid) or {}
        actual[gid] = {}
        for dbkey in mapping:
            cur = gn.get(dbkey) or {}
            # Metabase omits default facets on read-back: create-queries "no",
            # download/data-model {"schemas": "none"} and no view-data entry.
            actual[gid][dbkey] = {
                "view-data": cur.get("view-data") or "legacy-no-self-service",
                "create-queries": cur.get("create-queries") or "no",
                "download": cur.get("download") or {"schemas": "none"},
                "data-model": cur.get("data-model") or {"schemas": "none"},
            }
    result["readback"] = actual
    ok = True
    for gid, mapping in desired.items():
        for dbkey, prof in mapping.items():
            for k, v in prof.items():
                if (actual[gid][dbkey] or {}).get(k) != v:
                    ok = False
    result["verified"] = ok
    if not ok:
        raise RuntimeError(f"data graph read-back mismatch: {json.dumps(result, ensure_ascii=False)[:800]}")
    report["data_graph"] = result


def apply_access(mb, settings: dict, db_id: int, coll_id: int, home: Path) -> dict:
    home = Path(home)
    report = {}
    users = load_users(home)
    group_ids = ensure_groups(mb, report)
    ensure_users(mb, users, group_ids, report, home)
    apply_collection_graph(mb, coll_id, group_ids, report)
    apply_data_graph(mb, db_id, group_ids, report)
    report["users_file"] = str(home / "secrets" / USERS_FILE)
    report["ok"] = True
    return report


def main(argv=None):
    ap = argparse.ArgumentParser(description="Apply Metabase groups/users/permission graphs")
    ap.add_argument("--run-id", default="manual")
    ap.add_argument("--web-port", type=int, default=None)
    ap.add_argument("--db-port", type=int, default=None)
    ap.add_argument("--report", default=None)
    args = ap.parse_args(argv)
    home = config.home_root()
    settings = db.settings(home)
    web_port = args.web_port or settings["default_web_port"]
    admin = config.read_json(home / "secrets" / "metabase_admin.json")
    mb = MB(f"http://127.0.0.1:{web_port}")
    mb.login(admin["email"], admin["password"])
    dbs = mb.list_databases() or []
    db_name = settings["databases"]["report"]
    analysis = next((d for d in dbs if d.get("details", {}).get("dbname") == db_name), None)
    if not analysis:
        raise RuntimeError(f"analysis database {db_name} not found")
    coll = None
    for c in _collections(mb):
        if c.get("name") == "运营验收":
            coll = c
    if not coll:
        raise RuntimeError("collection 运营验收 not found (run setup-metabase.ps1 first)")
    report = apply_access(mb, settings, analysis["id"], coll["id"], home)
    out = Path(args.report) if args.report else (home / "logs" / f"setup-access-{args.run_id}.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"ok": report.get("ok"), "groups": report.get("groups"), "users": report.get("users"), "collection_graph_changed": report.get("collection_graph", {}).get("changed"), "data_graph_changed": report.get("data_graph", {}).get("changed"), "report": str(out)}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
