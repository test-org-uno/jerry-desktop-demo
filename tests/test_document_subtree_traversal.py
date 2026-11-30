"""
Mocked regression tests for Generic UI Automation Document-Subtree Traversal
and Planner/Verifier title-independent URL verification:
1. Heading beyond the outer-window traversal budget.
2. Heading inside a discovered DocumentControl subtree.
3. Nested HeadingControl with descendant TextControl.
4. Empty document subtree.
5. No HeadingControl (links/first text never misclassified as headings).
6. Multiple headings and max_headings limit.
7. Duplicate nodes and cycles.
8. Depth and node budget exhaustion (outer, document, heading descendant).
9. Time budget exhaustion.
10. Protected HWND/PID rejection (root and nested nodes).
11. Stale or changing browser window title.
12. URL verification independent of title matching (+ Planner/Auditor prompts).

Zero live network calls, desktop actions, or config/DB mutations.
"""

import os
import sys
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import win32gui
import core.perception as perception_mod
from core.actions import actions
from core.outcome_reasoner import (
    AUDITOR_SYSTEM_PROMPT,
    PLANNER_SYSTEM_PROMPT,
    OutcomePlan,
    OutcomeReasoner,
    ToolCapabilityCatalog,
    outcome_reasoner,
)
from core.perception import perception
from core.shell import shell
from core.tools import TOOL_DEFINITIONS, tool_dispatcher
from core.verifier import verifier


def _fake_uia_ctrl(
    name,
    ctype,
    left=0,
    top=0,
    width=100,
    height=30,
    auto_id="",
    value="",
    children=None,
    hwnd=0,
    pid=0,
    runtime_id=None,
):
    ctrl = MagicMock()
    ctrl.Name = name
    ctrl.ControlTypeName = ctype
    ctrl.AutomationId = auto_id
    ctrl.NativeWindowHandle = hwnd
    ctrl.ProcessId = pid
    ctrl.IsEnabled = True
    rect = MagicMock()
    rect.left = left
    rect.top = top
    rect.width.return_value = width
    rect.height.return_value = height
    ctrl.BoundingRectangle = rect
    vp = MagicMock()
    vp.Value = value
    ctrl.GetValuePattern.return_value = vp
    ctrl.GetChildren.return_value = children or []
    if runtime_id is not None:
        ctrl.GetRuntimeId.return_value = runtime_id
    return ctrl


def _run_mock_inspect(children, win_info=None, is_forbidden_fn=None, is_pid_forbidden_fn=None, **inspect_kwargs):
    if win_info is None:
        win_info = {
            "hwnd": 328788,
            "title": "Portal - Browser",
            "process_name": "chrome.exe",
            "pid": 14144,
            "class_name": "Chrome_WidgetWin_1",
            "state": "maximized",
        }
    root = _fake_uia_ctrl(
        win_info["title"],
        "WindowControl",
        0, 0, 1920, 1080,
        children=children,
        hwnd=win_info["hwnd"],
        pid=win_info.get("pid", 0),
    )
    root.Exists.return_value = True
    forbid_hwnd = is_forbidden_fn or (lambda h: False)
    forbid_pid = is_pid_forbidden_fn or (lambda p: False)
    with patch.object(win32gui, "IsWindow", return_value=True), \
         patch("core.actions.is_forbidden_input_target", side_effect=forbid_hwnd), \
         patch("core.actions._is_pid_forbidden", side_effect=forbid_pid), \
         patch("core.actions.run_on_interactive_desktop", side_effect=RuntimeError("mocked")), \
         patch("core.perception.WindowsPerception.get_window_info", return_value=win_info), \
         patch("uiautomation.ControlFromHandle", return_value=root):
        return perception.get_ui_elements(hwnd=win_info["hwnd"], **inspect_kwargs)


def _make_plan(required_subgoals, prompt="Test task", desired="End state reached"):
    return OutcomePlan.from_dict(
        {
            "user_intent": prompt,
            "desired_end_state": desired,
            "is_conversational": False,
            "is_single_atomic": len(required_subgoals) <= 1,
            "clarification_policy": {"needs_clarification": False, "reason": "", "question": "", "options": []},
            "preconditions_and_constraints": [],
            "required_subgoals": required_subgoals,
            "overall_verification_criteria": [desired],
        },
        prompt,
        ToolCapabilityCatalog.from_definitions(TOOL_DEFINITIONS),
    )


class TestDocumentSubtreeTraversal(unittest.TestCase):
    def setUp(self):
        tool_dispatcher.reset_session_state()

    def test_01_heading_beyond_outer_window_traversal_budget(self):
        """1. Large outer browser chrome exceeding outer_max_nodes must not starve DocumentControl headings."""
        bookmarks_bar = _fake_uia_ctrl(
            "Bookmarks",
            "PaneControl",
            0, 60, 1920, 40,
            children=[
                _fake_uia_ctrl(f"Bookmark {i}", "ButtonControl", i * 10, 65, 25, 25, auto_id=f"bm_{i}")
                for i in range(120)
            ],
        )
        tab_strip = _fake_uia_ctrl(
            "Tabs",
            "TabControl",
            0, 0, 1920, 40,
            children=[_fake_uia_ctrl(f"Tab {i}", "TabItemControl", i * 100, 0, 95, 36) for i in range(40)],
        )
        # Nav list inside DocumentControl BEFORE main GroupControl
        doc_nav = _fake_uia_ctrl(
            "Site Navigation",
            "ListControl",
            0, 120, 1920, 60,
            children=[
                _fake_uia_ctrl(f"Nav Item {i}", "HyperlinkControl", i * 40, 130, 80, 30)
                for i in range(60)
            ],
        )
        main_section = _fake_uia_ctrl(
            "Main Content",
            "GroupControl",
            100, 220, 1200, 600,
            children=[
                _fake_uia_ctrl("Primary Semantic Heading", "HeadingControl", 120, 240, 500, 48),
            ],
        )
        root_doc = _fake_uia_ctrl(
            "Document Title That Differs",
            "DocumentControl",
            0, 110, 1920, 900,
            auto_id="RootWebArea",
            value="https://docs.invalid/section/",
            children=[doc_nav, main_section],
        )

        # Strict outer budget (30 nodes): outer bookmarks+tabs exceed 30, yet BFS discovers RootWebArea
        # and Phase 2 uses its dedicated doc_max_nodes budget to extract Primary Semantic Heading.
        res = _run_mock_inspect(
            [bookmarks_bar, tab_strip, root_doc],
            max_elements=20,
            outer_max_nodes=30,
            doc_max_nodes=80,
        )

        self.assertTrue(res["observation_success"])
        self.assertEqual(res["document_title"], "Document Title That Differs")
        self.assertEqual(res["primary_heading"], "Primary Semantic Heading")
        self.assertEqual(
            res["headings"],
            [{"text": "Primary Semantic Heading", "source_type": "HeadingControl", "text_source": "name"}],
        )
        self.assertEqual(res["traversal_stats"]["outer_nodes_visited"], 30)
        self.assertTrue(res["traversal_stats"]["outer_budget_exhausted"])
        self.assertGreater(res["traversal_stats"]["document_nodes_visited"], 0)
        self.assertLessEqual(res["traversal_stats"]["document_nodes_visited"], 80)
        self.assertLessEqual(len(res["elements"]), 20)
        self.assertTrue(any(e["type"] == "Heading" and e["name"] == "Primary Semantic Heading" for e in res["elements"]))

    def test_02_heading_inside_discovered_document_control_subtree(self):
        """2. Wrapper DocumentControl -> nested RootWebArea DocumentControl subtree is discovered and inspected."""
        inner_root = _fake_uia_ctrl(
            "Inner Reference Guide",
            "DocumentControl",
            0, 120, 1900, 880,
            auto_id="RootWebArea",
            value="https://example.invalid/guide/",
            children=[
                _fake_uia_ctrl("Global Nav", "ListControl", 0, 120, 1900, 50, children=[
                    _fake_uia_ctrl("Skip", "HyperlinkControl", 10, 125, 60, 24),
                    _fake_uia_ctrl("Docs", "HyperlinkControl", 80, 125, 60, 24),
                ]),
                _fake_uia_ctrl("Article Body", "GroupControl", 40, 200, 1000, 500, children=[
                    _fake_uia_ctrl("Index", "HeadingControl", 60, 220, 300, 42),
                ]),
            ],
        )
        outer_shell_doc = _fake_uia_ctrl(
            "",
            "DocumentControl",
            0, 110, 1920, 900,
            auto_id="view_1034",
            children=[inner_root],
        )
        container_pane = _fake_uia_ctrl("", "PaneControl", 0, 105, 1920, 910, children=[outer_shell_doc])

        res = _run_mock_inspect([container_pane])

        self.assertEqual(res["document_title"], "Inner Reference Guide")
        self.assertEqual(res["primary_heading"], "Index")
        self.assertEqual(res["current_url"], "https://example.invalid/guide/")
        self.assertEqual(res["traversal_stats"]["documents_discovered"], 1)
        self.assertEqual(len(res["document_subtrees"]), 1)
        self.assertEqual(res["document_subtrees"][0]["hwnd"], 328788)
        self.assertEqual(res["document_subtrees"][0]["pid"], 14144)

    def test_03_nested_heading_control_with_descendant_text_control(self):
        """3. Empty HeadingControl.Name walks bounded descendant TextControl and preserves provenance."""
        heading = _fake_uia_ctrl(
            "",
            "HeadingControl",
            80, 220, 500, 48,
            children=[
                _fake_uia_ctrl(
                    "",
                    "PaneControl",
                    80, 220, 500, 48,
                    children=[
                        _fake_uia_ctrl("Structured", "TextControl", 80, 220, 120, 48),
                        _fake_uia_ctrl("Pattern Index", "TextControl", 210, 220, 200, 48),
                    ],
                )
            ],
        )
        doc = _fake_uia_ctrl(
            "Pattern Docs",
            "DocumentControl",
            0, 100, 1920, 900,
            auto_id="RootWebArea",
            children=[heading],
        )
        res = _run_mock_inspect([doc])

        self.assertEqual(res["document_title"], "Pattern Docs")
        self.assertEqual(res["primary_heading"], "Structured Pattern Index")
        self.assertEqual(
            res["headings"],
            [{"text": "Structured Pattern Index", "source_type": "HeadingControl", "text_source": "descendant_text"}],
        )

    def test_04_empty_document_subtree(self):
        """4. Empty DocumentControl returns valid observation with empty headings and no fabrication."""
        empty_doc = _fake_uia_ctrl(
            "Blank Tab",
            "DocumentControl",
            0, 100, 1920, 900,
            auto_id="RootWebArea",
            value="about:blank",
            children=[],
        )
        res = _run_mock_inspect([empty_doc])

        self.assertTrue(res["success"])
        self.assertTrue(res["observation_success"])
        self.assertTrue(res["evidence_observed"])
        self.assertEqual(res["document_title"], "Blank Tab")
        self.assertEqual(res["headings"], [])
        self.assertIsNone(res["primary_heading"])
        self.assertIsNone(res["browser_info"]["heading"])

    def test_05_no_heading_control_never_promotes_links_or_first_text(self):
        """5. Navigation links and leading TextControls are never classified as headings without HeadingControl."""
        doc = _fake_uia_ctrl(
            "Navigation Only Page",
            "DocumentControl",
            0, 100, 1920, 900,
            auto_id="RootWebArea",
            value="https://navonly.invalid/",
            children=[
                _fake_uia_ctrl("Skip To Content", "HyperlinkControl", 20, 120, 140, 24),
                _fake_uia_ctrl("First Tagline Text", "TextControl", 20, 150, 300, 28),
                _fake_uia_ctrl("Home", "HyperlinkControl", 20, 190, 80, 24),
                _fake_uia_ctrl("Important Action", "ButtonControl", 120, 190, 140, 32),
                _fake_uia_ctrl("Body paragraph content", "TextControl", 20, 260, 500, 40),
            ],
        )
        res = _run_mock_inspect([doc])

        self.assertEqual(res["document_title"], "Navigation Only Page")
        self.assertEqual(res["headings"], [])
        self.assertIsNone(res["primary_heading"])
        self.assertIsNone(res["browser_info"]["primary_heading"])
        self.assertNotIn("First Tagline Text", str(res["headings"]))
        self.assertNotIn("Skip To Content", str(res["headings"]))

    def test_06_multiple_headings_and_max_headings_limit(self):
        """6. Multiple HeadingControls are preserved in order and bounded cleanly by max_headings."""
        doc = _fake_uia_ctrl(
            "Multi Section Doc",
            "DocumentControl",
            0, 100, 1920, 900,
            auto_id="RootWebArea",
            children=[
                _fake_uia_ctrl(f"Heading {i}", "HeadingControl", 40, 140 + i * 50, 400, 36)
                for i in range(1, 7)
            ],
        )
        res_all = _run_mock_inspect([doc], max_headings=10)
        self.assertEqual(len(res_all["headings"]), 6)
        self.assertEqual(res_all["primary_heading"], "Heading 1")
        self.assertFalse(res_all["traversal_stats"]["heading_limit_reached"])

        res_capped = _run_mock_inspect([doc], max_headings=3)
        self.assertEqual([h["text"] for h in res_capped["headings"]], ["Heading 1", "Heading 2", "Heading 3"])
        self.assertEqual(res_capped["primary_heading"], "Heading 1")
        self.assertTrue(res_capped["traversal_stats"]["heading_limit_reached"])

    def test_07_duplicate_nodes_and_cycles(self):
        """7. Duplicate Python instances, shared UIA RuntimeIds, and cycles are skipped without infinite loops."""
        shared_txt = _fake_uia_ctrl("Shared Title", "TextControl", 40, 140, 200, 30, runtime_id=(42, 9001))
        dup_empty_h = _fake_uia_ctrl("", "HeadingControl", 40, 140, 300, 40, runtime_id=(42, 9002), children=[shared_txt, shared_txt])
        h_a = _fake_uia_ctrl("Unique Section", "HeadingControl", 40, 200, 300, 40, runtime_id=(42, 1001))
        h_b = _fake_uia_ctrl("Unique Section", "HeadingControl", 40, 200, 300, 40, runtime_id=(42, 1001))
        cyclic_pane = _fake_uia_ctrl("Loop Pane", "GroupControl", 20, 120, 500, 500)
        doc = _fake_uia_ctrl(
            "Cyclic Doc",
            "DocumentControl",
            0, 100, 1920, 900,
            auto_id="RootWebArea",
            runtime_id=(42, 1000),
            children=[dup_empty_h, h_a, h_b, cyclic_pane],
        )
        # Create explicit UIA cycle back to doc and h_a
        cyclic_pane.GetChildren.return_value = [doc, h_a]

        res = _run_mock_inspect([doc])

        self.assertEqual([h["text"] for h in res["headings"]], ["Shared Title", "Unique Section"])
        self.assertGreaterEqual(res["traversal_stats"]["duplicate_nodes_skipped"], 2)

    def test_08_depth_and_node_budget_exhaustion(self):
        """8. Independent outer, document, and descendant depth/node budgets halt cleanly within bounds."""
        # Case A: Outer depth and outer node exhaustion
        deep_outer = _fake_uia_ctrl(
            "Outer L1", "PaneControl", 0, 0, 500, 500, auto_id="l1",
            children=[_fake_uia_ctrl(
                "Outer L2", "PaneControl", 0, 0, 400, 400, auto_id="l2",
                children=[_fake_uia_ctrl(
                    "Outer L3", "PaneControl", 0, 0, 300, 300, auto_id="l3",
                    children=[_fake_uia_ctrl("Deep Button", "ButtonControl", 10, 10, 80, 30)],
                )],
            )],
        )
        res_outer_depth = _run_mock_inspect([deep_outer], outer_max_depth=2)
        self.assertTrue(res_outer_depth["traversal_stats"]["outer_depth_limit_reached"])
        self.assertFalse(any(e["name"] == "Deep Button" for e in res_outer_depth["elements"]))

        # Case B: Document node budget exhaustion
        many_doc_links = [_fake_uia_ctrl(f"Link {i}", "HyperlinkControl", 10, i * 20, 100, 18) for i in range(40)]
        doc_big = _fake_uia_ctrl("Big Doc", "DocumentControl", 0, 100, 1920, 900, auto_id="RootWebArea", children=many_doc_links)
        res_doc_nodes = _run_mock_inspect([doc_big], doc_max_nodes=12)
        self.assertTrue(res_doc_nodes["traversal_stats"]["doc_budget_exhausted"])
        self.assertEqual(res_doc_nodes["traversal_stats"]["document_nodes_visited"], 12)

        # Case C: Document depth exhaustion
        deep_doc_leaf = _fake_uia_ctrl("Buried Heading", "HeadingControl", 20, 200, 300, 40)
        deep_doc = _fake_uia_ctrl(
            "Doc Depth Test", "DocumentControl", 0, 100, 1920, 900, auto_id="RootWebArea",
            children=[_fake_uia_ctrl(
                "D1", "GroupControl", 0, 100, 1000, 500, auto_id="d1",
                children=[_fake_uia_ctrl(
                    "D2", "GroupControl", 0, 100, 900, 400, auto_id="d2",
                    children=[_fake_uia_ctrl("D3", "GroupControl", 0, 100, 800, 300, auto_id="d3", children=[deep_doc_leaf])],
                )],
            )],
        )
        res_doc_depth = _run_mock_inspect([deep_doc], doc_max_depth=2)
        self.assertTrue(res_doc_depth["traversal_stats"]["doc_depth_limit_reached"])
        self.assertEqual(res_doc_depth["headings"], [])

        # Case D: Heading descendant depth exhaustion
        deep_heading = _fake_uia_ctrl(
            "", "HeadingControl", 20, 150, 400, 40,
            children=[_fake_uia_ctrl(
                "", "PaneControl", 20, 150, 400, 40,
                children=[_fake_uia_ctrl(
                    "", "PaneControl", 20, 150, 400, 40,
                    children=[_fake_uia_ctrl("Too Deep Text", "TextControl", 20, 150, 200, 30)],
                )],
            )],
        )
        doc_hdepth = _fake_uia_ctrl("HDepth Doc", "DocumentControl", 0, 100, 1920, 900, children=[deep_heading])
        res_hdepth = _run_mock_inspect([doc_hdepth], heading_descendant_max_depth=1)
        self.assertTrue(res_hdepth["traversal_stats"]["descendant_depth_limit_reached"])
        self.assertEqual(res_hdepth["headings"], [])

    def test_09_time_budget_exhaustion(self):
        """9. Per-inspection time budget stops traversal gracefully without errors."""
        doc = _fake_uia_ctrl(
            "Timed Doc",
            "DocumentControl",
            0, 100, 1920, 900,
            auto_id="RootWebArea",
            children=[
                _fake_uia_ctrl(f"Item {i}", "HyperlinkControl", 20, 120 + i * 25, 200, 20)
                for i in range(50)
            ],
        )
        ticks = iter([100.0, 100.005, 100.01, 100.02, 105.0, 105.0, 105.0])

        def _advancing_monotonic():
            return next(ticks, 105.0)

        with patch.object(perception_mod.time, "monotonic", side_effect=_advancing_monotonic):
            res = _run_mock_inspect([doc], time_budget_sec=0.5)

        self.assertTrue(res["success"])
        self.assertTrue(res["observation_success"])
        self.assertTrue(res["traversal_stats"]["time_budget_exhausted"])

    def test_10_protected_hwnd_pid_rejection(self):
        """10. Protected root HWND/PID abort cleanly; protected or foreign child controls are skipped."""
        # A: Protected root HWND
        with patch.object(win32gui, "IsWindow", return_value=True), \
             patch("core.actions.is_forbidden_input_target", return_value=True), \
             patch("core.actions._is_pid_forbidden", return_value=False), \
             patch("core.perception.WindowsPerception.get_window_info", return_value={"hwnd": 196810, "pid": 500, "title": "IDE"}):
            res_hwnd = perception.get_ui_elements(hwnd=196810)
        self.assertFalse(res_hwnd["success"])
        self.assertFalse(res_hwnd["observation_success"])
        self.assertIn("protected", res_hwnd["error"].lower())

        # B: Protected root PID even when HWND check returns False
        with patch.object(win32gui, "IsWindow", return_value=True), \
             patch("core.actions.is_forbidden_input_target", return_value=False), \
             patch("core.actions._is_pid_forbidden", side_effect=lambda pid: pid == 9001), \
             patch("core.perception.WindowsPerception.get_window_info", return_value={"hwnd": 222333, "pid": 9001, "title": "Terminal"}):
            res_pid = perception.get_ui_elements(hwnd=222333)
        self.assertFalse(res_pid["success"])
        self.assertFalse(res_pid["observation_success"])
        self.assertIn("protected", res_pid["error"].lower())

        # C: Nested protected DocumentControl & foreign-process child skipped cleanly
        secret_doc = _fake_uia_ctrl(
            "Secret Terminal Doc",
            "DocumentControl",
            0, 100, 800, 600,
            hwnd=99999,
            pid=88888,
            children=[_fake_uia_ctrl("Secret Heading", "HeadingControl", 10, 120, 300, 40)],
        )
        foreign_btn = _fake_uia_ctrl("Foreign Window Btn", "ButtonControl", 10, 50, 100, 30, hwnd=77777, pid=44444)
        safe_doc = _fake_uia_ctrl(
            "Public Doc",
            "DocumentControl",
            0, 100, 1920, 900,
            auto_id="RootWebArea",
            children=[_fake_uia_ctrl("Public Main Heading", "HeadingControl", 40, 160, 400, 40)],
        )
        res_mixed = _run_mock_inspect(
            [secret_doc, foreign_btn, safe_doc],
            is_forbidden_fn=lambda h: int(h) == 99999,
            is_pid_forbidden_fn=lambda p: int(p) == 88888,
        )
        self.assertEqual(res_mixed["primary_heading"], "Public Main Heading")
        self.assertEqual(res_mixed["document_title"], "Public Doc")
        self.assertGreaterEqual(res_mixed["traversal_stats"]["unsafe_nodes_skipped"], 2)
        self.assertNotIn("Secret", str(res_mixed))
        self.assertNotIn("Foreign Window Btn", str(res_mixed))

    def test_11_stale_or_changing_browser_window_title(self):
        """11. Stale ('Untitled - Google Chrome') or non-URL title succeeds when HWND and observed_url verify."""
        windows = [
            {"hwnd": 328788, "title": "Untitled - Google Chrome", "process_name": "chrome.exe", "pid": 14144}
        ]
        edit_ctrl = _fake_uia_ctrl(
            "Address and search bar", "EditControl", 100, 50, 800, 32,
            value="https://www.w3.org/WAI/ARIA/apg/example-index/",
        )
        doc_ctrl = _fake_uia_ctrl(
            "Index | APG | WAI | W3C", "DocumentControl", 0, 100, 1920, 900,
            auto_id="RootWebArea",
            value="https://www.w3.org/WAI/ARIA/apg/example-index/",
        )
        top_ctrl = MagicMock()
        top_ctrl.Exists.return_value = True

        with patch("core.perception.perception.list_visible_windows", return_value=windows), \
             patch("core.actions.is_forbidden_input_target", return_value=False), \
             patch.object(actions, "activate_and_focus_window", return_value={"success": True}), \
             patch.object(win32gui, "IsWindow", return_value=True), \
             patch.object(shell, "launch_app", return_value={"success": True, "pid": 4772}), \
             patch("uiautomation.ControlFromHandle", return_value=top_ctrl), \
             patch("uiautomation.WalkControl", side_effect=lambda *a, **k: [(edit_ctrl, 1), (doc_ctrl, 2)]), \
             patch("time.sleep", return_value=None), \
             tool_dispatcher.test_bypass_scope():
            res = tool_dispatcher.execute(
                "launch_application",
                {
                    "app_name": "chrome",
                    "args": "https://www.w3.org/WAI/ARIA/apg/example-index/",
                    "force_new": True,
                },
                bypass_authorization=True
            )

        self.assertTrue(res["success"])
        self.assertTrue(res["verified"])
        self.assertEqual(res["hwnd"], 328788)
        self.assertTrue(res["browser_navigation"]["url_verified"])
        self.assertEqual(res["browser_navigation"]["observed_url"], "https://www.w3.org/WAI/ARIA/apg/example-index/")
        self.assertEqual(res["browser_navigation"]["window_title"], "Untitled - Google Chrome")

        # Title changing mid-load from Untitled to unrelated non-URL page title still verifies via observed_url
        changing_polls = [
            [{"hwnd": 328788, "title": "Untitled - Google Chrome", "process_name": "chrome.exe", "pid": 14144}],
            [{"hwnd": 328788, "title": "Index | APG | WAI | W3C - Google Chrome", "process_name": "chrome.exe", "pid": 14144}],
        ]
        p_idx = {"i": 0}

        def _poll_changing(**kwargs):
            i = min(p_idx["i"], len(changing_polls) - 1)
            p_idx["i"] += 1
            return changing_polls[i]

        with patch("core.perception.perception.list_visible_windows", side_effect=_poll_changing), \
             patch("core.actions.is_forbidden_input_target", return_value=False), \
             patch.object(win32gui, "IsWindow", return_value=False), \
             patch("uiautomation.ControlFromHandle", return_value=top_ctrl), \
             patch("uiautomation.WalkControl", side_effect=lambda *a, **k: [(edit_ctrl, 1), (doc_ctrl, 2)]), \
             patch("time.sleep", return_value=None):
            nav = verifier.verify_browser_navigation(
                expected_url="https://www.w3.org/WAI/ARIA/apg/example-index/",
                browser_name="chrome",
                target_hwnd=328788,
                timeout=0.5,
            )
        self.assertTrue(nav["verified"])
        self.assertTrue(nav["url_verified"])
        self.assertEqual(nav["window_title"], "Index | APG | WAI | W3C - Google Chrome")

    def test_12_url_verification_independent_of_title_matching(self):
        """12. Window title cannot fake URL proof; observed_url + HWND satisfies navigation & audit without title match."""
        # Subtest A: Title contains 'example.com' while address bar points elsewhere -> MUST FAIL!
        fake_title_windows = [
            {"hwnd": 328788, "title": "example.com - Google Chrome", "process_name": "chrome.exe", "pid": 14144}
        ]
        wrong_edit = _fake_uia_ctrl("Address bar", "EditControl", 100, 50, 800, 32, value="https://unrelated.invalid/")
        wrong_doc = _fake_uia_ctrl("example.com", "DocumentControl", 0, 100, 1920, 900, value="https://unrelated.invalid/")
        top_ctrl = MagicMock()
        top_ctrl.Exists.return_value = True

        with patch("core.perception.perception.list_visible_windows", return_value=fake_title_windows), \
             patch("core.actions.is_forbidden_input_target", return_value=False), \
             patch.object(win32gui, "IsWindow", return_value=False), \
             patch("uiautomation.ControlFromHandle", return_value=top_ctrl), \
             patch("uiautomation.WalkControl", side_effect=lambda *a, **k: [(wrong_edit, 1), (wrong_doc, 2)]):
            nav_wrong = verifier.verify_browser_navigation(
                expected_url="https://example.com",
                browser_name="chrome",
                target_hwnd=328788,
                timeout=0.05,
            )
            launch_wrong = verifier.verify_app_launch(
                "chrome.exe",
                max_wait=0.1,
                pre_launch_hwnds={328788},
                expected_args="https://example.com",
            )

        self.assertFalse(nav_wrong["verified"])
        self.assertFalse(nav_wrong["url_verified"])
        self.assertFalse(launch_wrong["verified"])

        # Subtest B: Planner/Auditor prompts stay within budgets & abstract, and Auditor sees observed_url + hwnd
        self.assertLess(len(PLANNER_SYSTEM_PROMPT), 2200)
        self.assertLess(len(AUDITOR_SYSTEM_PROMPT), 1600)
        self.assertIn("window title", PLANNER_SYSTEM_PROMPT.lower())
        self.assertIn("observed_url", AUDITOR_SYSTEM_PROMPT.lower())

        plan = _make_plan(
            [
                {
                    "id": "launch_browser",
                    "title": "Launch browser to target URL",
                    "description": "Open target URL and verify observed URL and HWND",
                    "role": "execute",
                    "candidate_tools": ["launch_application"],
                    "success_criteria": ["Valid HWND returned", "Observed URL matches requested site"],
                    "required": True,
                }
            ],
            prompt="Open Chrome to https://docs.invalid/apg/",
            desired="Browser HWND holds the requested URL.",
        )
        from core.plan_scope_authorizer import PlanScopeAuthorizer
        launch_auth = PlanScopeAuthorizer._build_authorized_decision(
            tool_name="launch_application",
            reason="Test migration provenance",
            arguments={"app_name": "chrome.exe"},
            authority_hash=PlanScopeAuthorizer._prompt_hash("Open Chrome to https://docs.invalid/apg/"),
            authorization_source="plan_subgoal",
        ).to_dict()
        launch_res = {
            "success": True,
            "verified": True,
            "hwnd": 328788,
            "browser_navigation": {
                "verified": True,
                "url_verified": True,
                "observed_url": "docs.invalid/apg/",
                "window_title": "Untitled - Google Chrome",
                "hwnd": 328788,
            },
            "evidence": "Delegated to existing 'chrome' instance (HWND 328788); Verified browser navigation (URL: 'docs.invalid/apg/'; Window: 'Untitled - Google Chrome' (HWND 328788))",
            "verification": {"verified": True, "type": "verified_observation", "end_state_verified": True},
            "authorization": launch_auth,
        }
        recs, _inv = OutcomeReasoner.build_execution_observations(["launch_application"], [launch_res])
        self.assertEqual(recs[0]["hwnd"], 328788)
        self.assertEqual(recs[0]["observed_url"], "docs.invalid/apg/")
        self.assertTrue(recs[0]["url_verified"])
        self.assertEqual(recs[0]["window_title"], "Untitled - Google Chrome")

        ev = outcome_reasoner.audit_outcome(
            plan,
            ["launch_application"],
            [launch_res],
            llm_json_fn=lambda s, u: {
                "completion_status": "complete",
                "desired_end_state_met": True,
                "auditor_reasoning": "HWND 328788 and observed_url verified navigation despite Untitled window title.",
                "subgoal_assessments": [{"id": "launch_browser", "status": "verified", "evidence": "HWND 328788, observed_url docs.invalid/apg/"}],
                "unverified_operations": [],
                "summary_text": "Browser navigated to docs.invalid/apg/.",
            },
        )
        self.assertEqual(ev.completion_status, "complete")
        self.assertTrue(ev.desired_end_state_met)


if __name__ == "__main__":
    unittest.main(verbosity=2)
