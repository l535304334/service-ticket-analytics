"""Regression tests for the second acceptance round (R2) fixes.

Covers the P3 findings from the 2026-12-28 21:15:50 acceptance report and stays
fully offline (no MySQL, no Metabase, no network):

* NEW-01 - requirements.txt path references, Node runtime note in versions.lock,
  repository metadata files included in the manifest/SHA256 list;
* NEW-02 - K6 width / followup layout geometry, F7 initial-publish wording;
* CARRY-01 - no silent `except: pass` blocks left in src/.
"""

from __future__ import annotations

import json
import re
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SRC = REPO / "src"
for _p in (str(SRC), str(REPO)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import qa_m07_rollback  # noqa: E402


def read_text(rel: str) -> str:
    return (REPO / rel).read_text(encoding="utf-8")


def dashboards() -> dict[str, dict]:
    data = json.loads(read_text("config/cards.json"))
    return {d["key"]: d for d in data["dashboards"]}


class R2New01PathsAndLockTest(unittest.TestCase):
    def test_requirements_path_is_config_qualified_everywhere(self):
        files = ["README.md", "REVIEW.md", "weekly-review.md"]
        files += ["docs/" + p.name for p in (REPO / "docs").glob("*.md")]
        bad = []
        pattern = re.compile(r"(?<!config/)requirements\.txt")
        for rel in files:
            for m in pattern.finditer(read_text(rel)):
                line = read_text(rel).count("\n", 0, m.start()) + 1
                bad.append(f"{rel}:{line}")
        self.assertEqual(bad, [], f"unqualified requirements.txt references: {bad}")

    def test_versions_lock_records_node_minimum_and_verified_versions(self):
        lock = json.loads(read_text("versions.lock"))
        node = lock["tools"]["supporting_tools_used_for_evidence_only"]["node"]
        self.assertEqual(node["version"], "v24.21.0")
        self.assertEqual(node["minimum_for_qa"], ">= 22")
        self.assertEqual(node["verified_on"], ["v24.21.0", "v22.19.0"])
        self.assertIn("fetch", node["notes"])

    def test_manifest_includes_repository_metadata_files(self):
        ps = read_text("scripts/make-manifest.ps1")
        m = re.search(r"\$topFiles\s*=\s*@\(([^)]*)\)", ps)
        self.assertIsNotNone(m, "topFiles array not found in make-manifest.ps1")
        for name in ("README.md", "REVIEW.md", "versions.lock", "weekly-review.md",
                     "LICENSE", ".gitattributes", ".gitignore"):
            self.assertIn(f"'{name}'", m.group(1), f"{name} missing from topFiles")


class R2New02LayoutAndF7Test(unittest.TestCase):
    def _assert_no_overlap(self, cards: list[dict], label: str):
        boxes = []
        for c in cards:
            x0, y0 = c["col"], c["row"]
            x1, y1 = x0 + c["size_x"], y0 + c["size_y"]
            self.assertGreaterEqual(x0, 0, f"{label}/{c['ref']}")
            self.assertLessEqual(x1, 24, f"{label}/{c['ref']} overflows 24 columns")
            boxes.append((c["ref"], x0, y0, x1, y1))
        for i, a in enumerate(boxes):
            for b in boxes[i + 1:]:
                if a[1] < b[3] and b[1] < a[3] and a[2] < b[4] and b[2] < a[4]:
                    self.fail(f"{label}: cards {a[0]} and {b[0]} overlap")
        return boxes

    def test_weekly_kpi_cards_wide_enough_for_k6_zero_denominator_text(self):
        weekly = dashboards()["weekly"]
        by_ref = {c["ref"]: c for c in weekly["cards"]}
        # K6 must be at least 8/24 wide so "暂无到期样本" is not truncated at 1366x768.
        self.assertGreaterEqual(by_ref["K6"]["size_x"], 8)
        for ref in ("K1", "K2", "K3", "K4", "K5", "K6"):
            self.assertEqual(by_ref[ref]["size_x"], 8, ref)
            self.assertEqual(by_ref[ref]["size_y"], 4, ref)
        self._assert_no_overlap(weekly["cards"], "weekly")
        rows = [(c["ref"], c["row"], c["size_y"]) for c in weekly["cards"]]
        self.assertEqual(rows, [
            ("K1", 0, 4), ("K2", 0, 4), ("K3", 0, 4),
            ("K4", 4, 4), ("K5", 4, 4), ("K6", 4, 4),
            ("K7", 8, 4), ("K8", 8, 4),
            ("T1", 12, 7), ("T2", 12, 7),
            ("S1", 19, 8), ("V1", 27, 4),
        ])

    def test_followup_starts_with_tall_f0_and_has_no_overlap(self):
        followup = dashboards()["followup"]
        by_ref = {c["ref"]: c for c in followup["cards"]}
        # F0 gets 4 rows (was 3) so the seven summary items do not force a vertical scrollbar.
        self.assertEqual(by_ref["F0"]["size_y"], 4)
        self.assertEqual((by_ref["F0"]["row"], by_ref["F0"]["col"], by_ref["F0"]["size_x"]), (0, 0, 24))
        self.assertEqual(by_ref["V1"]["row"], 4)
        boxes = self._assert_no_overlap(followup["cards"], "followup")
        self.assertEqual([b[0] for b in boxes],
                         ["F0", "V1", "F1", "F2", "F3", "F4", "F5", "F6", "F7"])
        # every card after F0 starts at/after the previous card ends, full width
        for prev, cur in zip(followup["cards"], followup["cards"][1:]):
            self.assertGreaterEqual(cur["row"], prev["row"] + prev["size_y"],
                                    f"{cur['ref']} overlaps vertically with {prev['ref']}")
            self.assertEqual((cur["col"], cur["size_x"]), (0, 24), cur["ref"])

    def test_f7_initial_publish_wording_in_view_and_docs(self):
        view = read_text("sql/views/002_followup_views.sql")
        self.assertIn("CASE WHEN l.from_version IS NULL", view)
        self.assertIn("CONCAT(l.action, ' 初始发布 -> v', l.to_version)", view)
        self.assertNotIn("COALESCE(CAST(l.from_version AS CHAR), '-')", view)
        for rel in ("docs/dashboard.md", "docs/metrics.md"):
            text = read_text(rel)
            self.assertIn("初始发布", text, rel)
            self.assertNotRegex(text, r"PUBLISH -|PUBLISH v-|v- ->", rel)
        card_sql = read_text("sql/cards/F7_publish_log.sql")
        self.assertIn("action_text", card_sql)
        self.assertNotIn("COALESCE(", card_sql)
        # R2: F7 display headers shortened so the 7 columns fit a 1366-wide full-width card
        self.assertIn("AS `时间`", card_sql)
        self.assertIn("AS `目标数据截至`", card_sql)
        self.assertNotIn("AS `时间（北京时间）`", card_sql)
        self.assertNotIn("AS `目标数据截至（北京时间）`", card_sql)
        browser = read_text("src/qa_browser.mjs")
        self.assertIn("expectedCols: ['时间', '动作', '目标数据截至', '夹具', '操作者', '说明', '当前指针']", browser)


class R2Carry01CleanupTest(unittest.TestCase):
    def test_no_silent_except_pass_in_src(self):
        pat = re.compile(r"except[^\n]*:\s*(?:#.*)?\n\s*pass\b")
        bad = []
        for p in sorted(SRC.glob("*.py")):
            text = p.read_text(encoding="utf-8")
            for m in pat.finditer(text):
                line = text.count("\n", 0, m.start()) + 1
                bad.append(f"{p.name}:{line}")
        self.assertEqual(bad, [], f"silent except: pass blocks: {bad}")
        for p in sorted(SRC.glob("*.py")):
            self.assertNotRegex(p.read_text(encoding="utf-8"), r"except\s*:\s*\n\s*pass\b")

    def test_generated_warnings_are_explicit_for_known_fallbacks(self):
        self.assertIn("RELEASE_LOCK failed after rollback", read_text("src/snapshot.py"))
        self.assertIn("collection_items fallback failed", read_text("src/mb_client.py"))
        self.assertIn("metadata fallback for database", read_text("src/mb_client.py"))
        self.assertIn("could not restrict permissions on", read_text("src/db.py"))
        self.assertIn("skipping group with non-integer id", read_text("src/verify_metabase.py"))
        self.assertIn("closing DB connection failed", read_text("src/qa_m07_rollback.py"))

    def test_extract_json_behaviour_preserved(self):
        fn = qa_m07_rollback.extract_json
        self.assertIsNone(fn(""))
        self.assertIsNone(fn("no json here"))
        self.assertEqual(fn('{"a": 1}'), {"a": 1})
        self.assertEqual(fn('prefix {"a": 2, "b": {"c": 3}} suffix'), {"a": 2, "b": {"c": 3}})
        self.assertEqual(fn('[1, 2, 3]'), [1, 2, 3])
        self.assertEqual(fn({"already": True}), {"already": True})


if __name__ == "__main__":
    unittest.main()
