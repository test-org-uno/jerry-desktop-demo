"""
Stage 6A.1 — Live Acceptance Defect Corrections (Mocked Regression Tests).

Covers:
- Defect 1: Deterministic primary_heading selection (H1 > lowest level > encounter order).
- Defect 2: Safe structured observation compaction for nested browser_info & headings
  without mid-JSON truncation, plus auditor parity in outcome_reasoner.
- Defect 3: Outer depth termination diagnostics & generic atomic leaf pruning.

Zero live desktop actions, zero live LLM calls, zero .env/config/DB mutations.
"""

import json
import os
import sys
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from core.agent import JerryAgent
from core.outcome_reasoner import outcome_reasoner
from tests.test_stage_6a_semantic_perception import _uia_ctrl, _run_inspect


class TestStage6A1DefectCorrections(unittest.TestCase):
    # --- Defect 1: Primary Heading Selection (Tests 1-7) ---

    def test_01_h2_before_h1_selects_h1_as_primary(self):
        """1. When an H2 appears before H1 in BFS order, H1 is selected as primary_heading."""
        h2 = _uia_ctrl("About the Index", "TextControl", 160, 411, 500, 35, aria_role="heading", aria_properties="level=2")
        h1 = _uia_ctrl("Index", "TextControl", 160, 320, 500, 58, aria_role="heading", aria_properties="level=1")
        doc = _uia_ctrl(
            "Index | APG | WAI | W3C", "DocumentControl", 0, 100, 1920, 900,
            auto_id="RootWebArea", value="https://www.w3.org/WAI/ARIA/apg/example-index/",
            children=[h2, h1],
        )
        res = _run_inspect([doc])

        self.assertEqual(res["primary_heading"], "Index")
        self.assertEqual(res["browser_info"]["heading"], "Index")
        self.assertEqual(res["browser_info"]["primary_heading"], "Index")
        self.assertIn("Heading: 'Index' (TextControl, AriaRole=heading, Level=1)", res["evidence"])
        # Complete collections preserved without removing secondary headings
        self.assertEqual([h["text"] for h in res["headings"]], ["About the Index", "Index"])
        self.assertEqual([p["text"] for p in res["heading_provenance"]], ["About the Index", "Index"])

    def test_02_h1_after_multiple_h2_headings(self):
        """2. H1 appearing after 4 H2 headings is selected as primary_heading and reaches Auditor."""
        h2s = [
            _uia_ctrl(f"Intro {i}", "TextControl", 100, 120 + i * 40, 400, 30, aria_role="heading", aria_properties="level=2")
            for i in range(4)
        ]
        h1 = _uia_ctrl("Main Document Title", "TextControl", 100, 320, 600, 50, aria_role="heading", aria_properties="level=1")
        doc = _uia_ctrl("Doc", "DocumentControl", 0, 100, 1920, 900, auto_id="RootWebArea", children=h2s + [h1])
        res = _run_inspect([doc])

        self.assertEqual(res["primary_heading"], "Main Document Title")
        self.assertEqual(len(res["headings"]), 5)

        recs, _ = outcome_reasoner.build_execution_observations(["inspect_window_elements"], [res])
        self.assertEqual(recs[0]["primary_heading"], "Main Document Title")
        self.assertEqual(recs[0]["headings"][0]["text"], "Main Document Title")
        self.assertEqual(recs[0]["heading_provenance"][0]["text"], "Main Document Title")

    def test_03_multiple_h1_headings_preserve_encounter_order(self):
        """3. Multiple H1 headings preserve deterministic encounter order."""
        h1_first = _uia_ctrl("Primary Page Heading", "TextControl", 100, 150, 400, 50, aria_role="heading", aria_properties="level=1")
        h1_second = _uia_ctrl("Secondary H1 Heading", "TextControl", 100, 550, 400, 50, aria_role="heading", aria_properties="level=1")
        doc = _uia_ctrl("Multi H1", "DocumentControl", 0, 100, 1920, 900, auto_id="RootWebArea", children=[h1_first, h1_second])
        res = _run_inspect([doc])

        self.assertEqual(res["primary_heading"], "Primary Page Heading")
        self.assertEqual([h["text"] for h in res["headings"]], ["Primary Page Heading", "Secondary H1 Heading"])

    def test_04_no_h1_selects_lowest_available_level(self):
        """4. When no H1 exists, lowest heading level (level 2 before level 3/4) is selected."""
        h4 = _uia_ctrl("Footnote Section", "TextControl", 100, 150, 300, 24, aria_role="heading", aria_properties="level=4")
        h3 = _uia_ctrl("Subsection A", "TextControl", 100, 200, 300, 30, aria_role="heading", aria_properties="level=3")
        h2_a = _uia_ctrl("First Section", "TextControl", 100, 260, 400, 36, aria_role="heading", aria_properties="level=2")
        h2_b = _uia_ctrl("Second Section", "TextControl", 100, 360, 400, 36, aria_role="heading", aria_properties="level=2")
        doc = _uia_ctrl("No H1", "DocumentControl", 0, 100, 1920, 900, auto_id="RootWebArea", children=[h4, h3, h2_a, h2_b])
        res = _run_inspect([doc])

        self.assertEqual(res["primary_heading"], "First Section")
        self.assertEqual(res["browser_info"]["heading"], "First Section")

    def test_05_missing_heading_levels_fallback_to_encounter_order(self):
        """5. When heading levels are unavailable, fallback uses first extracted heading in encounter order."""
        h_a = _uia_ctrl("First Unlevelled Heading", "HeadingControl", 100, 150, 400, 40)
        h_b = _uia_ctrl("Second Unlevelled Heading", "TextControl", 100, 250, 400, 40, aria_role="heading")
        doc = _uia_ctrl("Unlevelled", "DocumentControl", 0, 100, 1920, 900, auto_id="RootWebArea", children=[h_a, h_b])
        res = _run_inspect([doc])

        self.assertEqual(res["primary_heading"], "First Unlevelled Heading")

    def test_06_no_semantic_headings_returns_none_never_promotes_non_headings(self):
        """6. With no semantic headings, primary_heading is None (never promotes Document title or TextControl)."""
        doc = _uia_ctrl(
            "Page Title That Must Not Be Heading", "DocumentControl", 0, 100, 1920, 900,
            auto_id="RootWebArea",
            children=[
                _uia_ctrl("Column Header", "HeaderControl", 50, 150, 200, 30),
                _uia_ctrl("Normal paragraph text", "TextControl", 50, 200, 400, 24),
            ],
        )
        res = _run_inspect([doc])

        self.assertIsNone(res["primary_heading"])
        self.assertEqual(res["headings"], [])
        self.assertIsNone(res["browser_info"]["heading"])

    def test_07_w3c_seven_heading_layout_selects_index(self):
        """7. Exact W3C 7-heading pattern ('About the Index' H2 before 'Index' H1) selects 'Index'."""
        headings_nodes = [
            _uia_ctrl("About the Index", "TextControl", 160, 411, 1176, 35, aria_role="heading", aria_properties="readonly=true;level=2"),
            _uia_ctrl("Index", "TextControl", 160, 320, 1176, 58, aria_role="heading", aria_properties="readonly=true;level=1"),
            _uia_ctrl("Examples by Role", "TextControl", 160, 655, 1176, 35, aria_role="heading", aria_properties="readonly=true;level=2"),
            _uia_ctrl("Examples By Properties and States", "TextControl", 160, 7698, 1176, 35, aria_role="heading", aria_properties="readonly=true;level=2"),
            _uia_ctrl("Experimental Examples", "TextControl", 160, 19006, 1176, 35, aria_role="heading", aria_properties="readonly=true;level=2"),
            _uia_ctrl("Page Contents", "TextControl", 1376, 335, 364, 45, aria_role="heading", aria_properties="readonly=true;level=2"),
            _uia_ctrl("Help improve this page", "TextControl", 211, 19334, 232, 21, aria_role="heading", aria_properties="readonly=true;level=2"),
        ]
        doc = _uia_ctrl(
            "Index | APG | WAI | W3C", "DocumentControl", 0, 109, 1920, 912,
            auto_id="RootWebArea", value="https://www.w3.org/WAI/ARIA/apg/example-index/",
            children=headings_nodes,
        )
        res = _run_inspect([doc])

        self.assertEqual(res["primary_heading"], "Index")
        self.assertEqual(res["browser_info"]["heading"], "Index")
        self.assertEqual(res["document_title"], "Index | APG | WAI | W3C")
        self.assertEqual(len(res["headings"]), 7)
        self.assertIn("Heading: 'Index' (TextControl, AriaRole=heading, Level=1)", res["evidence"])

    # --- Defect 2: Safe Structured Observation Compaction (Tests 8-14) ---

    @staticmethod
    def _sample_w3c_payload(num_headings: int = 7, aria_prop_len: int = 100):
        long_props = "readonly=true;expanded=false;" + ("x=" + "a" * max(1, aria_prop_len - 30))
        headings = []
        provenance = []
        titles = [
            ("About the Index", 2),
            ("Index", 1),
            ("Examples by Role", 2),
            ("Examples By Properties and States", 2),
            ("Experimental Examples", 2),
            ("Page Contents", 2),
            ("Help improve this page", 2),
        ]
        for i in range(num_headings):
            txt, lvl = titles[i] if i < len(titles) else (f"Extra Heading {i}", 2)
            rec = {
                "text": txt,
                "source_type": "TextControl",
                "text_source": "name",
                "semantic_source": "aria_role",
                "aria_role": "heading",
                "aria_properties": f"{long_props};level={lvl}",
                "heading_level": lvl,
                "hwnd": 328788,
                "pid": 14144,
            }
            headings.append(rec)
            provenance.append({**rec, "control_type": "TextControl"})

        return {
            "success": True,
            "verified": True,
            "window": {"hwnd": 328788, "title": "Index | APG | WAI | W3C - Google Chrome", "process_name": "chrome.exe"},
            "document_title": "Index | APG | WAI | W3C",
            "current_url": "w3.org/WAI/ARIA/apg/example-index/",
            "primary_heading": "Index",
            "headings": headings,
            "heading_provenance": provenance,
            "elements": [{"name": f"Btn {i}", "type": "Button", "rect": {"x": i, "y": 10, "width": 30, "height": 30}} for i in range(40)],
            "traversal_stats": {
                "outer_nodes_visited": 191,
                "document_nodes_visited": 500,
                "documents_discovered": 6,
                "headings_extracted": num_headings,
                "leaf_nodes_not_queued": 219,
                "termination_reasons": ["doc_budget_exhausted"],
            },
            "browser_info": {
                "current_url": "w3.org/WAI/ARIA/apg/example-index/",
                "document_title": "Index | APG | WAI | W3C",
                "headings": headings,
                "primary_heading": "Index",
                "heading": "Index",
                "window_title": "Index | APG | WAI | W3C - Google Chrome",
            },
            "evidence": "Observed 40 UI elements; URL: 'w3.org/WAI/ARIA/apg/example-index/'; Heading: 'Index' (TextControl, AriaRole=heading, Level=1)",
        }

    def test_08_seven_headings_with_full_provenance_compacts_cleanly_within_1600(self):
        """8. Seven headings with full provenance compact to valid JSON <=1600 preserving H1 & diagnostics."""
        payload = self._sample_w3c_payload(num_headings=7, aria_prop_len=110)
        out = JerryAgent._compact_live_tool_output("inspect_window_elements", payload, max_chars=1600)

        self.assertLessEqual(len(out), 1600)
        parsed = json.loads(out)
        self.assertEqual(parsed["browser_info"]["primary_heading"], "Index")
        self.assertEqual(parsed["browser_info"]["current_url"], "w3.org/WAI/ARIA/apg/example-index/")
        self.assertEqual(parsed["browser_info"]["document_title"], "Index | APG | WAI | W3C")
        self.assertEqual(parsed["browser_info"]["headings"][0]["text"], "Index")
        self.assertEqual(parsed["browser_info"]["headings"][0]["heading_level"], 1)
        self.assertEqual(parsed["browser_info"]["headings"][0]["semantic_source"], "aria_role")
        self.assertIn("heading_provenance", parsed)
        self.assertIn("traversal_summary", parsed)
        self.assertIn("evidence", parsed)

    def test_09_oversized_heading_collection_preserves_h1_in_valid_json(self):
        """9. Oversized heading collection (20 headings) prioritizes H1 and produces valid JSON."""
        payload = self._sample_w3c_payload(num_headings=20, aria_prop_len=90)
        out = JerryAgent._compact_live_tool_output("inspect_window_elements", payload, max_chars=1200)

        self.assertLessEqual(len(out), 1200)
        parsed = json.loads(out)
        bi = parsed.get("browser_info", {})
        self.assertEqual(bi.get("primary_heading"), "Index")
        self.assertEqual(bi["headings"][0]["text"], "Index")
        self.assertEqual(bi["headings"][0]["heading_level"], 1)

    def test_10_oversized_aria_properties_never_corrupts_json(self):
        """10. Huge 600-char AriaProperties on every heading never triggers mid-string JSON slicing."""
        payload = self._sample_w3c_payload(num_headings=10, aria_prop_len=600)
        out = JerryAgent._compact_live_tool_output("inspect_window_elements", payload, max_chars=1000)

        self.assertLessEqual(len(out), 1000)
        parsed = json.loads(out)
        self.assertEqual(parsed["browser_info"]["primary_heading"], "Index")
        self.assertEqual(parsed["browser_info"]["headings"][0]["text"], "Index")

    def test_11_very_small_character_budgets_always_produce_valid_json(self):
        """11. Very small budgets (450, 260, 140 chars) ALWAYS produce valid parseable JSON."""
        payload = self._sample_w3c_payload(num_headings=7, aria_prop_len=120)
        for budget in (450, 260, 140):
            out = JerryAgent._compact_live_tool_output("inspect_window_elements", payload, max_chars=budget)
            self.assertLessEqual(len(out), budget)
            parsed = json.loads(out)
            self.assertTrue(parsed.get("success"))
            if budget >= 260:
                self.assertIn("Index", json.dumps(parsed))

    def test_12_malformed_json_string_input_reports_malformed_condition(self):
        """12. Malformed JSON tool output is reported explicitly as malformed_output in valid JSON."""
        bad_raw = '{"success": true, "browser_info": {"headings": [{"text": "Broken'
        out = JerryAgent._compact_live_tool_output("inspect_window_elements", bad_raw, max_chars=400)

        self.assertLessEqual(len(out), 400)
        parsed = json.loads(out)
        self.assertTrue(parsed.get("malformed_output"))
        self.assertFalse(parsed.get("success"))
        self.assertIn("Malformed JSON", parsed.get("error", ""))

    def test_13_valid_json_string_input_is_parsed_before_compacting(self):
        """13. Valid serialized JSON string tool output is parsed and compacted structurally."""
        raw_str = json.dumps(self._sample_w3c_payload(num_headings=7, aria_prop_len=120))
        out = JerryAgent._compact_live_tool_output("inspect_window_elements", raw_str, max_chars=1100)

        self.assertLessEqual(len(out), 1100)
        parsed = json.loads(out)
        self.assertEqual(parsed["browser_info"]["primary_heading"], "Index")

    # --- Defect 3: Outer Depth Termination & Atomic Leaf Pruning (Tests 14-16) ---

    def test_14_atomic_outer_controls_pruned_without_losing_url_or_document(self):
        """14. Edit/CheckBox/Radio/Slider/ScrollBar controls are not queued in Phase 1 while preserving URL & doc."""
        addr = _uia_ctrl(
            "Address and search bar", "EditControl", 150, 60, 800, 32,
            value="https://www.w3.org/WAI/ARIA/apg/example-index/",
            children=[_uia_ctrl("Never Queued", "TextControl", 150, 60, 100, 20)],
        )
        chrome_widgets = [
            _uia_ctrl("Zoom Slider", "SliderControl", 10, 60, 50, 20),
            _uia_ctrl("Vertical Scroll", "ScrollBarControl", 1900, 100, 18, 900),
            _uia_ctrl("Sync", "CheckBoxControl", 1800, 60, 24, 24),
            _uia_ctrl("Mode", "RadioButtonControl", 1760, 60, 24, 24),
        ]
        doc = _uia_ctrl(
            "Index | APG | WAI | W3C", "DocumentControl", 0, 100, 1920, 900,
            auto_id="RootWebArea",
            children=[_uia_ctrl("Index", "TextControl", 160, 320, 400, 50, aria_role="heading", aria_properties="level=1")],
        )
        res = _run_inspect([addr] + chrome_widgets + [doc])

        self.assertEqual(res["current_url"], "https://www.w3.org/WAI/ARIA/apg/example-index/")
        self.assertEqual(res["primary_heading"], "Index")
        self.assertGreaterEqual(res["traversal_stats"]["leaf_nodes_not_queued"], 5)
        self.assertNotIn("Never Queued", str(res["elements"]))

    def test_15_deep_outer_containers_report_accurate_depth_limit_diagnostics(self):
        """15. Deep genuine outer PaneControl branches exceeding outer_max_depth record accurate diagnostics."""
        deep_leaf = _uia_ctrl("Deep Chrome Button", "ButtonControl", 10, 10, 40, 20)
        nested = _uia_ctrl("Pane D3", "PaneControl", 0, 0, 200, 40, children=[deep_leaf])
        nested = _uia_ctrl("Pane D2", "PaneControl", 0, 0, 200, 40, children=[nested])
        nested = _uia_ctrl("Pane D1", "PaneControl", 0, 0, 200, 40, children=[nested])
        doc = _uia_ctrl(
            "Active Doc", "DocumentControl", 0, 100, 1920, 900,
            auto_id="RootWebArea",
            children=[_uia_ctrl("Index", "TextControl", 160, 320, 400, 50, aria_role="heading", aria_properties="level=1")],
        )
        res = _run_inspect([nested, doc], outer_max_depth=2)

        ts = res["traversal_stats"]
        self.assertTrue(ts["outer_depth_limit_reached"])
        self.assertGreaterEqual(ts["skip_reasons"].get("outer_depth_limit", 0), 1)
        self.assertIn("outer_depth_limit_reached", ts["termination_reasons"])
        self.assertEqual(res["primary_heading"], "Index")


if __name__ == "__main__":
    unittest.main()
