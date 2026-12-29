"""Minimal zero-dependency Metabase HTTP client used by setup/verify/rebind.

Only the standard library is used so the module also works with the system
Python before the runtime dependencies path is configured.  It targets the
v0.66.x HTTP API and handles both immediate and asynchronous query replies.
"""
from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any


class MBError(RuntimeError):
    def __init__(self, method: str, path: str, status: int, body: Any):
        self.method = method
        self.path = path
        self.status = status
        self.body = body
        text = body if isinstance(body, str) else json.dumps(body, ensure_ascii=False)
        super().__init__(f"{method} {path} -> HTTP {status}: {text[:600]}")


class MB:
    def __init__(self, base_url: str, timeout: float = 60):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.token: str | None = None

    # -- low level -----------------------------------------------------
    def raw(self, method: str, path: str, body: Any = None, *, headers: dict | None = None, timeout: float | None = None) -> tuple[int, Any, dict]:
        url = self.base_url + path
        data = None
        hdrs = {"Accept": "application/json"}
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            hdrs["Content-Type"] = "application/json"
        if headers:
            hdrs.update(headers)
        req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout or self.timeout) as resp:
                raw = resp.read().decode("utf-8", "replace")
                try:
                    parsed = json.loads(raw) if raw else None
                except json.JSONDecodeError:
                    parsed = raw
                return resp.status, parsed, dict(resp.headers)
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", "replace")
            try:
                parsed = json.loads(raw) if raw else None
            except json.JSONDecodeError:
                parsed = raw
            return exc.code, parsed, dict(exc.headers or {})

    def request(self, method: str, path: str, body: Any = None, *, headers: dict | None = None, timeout: float | None = None, ok: tuple[int, ...] = (200, 201, 202, 204)) -> Any:
        hdrs = dict(headers or {})
        if self.token and "X-Metabase-Session" not in hdrs:
            hdrs["X-Metabase-Session"] = self.token
        status, parsed, _ = self.raw(method, path, body, headers=hdrs, timeout=timeout)
        if status not in ok:
            raise MBError(method, path, status, parsed)
        return parsed

    # -- health / auth -------------------------------------------------
    def wait_health(self, total_timeout: float = 180) -> dict:
        deadline = time.time() + total_timeout
        last: Any = None
        while time.time() < deadline:
            try:
                status, parsed, _ = self.raw("GET", "/api/health", timeout=10)
                last = (status, parsed)
                if status == 200 and isinstance(parsed, dict) and str(parsed.get("status", "")).lower() in ("ok", "pass"):
                    return parsed
            except Exception as exc:  # noqa: BLE001
                last = f"{type(exc).__name__}: {exc}"
            time.sleep(2)
        raise RuntimeError(f"Metabase at {self.base_url} did not become healthy within {total_timeout:.0f}s (last={last!r})")

    def login(self, email: str, password: str) -> str:
        res = self.request("POST", "/api/session", {"username": email, "password": password})
        tok = res.get("id") if isinstance(res, dict) else None
        if not tok:
            raise RuntimeError(f"login returned no session token: {res!r}")
        self.token = tok
        return tok

    def logout(self) -> None:
        if self.token:
            try:
                self.raw("DELETE", "/api/session", headers={"X-Metabase-Session": self.token})
            except Exception as exc:  # noqa: BLE001
                print(f"WARNING: logout request failed: {exc}", file=sys.stderr)
            self.token = None

    def user(self) -> dict:
        return self.request("GET", "/api/user/current")

    # -- databases -----------------------------------------------------
    def list_databases(self) -> list[dict]:
        res = self.request("GET", "/api/database")
        return res.get("data", res) if isinstance(res, dict) else res

    # -- settings / first-run setup -----------------------------------
    def session_properties(self) -> dict:
        res = self.request("GET", "/api/session/properties")
        return res if isinstance(res, dict) else {}

    def setup(self, token: str, user: dict, prefs: dict) -> Any:
        return self.request("POST", "/api/setup", {"token": token, "user": user, "prefs": prefs})

    def list_settings(self) -> list[dict]:
        res = self.request("GET", "/api/setting")
        if isinstance(res, list):
            return res
        if isinstance(res, dict):
            return res.get("data") or []
        return []

    def put_setting(self, key: str, value: Any) -> Any:
        return self.request("PUT", f"/api/setting/{key}", {"value": value})

    # -- collections ---------------------------------------------------
    def _walk_collections(self, items: Any, out: list) -> None:
        if isinstance(items, dict):
            items = items.get("data") or items.get("collections") or []
        for it in items or []:
            if isinstance(it, dict):
                out.append(it)
                self._walk_collections(it.get("children"), out)

    def all_collections(self) -> list[dict]:
        out: list[dict] = []
        for path in ("/api/collection", "/api/collection/tree"):
            try:
                res = self.request("GET", path)
            except MBError:
                continue
            self._walk_collections(res, out)
            if out:
                break
        return out

    def find_collection(self, name: str) -> dict | None:
        for c in self.all_collections():
            if c.get("name") == name:
                return c
        try:
            for it in self.collection_items("root", models=("collection",)):
                if it.get("name") == name:
                    return it
        except MBError as exc:
            print(f"WARNING: collection_items fallback failed while looking up {name!r}: {exc}", file=sys.stderr)
        return None

    def create_collection(self, name: str, description: str = "", color: str = "#509EE3", parent_id: int | None = None) -> dict:
        return self.request("POST", "/api/collection", {"name": name, "description": description, "color": color, "parent_id": parent_id})

    def collection_items(self, coll_id: Any, models: tuple[str, ...] = ("card",), limit: int = 200) -> list[dict]:
        params = [("models", m) for m in models] + [("limit", str(limit))]
        res = self.request("GET", f"/api/collection/{coll_id}/items?{urllib.parse.urlencode(params)}")
        if isinstance(res, dict):
            return res.get("data") or []
        return res or []

    # -- databases -----------------------------------------------------
    def create_database(self, body: dict) -> dict:
        return self.request("POST", "/api/database", body)

    def update_database(self, db_id: int, body: dict) -> dict:
        return self.request("PUT", f"/api/database/{db_id}", body)

    def get_database(self, db_id: int, include_tables: bool = True) -> dict:
        res = self.request("GET", f"/api/database/{db_id}" + ("?include=tables" if include_tables else ""))
        if isinstance(res, dict) and include_tables and not res.get("tables"):
            try:
                meta = self.request("GET", f"/api/database/{db_id}/metadata")
                if isinstance(meta, dict) and isinstance(meta.get("tables"), list):
                    res["tables"] = meta["tables"]
            except MBError as exc:
                print(f"WARNING: metadata fallback for database {db_id} failed: {exc}", file=sys.stderr)
        return res

    def sync_database(self, db_id: int) -> Any:
        return self.request("POST", f"/api/database/{db_id}/sync_schema", {})

    # -- cards ---------------------------------------------------------
    def create_card(self, body: dict) -> dict:
        return self.request("POST", "/api/card", body)

    def update_card(self, card_id: int, body: dict) -> dict:
        return self.request("PUT", f"/api/card/{card_id}", body)

    def get_card(self, card_id: int) -> dict:
        return self.request("GET", f"/api/card/{card_id}")

    def delete_card(self, card_id: int) -> Any:
        return self.request("DELETE", f"/api/card/{card_id}", ok=(200, 204))

    # -- dashboards ----------------------------------------------------
    def create_dashboard(self, body: dict) -> dict:
        return self.request("POST", "/api/dashboard", body)

    def update_dashboard(self, dash_id: int, body: dict) -> dict:
        return self.request("PUT", f"/api/dashboard/{dash_id}", body)

    def get_dashboard(self, dash_id: int) -> dict:
        return self.request("GET", f"/api/dashboard/{dash_id}")

    def delete_dashboard(self, dash_id: int) -> Any:
        return self.request("DELETE", f"/api/dashboard/{dash_id}", ok=(200, 204))

    # -- groups / users / permissions ---------------------------------
    def list_groups(self) -> list[dict]:
        res = self.request("GET", "/api/permissions/group")
        if isinstance(res, list):
            return res
        if isinstance(res, dict):
            return res.get("data") or res.get("groups") or []
        return []

    def create_group(self, name: str) -> dict:
        return self.request("POST", "/api/permissions/group", {"name": name})

    def get_group(self, gid: int) -> dict:
        return self.request("GET", f"/api/permissions/group/{gid}")

    def delete_group(self, gid: int) -> Any:
        return self.request("DELETE", f"/api/permissions/group/{gid}", ok=(200, 204))

    def list_users(self) -> list[dict]:
        res = self.request("GET", "/api/user")
        if isinstance(res, list):
            return res
        if isinstance(res, dict):
            return res.get("data") or []
        return []

    def get_user(self, uid: int) -> dict:
        return self.request("GET", f"/api/user/{uid}")

    def create_user(self, body: dict) -> dict:
        return self.request("POST", "/api/user", body)

    def update_user(self, uid: int, body: dict) -> dict:
        return self.request("PUT", f"/api/user/{uid}", body)

    def add_user_to_group(self, group_id: int, user_id: int) -> Any:
        """Add a user to a group, tolerating the endpoint layout of the release."""
        attempts = [
            ("POST", "/api/permissions/membership", {"group_id": group_id, "user_id": user_id}),
            ("POST", f"/api/permissions/group/{group_id}/user", {"user_id": user_id}),
            ("POST", f"/api/permissions/group/{group_id}/members", {"user_ids": [user_id]}),
            ("PUT", f"/api/permissions/group/{group_id}/members", {"user_ids": [user_id]}),
        ]
        last: Exception | None = None
        for method, path, body in attempts:
            try:
                return self.request(method, path, body)
            except MBError as exc:
                last = exc
                if exc.status in (404, 405):
                    continue
                raise
        raise last or RuntimeError("no membership endpoint worked")

    def permissions_graph(self) -> dict:
        return self.request("GET", "/api/permissions/graph")

    def put_permissions_graph(self, graph: dict) -> dict:
        return self.request("PUT", "/api/permissions/graph", graph)

    def collection_graph(self) -> dict:
        return self.request("GET", "/api/collection/graph")

    def put_collection_graph(self, graph: dict) -> dict:
        return self.request("PUT", "/api/collection/graph", graph)

    def permissions_group_graph(self, group_id: int) -> dict:
        return self.request("GET", f"/api/permissions/graph/group/{group_id}")

    def put_permissions_group_graph(self, group_id: int, graph: dict) -> dict:
        return self.request("PUT", f"/api/permissions/graph/group/{group_id}", graph)

    # -- query helpers -------------------------------------------------
    def poll_query(self, poll, *, timeout: float = 120, interval: float = 0.5) -> dict:
        """Poll an async query endpoint; poll() returns (status, body)."""
        deadline = time.time() + timeout
        while time.time() < deadline:
            status, body = poll()
            if status == 200 and isinstance(body, dict) and body.get("status") in ("completed", "failed", "error"):
                return body
            if status == 200 and isinstance(body, dict) and "data" in body and body.get("status") is None:
                return body
            if status == 202 and isinstance(body, dict) and body.get("query_id") is not None:
                time.sleep(interval)
                continue
            if isinstance(body, dict) and body.get("status") in ("failed", "error"):
                return body
            time.sleep(interval)
        raise RuntimeError(f"query did not finish within {timeout:.0f}s")

    def run_dataset(self, database: int, query: str, parameters: list | None = None, *, timeout: float = 120) -> dict:
        """Run an ad-hoc native SQL statement as the logged-in user."""
        res = self.request("POST", "/api/dataset", {
            "database": database, "type": "native",
            "native": {"query": query, "template-tags": {}},
            "parameters": parameters or [],
        }, timeout=timeout)
        if isinstance(res, dict) and res.get("data") is not None:
            return res
        qid = res.get("query_id") if isinstance(res, dict) else None
        if qid is None:
            return res if isinstance(res, dict) else {"raw": res}
        def _poll():
            st, body, _ = self.raw("GET", f"/api/dataset/{qid}", headers={"X-Metabase-Session": self.token or ""})
            return st, body
        return self.poll_query(_poll, timeout=timeout)

    def run_card(self, card_id: int, parameters: list | None = None, *, timeout: float = 120, ignore_cache: bool = True) -> dict:
        """Run a saved card with template-tag parameters."""
        body: dict[str, Any] = {"parameters": parameters or [], "ignore_cache": ignore_cache}
        res = self.request("POST", f"/api/card/{card_id}/query", body, timeout=timeout)
        if isinstance(res, dict) and res.get("data") is not None:
            return res
        qid = res.get("query_id") if isinstance(res, dict) else None
        if qid is None:
            return res if isinstance(res, dict) else {"raw": res}
        def _poll():
            st, b, _ = self.raw("GET", f"/api/card/{card_id}/query/{qid}", headers={"X-Metabase-Session": self.token or ""})
            return st, b
        return self.poll_query(_poll, timeout=timeout)


def rows_of(result: dict) -> list[list]:
    """Extract rows from a /api/dataset or /api/card query response."""
    data = result.get("data") if isinstance(result, dict) else None
    if isinstance(data, dict):
        rows = data.get("rows")
        if rows is not None:
            return rows
    return []


def cols_of(result: dict) -> list[str]:
    data = result.get("data") if isinstance(result, dict) else None
    if isinstance(data, dict):
        return [str(c.get("name")) for c in data.get("cols", [])]
    return []


def error_of(result: dict) -> str | None:
    if not isinstance(result, dict):
        return str(result)
    if result.get("status") in ("failed", "error"):
        return str(result.get("error") or result.get("message") or result)
    err = result.get("error")
    if err:
        return str(err)
    body = result.get("body")
    if isinstance(body, dict) and body.get("error"):
        return str(body["error"])
    return None
