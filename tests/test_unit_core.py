"""Offline unit tests for the core helpers (no database or Metabase needed)."""
from __future__ import annotations

import json
import sys
import unittest
from datetime import date, datetime
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from src import config, migrate, mb_client, timeutil  # noqa: E402


class TimeUtilTests(unittest.TestCase):
    def test_parse_requires_explicit_offset(self):
        with self.assertRaises(timeutil.TimeParseError):
            timeutil.parse_offset_datetime("2026-06-01 08:00:00")
        with self.assertRaises(timeutil.TimeParseError):
            timeutil.parse_offset_datetime("")
        with self.assertRaises(timeutil.TimeParseError):
            timeutil.parse_offset_datetime("not-a-date")

    def test_parse_converts_to_naive_utc(self):
        self.assertEqual(
            timeutil.parse_offset_datetime("2026-06-01T08:00:00+08:00"),
            datetime(2026, 6, 1, 0, 0, 0),
        )
        self.assertEqual(
            timeutil.parse_offset_datetime("2026-06-01T00:00:00Z"),
            datetime(2026, 6, 1, 0, 0, 0),
        )
        self.assertEqual(
            timeutil.parse_offset_datetime("2026-05-31T20:00:00-04:00"),
            datetime(2026, 6, 1, 0, 0, 0),
        )

    def test_beijing_week_boundary_is_monday_midnight_local(self):
        # 2026-05-31 16:00 UTC is Monday 2026-06-01 00:00 in Beijing.
        sunday_late = timeutil.parse_offset_datetime("2026-05-31T23:59:59+08:00")
        monday = timeutil.parse_offset_datetime("2026-06-01T00:00:00+08:00")
        self.assertEqual(timeutil.beijing_week_start(sunday_late), date(2026, 5, 25))
        self.assertEqual(timeutil.beijing_week_start(monday), date(2026, 6, 1))
        start_utc, end_utc = timeutil.week_bounds_utc(date(2026, 6, 1))
        self.assertEqual(start_utc, datetime(2026, 5, 31, 16, 0, 0))
        self.assertEqual(end_utc, datetime(2026, 6, 7, 16, 0, 0))
        self.assertEqual(timeutil.to_beijing(start_utc), datetime(2026, 6, 1, 0, 0, 0))

    def test_week_bounds_rejects_non_monday(self):
        with self.assertRaises(ValueError):
            timeutil.week_bounds_utc(date(2026, 6, 2))

    def test_due_at_targets(self):
        created = datetime(2026, 6, 1, 0, 30, 0)
        self.assertEqual(timeutil.due_at(created, "P1"), datetime(2026, 6, 1, 1, 30, 0))
        self.assertEqual(timeutil.due_at(created, "P2"), datetime(2026, 6, 1, 4, 30, 0))

    def test_local_text_converts_exactly_once(self):
        self.assertEqual(timeutil.local_text(datetime(2026, 5, 31, 16, 0, 0)), "2026-06-01 00:00")
        self.assertIsNone(timeutil.local_text(None))


class ConfigTests(unittest.TestCase):
    def test_validate_run_id(self):
        self.assertEqual(config.validate_run_id("review01"), "review01")
        self.assertEqual(config.validate_run_id("a1"), "a1")
        for bad in ("", "A", "1", "review_01", "review 01", "../x", "a" * 26, "-abc", "abc!"):
            with self.assertRaises(ValueError, msg=bad):
                config.validate_run_id(bad)

    def test_repo_root_is_workspace(self):
        self.assertTrue((config.REPO_ROOT / "src" / "runtime.py").exists())


class MigrateSplitTests(unittest.TestCase):
    def test_split_handles_comments_and_quotes(self):
        script = """
-- leading comment with ; semicolon
CREATE TABLE t (id INT, note VARCHAR(20) DEFAULT 'a;b');
# hash comment; ignored
/* block ; comment */
INSERT INTO t VALUES (1, 'it\\'s; ok');
CREATE OR REPLACE VIEW v AS SELECT id FROM t;
"""
        stmts = migrate.split_statements(script)
        self.assertEqual(len(stmts), 3, stmts)
        self.assertTrue(stmts[0].startswith("CREATE TABLE t"))
        self.assertIn("'a;b'", stmts[0])
        self.assertIn("it\\'s; ok", stmts[1])
        self.assertTrue(stmts[2].startswith("CREATE OR REPLACE VIEW"))

    def test_split_handles_backtick_identifiers_and_double_quotes(self):
        script = 'CREATE TABLE `weird;name` (`a;b` INT); SELECT "x;y"; SELECT 1;'
        stmts = migrate.split_statements(script)
        self.assertEqual(len(stmts), 3, stmts)
        self.assertIn("`weird;name`", stmts[0])
        self.assertEqual(stmts[2], "SELECT 1")

    def test_split_ignores_trailing_whitespace_and_empty(self):
        self.assertEqual(migrate.split_statements("  ;; \n -- x\n "), [])

    def test_repo_sql_files_parse_and_have_sha(self):
        found = {}
        for sub in ("migrations", "views", "quality"):
            directory = config.repo_path("sql", sub)
            for path in sorted(directory.glob("*.sql")):
                text = path.read_text(encoding="utf-8")
                found[f"{sub}/{path.name}"] = {
                    "statements": migrate.split_statements(text),
                    "sha256": migrate._sha256_text(text),
                }
        for required in ("migrations/001_schema.sql", "migrations/002_snapshot_log.sql",
                         "views/001_report_views.sql", "views/002_followup_views.sql",
                         "quality/001_quality_views.sql"):
            self.assertIn(required, found)
        for name, f in found.items():
            self.assertGreater(len(f["statements"]), 0, name)
            self.assertEqual(len(f["sha256"]), 64, name)


class MbClientHelperTests(unittest.TestCase):
    def test_rows_and_cols_extraction(self):
        res = {"status": "completed", "data": {"cols": [{"name": "c1"}, {"name": "c2"}], "rows": [[1, "a"], [2, "b"]]}}
        self.assertEqual(mb_client.rows_of(res), [[1, "a"], [2, "b"]])
        self.assertEqual(mb_client.cols_of(res), ["c1", "c2"])
        self.assertIsNone(mb_client.error_of(res))

    def test_error_detection(self):
        self.assertIn("boom", mb_client.error_of({"status": "failed", "error": "boom"}))
        self.assertIn("bad", mb_client.error_of({"status": "completed", "error": "bad"}))
        self.assertIsNone(mb_client.error_of({"status": "completed", "data": {"rows": []}}))
        self.assertEqual(mb_client.rows_of({"status": "failed"}), [])


if __name__ == "__main__":
    unittest.main()
