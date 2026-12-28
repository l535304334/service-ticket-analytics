"""Regression tests for the independent-acceptance remediation items.

Covers the repository-level fixes only and stays fully offline (no MySQL, no
Metabase, no network):

* DEF-02 - root .gitattributes line-ending policy;
* DEF-10 - dead code removed, card SQL comments match declared params;
* RISK-01 - config/requirements.txt pinned with --require-hashes;
* RISK-02 - root LICENSE (MIT, "service-ops-bi contributors");
* DEF-06 - S1 single-base + week-pushdown SQL and snapshot_batch membership;
* DEF-07 - ops_view_owner table-level whitelist and credential literal guard;
* DEF-10 - external CSV validation warning + self-consistency, privacy scan.
"""

from __future__ import annotations

import fnmatch
import importlib
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SRC = REPO / "src"
for _p in (str(SRC), str(REPO)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import db  # noqa: E402
import rules  # noqa: E402
import validate  # noqa: E402
import verify_permissions as vp  # noqa: E402

SITE_MAP = {"华东站点": "east", "华南站点": "south", "华北站点": "north"}
TEAM_MAP = {"实施一组": "team1", "实施二组": "team2", "实施三组": "team3"}
HEADER_LINE = "source,event_id,ticket_id,site,team,priority,event_type,occurred_at,ingested_at"

# Wheel sha256 digests verified against the PyPI JSON API on 2026-12-28.
EXPECTED_REQUIREMENTS = {
    "PyMySQL": ("1.2.4", "e169bed906168fffd0088925f45b3df024c2775c6fd128da0df773d47c458840"),
    "cryptography": ("46.0.3", "a9a3008438615669153eb86b26b61e09993921ebdd75385ddd748702c5adfddb"),
    "cffi": ("2.1.1", "1aa5645c30469b09530c4ebca77ebf8f17618293c58f8549cb1a543a50236e7d"),
    "pycparser": ("3.12", "a076f3f489b39b43ed13563a1dafe42447445bec2e294154ec5c57fcdda4c85e"),
}


def read_text(rel: str) -> str:
    return (REPO / rel).read_text(encoding="utf-8")


def gitattributes_rules() -> list[tuple[str, list[str]]]:
    """Parse the root .gitattributes into (pattern, tokens) rules in file order."""
    out = []
    for raw in read_text(".gitattributes").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        out.append((parts[0], parts[1:]))
    return out


def effective_attrs(rel: str) -> dict[str, str]:
    """Minimal git-attribute matcher (no directory patterns are used in the file)."""
    attrs: dict[str, str] = {}
    base = rel.rsplit("/", 1)[-1]
    for pattern, tokens in gitattributes_rules():
        target = rel if "/" in pattern else base
        if not fnmatch.fnmatchcase(target, pattern):
            continue
        for token in tokens:
            if token == "binary":
                attrs.update({"text": "-text", "diff": "-diff", "merge": "-merge"})
            elif token.startswith("eol="):
                attrs["eol"] = token.split("=", 1)[1]
            elif token.startswith("-") or token.startswith("text"):
                attrs["text"] = token
    return attrs


def parse_requirements() -> dict[str, tuple[str, list[str]]]:
    """Return {name: (version, [sha256...])} from logical requirement lines."""
    lines = read_text("config/requirements.txt").splitlines()
    logical: list[str] = []
    buf = ""
    for raw in lines:
        s = raw.strip()
        if not s or s.startswith("#"):
            continue
        if s.endswith("\\"):
            buf += s[:-1].strip() + " "
            continue
        logical.append((buf + s).strip())
        buf = ""
    assert buf == "", "dangling line continuation in requirements.txt"
    out: dict[str, tuple[str, list[str]]] = {}
    for entry in logical:
        m = re.match(r"^([A-Za-z0-9_.-]+)==([A-Za-z0-9_.+-]+)\s+(.*)$", entry)
        if not m:
            raise AssertionError(f"unpinned or unparsable requirement: {entry!r}")
        name, version, rest = m.groups()
        hashes = re.findall(r"--hash=sha256:([0-9a-f]{64})", rest)
        leftover = re.sub(r"--hash=sha256:[0-9a-f]{64}", "", rest).strip()
        if leftover or not hashes:
            raise AssertionError(f"only --hash=sha256 options allowed after {name}=={version}: {rest!r}")
        if name in out:
            raise AssertionError(f"duplicate requirement {name}")
        out[name] = (version, hashes)
    return out


class GitAttributesTests(unittest.TestCase):
    """DEF-02: root .gitattributes normalizes text and protects binary files."""

    def test_text_files_are_lf(self):
        text_paths = [
            "fixtures/golden/events.csv",
            "fixtures/big/events.csv",
            "fixtures/golden/expected.json",
            "config/cards.json",
            "sql/cards/F7_publish_log.sql",
            "src/rules.py",
            "scripts/build-dashboard.mjs",
            "README.md",
            "docs/fixtures.md",
            "SHA256SUMS.txt",
            "versions.lock",
            "config/requirements.txt",
            ".gitignore",
            "LICENSE",
            ".gitattributes",
        ]
        for rel in text_paths:
            attrs = effective_attrs(rel)
            self.assertEqual(attrs.get("eol"), "lf", rel)
            self.assertIn(attrs.get("text"), ("text", "text=auto"), rel)
            self.assertNotEqual(attrs.get("text"), "-text", rel)

    def test_powershell_scripts_are_crlf(self):
        for rel in ("scripts/_common.ps1", "scripts/import.ps1", "scripts/qa-m07-rollback.ps1"):
            attrs = effective_attrs(rel)
            self.assertEqual(attrs.get("text"), "text", rel)
            self.assertEqual(attrs.get("eol"), "crlf", rel)

    def test_binary_assets_are_never_converted(self):
        for rel in (
            "evidence/M07/screenshot.png",
            "evidence/M08/dashboard.png",
            "docs/assets/shot.jpg",
        ):
            attrs = effective_attrs(rel)
            self.assertEqual(attrs.get("text"), "-text", rel)
            self.assertEqual(attrs.get("diff"), "-diff", rel)

    def test_logs_are_auto_detected_not_forced(self):
        # 29 captured PowerShell logs contain CRCRLF and are binary in git;
        # forcing "*.log text" would rewrite audit evidence.  Text logs still
        # get LF through "* text=auto eol=lf".
        rules_map = gitattributes_rules()
        self.assertFalse(
            [pat for pat, _ in rules_map if pat.lower() in ("*.log", "*.log*")],
            "*.log must not be forced to text",
        )
        attrs = effective_attrs("evidence/M07/m07-run.log")
        self.assertEqual(attrs.get("text"), "text=auto")
        self.assertEqual(attrs.get("eol"), "lf")
        self.assertIn("CRCRLF", read_text(".gitattributes"))

    def test_worktree_text_artifacts_have_no_cr(self):
        for rel in (
            "fixtures/golden/events.csv",
            "fixtures/golden/expected.json",
            "fixtures/big/manifest.json",
            "sql/cards/F7_publish_log.sql",
            "src/rules.py",
            "tests/test_remediation.py",
            "config/requirements.txt",
            "LICENSE",
            ".gitattributes",
        ):
            data = (REPO / rel).read_bytes()
            self.assertNotIn(b"\r", data, rel)
            self.assertTrue(data.endswith(b"\n"), rel)


class LicenseTests(unittest.TestCase):
    """RISK-02: root LICENSE is the standard MIT text with a project copyright."""

    def test_mit_license(self):
        text = read_text("LICENSE")
        self.assertTrue(text.startswith("MIT License\n"))
        self.assertIn("Copyright (c) 2026 service-ops-bi contributors", text)
        for phrase in (
            "Permission is hereby granted, free of charge",
            'THE SOFTWARE IS PROVIDED "AS IS"',
            "WITHOUT WARRANTY OF ANY KIND",
            "IN NO EVENT SHALL THE",
            "AUTHORS OR COPYRIGHT HOLDERS BE LIABLE",
        ):
            self.assertIn(phrase, text)
        self.assertNotIn("\t", text)
        self.assertNotIn("Copyright (c) 2026 service-ops-bi contributors\n\n\n", text)


class RequirementsTests(unittest.TestCase):
    """RISK-01: pinned, hash-locked runtime dependencies."""

    def test_pins_and_hashes(self):
        parsed = parse_requirements()
        self.assertEqual(
            {name: (ver, hashes) for name, (ver, hashes) in parsed.items()},
            {name: (ver, [digest]) for name, (ver, digest) in EXPECTED_REQUIREMENTS.items()},
        )

    def test_require_hashes_documented(self):
        text = read_text("config/requirements.txt")
        self.assertIn("--require-hashes", text)
        self.assertIn("pypi.org", text)
        self.assertIn("sha256", text)
        # Every non-comment logical line must carry at least one --hash.
        logical = [l for l in text.splitlines() if l.startswith(("PyMySQL", "cryptography", "cffi", "pycparser"))]
        self.assertEqual(len(logical), 4)
        for line in logical:
            self.assertRegex(line, r"==\d")
            self.assertTrue(line.rstrip().endswith("\\"), f"expected continuation line: {line}")


class Def10Tests(unittest.TestCase):
    """DEF-10: remove dead code paths and misleading comments."""

    def test_dead_helpers_removed(self):
        self.assertFalse(hasattr(rules, "_ticket_events_map"))
        self.assertFalse(hasattr(rules, "_ticket_key"))

    def test_dead_patterns_absent(self):
        self.assertNotIn('.replace("_-.", "_-.")', read_text("src/rules.py"))
        self.assertNotIn("if False else", read_text("src/setup_metabase.py"))
        self.assertNotIn("except Exception:", read_text("src/qa_m03_m06.py"))
        setup_access = read_text("src/setup_access.py")
        self.assertIsNone(
            re.search(r'if not user\.get\("is_active", True\):\s*\n\s*pass', setup_access)
        )
        self.assertNotIn("make sure the password on disk", setup_access)

    def test_invalid_source_row_still_rejected(self):
        rows = [
            # space in source -> invalid token
            "bad source,EVT-S1,T-S1,华东站点,实施一组,P1,CREATE,2026-06-01T00:00:00+08:00,2026-06-01T00:00:30+08:00",
            # 17 chars -> over the 16-char limit
            "a" * 17 + ",EVT-S2,T-S2,华东站点,实施一组,P1,CREATE,2026-06-01T00:00:00+08:00,2026-06-01T00:00:30+08:00",
            # leading punctuation -> must start with a letter or digit
            "-lead,EVT-S3,T-S3,华东站点,实施一组,P1,CREATE,2026-06-01T00:00:00+08:00,2026-06-01T00:00:30+08:00",
        ]
        csv_bytes = (HEADER_LINE + "\n" + "\n".join(rows) + "\n").encode("utf-8")
        plan = rules.plan_batch(csv_bytes, [], SITE_MAP, TEAM_MAP)
        self.assertEqual(plan.outcome, rules.OUTCOME_REJECTED)
        self.assertEqual(plan.error_code, rules.ERR_BATCH)
        self.assertEqual(plan.new_rows, 0)
        self.assertEqual(plan.events, [])
        self.assertEqual(len(plan.rows), 3)
        for row in plan.rows:
            self.assertEqual(row.error_code, rules.ERR_SOURCE)
            self.assertEqual(row.error_field, "source")
            self.assertIn("invalid source:", row.error_message)
            self.assertIn("1-16 chars", row.error_message)
            self.assertNotIn("replace", row.error_message)

    def test_load_admin_writes_under_home_secrets(self):
        setup_metabase = importlib.import_module("setup_metabase")
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "runtime-home"
            admin = setup_metabase.load_admin(home, "服务工单运营分析")
            secret = home / "secrets" / "metabase_admin.json"
            self.assertTrue(secret.exists(), "metabase_admin.json must be under <home>/secrets")
            self.assertFalse((home / "secrets" / "credentials.json").exists(),
                             "loader credentials must not be created by load_admin")
            data = json.loads(secret.read_text(encoding="utf-8"))
            self.assertEqual(data["email"], "admin@service-ops.local")
            self.assertEqual(data["site_name"], "服务工单运营分析")
            self.assertTrue(data["password"].startswith("MbAdmin!"))
            self.assertEqual(admin["password"], data["password"])
            # Idempotent: a second call reuses the stored password.
            again = setup_metabase.load_admin(home, "服务工单运营分析")
            self.assertEqual(again["password"], data["password"])

    def test_run_load_tolerates_unreadable_report(self):
        qa = importlib.import_module("src.qa_m03_m06")
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "report.json"
            bad.write_text("{not valid json", encoding="utf-8")
            # --help makes src.load exit immediately without touching MySQL.
            res = qa.run_load(["--help"], bad)
            self.assertEqual(res["returncode"], 0)
            self.assertIsNone(res["json"], "malformed report JSON must yield json=None")
            # A directory as report path raises OSError on read_text (also tolerated).
            res_dir = qa.run_load(["--help"], Path(tmp))
            self.assertEqual(res_dir["returncode"], 0)
            self.assertIsNone(res_dir["json"])

    def test_card_sql_uses_only_declared_params(self):
        cards = json.loads(read_text("config/cards.json"))["cards"]
        by_key = {c["key"]: c for c in cards}
        self.assertIn("F7", by_key)
        self.assertEqual(by_key["F7"]["params"], [])
        for card in cards:
            sql = read_text(card["file"])
            used = set(re.findall(r"\{\{\s*([A-Za-z_][A-Za-z0-9_]*)\s*\}\}", sql))
            declared = set(card.get("params", []))
            self.assertEqual(used, declared, f"{card['key']}: SQL variables != declared params")
        f7_sql = read_text(by_key["F7"]["file"])
        self.assertNotIn("{{", f7_sql)
        self.assertNotIn("Variables:", f7_sql)


# ---------------------------------------------------------------------------
# Stage-3 remediation: DEF-06 SQL, DEF-07 permissions, external-CSV validate,
# and the privacy scan of evidence/ + fixtures/.
# ---------------------------------------------------------------------------

# A Windows profile path may be raw (logs) or JSON-escaped (C:\\Users\\...).
PRIVACY_USER_PATH_RE = re.compile(r"[A-Za-z]:[\\/]+Users[\\/]+")
PRIVACY_REPO_NAME = "Metabase 服务工单运营分析平台"
PRIVACY_SECRET_RE = re.compile(
    r'"(password|passwd|pwd|secret|token|api_key|encryption_key)"\s*:\s*"([^"]*)"', re.I
)
PRIVACY_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@([A-Za-z0-9.-]+\.[A-Za-z]{2,})")
ALLOWED_EMAIL_DOMAIN = "service-ops.local"
PRIVACY_PLACEHOLDER_RE = re.compile(r"^(<.*>|\*+|REDACTED|\[redacted\]|x+)$", re.I)
PRIVACY_TEXT_SUFFIXES = {
    ".json", ".log", ".md", ".txt", ".ini", ".ps1", ".csv", ".sql", ".py",
    ".yml", ".yaml", ".html", ".js", ".mjs", ".xml", ".conf", ".cfg", ".sh", "",
}


def privacy_issues(root: Path) -> list[str]:
    """Scan text files under *root* for local paths, credentials and real emails."""
    issues: list[str] = []
    for path in sorted(p for p in root.rglob("*") if p.is_file()):
        if path.suffix.lower() not in PRIVACY_TEXT_SUFFIXES:
            continue
        rel = path.relative_to(root).as_posix()
        text = path.read_text(encoding="utf-8", errors="ignore")
        if PRIVACY_USER_PATH_RE.search(text):
            issues.append(f"{rel}: Windows user-profile path")
        if PRIVACY_REPO_NAME in text:
            issues.append(f"{rel}: absolute repo path")
        if re.search(r"MbAdmin", text, re.I):
            issues.append(f"{rel}: synthetic admin password marker")
        if re.search(r"(?<![A-Za-z])lai(?![A-Za-z])", text):
            issues.append(f"{rel}: local username 'lai'")
        for m in PRIVACY_SECRET_RE.finditer(text):
            if m.group(2) and not PRIVACY_PLACEHOLDER_RE.match(m.group(2)):
                issues.append(f"{rel}: non-redacted secret value for {m.group(1)}")
        for m in PRIVACY_EMAIL_RE.finditer(text):
            domain = m.group(1).lower()
            if domain != ALLOWED_EMAIL_DOMAIN and not domain.endswith("." + ALLOWED_EMAIL_DOMAIN):
                issues.append(f"{rel}: non-synthetic email address {m.group(0)}")
    return issues


class PrivacyScanTests(unittest.TestCase):
    """evidence/ and fixtures/ must stay desensitised (no local paths, credentials, real emails)."""

    def test_evidence_privacy_scan_clean(self):
        evidence = REPO / "evidence"
        text_files = [
            p for p in evidence.rglob("*")
            if p.is_file() and p.suffix.lower() in PRIVACY_TEXT_SUFFIXES
        ]
        self.assertGreaterEqual(len(text_files), 100, "privacy scan would be vacuous")
        issues = privacy_issues(evidence)
        self.assertEqual(issues, [], "privacy findings in evidence/: " + "; ".join(issues[:12]))

    def test_fixtures_privacy_scan_clean(self):
        issues = privacy_issues(REPO / "fixtures")
        self.assertEqual(issues, [], "privacy findings in fixtures/: " + "; ".join(issues[:12]))

    def test_privacy_scanner_positive_control(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "leak.json").write_text(
                json.dumps({
                    "password": "s3cret-value",
                    "note": r"C:\Users\somebody\repo",
                    "contact": "someone@example.com",
                }),
                encoding="utf-8",
            )
            issues = privacy_issues(Path(tmp))
        self.assertTrue(any("non-redacted secret value for password" in i for i in issues), issues)
        self.assertTrue(any("Windows user-profile path" in i for i in issues), issues)
        self.assertTrue(any("non-synthetic email address someone@example.com" in i for i in issues), issues)


class SqlStructureTests(unittest.TestCase):
    """DEF-06: S1 evaluates the summary once with week pushdown; views use snapshot_batch."""

    def test_s1_single_base_evaluation_and_week_pushdown(self):
        sql = read_text("sql/cards/S1_conservation.sql")
        # v_weekly_summary is referenced exactly once (f) and f is scanned once.
        # The DEF-06 header comment also names the view, so count over SQL code only.
        sql_code = "\n".join(
            line for line in sql.splitlines() if not line.lstrip().startswith("--")
        )
        self.assertEqual(sql_code.count("v_weekly_summary"), 1)
        self.assertEqual(len(re.findall(r"\bFROM\s+f\b", sql_code)), 1)
        self.assertNotIn("WITH sel", sql)
        self.assertNotIn("JOIN sel", sql)
        # Week predicate pushed into the single scan: explicit week -> literal
        # Monday expression, empty/latest -> scalar MAX(week_start) subquery.
        self.assertIn("DATE_SUB(DATE({{week}}), INTERVAL WEEKDAY(DATE({{week}})) DAY)", sql)
        self.assertIn("SELECT MAX(wd0.week_start) FROM ops_report.v_week_dim wd0", sql)
        self.assertIn("COALESCE(NULLIF({{week}}, ''), 'latest') IN ('', 'latest')", sql)
        # One base aggregate over (site, team), then two light UNION ALL branches.
        self.assertIn("GROUP BY site_code, site_name, team_code, team_name", sql)
        self.assertEqual(sql_code.count("UNION ALL"), 2)
        self.assertEqual(len(re.findall(r"\bFROM\s+base\b", sql_code)), 3)
        # Filters, zero-denominator wording and audit note preserved.
        self.assertIn("s.site_code = {{site}}", sql)
        self.assertIn("s.team_code = {{team}}", sql)
        self.assertIn("暂无到期样本", sql)
        self.assertIn("DEF-06", sql)

    def test_timeline_views_use_snapshot_batch_membership(self):
        view = read_text("sql/views/002_followup_views.sql")
        join = (
            "JOIN ops_dw.snapshot_batch sb ON sb.snapshot_version = ps.snapshot_version "
            "AND sb.batch_id = e.batch_id"
        )
        self.assertEqual(view.count(join), 2, "both timeline views must use snapshot_batch membership")
        self.assertNotIn("ev.snapshot_version <= ps.snapshot_version", view)
        self.assertIn("DEFINER = 'ops_view_owner'@'127.0.0.1'", view)

    def test_snapshot_batch_used_by_migration_validate_and_permissions(self):
        migration = read_text("sql/migrations/003_snapshot_batch.sql")
        self.assertIn("snapshot_batch", migration)
        self.assertIn("CREATE TABLE", migration)
        validate_src = read_text("src/validate.py")
        self.assertIn("event_count == version events (snapshot_batch)", validate_src)
        self.assertIn("ticket_event: every row belongs to a snapshot version (snapshot_batch)", validate_src)
        self.assertIn("snapshot_batch: only committed batches and existing versions", validate_src)


OWNER_READ_TABLES_EXPECTED = [
    "dim_site", "dim_team", "import_batch", "ticket_event", "snapshot_version",
    "published_snapshot", "weekly_period", "weekly_ticket", "snapshot_log", "snapshot_batch",
]
OWNER_FORBIDDEN_TABLES_EXPECTED = ["raw_event", "reject_row", "schema_migration"]


class _GrantsCursor:
    """Minimal cursor answering the two query shapes used by check_grants_matrix."""

    def __init__(self, grants):
        self.grants = grants
        self._rows = []

    def execute(self, sql, params=None):
        s = " ".join(sql.split())
        if "FROM mysql.user" in s:
            self._rows = [("root", "localhost"), ("root", "127.0.0.1")] + [
                (name, "127.0.0.1")
                for name in ("ops_migrate", "ops_view_owner", "ops_loader", "bi_reader", "mb_runtime")
            ]
            return
        m = re.search(r"SHOW GRANTS FOR '([^']+)'@'([^']+)'", s)
        if not m:
            raise AssertionError(f"unexpected SQL: {s}")
        self._rows = [(g,) for g in self.grants.get((m.group(1), m.group(2)), [])]

    def fetchall(self):
        return list(self._rows)


def _grant_world(owner_grants):
    def to(who):
        return f"TO `{who}`@`127.0.0.1`"

    return {
        ("bi_reader", "127.0.0.1"): [
            "GRANT USAGE ON *.* " + to("bi_reader"),
        ] + [f"GRANT SELECT ON `ops_report`.`{v}` " + to("bi_reader") for v in vp.REPORT_VIEWS],
        ("ops_loader", "127.0.0.1"): [
            "GRANT USAGE ON *.* " + to("ops_loader"),
            "GRANT SELECT, INSERT, UPDATE, DELETE ON `ops_dw`.* " + to("ops_loader"),
        ],
        ("ops_view_owner", "127.0.0.1"): [
            "GRANT USAGE ON *.* " + to("ops_view_owner"),
        ] + owner_grants + [
            f"GRANT SELECT ON `ops_report`.`{v}` " + to("ops_view_owner") for v in vp.REPORT_VIEWS
        ],
        ("mb_runtime", "127.0.0.1"): [
            "GRANT USAGE ON *.* " + to("mb_runtime"),
            "GRANT ALL PRIVILEGES ON `mb_app`.* " + to("mb_runtime"),
        ],
        ("ops_migrate", "127.0.0.1"): [
            "GRANT USAGE ON *.* " + to("ops_migrate"),
            "GRANT ALL PRIVILEGES ON `ops_dw`.* " + to("ops_migrate"),
            "GRANT ALL PRIVILEGES ON `ops_report`.* " + to("ops_migrate"),
            "GRANT SET_ANY_DEFINER ON *.* " + to("ops_migrate"),
        ],
    }


def _owner_select_grants():
    to = "TO `ops_view_owner`@`127.0.0.1`"
    return [f"GRANT SELECT ON `ops_dw`.`{t}` {to}" for t in vp.OWNER_READ_TABLES]


OWNER_GRANT_CHECK_ALL = "ops_view_owner: SELECT granted on every report-referenced ops_dw table (no wildcard)"
OWNER_GRANT_CHECK_NEG = (
    "ops_view_owner: no wildcard grant and no access to raw_event/reject_row/schema_migration"
)
OWNER_GRANT_CHECK_ONLY = (
    "ops_view_owner: SELECT-only (tables + defined report views; no write/DDL/global)"
)


class PermissionsWhitelistTests(unittest.TestCase):
    """DEF-07: ops_view_owner reads exactly the 10 report-referenced tables, table by table."""

    def test_owner_read_tables_exact_whitelist(self):
        self.assertEqual(list(db.OPS_VIEW_OWNER_TABLES), OWNER_READ_TABLES_EXPECTED)
        self.assertEqual(vp.OWNER_READ_TABLES, OWNER_READ_TABLES_EXPECTED)
        self.assertEqual(vp.OWNER_FORBIDDEN_TABLES, OWNER_FORBIDDEN_TABLES_EXPECTED)
        self.assertEqual(set(vp.OWNER_READ_TABLES) & set(vp.OWNER_FORBIDDEN_TABLES), set())
        self.assertEqual(set(vp.DW_TABLES), set(vp.OWNER_READ_TABLES) | set(vp.OWNER_FORBIDDEN_TABLES))
        self.assertEqual(len(vp.DW_TABLES), len(set(vp.DW_TABLES)))
        self.assertIn("snapshot_batch", vp.OWNER_READ_TABLES)

    def test_whitelist_tables_are_created_by_migrations(self):
        created = set()
        for path in sorted((REPO / "sql" / "migrations").glob("*.sql")):
            created |= set(re.findall(
                r"CREATE TABLE(?: IF NOT EXISTS)?\s+(?:ops_dw\.)?\`?(\w+)\`?",
                path.read_text(encoding="utf-8"),
            ))
        self.assertTrue(set(vp.DW_TABLES) <= created,
                        f"tables missing from sql/migrations: {sorted(set(vp.DW_TABLES) - created)}")
        self.assertTrue(set(vp.OWNER_FORBIDDEN_TABLES) <= created)

    def test_verify_permissions_uses_whitelist_and_forbidden_list(self):
        src = read_text("src/verify_permissions.py")
        self.assertIn("for t in OWNER_READ_TABLES:", src)
        self.assertIn("for t in OWNER_FORBIDDEN_TABLES:", src)
        self.assertIn("missing_owner = [t for t in OWNER_READ_TABLES", src)
        self.assertIn("forbidden_grants = [g for g in og if", src)
        self.assertIn("OWNER_READ_TABLES = list(db.OPS_VIEW_OWNER_TABLES)", src)

    def test_grants_matrix_passes_with_table_level_whitelist(self):
        m = vp.Matrix()
        vp.check_grants_matrix(m, _GrantsCursor(_grant_world(_owner_select_grants())), {})
        self.assertEqual(m.failures, 0, [r for r in m.rows if not r["ok"]])
        owner_rows = [
            r for r in m.rows if r["account"] == "matrix" and r["check"].startswith("ops_view_owner:")
        ]
        self.assertEqual(len(owner_rows), 3)
        self.assertTrue(all(r["ok"] for r in owner_rows))
        self.assertGreaterEqual(len(m.rows), 12)

    def test_wildcard_grant_fails_matrix(self):
        grants = ["GRANT SELECT ON `ops_dw`.* TO `ops_view_owner`@`127.0.0.1`"]
        m = vp.Matrix()
        vp.check_grants_matrix(m, _GrantsCursor(_grant_world(grants)), {})
        failed = {r["check"] for r in m.rows if not r["ok"]}
        self.assertIn(OWNER_GRANT_CHECK_ALL, failed)
        self.assertIn(OWNER_GRANT_CHECK_NEG, failed)
        self.assertIn(OWNER_GRANT_CHECK_ONLY, failed)

    def test_extra_grant_on_audit_table_fails_matrix(self):
        grants = _owner_select_grants() + [
            "GRANT SELECT ON `ops_dw`.`raw_event` TO `ops_view_owner`@`127.0.0.1`"
        ]
        m = vp.Matrix()
        vp.check_grants_matrix(m, _GrantsCursor(_grant_world(grants)), {})
        failed = [r for r in m.rows if not r["ok"]]
        self.assertEqual(m.failures, 2, [r["check"] for r in failed])
        names = {r["check"] for r in failed}
        self.assertIn(OWNER_GRANT_CHECK_NEG, names)
        self.assertIn(OWNER_GRANT_CHECK_ONLY, names)
        self.assertTrue(any("raw_event" in r["detail"] for r in failed))

    def test_missing_table_grant_fails_matrix(self):
        grants = [g for g in _owner_select_grants() if "`published_snapshot`" not in g]
        m = vp.Matrix()
        vp.check_grants_matrix(m, _GrantsCursor(_grant_world(grants)), {})
        failed = [r for r in m.rows if not r["ok"]]
        self.assertEqual(m.failures, 2, [r["check"] for r in failed])
        positive = next(r for r in failed if "SELECT granted on every" in r["check"])
        self.assertIn("published_snapshot", positive["detail"])
        self.assertIn("missing=", positive["detail"])


class CredentialLiteralTests(unittest.TestCase):
    """DEF-07: credentials interpolated into account DDL must be ASCII alphanumeric."""

    def test_password_literal_accepts_alphanumeric(self):
        self.assertEqual(db._password_literal({"mysql_root": "Abc123"}, "mysql_root"), "Abc123")
        self.assertEqual(db._password_literal({"k": "A" * 64}, "k"), "A" * 64)

    def test_password_literal_rejects_unsafe_values(self):
        bad = ["", None, "abc!", "abc def", "abc-def", "abc.def", "abc'def", "abc\n", "密码", "abc;DROP"]
        for value in bad:
            with self.subTest(value=value):
                with self.assertRaises(RuntimeError) as ctx:
                    db._password_literal({"mysql_root": value}, "mysql_root")
                msg = str(ctx.exception)
                self.assertIn("credential 'mysql_root' must be non-empty ASCII alphanumeric", msg)
                self.assertIn("refusing to build account DDL", msg)
        with self.assertRaises(RuntimeError):
            db._password_literal({}, "ops_loader")

    def test_owner_has_no_schema_wide_grant_in_db_provisioning(self):
        src = read_text("src/db.py")
        self.assertNotIn("GRANT SELECT ON `{dbs['business']}`.* TO 'ops_view_owner'", src)
        self.assertIn("OPS_VIEW_OWNER_TABLES", src)
        self.assertIn("_password_literal(creds, key)", src)
        for key in ("mysql_root", "mysql_root_localhost", "ops_migrate", "ops_view_owner",
                    "ops_loader", "bi_reader", "mb_runtime"):
            self.assertIn(f'"{key}"', src)


_BATCH_COLS = [
    "batch_id", "run_id", "fixture_name", "file_name", "file_sha256", "actor", "status",
    "input_rows", "new_rows", "duplicate_rows", "rejected_rows", "blocked_rows",
    "before_version", "after_version", "error_code", "error_message",
    "started_at_utc", "finished_at_utc",
]


class _ValidateCursor:
    """Fake DB cursor for db_batch_info + validate_unknown_batch queries."""

    def __init__(self, batch_row, rejects=(), raw_rows=(), versions=()):
        self.batch_row = batch_row
        self.rejects = list(rejects)
        self.raw_rows = list(raw_rows)
        self.versions = list(versions)
        self.description = []
        self._rows = []

    def execute(self, sql, params=None):
        s = " ".join(sql.split())
        self.description = []
        if "FROM ops_dw.import_batch ORDER BY batch_id" in s:
            self.description = [(c,) for c in _BATCH_COLS]
            self._rows = [tuple(self.batch_row[c] for c in _BATCH_COLS)]
        elif "FROM ops_dw.reject_row" in s:
            self._rows = [tuple(r) for r in self.rejects]
        elif "SUM(parse_status='accepted')" in s:
            nos = [r[0] for r in self.raw_rows]
            self._rows = [(
                len(self.raw_rows),
                sum(1 for r in self.raw_rows if r[1] == "accepted"),
                sum(1 for r in self.raw_rows if r[1] == "duplicate"),
                sum(1 for r in self.raw_rows if r[1] == "rejected"),
                sum(1 for r in self.raw_rows if r[1] == "blocked"),
                min(nos) if nos else None,
                max(nos) if nos else None,
            )]
        elif "ops_dw.raw_event" in s and "ORDER BY row_no" in s:
            self._rows = [tuple(r) for r in self.raw_rows]
        elif "FROM ops_dw.snapshot_version WHERE batch_id=%s" in s:
            self._rows = [tuple(v) for v in self.versions]
        else:
            raise AssertionError(f"unexpected SQL: {s}")

    def fetchall(self):
        return list(self._rows)

    def fetchone(self):
        return self._rows[0] if self._rows else None


def _batch_row(**overrides):
    row = {
        "batch_id": 1, "run_id": "review-ext", "fixture_name": "golden",
        "file_name": "events.csv", "file_sha256": "f" * 64, "actor": "tester",
        "status": "committed", "input_rows": 2, "new_rows": 2, "duplicate_rows": 0,
        "rejected_rows": 0, "blocked_rows": 0, "before_version": 2, "after_version": 3,
        "error_code": None, "error_message": None,
        "started_at_utc": "2026-12-28 10:00:00", "finished_at_utc": "2026-12-28 10:00:01",
    }
    row.update(overrides)
    return row


_ACCEPTED_2 = [(2, "accepted", None), (3, "accepted", None)]


def _warning_rows(c):
    """Warning-severity checks produced by Checker (passing warnings are not 'failures')."""
    return [r for r in c.checks if r.get("severity") == "warning"]


class ValidateExternalCsvTests(unittest.TestCase):
    """DEF-10: an external CSV that reuses a fixture name is self-checked with a warning."""

    def test_external_csv_reusing_fixture_name_is_warning_not_failure(self):
        c = validate.Checker()
        cur = _ValidateCursor(_batch_row(), raw_rows=_ACCEPTED_2, versions=[(3, "published")])
        validate.validate_batches(c, cur, {"batches": []})
        self.assertEqual(c.failures, 0, [r for r in c.checks if not r["ok"]])
        # Warnings are reported as warning-severity checks that pass; Checker.warnings
        # only counts FAILED warning checks.
        warning_rows = _warning_rows(c)
        self.assertEqual(len(warning_rows), 2)
        self.assertTrue(all(r["ok"] for r in warning_rows))
        self.assertEqual(c.warnings, 0)
        self.assertTrue(c.summary()["passed"])
        names = [r["name"] for r in c.checks]
        self.assertIn("history batch 1 golden: external CSV reusing fixture name", names)
        self.assertIn("history batch 1 golden: no matching expected (self-consistency only)", names)
        self.assertIn("history batch 1 golden: committed batch has a snapshot version", names)
        self.assertFalse(any(n.startswith("batch[1]") for n in names), "official oracle must not be applied")
        warn = next(r for r in c.checks if "external CSV reusing fixture name" in r["name"])
        self.assertEqual(warn["severity"], "warning")
        self.assertIn("not in fixtures/golden/expected.json", warn["detail"])
        self.assertIn("official expected oracle not applied", warn["detail"])

    def test_external_csv_self_consistency_failure_is_detected(self):
        c = validate.Checker()
        cur = _ValidateCursor(
            _batch_row(new_rows=1, duplicate_rows=0),
            raw_rows=_ACCEPTED_2, versions=[(3, "published")],
        )
        validate.validate_batches(c, cur, {"batches": []})
        self.assertEqual(c.failures, 1)
        self.assertFalse(c.summary()["passed"])
        bad = [r for r in c.checks if not r["ok"]]
        self.assertEqual(bad[0]["name"], "history batch 1 golden: raw accepted == new_rows")
        self.assertEqual(bad[0]["severity"], "error")

    def test_unknown_fixture_without_expected_is_only_self_checked(self):
        fx = "operator_extra_zzz"
        self.assertFalse((REPO / "fixtures" / fx / "expected.json").exists())
        c = validate.Checker()
        cur = _ValidateCursor(
            _batch_row(fixture_name=fx, file_name="extra.csv"),
            raw_rows=_ACCEPTED_2, versions=[(3, "published")],
        )
        validate.validate_batches(c, cur, {"batches": []})
        self.assertEqual(c.failures, 0, [r for r in c.checks if not r["ok"]])
        self.assertEqual(len(_warning_rows(c)), 1)
        names = [r["name"] for r in c.checks]
        self.assertIn(f"history batch 1 {fx}: no matching expected (self-consistency only)", names)
        self.assertNotIn(f"history batch 1 {fx}: external CSV reusing fixture name", names)
        self.assertIn(f"history batch 1 {fx}: committed batch has a snapshot version", names)

    def test_rejected_unknown_batch_must_not_publish_version(self):
        row = _batch_row(
            status="rejected", input_rows=0, new_rows=0, rejected_rows=0, blocked_rows=0,
            after_version=None, error_code="SOME_REJECT",
        )
        c = validate.Checker()
        validate.validate_batches(c, _ValidateCursor(row), {"batches": []})
        self.assertEqual(c.failures, 0, [r for r in c.checks if not r["ok"]])
        self.assertEqual(len(_warning_rows(c)), 2)
        self.assertIn("history batch 1 golden: non-committed batch publishes no version",
                      [r["name"] for r in c.checks])

        c2 = validate.Checker()
        validate.validate_batches(
            c2, _ValidateCursor(row, versions=[(3, "published")]), {"batches": []}
        )
        self.assertEqual(c2.failures, 1)
        bad = [r for r in c2.checks if not r["ok"]]
        self.assertEqual(bad[0]["name"], "history batch 1 golden: non-committed batch publishes no version")

    def test_official_sha_still_uses_expected_oracle(self):
        expected = json.loads(read_text("fixtures/golden/expected.json"))
        batch = expected["batches"][0]
        n = int(batch["input_rows"])
        row = _batch_row(
            fixture_name="golden", file_sha256=batch["sha256"],
            input_rows=n, new_rows=int(batch["new_rows"]),
            duplicate_rows=int(batch["duplicate_rows"]),
            rejected_rows=int(batch["rejected_rows"]),
            blocked_rows=int(batch["blocked_rows"]),
            before_version=None, after_version=None,
        )
        raw = [(2 + i, "accepted", None) for i in range(n)]
        c = validate.Checker()
        validate.validate_batches(c, _ValidateCursor(row, raw_rows=raw), {"batches": [batch]})
        self.assertEqual(c.failures, 0, [r for r in c.checks if not r["ok"]])
        self.assertEqual(_warning_rows(c), [])
        names = [r["name"] for r in c.checks]
        self.assertIn("batch[1] golden: outcome", names)
        self.assertIn("batch[1] golden: raw accepted == new_rows", names)
        self.assertFalse(any("external CSV" in n for n in names))


if __name__ == "__main__":
    unittest.main()
