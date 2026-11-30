"""
Mocked regression tests for session d9ecbb80 improvements:
- Stage A: Planner capability clarity & minimal optional focus steps (preserving genuine focus).
- Stage B: Generic UIA HeadingControl extraction (distinct from DocumentControl.Name / document_title,
  with descendant TextControl fallback and toolbar starvation prevention).
- Stage C: Evidence survival through WindowsPerception -> inspect_window_elements ->
  _compact_live_tool_output -> build_execution_observations -> Auditor input & invariants.

Zero live network calls, desktop actions, or config/DB mutations.
"""

import json
import os
import sys
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import win32gui
from core.agent import JerryAgent
from core.outcome_reasoner import (
    AUDITOR_SYSTEM_PROMPT,
    PLANNER_SYSTEM_PROMPT,
    OutcomePlan,
    OutcomeReasoner,
    ToolCapabilityCatalog,
    outcome_reasoner,
)
from core.perception import perception
from core.tools import TOOL_DEFINITIONS, tool_dispatcher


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
    return ctrl


def _run_mock_inspect(children, win_info=None, max_elements=35):
    if win_info is None:
        win_info = {
            "hwnd": 456789,
            "title": "Portal Docs - Browser",
            "process_name": "chrome.exe",
            "pid": 14144,
            "class_name": "Chrome_WidgetWin_1",
            "state": "normal",
        }
    root = _fake_uia_ctrl(win_info["title"], "WindowControl", 0, 0, 1920, 1080, children=children)
    root.Exists.return_value = True
    with patch.object(win32gui, "IsWindow", return_value=True), \
         patch("core.actions.is_forbidden_input_target", return_value=False), \
         patch("core.actions._is_pid_forbidden", return_value=False), \
         patch("core.actions.run_on_interactive_desktop", side_effect=RuntimeError("mocked")), \
         patch("core.perception.WindowsPerception.get_window_info", return_value=win_info), \
         patch("uiautomation.ControlFromHandle", return_value=root), \
         tool_dispatcher.test_bypass_scope():
        return tool_dispatcher.execute("inspect_window_elements", {"hwnd": win_info["hwnd"], "max_elements": max_elements}, bypass_authorization=True)


def _make_plan(required_subgoals, prompt="Test", desired="Test end state"):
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


class TestHeadingExtractionAndPlannerClarity(unittest.TestCase):
    def setUp(self):
        tool_dispatcher.reset_session_state()

    def test_01_document_title_differs_from_h1_heading(self):
        """1. When DocumentControl.Name differs from HeadingControl, both are preserved distinctly."""
        doc = _fake_uia_ctrl(
            "Company Home - Acme Portal",
            "DocumentControl",
            0, 100, 1920, 900,
            auto_id="RootWebArea",
            value="https://portal.invalid/docs",
            children=[
                _fake_uia_ctrl("Welcome to Developer Docs", "HeadingControl", 100, 180, 600, 48),
                _fake_uia_ctrl("Intro paragraph text.", "TextControl", 100, 240, 600, 30),
            ],
        )
        res = _run_mock_inspect([doc])

        self.assertTrue(res["observation_success"])
        self.assertEqual(res["document_title"], "Company Home - Acme Portal")
        self.assertEqual(res["primary_heading"], "Welcome to Developer Docs")
        self.assertEqual(
            res["headings"],
            [{"text": "Welcome to Developer Docs", "source_type": "HeadingControl", "text_source": "name"}],
        )
        self.assertEqual(res["browser_info"]["document_title"], "Company Home - Acme Portal")
        self.assertEqual(res["browser_info"]["primary_heading"], "Welcome to Developer Docs")
        self.assertEqual(res["browser_info"]["heading"], "Welcome to Developer Docs")
        self.assertEqual(res["browser_info"]["current_url"], "https://portal.invalid/docs")
        self.assertEqual(res["window"]["hwnd"], 456789)

    def test_02_document_title_not_reported_as_heading(self):
        """2. DocumentControl.Name must NEVER populate headings, primary_heading, or browser_info.heading."""
        doc = _fake_uia_ctrl(
            "Some Page Title",
            "DocumentControl",
            0, 100, 1920, 900,
            auto_id="RootWebArea",
            value="https://site.invalid/",
            children=[
                _fake_uia_ctrl("Regular paragraph text only.", "TextControl", 100, 240, 600, 30),
            ],
        )
        res = _run_mock_inspect([doc])

        self.assertEqual(res["document_title"], "Some Page Title")
        self.assertEqual(res["headings"], [])
        self.assertIsNone(res["primary_heading"])
        self.assertIsNone(res["browser_info"]["primary_heading"])
        self.assertIsNone(res["browser_info"]["heading"])
        self.assertIn("DocumentTitle: 'Some Page Title'", res["evidence"])
        self.assertNotIn("Heading:", res["evidence"])

        # Auditor/invariants must NOT let document_title alone satisfy a requested main-heading subgoal
        plan = _make_plan(
            [{
                "id": "read_heading",
                "title": "Read main page heading",
                "description": "Extract H1 heading text",
                "role": "inspect",
                "candidate_tools": ["inspect_window_elements"],
                "success_criteria": ["Actual main heading observed"],
                "required": True,
            }]
        )
        lying_auditor = lambda s, u: {
            "completion_status": "complete",
            "desired_end_state_met": True,
            "auditor_reasoning": "Claimed document_title is the heading.",
            "subgoal_assessments": [{"id": "read_heading", "status": "verified", "evidence": "Some Page Title"}],
            "unverified_operations": [],
            "summary_text": "Heading is Some Page Title.",
        }
        ev = outcome_reasoner.audit_outcome(plan, ["inspect_window_elements"], [res], llm_json_fn=lying_auditor)
        self.assertNotEqual(ev.completion_status, "complete")
        self.assertFalse(ev.desired_end_state_met)
        self.assertEqual(len(ev.completed_subgoals), 0)

    def test_03_heading_control_name_correctly_extracted(self):
        """3. HeadingControl.Name is extracted cleanly in generic (even non-browser) windows."""
        non_browser_win = {
            "hwnd": 777111,
            "title": "Document Viewer",
            "process_name": "viewer.exe",
            "pid": 8888,
            "class_name": "DocWin",
            "state": "normal",
        }
        doc = _fake_uia_ctrl(
            "Quarterly Summary Doc",
            "DocumentControl",
            0, 50, 1200, 800,
            children=[
                _fake_uia_ctrl("Release Notes 2.0", "HeadingControl", 40, 80, 400, 40),
                _fake_uia_ctrl("Overview Section", "HeadingControl", 40, 200, 400, 32),
            ],
        )
        res = _run_mock_inspect([doc], win_info=non_browser_win)

        self.assertEqual(res["document_title"], "Quarterly Summary Doc")
        self.assertEqual(res["primary_heading"], "Release Notes 2.0")
        self.assertEqual([h["text"] for h in res["headings"]], ["Release Notes 2.0", "Overview Section"])
        self.assertEqual(res["headings"][0]["source_type"], "HeadingControl")
        self.assertEqual(res["headings"][0]["text_source"], "name")

    def test_04_heading_control_empty_name_uses_descendant_text_control(self):
        """4. HeadingControl with empty Name inspects descendant TextControl and preserves source_type."""
        heading_inner = _fake_uia_ctrl(
            "",
            "HeadingControl",
            100, 180, 500, 48,
            children=[
                _fake_uia_ctrl(
                    "",
                    "PaneControl",
                    100, 180, 500, 48,
                    children=[
                        _fake_uia_ctrl("Nested Section Title", "TextControl", 100, 180, 500, 48),
                    ],
                )
            ],
        )
        doc = _fake_uia_ctrl(
            "Outer Tab Title",
            "DocumentControl",
            0, 100, 1920, 900,
            auto_id="RootWebArea",
            value="https://nested.invalid/",
            children=[heading_inner],
        )
        res = _run_mock_inspect([doc])

        self.assertEqual(res["document_title"], "Outer Tab Title")
        self.assertEqual(res["primary_heading"], "Nested Section Title")
        self.assertEqual(
            res["headings"],
            [{"text": "Nested Section Title", "source_type": "HeadingControl", "text_source": "descendant_text"}],
        )
        heading_els = [e for e in res["elements"] if e["type"] == "Heading"]
        self.assertEqual(len(heading_els), 1)
        self.assertEqual(heading_els[0]["name"], "Nested Section Title")
        self.assertEqual(heading_els[0]["source_type"], "HeadingControl")
        self.assertEqual(heading_els[0]["text_source"], "descendant_text")
        # Child TextControl should not create a duplicate heading entry
        self.assertEqual(len(res["headings"]), 1)

    def test_05_no_heading_control_means_no_fabricated_primary_heading(self):
        """5. Without HeadingControl, unrelated TextControl / TabItem / window title are NOT fabricated into headings."""
        controls = [
            _fake_uia_ctrl("Tab Title Here", "TabItemControl", 10, 0, 120, 32),
            _fake_uia_ctrl("Short unrelated text", "TextControl", 20, 300, 200, 24),
            _fake_uia_ctrl("Footer notice", "TextControl", 20, 900, 200, 24),
        ]
        res = _run_mock_inspect(controls)

        self.assertEqual(res["headings"], [])
        self.assertIsNone(res["primary_heading"])
        self.assertEqual(res["document_title"], "")
        self.assertIsNone(res["browser_info"]["primary_heading"])
        self.assertIsNone(res["browser_info"]["heading"])

    def test_06_toolbar_elements_do_not_starve_heading_extraction(self):
        """6. Many outer toolbar buttons must not prevent extracting headings inside the document subtree."""
        toolbar_buttons = [
            _fake_uia_ctrl(f"Bookmark {i}", "ButtonControl", i * 35, 108, 32, 32, auto_id=f"bm_{i}")
            for i in range(45)
        ]
        doc = _fake_uia_ctrl(
            "Deep Document Title",
            "DocumentControl",
            0, 150, 1920, 870,
            auto_id="RootWebArea",
            value="https://deep.invalid/page",
            children=[
                _fake_uia_ctrl("Deep Document Heading", "HeadingControl", 200, 220, 600, 50),
                _fake_uia_ctrl("Body paragraph.", "TextControl", 200, 290, 600, 40),
            ],
        )
        res = _run_mock_inspect(toolbar_buttons + [doc], max_elements=35)

        self.assertLessEqual(len(res["elements"]), 35)
        self.assertEqual(res["document_title"], "Deep Document Title")
        self.assertEqual(res["primary_heading"], "Deep Document Heading")
        self.assertEqual(res["headings"][0]["source_type"], "HeadingControl")
        self.assertTrue(any(e["type"] == "Heading" and e["name"] == "Deep Document Heading" for e in res["elements"]))

    def test_07_heading_evidence_survives_compaction_and_reaches_auditor(self):
        """7. Structured heading evidence survives _compact_live_tool_output -> build_execution_observations -> Auditor."""
        toolbar_buttons = [
            _fake_uia_ctrl(f"Toolbar Item {i}", "ButtonControl", i * 30, 108, 28, 28)
            for i in range(38)
        ]
        doc = _fake_uia_ctrl(
            "Doc Title Alpha",
            "DocumentControl",
            0, 150, 1920, 870,
            auto_id="RootWebArea",
            value="https://alpha.invalid/",
            children=[_fake_uia_ctrl("Actual Heading Alpha", "HeadingControl", 200, 220, 600, 50)],
        )
        res = _run_mock_inspect(toolbar_buttons + [doc], max_elements=40)

        # Normal live compaction (1200 chars) preserves headings, primary_heading, document_title
        compacted_str = JerryAgent._compact_live_tool_output("inspect_window_elements", res, max_chars=1200)
        self.assertLessEqual(len(compacted_str), 1200)
        compacted = json.loads(compacted_str)
        self.assertEqual(compacted.get("primary_heading") or compacted["browser_info"]["primary_heading"], "Actual Heading Alpha")
        self.assertEqual(compacted.get("document_title") or compacted["browser_info"]["document_title"], "Doc Title Alpha")
        self.assertEqual(compacted["browser_info"]["primary_heading"], "Actual Heading Alpha")

        # Extreme fallback compaction (560 chars) ALSO retains heading evidence and authorization
        extreme_str = JerryAgent._compact_live_tool_output("inspect_window_elements", res, max_chars=560)
        extreme = json.loads(extreme_str)
        self.assertEqual(
            extreme.get("primary_heading") or extreme.get("browser_info", {}).get("primary_heading"),
            "Actual Heading Alpha",
        )
        self.assertTrue(extreme["authorization"]["authorized"])

        from core.plan_scope_authorizer import PlanScopeAuthorizer
        res["authorization"] = PlanScopeAuthorizer._build_authorized_decision(
            tool_name="inspect_window_elements",
            reason="Test provenance fixture",
            arguments={},
            authority_hash=PlanScopeAuthorizer._prompt_hash("Test"),
            authorization_source="plan_subgoal",
        ).to_dict()

        # build_execution_observations & _build_auditor_input preserve structured heading evidence
        records, inv = OutcomeReasoner.build_execution_observations(["inspect_window_elements"], [res])
        self.assertFalse(records[0]["failed"])
        self.assertFalse(inv["any_failed_tool"])
        self.assertEqual(records[0]["document_title"], "Doc Title Alpha")
        self.assertEqual(records[0]["primary_heading"], "Actual Heading Alpha")
        self.assertEqual(records[0]["headings"][0]["source_type"], "HeadingControl")

        plan = _make_plan(
            [{
                "id": "read_h1",
                "title": "Read page heading",
                "description": "Capture main heading",
                "role": "inspect",
                "candidate_tools": ["inspect_window_elements"],
                "success_criteria": ["Heading Actual Heading Alpha observed"],
                "required": True,
            }]
        )
        auditor_input = OutcomeReasoner._build_auditor_input(plan, records, inv, "The heading is Actual Heading Alpha.")
        self.assertIn("Actual Heading Alpha", auditor_input)
        self.assertIn("Doc Title Alpha", auditor_input)
        self.assertIn("HeadingControl", auditor_input)

        captured_prompts = []

        def _auditor_fn(sys_p, user_p):
            captured_prompts.append((sys_p, user_p))
            return {
                "completion_status": "complete",
                "desired_end_state_met": True,
                "auditor_reasoning": "HeadingControl text Actual Heading Alpha observed distinctly from document_title.",
                "subgoal_assessments": [{"id": "read_h1", "status": "verified", "evidence": "HeadingControl: Actual Heading Alpha"}],
                "unverified_operations": [],
                "summary_text": "Heading says: Actual Heading Alpha",
            }

        ev = outcome_reasoner.audit_outcome(plan, ["inspect_window_elements"], [res], llm_json_fn=_auditor_fn)
        self.assertEqual(ev.completion_status, "complete")
        self.assertTrue(ev.desired_end_state_met)
        self.assertIn("document_title", captured_prompts[0][0])

    def test_08_launch_hwnd_usable_directly_without_unnecessary_focus_subgoal(self):
        """8. Planner prompts & TOOL_DEFINITIONS clarify direct HWND inspection; launch + inspect completes cleanly."""
        tools_by_name = {t["function"]["name"]: t["function"]["description"] for t in TOOL_DEFINITIONS}
        self.assertIn("HWND", tools_by_name["launch_application"])
        self.assertIn("switch_to_window", tools_by_name["inspect_window_elements"])
        self.assertIn("unfocused", tools_by_name["switch_to_window"].lower())
        self.assertIn("switch_to_window", PLANNER_SYSTEM_PROMPT)
        self.assertIn("required=false", PLANNER_SYSTEM_PROMPT)

        # Prompt budgets remain within Stage 2 limits
        cat_text = ToolCapabilityCatalog.from_definitions(TOOL_DEFINITIONS).render_for_prompt()
        self.assertLess(len(cat_text), 2200)
        self.assertLess(len(PLANNER_SYSTEM_PROMPT), 2200)
        self.assertLess(len(AUDITOR_SYSTEM_PROMPT), 1600)

        # Minimal 2-subgoal plan (plus optional focus required=False) completes with launch + inspect
        plan = _make_plan(
            [
                {
                    "id": "open_app",
                    "title": "Launch app to target",
                    "description": "Launch app and obtain HWND",
                    "role": "execute",
                    "candidate_tools": ["launch_application"],
                    "success_criteria": ["Window active"],
                    "required": True,
                },
                {
                    "id": "optional_focus",
                    "title": "Focus if backgrounded",
                    "description": "Focus only if needed",
                    "role": "execute",
                    "candidate_tools": ["switch_to_window"],
                    "success_criteria": ["Focused if needed"],
                    "required": False,
                },
                {
                    "id": "read_heading",
                    "title": "Read page heading",
                    "description": "Inspect HWND directly",
                    "role": "inspect",
                    "candidate_tools": ["inspect_window_elements"],
                    "success_criteria": ["Heading observed"],
                    "required": True,
                },
            ]
        )
        from core.plan_scope_authorizer import PlanScopeAuthorizer
        _mk_h_auth = lambda t, p="Test": PlanScopeAuthorizer._build_authorized_decision(
            tool_name=t, reason="Test provenance fixture", arguments={}, authority_hash=PlanScopeAuthorizer._prompt_hash(p), authorization_source="plan_subgoal"
        ).to_dict()
        launch_res = {
            "success": True,
            "verified": True,
            "hwnd": 456789,
            "evidence": "Delegated to existing instance (HWND 456789)",
            "verification": {"verified": True, "type": "verified_observation", "end_state_verified": True},
            "authorization": _mk_h_auth("launch_application"),
        }
        inspect_res = _run_mock_inspect([
            _fake_uia_ctrl(
                "Doc Title",
                "DocumentControl",
                0, 100, 1920, 900,
                children=[_fake_uia_ctrl("Main Page Heading", "HeadingControl", 100, 180, 500, 48)],
            )
        ])
        inspect_res["authorization"] = _mk_h_auth("inspect_window_elements")
        ev = outcome_reasoner.audit_outcome(
            plan,
            ["launch_application", "inspect_window_elements"],
            [launch_res, inspect_res],
            llm_json_fn=lambda s, u: {
                "completion_status": "complete",
                "desired_end_state_met": True,
                "auditor_reasoning": "Required launch and heading inspection succeeded.",
                "subgoal_assessments": [
                    {"id": "open_app", "status": "verified", "evidence": "HWND 456789"},
                    {"id": "optional_focus", "status": "pending", "evidence": "Optional; HWND inspected directly"},
                    {"id": "read_heading", "status": "verified", "evidence": "Main Page Heading"},
                ],
                "unverified_operations": [],
                "summary_text": "Heading is Main Page Heading.",
            },
        )
        self.assertEqual(ev.completion_status, "complete")
        self.assertTrue(ev.desired_end_state_met)

    def test_09_genuine_focus_requirement_remains_required(self):
        """9. When focus IS a required subgoal and never executed, pipeline must NOT claim complete."""
        plan = _make_plan(
            [
                {
                    "id": "open_app",
                    "title": "Open app",
                    "description": "Launch app",
                    "role": "execute",
                    "candidate_tools": ["launch_application"],
                    "success_criteria": ["App launched"],
                    "required": True,
                },
                {
                    "id": "focus_window",
                    "title": "Bring window to foreground",
                    "description": "Explicitly focus window",
                    "role": "execute",
                    "candidate_tools": ["switch_to_window"],
                    "success_criteria": ["Window focused"],
                    "required": True,
                },
            ],
            prompt="Open Notepad and bring it to focus.",
            desired="Notepad open and focused.",
        )
        from core.plan_scope_authorizer import PlanScopeAuthorizer
        launch_res = {
            "success": True,
            "verified": True,
            "hwnd": 111222,
            "evidence": "Launched notepad.exe (HWND 111222)",
            "verification": {"verified": True, "type": "verified_observation", "end_state_verified": True},
            "authorization": PlanScopeAuthorizer._build_authorized_decision(
                tool_name="launch_application",
                reason="Test provenance fixture",
                arguments={},
                authority_hash=PlanScopeAuthorizer._prompt_hash("Open Notepad and bring it to focus."),
                authorization_source="plan_subgoal",
            ).to_dict(),
        }
        # Even if Auditor lies and claims focus_window verified + complete, invariant blocks complete
        lying = lambda s, u: {
            "completion_status": "complete",
            "desired_end_state_met": True,
            "auditor_reasoning": "Assumed launch focused it.",
            "subgoal_assessments": [
                {"id": "open_app", "status": "verified", "evidence": "HWND 111222"},
                {"id": "focus_window", "status": "verified", "evidence": "Assumed"},
            ],
            "unverified_operations": [],
            "summary_text": "Done!",
        }
        ev = outcome_reasoner.audit_outcome(plan, ["launch_application"], [launch_res], llm_json_fn=lying)
        self.assertNotEqual(ev.completion_status, "complete")
        self.assertEqual(ev.completion_status, "partial")
        self.assertFalse(ev.desired_end_state_met)
        self.assertEqual([r["id"] for r in ev.remaining_subgoals], ["focus_window"])

    def test_10_safety_and_descendant_hwnd_protections_remain_intact(self):
        """10. Protected child HWND inside empty HeadingControl is skipped cleanly; safety boundaries intact."""
        protected_text = _fake_uia_ctrl("Secret IDE Text", "TextControl", 10, 10, 200, 30, hwnd=99999)
        safe_text = _fake_uia_ctrl("Public Heading Text", "TextControl", 10, 50, 200, 30, hwnd=0)
        heading = _fake_uia_ctrl("", "HeadingControl", 10, 10, 400, 80, children=[protected_text, safe_text])
        doc = _fake_uia_ctrl("Safe Doc", "DocumentControl", 0, 100, 1920, 900, children=[heading])

        win_info = {
            "hwnd": 456789,
            "title": "Viewer",
            "process_name": "viewer.exe",
            "pid": 14144,
            "class_name": "ViewerWin",
            "state": "normal",
        }
        root = _fake_uia_ctrl("Viewer", "WindowControl", 0, 0, 1920, 1080, children=[doc])
        root.Exists.return_value = True

        def _is_forbidden(h):
            return int(h) == 99999

        with patch.object(win32gui, "IsWindow", return_value=True), \
             patch("core.actions.is_forbidden_input_target", side_effect=_is_forbidden), \
             patch("core.actions._is_pid_forbidden", return_value=False), \
             patch("core.actions.run_on_interactive_desktop", side_effect=RuntimeError("mocked")), \
             patch("core.perception.WindowsPerception.get_window_info", return_value=win_info), \
             patch("uiautomation.ControlFromHandle", return_value=root), \
             tool_dispatcher.test_bypass_scope():
            res = tool_dispatcher.execute("inspect_window_elements", {"hwnd": 456789}, bypass_authorization=True)

        self.assertEqual(res["primary_heading"], "Public Heading Text")
        self.assertNotIn("Secret IDE Text", str(res))


if __name__ == "__main__":
    unittest.main(verbosity=2)
