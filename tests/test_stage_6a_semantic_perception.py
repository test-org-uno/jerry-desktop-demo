"""
Stage 6A Mocked Regression Suite — Universal UI Automation Perception
(Semantic Heading Recognition, Landmark-Prioritized Traversal & Diagnostics).

Covers all 25 required scenarios using realistic Windows UIA property semantics
validated against the installed uiautomation package:
- PropertyId.AriaRoleProperty (30101)
- PropertyId.AriaPropertiesProperty (30102)
- PropertyId.LevelProperty (30154)
- PropertyId.LandmarkTypeProperty (30157: Main=80002, Navigation=80003)
- PropertyId.LocalizedLandmarkTypeProperty (30158)
- PropertyId.LocalizedControlTypeProperty (30004)
- UIA HeadingLevel (30173: Heading1=80051..Heading9=80059, None=80050)

Zero live desktop actions, external LLM calls, or config/DB mutations.
"""

import json
import os
import sys
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import win32gui
import core.perception as perception_mod
from core.agent import JerryAgent
from core.outcome_reasoner import OutcomeReasoner
from core.perception import WindowsPerception, perception


def _uia_ctrl(
    name="",
    ctype="TextControl",
    left=0,
    top=0,
    width=120,
    height=32,
    auto_id="",
    value="",
    children=None,
    hwnd=0,
    pid=0,
    runtime_id=None,
    aria_role=None,
    aria_properties=None,
    localized_control_type=None,
    heading_level=None,
    level=None,
    landmark_type=None,
    localized_landmark_type=None,
):
    ctrl = MagicMock()
    ctrl.Name = name
    ctrl.ControlTypeName = ctype
    ctrl.AutomationId = auto_id
    ctrl.NativeWindowHandle = hwnd
    ctrl.ProcessId = pid
    ctrl.IsEnabled = True
    if aria_role is not None:
        ctrl.AriaRole = aria_role
    if aria_properties is not None:
        ctrl.AriaProperties = aria_properties
    if localized_control_type is not None:
        ctrl.LocalizedControlType = localized_control_type
    if heading_level is not None:
        ctrl.HeadingLevel = heading_level

    prop_map = {}
    if aria_role is not None:
        prop_map[30101] = aria_role
    if aria_properties is not None:
        prop_map[30102] = aria_properties
    if localized_control_type is not None:
        prop_map[30004] = localized_control_type
    if level is not None:
        prop_map[30154] = level
    if landmark_type is not None:
        prop_map[30157] = landmark_type
    if localized_landmark_type is not None:
        prop_map[30158] = localized_landmark_type
    if heading_level is not None:
        prop_map[30173] = heading_level

    def _get_prop(pid_arg):
        return prop_map.get(pid_arg, None)

    ctrl.GetPropertyValue.side_effect = _get_prop

    rect = MagicMock()
    rect.left = left
    rect.top = top
    rect.width.return_value = width
    rect.height.return_value = height
    ctrl.BoundingRectangle = rect

    vp = MagicMock()
    vp.Value = value
    ctrl.GetValuePattern.return_value = vp
    ctrl.GetChildren.return_value = children if children is not None else []
    if runtime_id is not None:
        ctrl.GetRuntimeId.return_value = runtime_id
    else:
        ctrl.GetRuntimeId.return_value = ()
    return ctrl


def _run_inspect(children, win_info=None, is_forbidden_fn=None, is_pid_forbidden_fn=None, is_same_proc_fn=None, **kwargs):
    if win_info is None:
        win_info = {
            "hwnd": 512001,
            "title": "Index | APG | WAI | W3C - Google Chrome",
            "process_name": "chrome.exe",
            "pid": 14144,
            "class_name": "Chrome_WidgetWin_1",
            "state": "maximized",
        }
    root = _uia_ctrl(
        name=win_info["title"],
        ctype="WindowControl",
        left=0,
        top=0,
        width=1920,
        height=1080,
        children=children,
        hwnd=win_info["hwnd"],
        pid=win_info.get("pid", 0),
    )
    root.Exists.return_value = True
    forbid_h = is_forbidden_fn or (lambda h: False)
    forbid_p = is_pid_forbidden_fn or (lambda p: False)
    same_p = is_same_proc_fn or (lambda h1, h2: int(h1) == int(h2))
    with patch.object(win32gui, "IsWindow", return_value=True), \
         patch("core.actions.is_forbidden_input_target", side_effect=forbid_h), \
         patch("core.actions._is_pid_forbidden", side_effect=forbid_p), \
         patch("core.actions.WindowsActions.is_same_process", side_effect=same_p), \
         patch("core.actions.run_on_interactive_desktop", side_effect=RuntimeError("mocked")), \
         patch("core.perception.WindowsPerception.get_window_info", return_value=win_info), \
         patch("uiautomation.ControlFromHandle", return_value=root):
        return perception.get_ui_elements(hwnd=win_info["hwnd"], **kwargs)


class TestStage6ASemanticPerception(unittest.TestCase):
    # --- Semantic heading recognition (Tests 1-10) ---

    def test_01_text_control_with_aria_role_heading_recognized(self):
        """1. Real Windows UIA TextControl with AriaRole='heading' is recognized without HeadingControl."""
        h1 = _uia_ctrl("Index", "TextControl", 160, 320, 400, 44, aria_role="heading", aria_properties="level=1")
        doc = _uia_ctrl("Index | APG | WAI | W3C", "DocumentControl", 0, 100, 1920, 900, auto_id="RootWebArea", value="https://www.w3.org/WAI/ARIA/apg/example-index/", children=[h1])
        res = _run_inspect([doc])

        self.assertEqual(res["primary_heading"], "Index")
        self.assertEqual(res["document_title"], "Index | APG | WAI | W3C")
        self.assertEqual(res["headings"][0]["source_type"], "TextControl")
        self.assertEqual(res["headings"][0]["semantic_source"], "aria_role")
        self.assertEqual(res["headings"][0]["aria_role"], "heading")
        self.assertEqual(res["headings"][0]["heading_level"], 1)

    def test_02_text_control_with_explicit_heading_level_recognized(self):
        """2. TextControl with UIA HeadingLevel (30173: 80051..80059) is recognized; HeadingLevel_None (80050) is rejected."""
        none_text = _uia_ctrl("Not A Heading", "TextControl", 20, 140, 200, 24, heading_level=80050)
        h2 = _uia_ctrl("Architecture Overview", "TextControl", 20, 200, 300, 36, heading_level=80052)
        doc = _uia_ctrl("Spec Doc", "DocumentControl", 0, 100, 1920, 900, auto_id="RootWebArea", children=[none_text, h2])
        res = _run_inspect([doc])

        self.assertEqual(res["primary_heading"], "Architecture Overview")
        self.assertEqual(len(res["headings"]), 1)
        self.assertEqual(res["headings"][0]["semantic_source"], "uia_heading_level")
        self.assertEqual(res["headings"][0]["heading_level"], 2)

    def test_03_explicit_aria_heading_semantics_preserved(self):
        """3. Explicit AriaRole='heading', AriaProperties 'role=heading;level=3', and corroborated LocalizedControlType preserve level/ARIA metadata."""
        c1 = _uia_ctrl("Guide", "TextControl", 10, 140, 200, 30, aria_properties="role=heading;level=3")
        c2 = _uia_ctrl("Corroborated Title", "TextControl", 10, 190, 250, 30, aria_properties="level=1", localized_control_type="heading")
        c3 = _uia_ctrl("Level Only Ignored", "TextControl", 10, 240, 200, 24, aria_properties="level=2")
        doc = _uia_ctrl("ARIA Doc", "DocumentControl", 0, 100, 1920, 900, auto_id="RootWebArea", children=[c1, c2, c3])
        res = _run_inspect([doc])

        self.assertEqual([h["text"] for h in res["headings"]], ["Guide", "Corroborated Title"])
        self.assertEqual(res["headings"][0]["semantic_source"], "aria_properties")
        self.assertEqual(res["headings"][0]["heading_level"], 3)
        self.assertEqual(res["headings"][1]["heading_level"], 1)

    def test_04_existing_heading_control_mocks_remain_compatible(self):
        """4. Legacy HeadingControl mocks stay 100% compatible with exact headings contract."""
        h = _uia_ctrl("Legacy H1", "HeadingControl", 40, 160, 400, 40)
        doc = _uia_ctrl("Legacy Doc", "DocumentControl", 0, 100, 1920, 900, auto_id="RootWebArea", children=[h])
        res = _run_inspect([doc])

        self.assertEqual(res["primary_heading"], "Legacy H1")
        self.assertEqual(res["headings"], [{"text": "Legacy H1", "source_type": "HeadingControl", "text_source": "name"}])
        self.assertEqual(res["heading_provenance"][0]["semantic_source"], "heading_control")

    def test_05_ordinary_text_control_not_classified_as_heading(self):
        """5. Ordinary TextControls (even with LevelProperty=1 from lists/trees or localized text) are NOT headings."""
        t1 = _uia_ctrl("ARIA Authoring Practices Guide", "TextControl", 20, 140, 400, 24, localized_control_type="text")
        t2 = _uia_ctrl("Tree Text Level 1", "TextControl", 20, 180, 200, 24, level=1)
        doc = _uia_ctrl("Doc", "DocumentControl", 0, 100, 1920, 900, auto_id="RootWebArea", children=[t1, t2])
        res = _run_inspect([doc])

        self.assertEqual(res["headings"], [])
        self.assertIsNone(res["primary_heading"])

    def test_06_hyperlink_control_not_classified_as_heading(self):
        """6. Navigation HyperlinkControls (even mentioning heading) are NOT classified as headings."""
        l1 = _uia_ctrl("APG Home", "HyperlinkControl", 20, 140, 120, 24, aria_role="link")
        l2 = _uia_ctrl("Heading Link", "HyperlinkControl", 20, 180, 160, 24, localized_control_type="heading link", level=1)
        doc = _uia_ctrl("Doc", "DocumentControl", 0, 100, 1920, 900, auto_id="RootWebArea", children=[l1, l2])
        res = _run_inspect([doc])

        self.assertEqual(res["headings"], [])
        self.assertIsNone(res["primary_heading"])

    def test_07_header_control_table_column_not_classified_as_heading(self):
        """7. Table/list HeaderControl and HeaderItemControl containing 'header' are NOT page headings."""
        hdr = _uia_ctrl(
            "Table Header",
            "HeaderControl",
            20, 300, 600, 30,
            localized_control_type="header",
            children=[
                _uia_ctrl("Role Header", "HeaderItemControl", 20, 300, 200, 30, localized_control_type="header item"),
            ],
        )
        doc = _uia_ctrl("Table Doc", "DocumentControl", 0, 100, 1920, 900, auto_id="RootWebArea", children=[hdr])
        res = _run_inspect([doc])

        self.assertEqual(res["headings"], [])
        self.assertIsNone(res["primary_heading"])

    def test_08_empty_semantic_heading_uses_bounded_descendant_text_control(self):
        """8. Empty semantic heading (AriaRole='heading', Name='') extracts bounded descendant TextControl text."""
        nested_h = _uia_ctrl(
            "",
            "GroupControl",
            80, 220, 500, 48,
            aria_role="heading",
            aria_properties="level=1",
            children=[
                _uia_ctrl(
                    "",
                    "PaneControl",
                    80, 220, 500, 48,
                    children=[
                        _uia_ctrl("ARIA", "TextControl", 80, 220, 100, 48),
                        _uia_ctrl("Index", "TextControl", 190, 220, 120, 48),
                    ],
                )
            ],
        )
        doc = _uia_ctrl("Doc", "DocumentControl", 0, 100, 1920, 900, auto_id="RootWebArea", children=[nested_h])
        res = _run_inspect([doc])

        self.assertEqual(res["primary_heading"], "ARIA Index")
        self.assertEqual(res["headings"][0]["text_source"], "descendant_text")
        self.assertEqual(res["headings"][0]["semantic_source"], "aria_role")
        self.assertEqual(res["headings"][0]["control_type"] if "control_type" in res["headings"][0] else res["headings"][0]["source_type"], "GroupControl")

    def test_09_property_access_exceptions_do_not_crash_traversal(self):
        """9. COM/Runtime exceptions on UIA properties do not crash classification or traversal."""
        faulty = _uia_ctrl("Bad Node", "TextControl", 20, 140, 200, 24)
        type(faulty).AriaRole = property(lambda self: (_ for _ in ()).throw(RuntimeError("COM Error")))
        type(faulty).AriaProperties = property(lambda self: (_ for _ in ()).throw(OSError("Detached")))
        faulty.GetPropertyValue.side_effect = RuntimeError("UIA failure")

        good_h = _uia_ctrl("Recovered Heading", "TextControl", 20, 200, 300, 40, aria_role="heading", heading_level=80051)
        doc = _uia_ctrl("Resilient Doc", "DocumentControl", 0, 100, 1920, 900, auto_id="RootWebArea", children=[faulty, good_h])
        res = _run_inspect([doc])

        self.assertTrue(res["observation_success"])
        self.assertEqual(res["primary_heading"], "Recovered Heading")

    def test_10_heading_provenance_is_retained(self):
        """10. Full heading provenance (semantic source, control type, ARIA role/props, level, text_source, HWND/PID) is retained."""
        h = _uia_ctrl(
            "About the Index",
            "TextControl",
            100, 260, 400, 40,
            hwnd=512001,
            pid=14144,
            aria_role="heading",
            aria_properties="level=2",
            heading_level=80052,
        )
        doc = _uia_ctrl("Index | APG", "DocumentControl", 0, 100, 1920, 900, auto_id="RootWebArea", value="https://w3.org/apg", children=[h])
        res = _run_inspect([doc])

        prov = res["heading_provenance"][0]
        self.assertEqual(prov["text"], "About the Index")
        self.assertEqual(prov["semantic_source"], "aria_role")
        self.assertEqual(prov["control_type"], "TextControl")
        self.assertEqual(prov["aria_role"], "heading")
        self.assertEqual(prov["aria_properties"], "level=2")
        self.assertEqual(prov["heading_level"], 2)
        self.assertEqual(prov["text_source"], "name")
        self.assertEqual(prov["hwnd"], 512001)
        self.assertEqual(prov["pid"], 14144)

    # --- Traversal prioritization (Tests 11-20) ---

    def test_11_active_rootwebarea_explored_before_empty_document_controls(self):
        """11. Prioritized active RootWebArea is explored BEFORE 5 empty unnamed DocumentControls consume budget."""
        empty_docs = [
            _uia_ctrl(
                "", "DocumentControl", 0, 110, 1920, 900, auto_id=f"view_{1034+i}",
                children=[_uia_ctrl(f"EmptyHost_{i}_{j}", "PaneControl", 0, 110, 100, 30, auto_id=f"ep_{j}") for j in range(30)],
            )
            for i in range(5)
        ]
        # Place empty_docs FIRST in outer window before active RootWebArea!
        active_h = _uia_ctrl("Index", "TextControl", 120, 300, 300, 44, aria_role="heading", aria_properties="level=1")
        active_doc = _uia_ctrl(
            "Index | APG | WAI | W3C", "DocumentControl", 0, 110, 1920, 900,
            auto_id="RootWebArea", value="https://www.w3.org/WAI/ARIA/apg/example-index/",
            children=[active_h],
        )

        # Even with tight doc_max_nodes=40, active RootWebArea runs first and extracts Index!
        res = _run_inspect(empty_docs + [active_doc], doc_max_nodes=40)

        self.assertEqual(res["primary_heading"], "Index")
        ts = res["traversal_stats"]
        self.assertEqual(ts["active_document"]["title"], "Index | APG | WAI | W3C")
        self.assertTrue(ts["per_document_nodes"][0]["is_root_web_area"])

    def test_12_main_landmark_explored_before_navigation_and_banner_regions(self):
        """12. Main landmark is drained BEFORE large navigation, banner, and complementary landmarks."""
        banner = _uia_ctrl(
            "Site Banner", "GroupControl", 0, 110, 1920, 80, aria_role="banner",
            children=[_uia_ctrl(f"Banner Link {i}", "HyperlinkControl", i * 20, 120, 60, 24, aria_role="link") for i in range(40)],
        )
        nav = _uia_ctrl(
            "APG Nav", "GroupControl", 0, 190, 1920, 60, landmark_type=80003,
            children=[_uia_ctrl(f"Nav Item {i}", "GroupControl", i * 20, 200, 80, 30, children=[
                _uia_ctrl(f"Nav {i}", "HyperlinkControl", i * 20, 200, 80, 30)
            ]) for i in range(40)],
        )
        toc = _uia_ctrl(
            "Page Contents", "GroupControl", 0, 260, 240, 400, aria_role="complementary",
            children=[_uia_ctrl(f"TOC Link {i}", "HyperlinkControl", 10, 280 + i * 20, 180, 20) for i in range(30)],
        )
        main = _uia_ctrl(
            "Main", "GroupControl", 260, 260, 1200, 600, aria_role="main", landmark_type=80002,
            children=[
                _uia_ctrl("", "GroupControl", 280, 280, 1000, 120, children=[
                    _uia_ctrl("Index", "TextControl", 300, 300, 300, 44, aria_role="heading", aria_properties="level=1"),
                ]),
                _uia_ctrl("Examples Table", "TableControl", 280, 420, 1000, 400, children=[
                    _uia_ctrl(f"Row {i}", "DataItemControl", 280, 440 + i * 20, 900, 20) for i in range(50)
                ]),
            ],
        )
        doc = _uia_ctrl(
            "Index | APG | WAI | W3C", "DocumentControl", 0, 110, 1920, 900,
            auto_id="RootWebArea", children=[banner, nav, toc, main],
        )

        # Under tight budget (7 nodes), main finishes extracting Index before ANY secondary landmark is popped!
        res_tight = _run_inspect([doc], doc_max_nodes=7)
        self.assertEqual(res_tight["primary_heading"], "Index")
        self.assertEqual(res_tight["traversal_stats"]["queue_pops"]["main_landmark_queue_pops"], 2)
        self.assertEqual(res_tight["traversal_stats"]["queue_pops"]["secondary_landmark_queue_pops"], 0)

        # With doc_max_nodes=25, main runs first, and the 50-row table in secondary_widget doesn't block heading discovery.
        res = _run_inspect([doc], doc_max_nodes=25)
        self.assertEqual(res["primary_heading"], "Index")
        self.assertGreaterEqual(res["traversal_stats"]["queue_pops"]["main_landmark_queue_pops"], 2)
        self.assertEqual(res["traversal_stats"]["queue_pops"]["secondary_widget_queue_pops"], 0)

    def test_13_leaf_controls_not_unnecessarily_queued(self):
        """13. Terminal leaf controls (Text, Hyperlink, Button, Image, Separator, ProgressBar) are not queued to frontier."""
        leaves = [
            _uia_ctrl("Text Leaf", "TextControl", 10, 120, 200, 20),
            _uia_ctrl("Nav Link", "HyperlinkControl", 10, 150, 120, 20, aria_role="link", children=[
                _uia_ctrl("Should Not Expand", "TextControl", 10, 150, 120, 20)
            ]),
            _uia_ctrl("Submit", "ButtonControl", 10, 180, 80, 30),
            _uia_ctrl("Logo", "ImageControl", 10, 220, 60, 60),
            _uia_ctrl("", "SeparatorControl", 10, 290, 400, 2),
            _uia_ctrl("Loading", "ProgressBarControl", 10, 300, 200, 12),
        ]
        # Unnamed container button with genuine semantic descendant SHOULD still expand!
        semantic_wrapper = _uia_ctrl(
            "", "ButtonControl", 10, 340, 300, 60,
            children=[_uia_ctrl("Wrapped Heading", "TextControl", 15, 345, 250, 30, aria_role="heading", aria_properties="level=2")],
        )
        doc = _uia_ctrl("Leaf Opt Doc", "DocumentControl", 0, 100, 1920, 900, auto_id="RootWebArea", children=leaves + [semantic_wrapper])
        res = _run_inspect([doc])

        self.assertEqual(res["primary_heading"], "Wrapped Heading")
        self.assertGreaterEqual(res["traversal_stats"]["leaf_nodes_not_queued"], 6)
        self.assertNotIn("Should Not Expand", str(res["elements"]))

    def test_14_relevant_leaf_controls_remain_in_observations(self):
        """14. Leaf optimization never drops useful Hyperlink, Button, or Text controls from elements output."""
        doc = _uia_ctrl(
            "Controls Doc", "DocumentControl", 0, 100, 1920, 900, auto_id="RootWebArea",
            children=[
                _uia_ctrl("Main Title", "TextControl", 20, 120, 300, 40, aria_role="heading", aria_properties="level=1"),
                _uia_ctrl("Learn more", "HyperlinkControl", 20, 180, 140, 24, value="https://example.invalid/more"),
                _uia_ctrl("Accept", "ButtonControl", 20, 220, 90, 32),
                _uia_ctrl("Description text", "TextControl", 20, 270, 300, 24),
            ],
        )
        res = _run_inspect([doc])
        names = {e["name"] for e in res["elements"]}
        self.assertIn("Main Title", names)
        self.assertIn("Learn more", names)
        self.assertIn("Accept", names)
        self.assertIn("Description text", names)

    def test_15_legitimate_nested_document_controls_still_discoverable(self):
        """15. Shell DocumentControl -> RootWebArea and nested iframe DocumentControls remain discoverable."""
        iframe_h = _uia_ctrl("Embedded Frame Heading", "TextControl", 60, 420, 300, 32, aria_role="heading", aria_properties="level=2")
        iframe = _uia_ctrl("Embedded Widget", "DocumentControl", 50, 400, 500, 300, children=[iframe_h])
        outer_h = _uia_ctrl("Main Document Heading", "TextControl", 40, 160, 400, 40, aria_role="heading", aria_properties="level=1")
        rwa = _uia_ctrl(
            "Outer Web Doc", "DocumentControl", 0, 100, 1920, 900,
            auto_id="RootWebArea", value="https://host.invalid/", children=[outer_h, iframe],
        )
        shell_doc = _uia_ctrl("", "DocumentControl", 0, 100, 1920, 900, auto_id="view_1034", children=[rwa])

        res = _run_inspect([shell_doc])

        self.assertEqual([h["text"] for h in res["headings"]], ["Main Document Heading", "Embedded Frame Heading"])
        self.assertGreaterEqual(res["traversal_stats"]["queue_pops"]["nested_doc_queue_pops"], 1)

    def test_16_duplicate_nodes_handled_correctly(self):
        """16. Duplicate RuntimeId controls and repeated object references are skipped cleanly."""
        h1 = _uia_ctrl("Unique Title", "TextControl", 20, 150, 300, 40, aria_role="heading", runtime_id=(42, 7001))
        h1_dup = _uia_ctrl("Unique Title", "TextControl", 20, 150, 300, 40, aria_role="heading", runtime_id=(42, 7001))
        doc = _uia_ctrl("Dup Doc", "DocumentControl", 0, 100, 1920, 900, auto_id="RootWebArea", children=[h1, h1_dup, h1])
        res = _run_inspect([doc])

        self.assertEqual(len(res["headings"]), 1)
        self.assertGreaterEqual(res["traversal_stats"]["duplicate_nodes_skipped"], 2)

    def test_17_runtime_id_less_wrapper_objects_bounded(self):
        """17. RuntimeId-less cyclic wrappers (empty RuntimeId + new object per GetChildren) terminate safely."""
        def _make_cyclic_node(depth_tag):
            n = _uia_ctrl(
                f"Wrapper Pane", "PaneControl", 0, 120, 800, 600, auto_id="wrap_node", runtime_id=(),
            )
            n.GetChildren.side_effect = lambda: [_make_cyclic_node(depth_tag + 1)]
            return n

        doc = _uia_ctrl(
            "Wrapper Loop Doc", "DocumentControl", 0, 100, 1920, 900,
            auto_id="RootWebArea", children=[_make_cyclic_node(0)],
        )
        res = _run_inspect([doc], doc_max_nodes=50, doc_max_depth=10)

        self.assertTrue(res["observation_success"])
        self.assertGreater(res["traversal_stats"]["duplicate_nodes_skipped"], 0)
        self.assertLessEqual(res["traversal_stats"]["document_nodes_visited"], 10)

    def test_18_per_document_resource_budgets_respected(self):
        """18. Multiple documents enforce per-document budgets and report accurate per_document_nodes metrics."""
        doc1 = _uia_ctrl(
            "Active Doc 1", "DocumentControl", 0, 100, 1920, 900, auto_id="RootWebArea",
            children=[_uia_ctrl(f"G1_{i}", "GroupControl", 10, i * 20, 100, 18, auto_id=f"g1_{i}") for i in range(60)],
        )
        empty_doc = _uia_ctrl(
            "", "DocumentControl", 0, 100, 1920, 900, auto_id="view_1034",
            children=[_uia_ctrl(f"E_{i}", "PaneControl", 10, i * 20, 100, 18, auto_id=f"e_{i}") for i in range(60)],
        )
        res = _run_inspect([empty_doc, doc1], doc_max_nodes=80)

        per_doc = res["traversal_stats"]["per_document_nodes"]
        self.assertEqual(per_doc[0]["title"], "Active Doc 1")
        self.assertEqual(sum(d["nodes_visited"] for d in per_doc), res["traversal_stats"]["document_nodes_visited"])
        self.assertLessEqual(res["traversal_stats"]["document_nodes_visited"], 80)

    def test_19_depth_exhaustion_reported_accurately(self):
        """19. Outer depth, document depth, max_depth_reached, and termination_reasons report accurately."""
        deep_doc = _uia_ctrl(
            "Deep Tree", "DocumentControl", 0, 100, 1920, 900, auto_id="RootWebArea",
            children=[_uia_ctrl(
                "L1", "GroupControl", 0, 100, 900, 500, auto_id="l1",
                children=[_uia_ctrl(
                    "L2", "GroupControl", 0, 100, 800, 400, auto_id="l2",
                    children=[_uia_ctrl("Hidden Heading", "TextControl", 10, 120, 300, 40, aria_role="heading")],
                )],
            )],
        )
        res = _run_inspect([deep_doc], doc_max_depth=2)
        ts = res["traversal_stats"]
        self.assertTrue(ts["doc_depth_limit_reached"])
        self.assertIn("doc_depth_limit_reached", ts["termination_reasons"])
        self.assertEqual(ts["max_depth_reached"]["document"], 2)
        self.assertEqual(res["headings"], [])

    def test_20_time_exhaustion_reported_accurately(self):
        """20. Time budget exhaustion stops gracefully and logs time_budget_exhausted in traversal_stats."""
        doc = _uia_ctrl(
            "Slow UIA Doc", "DocumentControl", 0, 100, 1920, 900, auto_id="RootWebArea",
            children=[_uia_ctrl(f"Group {i}", "GroupControl", 10, i * 20, 100, 20, auto_id=f"s_{i}") for i in range(40)],
        )
        ticks = iter([50.0, 50.01, 50.02, 55.0, 55.0])
        with patch.object(perception_mod.time, "monotonic", side_effect=lambda: next(ticks, 55.0)):
            res = _run_inspect([doc], time_budget_sec=0.5)

        ts = res["traversal_stats"]
        self.assertTrue(res["observation_success"])
        self.assertTrue(ts["time_budget_exhausted"])
        self.assertIn("time_budget_exhausted", ts["termination_reasons"])

    # --- Safety and compatibility (Tests 21-25) ---

    def test_21_protected_hwnds_remain_excluded(self):
        """21. Protected top-level HWND aborts cleanly; nested protected HWND is skipped with skip_reasons."""
        prot_doc = _uia_ctrl(
            "IDE View", "DocumentControl", 0, 100, 800, 600, hwnd=99999,
            children=[_uia_ctrl("Secret Heading", "TextControl", 10, 120, 200, 30, aria_role="heading")],
        )
        safe_doc = _uia_ctrl(
            "Public View", "DocumentControl", 0, 100, 1920, 900, auto_id="RootWebArea",
            children=[_uia_ctrl("Public Heading", "TextControl", 20, 150, 200, 30, aria_role="heading")],
        )
        res = _run_inspect([prot_doc, safe_doc], is_forbidden_fn=lambda h: int(h) == 99999)
        self.assertEqual(res["primary_heading"], "Public Heading")
        self.assertNotIn("Secret Heading", str(res))
        self.assertGreaterEqual(res["traversal_stats"]["skip_reasons"].get("protected_target", 0), 1)

    def test_22_foreign_or_protected_pids_remain_excluded(self):
        """22. Protected root/child PIDs and foreign-process HWNDs are strictly excluded."""
        foreign = _uia_ctrl("Foreign App", "DocumentControl", 0, 100, 500, 500, hwnd=88888, pid=55555)
        prot_pid_ctrl = _uia_ctrl("Terminal Panel", "GroupControl", 0, 100, 500, 500, pid=9009)
        safe_doc = _uia_ctrl(
            "Safe View", "DocumentControl", 0, 100, 1920, 900, auto_id="RootWebArea",
            children=[_uia_ctrl("Safe H1", "TextControl", 20, 150, 200, 30, aria_role="heading")],
        )
        res = _run_inspect([foreign, prot_pid_ctrl, safe_doc], is_pid_forbidden_fn=lambda p: int(p) == 9009)
        self.assertEqual(res["primary_heading"], "Safe H1")
        self.assertNotIn("Foreign App", str(res))
        self.assertNotIn("Terminal Panel", str(res))
        self.assertGreaterEqual(res["traversal_stats"]["unsafe_nodes_skipped"], 2)

    def test_23_existing_output_limits_remain_intact(self):
        """23. Output elements count stays bounded by effective_max_elements (<=40) while preserving headings."""
        buttons = [_uia_ctrl(f"Btn {i}", "ButtonControl", i * 20, 120, 40, 25) for i in range(60)]
        h = _uia_ctrl("Important H1", "TextControl", 20, 200, 300, 40, aria_role="heading", aria_properties="level=1")
        doc = _uia_ctrl("Doc", "DocumentControl", 0, 100, 1920, 900, auto_id="RootWebArea", children=buttons + [h])
        res = _run_inspect([doc], max_elements=100)

        self.assertLessEqual(len(res["elements"]), 40)
        self.assertEqual(res["primary_heading"], "Important H1")
        self.assertTrue(any(e["type"] == "Heading" and e["name"] == "Important H1" for e in res["elements"]))

    def test_24_existing_observation_metadata_preserved(self):
        """24. Observation status flags, browser_info, and compact diagnostics survive compaction and observation building."""
        h = _uia_ctrl("Index", "TextControl", 120, 260, 300, 44, aria_role="heading", aria_properties="level=1")
        doc = _uia_ctrl("Index | APG | WAI | W3C", "DocumentControl", 0, 110, 1920, 900, auto_id="RootWebArea", value="https://w3.org/apg", children=[h])
        res = _run_inspect([doc])

        self.assertTrue(res["observation_success"])
        self.assertTrue(res["evidence_observed"])
        self.assertIs(res["verification"]["end_state_verified"], False)
        self.assertEqual(res["browser_info"]["primary_heading"], "Index")

        compacted = json.loads(JerryAgent._compact_live_tool_output("inspect_window_elements", res, max_chars=1200))
        self.assertEqual(compacted["primary_heading"], "Index")

        recs, inv = OutcomeReasoner.build_execution_observations(["inspect_window_elements"], [res])
        self.assertFalse(inv["any_failed_tool"])
        self.assertEqual(recs[0]["primary_heading"], "Index")
        self.assertIn("traversal_summary", recs[0])
        self.assertIn("heading_provenance", recs[0])

    def test_25_existing_heading_document_title_separation_intact(self):
        """25. W3C-shaped tree keeps DocumentControl.Name ('Index | APG | WAI | W3C') distinct from h1 ('Index')."""
        banner = _uia_ctrl(
            "", "GroupControl", 0, 110, 1920, 80, aria_role="banner",
            children=[
                _uia_ctrl("Skip To Content", "ButtonControl", 10, 110, 120, 30),
                _uia_ctrl("ARIA Authoring Practices Guide (APG)", "HyperlinkControl", 150, 120, 300, 28, aria_role="link"),
            ],
        )
        main = _uia_ctrl(
            "", "GroupControl", 100, 240, 1200, 600, aria_role="main", landmark_type=80002,
            children=[
                _uia_ctrl("Index", "TextControl", 120, 260, 200, 44, aria_role="heading", aria_properties="level=1"),
                _uia_ctrl("About the Index", "TextControl", 120, 320, 300, 36, aria_role="heading", aria_properties="level=2"),
            ],
        )
        rwa = _uia_ctrl("Index | APG | WAI | W3C", "DocumentControl", 0, 110, 1920, 900, auto_id="RootWebArea", value="https://www.w3.org/WAI/ARIA/apg/example-index/", children=[banner, main])
        res = _run_inspect([rwa])

        self.assertEqual(res["document_title"], "Index | APG | WAI | W3C")
        self.assertEqual(res["primary_heading"], "Index")
        self.assertEqual([h["text"] for h in res["headings"]], ["Index", "About the Index"])
        self.assertNotIn("Skip To Content", str(res["headings"]))
        self.assertNotIn("ARIA Authoring Practices Guide", str(res["headings"]))


if __name__ == "__main__":
    unittest.main(verbosity=2)
