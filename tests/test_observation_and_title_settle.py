"""
Mocked regression tests for:
1. Uniform read-only observation results (inspect_window_elements & get_screen_state)
   distinguishing observation_success, evidence_observed, and end_state_verified.
2. Generic window title settle/refresh and RootWebArea Document evidence without
   assuming URL match proves a heading match or breaking safety invariants.

Zero live network calls, desktop actions, or config/DB mutations.
"""

import os
import sys
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import win32gui
from core.outcome_reasoner import (
    OutcomePlan,
    OutcomeReasoner,
    ToolCapabilityCatalog,
    outcome_reasoner,
)
from core.perception import perception
from core.tools import TOOL_DEFINITIONS, tool_dispatcher
from core.verifier import _refresh_window_title_for_hwnd, verifier


def _fake_uia_ctrl(name, ctype, left, top, width, height, auto_id="", value="", children=None):
    ctrl = MagicMock()
    ctrl.Name = name
    ctrl.ControlTypeName = ctype
    ctrl.AutomationId = auto_id
    ctrl.NativeWindowHandle = 0
    ctrl.ProcessId = 0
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


def _make_plan(required_subgoals, prompt="Test task", user_intent="Test intent", desired_end_state="Test end state"):
    return OutcomePlan.from_dict(
        {
            "user_intent": user_intent,
            "desired_end_state": desired_end_state,
            "is_conversational": False,
            "is_single_atomic": len(required_subgoals) <= 1,
            "clarification_policy": {"needs_clarification": False, "reason": "", "question": "", "options": []},
            "preconditions_and_constraints": [],
            "required_subgoals": required_subgoals,
            "overall_verification_criteria": [desired_end_state],
        },
        prompt,
        ToolCapabilityCatalog.from_definitions(TOOL_DEFINITIONS),
    )


class TestObservationAndTitleSettle(unittest.TestCase):
    def setUp(self):
        tool_dispatcher.reset_session_state()

    def test_A_successful_inspect_window_elements_not_classified_as_failed(self):
        """A. Successful inspect_window_elements returns observation metadata and is not marked failed."""
        fake_win_info = {
            "hwnd": 328788,
            "title": "Example Domain - Google Chrome",
            "process_name": "chrome.exe",
            "pid": 14144,
            "class_name": "Chrome_WidgetWin_1",
            "state": "maximized",
        }
        children = [
            _fake_uia_ctrl("Address and search bar", "EditControl", 198, 64, 1495, 31, auto_id="view_1012", value="example.com"),
            _fake_uia_ctrl("Example Domain", "DocumentControl", 0, 109, 1920, 912, auto_id="RootWebArea", value="https://example.com/"),
            _fake_uia_ctrl("Example Domain", "HeadingControl", 692, 200, 500, 48),
        ]
        root_ctrl = _fake_uia_ctrl("Example Domain - Google Chrome", "WindowControl", 0, 0, 1920, 1080, children=children)
        root_ctrl.Exists.return_value = True

        with patch.object(win32gui, "IsWindow", return_value=True), \
             patch("core.actions.is_forbidden_input_target", return_value=False), \
             patch("core.actions._is_pid_forbidden", return_value=False), \
             patch("core.actions.run_on_interactive_desktop", side_effect=RuntimeError("mocked main thread")), \
             patch("core.perception.WindowsPerception.get_window_info", return_value=fake_win_info), \
             patch("uiautomation.ControlFromHandle", return_value=root_ctrl), \
             tool_dispatcher.test_bypass_scope():
            res = tool_dispatcher.execute("inspect_window_elements", {"hwnd": 328788, "max_elements": 35}, bypass_authorization=True)

        self.assertTrue(res["success"])
        self.assertTrue(res["verified"])
        self.assertTrue(res["observation_success"])
        self.assertTrue(res["evidence_observed"])
        self.assertIn("328788", res["verification_target"])
        self.assertIn("Example Domain", res["evidence"])
        self.assertIs(res["verification"]["end_state_verified"], False)
        self.assertTrue(res["verification"]["observation_success"])
        self.assertTrue(res["verification"]["evidence_observed"])

        records, inv = OutcomeReasoner.build_execution_observations(["inspect_window_elements"], [res])
        self.assertFalse(records[0]["failed"])
        self.assertTrue(records[0]["observation_success"])
        self.assertTrue(records[0]["evidence_observed"])
        self.assertFalse(records[0]["end_state_verified"])
        self.assertFalse(inv["any_failed_tool"])
        self.assertEqual(records[0]["browser_info"]["primary_heading"], "Example Domain")
        self.assertEqual(records[0]["document_title"], "Example Domain")
        self.assertEqual(records[0]["window"]["hwnd"], 328788)

        # Even if a raw observation dict lacks success/verified fields, valid UIA payload must not be failed=True
        raw_legacy_obs = {
            "window": fake_win_info,
            "elements": [{"name": "Example Domain", "type": "Document"}],
            "browser_info": {"current_url": "example.com", "heading": "Example Domain", "window_title": "Example Domain - Google Chrome"},
        }
        raw_records, raw_inv = OutcomeReasoner.build_execution_observations(["inspect_window_elements"], [raw_legacy_obs])
        self.assertFalse(raw_records[0]["failed"])
        self.assertTrue(raw_records[0]["observation_success"])
        self.assertTrue(raw_records[0]["evidence_observed"])
        self.assertFalse(raw_records[0]["end_state_verified"])
        self.assertFalse(raw_inv["any_failed_tool"])

    def test_B_successful_get_screen_state_not_classified_as_failed(self):
        """B. Successful get_screen_state returns observation metadata and preserves active_window."""
        fake_active = {
            "hwnd": 328788,
            "title": "Example Domain - Google Chrome",
            "process_name": "chrome.exe",
            "pid": 14144,
            "class_name": "Chrome_WidgetWin_1",
            "rect": {"left": 0, "top": 0, "right": 1920, "bottom": 1080, "width": 1920, "height": 1080},
            "state": "maximized",
        }
        fake_status = {"screen_resolution": "1920x1080", "cpu_percent": "4.0%", "memory_used": "30%"}

        with patch.object(perception, "get_active_window", return_value=fake_active), \
             patch.object(perception, "get_system_status", return_value=fake_status), \
             tool_dispatcher.test_bypass_scope():
            res = tool_dispatcher.execute("get_screen_state", {"include_all_windows": False}, bypass_authorization=True)

        self.assertTrue(res["success"])
        self.assertTrue(res["verified"])
        self.assertTrue(res["observation_success"])
        self.assertTrue(res["evidence_observed"])
        self.assertEqual(res["verification_target"], "Desktop screen state")
        self.assertIn("Example Domain - Google Chrome", res["evidence"])
        self.assertIs(res["verification"]["end_state_verified"], False)

        records, inv = OutcomeReasoner.build_execution_observations(["get_screen_state"], [res])
        self.assertFalse(records[0]["failed"])
        self.assertTrue(records[0]["observation_success"])
        self.assertTrue(records[0]["evidence_observed"])
        self.assertFalse(records[0]["end_state_verified"])
        self.assertFalse(inv["any_failed_tool"])
        self.assertEqual(records[0]["active_window"]["title"], "Example Domain - Google Chrome")
        self.assertEqual(records[0]["active_window"]["hwnd"], 328788)

        # Raw get_screen_state dict omitting success/verified keys is also not marked failed
        raw_ss = {"active_window": fake_active, "system_overview": fake_status}
        raw_recs, raw_inv = OutcomeReasoner.build_execution_observations(["get_screen_state"], [raw_ss])
        self.assertFalse(raw_recs[0]["failed"])
        self.assertTrue(raw_recs[0]["observation_success"])
        self.assertEqual(raw_recs[0]["active_window"]["hwnd"], 328788)
        self.assertFalse(raw_inv["any_failed_tool"])

    def test_C_successful_observation_does_not_satisfy_unrelated_end_state(self):
        """C. A successful read-only observation never auto-satisfies unrelated end-state criteria."""
        obs_result = {
            "window": {"hwnd": 328788, "title": "Example Domain - Google Chrome", "process_name": "chrome.exe"},
            "elements": [{"name": "Example Domain", "type": "Document"}],
            "browser_info": {"current_url": "example.com", "heading": "Example Domain", "window_title": "Example Domain - Google Chrome"},
            "success": True,
            "verified": True,
            "observation_success": True,
            "evidence_observed": True,
            "verification_target": "UI inspection (HWND 328788)",
            "evidence": "Observed 1 UI elements in 'Example Domain - Google Chrome'",
            "verification": {
                "verified": True,
                "type": "verified_observation",
                "observation_success": True,
                "evidence_observed": True,
                "end_state_verified": False,
                "target": "UI inspection (HWND 328788)",
                "evidence": "Observed 1 UI elements in 'Example Domain - Google Chrome'",
            },
        }

        # 1. Record itself must NOT have end_state_verified=True
        recs, _ = OutcomeReasoner.build_execution_observations(["inspect_window_elements"], [obs_result])
        self.assertFalse(recs[0]["end_state_verified"])

        # 2. Unrelated execution criterion (create a report file) -> even lying Auditor cannot mark complete
        unrelated_plan = _make_plan(
            [
                {
                    "id": "write_report",
                    "title": "Write summary report file",
                    "description": "Write C:/tmp/report.txt",
                    "role": "execute",
                    "candidate_tools": ["write_file"],
                    "success_criteria": ["File written and read back"],
                    "required": True,
                }
            ],
            prompt="Write summary report file",
            desired_end_state="C:/tmp/report.txt exists with summary",
        )
        lying_auditor = lambda s, u: {
            "completion_status": "complete",
            "desired_end_state_met": True,
            "auditor_reasoning": "Looks observed.",
            "subgoal_assessments": [{"id": "write_report", "title": "Write summary report file", "status": "verified", "evidence": "Observed Chrome"}],
            "unverified_operations": [],
            "summary_text": "All done!",
        }
        ev = outcome_reasoner.audit_outcome(
            unrelated_plan,
            ["inspect_window_elements"],
            [obs_result],
            llm_json_fn=lying_auditor,
        )
        self.assertNotEqual(ev.completion_status, "complete")
        self.assertFalse(ev.desired_end_state_met)
        self.assertEqual(len(ev.completed_subgoals), 0)

        # 3. Empty observation (evidence_observed=False) cannot verify even an inspect subgoal when Auditor lies
        empty_obs = {
            **obs_result,
            "elements": [],
            "window": {"hwnd": 328788, "title": "", "process_name": "chrome.exe"},
            "browser_info": {},
            "evidence_observed": False,
            "verification": {**obs_result["verification"], "evidence_observed": False},
        }
        inspect_plan = _make_plan(
            [
                {
                    "id": "read_heading",
                    "title": "Read page heading",
                    "description": "Read heading",
                    "role": "inspect",
                    "candidate_tools": ["inspect_window_elements"],
                    "success_criteria": ["Page heading observed"],
                    "required": True,
                }
            ]
        )
        ev_empty = outcome_reasoner.audit_outcome(
            inspect_plan,
            ["inspect_window_elements"],
            [empty_obs],
            llm_json_fn=lambda s, u: {
                "completion_status": "complete",
                "desired_end_state_met": True,
                "auditor_reasoning": "Claimed ok",
                "subgoal_assessments": [{"id": "read_heading", "status": "verified", "evidence": "Empty"}],
                "unverified_operations": [],
                "summary_text": "Done",
            },
        )
        self.assertNotEqual(ev_empty.completion_status, "complete")
        self.assertFalse(ev_empty.desired_end_state_met)

    def test_D_rootwebarea_name_provides_heading_evidence_when_criterion_matches(self):
        """D. Document/RootWebArea name satisfies a matching heading criterion and passes end-to-end Audit."""
        mock_windows = [
            {"hwnd": 328788, "title": "Token Cost Assessment - Google Chrome", "process_name": "chrome.exe", "pid": 14144}
        ]
        edit_ctrl = _fake_uia_ctrl("Address and search bar", "EditControl", 10, 10, 400, 30, value="example.com")
        doc_ctrl = _fake_uia_ctrl("Example Domain", "DocumentControl", 0, 100, 1920, 900, auto_id="RootWebArea", value="https://example.com/")
        top_ctrl = MagicMock()
        top_ctrl.Exists.return_value = True

        with patch("core.perception.perception.list_visible_windows", return_value=mock_windows), \
             patch("core.actions.is_forbidden_input_target", return_value=False), \
             patch.object(win32gui, "IsWindow", return_value=False), \
             patch("uiautomation.ControlFromHandle", return_value=top_ctrl), \
             patch("uiautomation.WalkControl", return_value=[(edit_ctrl, 1), (doc_ctrl, 2)]):
            nav = verifier.verify_browser_navigation(
                expected_url="https://example.com",
                expected_heading="Example Domain",
                browser_name="chrome",
                target_hwnd=328788,
                timeout=0.05,
            )

        self.assertTrue(nav["verified"])
        self.assertTrue(nav["url_verified"])
        self.assertTrue(nav["heading_verified"])
        self.assertEqual(nav["observed_heading"], "Example Domain")
        self.assertEqual(nav["document_name"], "Example Domain")

        # Full audit replay with launch_application + get_screen_state + inspect_window_elements (RootWebArea)
        plan = _make_plan(
            [
                {
                    "id": "open_browser",
                    "title": "Open Chrome to example.com",
                    "description": "Launch Chrome",
                    "role": "execute",
                    "candidate_tools": ["launch_application"],
                    "success_criteria": ["Chrome shows example.com"],
                    "required": True,
                },
                {
                    "id": "read_heading",
                    "title": "Read page heading",
                    "description": "Extract heading",
                    "role": "verify",
                    "candidate_tools": ["inspect_window_elements"],
                    "success_criteria": ["Heading Example Domain observed"],
                    "required": True,
                },
            ],
            prompt="Open Chrome, go to https://example.com, read the page heading.",
            desired_end_state="Chrome displays example.com and page heading Example Domain is reported.",
        )
        from core.plan_scope_authorizer import PlanScopeAuthorizer
        d_prompt_hash = PlanScopeAuthorizer._prompt_hash("Open Chrome, go to https://example.com, read the page heading.")
        _mk_auth = lambda t: PlanScopeAuthorizer._build_authorized_decision(
            tool_name=t, reason="Test provenance fixture", arguments={}, authority_hash=d_prompt_hash, authorization_source="plan_subgoal"
        ).to_dict()
        tool_results = [
            {
                "success": True,
                "verified": True,
                "hwnd": 328788,
                "evidence": "Delegated to existing 'chrome' instance (HWND 328788); Verified browser navigation (URL: 'example.com'; Window: 'Example Domain - Google Chrome' (HWND 328788))",
                "verification": {"verified": True, "type": "verified_observation", "end_state_verified": True},
                "authorization": _mk_auth("launch_application"),
            },
            {
                "active_window": {"hwnd": 328788, "title": "Example Domain - Google Chrome", "process_name": "chrome.exe", "state": "maximized"},
                "system_overview": {"screen_resolution": "1920x1080"},
                "success": True,
                "verified": True,
                "observation_success": True,
                "evidence_observed": True,
                "verification": {"verified": True, "type": "verified_observation", "observation_success": True, "evidence_observed": True, "end_state_verified": False},
                "authorization": _mk_auth("get_screen_state"),
            },
            {
                "window": {"hwnd": 328788, "title": "Example Domain - Google Chrome", "process_name": "chrome.exe"},
                "document_title": "Example Domain",
                "headings": [{"text": "Example Domain", "source_type": "HeadingControl", "text_source": "name"}],
                "primary_heading": "Example Domain",
                "elements": [
                    {"name": "Example Domain", "type": "Document", "automation_id": "RootWebArea", "value": "https://example.com/"},
                    {"name": "Example Domain", "type": "Heading", "source_type": "HeadingControl"},
                ],
                "browser_info": {
                    "current_url": "example.com",
                    "document_title": "Example Domain",
                    "headings": [{"text": "Example Domain", "source_type": "HeadingControl", "text_source": "name"}],
                    "primary_heading": "Example Domain",
                    "heading": "Example Domain",
                    "window_title": "Example Domain - Google Chrome",
                },
                "success": True,
                "verified": True,
                "observation_success": True,
                "evidence_observed": True,
                "verification": {"verified": True, "type": "verified_observation", "observation_success": True, "evidence_observed": True, "end_state_verified": False},
                "authorization": _mk_auth("inspect_window_elements"),
            },
        ]
        ev = outcome_reasoner.audit_outcome(
            plan,
            ["launch_application", "get_screen_state", "inspect_window_elements"],
            tool_results,
            llm_text="The heading says Example Domain.",
            llm_json_fn=lambda s, u: {
                "completion_status": "complete",
                "desired_end_state_met": True,
                "auditor_reasoning": "Launch and RootWebArea heading Example Domain verified.",
                "subgoal_assessments": [
                    {"id": "open_browser", "status": "verified", "evidence": "Example Domain - Google Chrome"},
                    {"id": "read_heading", "status": "verified", "evidence": "RootWebArea Document 'Example Domain'"},
                ],
                "unverified_operations": [],
                "summary_text": "The page heading on https://example.com says: Example Domain",
            },
        )
        self.assertEqual(ev.completion_status, "complete")
        self.assertTrue(ev.desired_end_state_met)
        self.assertEqual([c["id"] for c in ev.completed_subgoals], ["open_browser", "read_heading"])

    def test_E_stale_initial_chrome_title_refreshes_after_navigation(self):
        """E. Stale pre-navigation title refreshes cleanly to settled title for the same HWND."""
        # Case 1: verify_app_launch settles stale title when verify_browser_navigation initially sees old title
        polls = [
            [{"hwnd": 328788, "title": "Token Cost Assessment - Google Chrome", "process_name": "chrome.exe", "pid": 14144}],
            [{"hwnd": 328788, "title": "Token Cost Assessment - Google Chrome", "process_name": "chrome.exe", "pid": 14144}],
            [{"hwnd": 328788, "title": "Example Domain - Google Chrome", "process_name": "chrome.exe", "pid": 14144}],
        ]
        idx_box = {"i": 0}

        def _poll_windows(**kwargs):
            i = min(idx_box["i"], len(polls) - 1)
            idx_box["i"] += 1
            return polls[i]

        edit_ctrl = _fake_uia_ctrl("Address and search bar", "EditControl", 10, 10, 400, 30, value="example.com")
        doc_ctrl = _fake_uia_ctrl("Example Domain", "DocumentControl", 0, 100, 1920, 900, auto_id="RootWebArea", value="https://example.com/")
        top_ctrl = MagicMock()
        top_ctrl.Exists.return_value = True

        with patch("core.perception.perception.list_visible_windows", side_effect=_poll_windows), \
             patch("core.actions.is_forbidden_input_target", return_value=False), \
             patch.object(win32gui, "IsWindow", return_value=False), \
             patch("uiautomation.ControlFromHandle", return_value=top_ctrl), \
             patch("uiautomation.WalkControl", side_effect=lambda *a, **k: [(edit_ctrl, 1), (doc_ctrl, 2)]), \
             patch("time.sleep", return_value=None):
            res = verifier.verify_app_launch(
                "chrome.exe",
                max_wait=1.0,
                pre_launch_hwnds={328788},
                target_pid=11040,
                expected_args="https://example.com",
            )

        self.assertTrue(res["verified"])
        self.assertEqual(res["hwnd"], 328788)
        self.assertEqual(res["title"], "Example Domain - Google Chrome")
        self.assertEqual(res["browser_navigation"]["window_title"], "Example Domain - Google Chrome")
        self.assertNotIn("Token Cost Assessment", res["evidence"])
        self.assertIn("Example Domain - Google Chrome", res["evidence"])

        # Case 2: Direct verify_browser_navigation with timeout > 0.1 refreshes stale poll-0 title
        direct_polls = [
            [{"hwnd": 328788, "title": "Token Cost Assessment - Google Chrome", "process_name": "chrome.exe", "pid": 14144}],
            [{"hwnd": 328788, "title": "Token Cost Assessment - Google Chrome", "process_name": "chrome.exe", "pid": 14144}],
            [{"hwnd": 328788, "title": "Example Domain - Google Chrome", "process_name": "chrome.exe", "pid": 14144}],
        ]
        d_idx = {"i": 0}

        def _direct_poll(**kwargs):
            i = min(d_idx["i"], len(direct_polls) - 1)
            d_idx["i"] += 1
            return direct_polls[i]

        with patch("core.perception.perception.list_visible_windows", side_effect=_direct_poll), \
             patch("core.actions.is_forbidden_input_target", return_value=False), \
             patch.object(win32gui, "IsWindow", return_value=False), \
             patch("uiautomation.ControlFromHandle", return_value=top_ctrl), \
             patch("uiautomation.WalkControl", side_effect=lambda *a, **k: [(edit_ctrl, 1), (doc_ctrl, 2)]), \
             patch("time.sleep", return_value=None):
            nav_res = verifier.verify_browser_navigation(
                expected_url="https://example.com",
                browser_name="chrome",
                target_hwnd=328788,
                timeout=0.5,
            )
        self.assertTrue(nav_res["verified"])
        self.assertEqual(nav_res["window_title"], "Example Domain - Google Chrome")
        self.assertEqual(nav_res["document_name"], "Example Domain")

    def test_F_url_match_alone_cannot_satisfy_requested_heading_criterion(self):
        """F. Matching URL or bare-URL title alone must fail when a specific heading is required."""
        mock_windows = [
            {"hwnd": 328788, "title": "example.com - Google Chrome", "process_name": "chrome.exe", "pid": 14144}
        ]
        edit_ctrl = _fake_uia_ctrl("Address and search bar", "EditControl", 10, 10, 400, 30, value="https://example.com/")
        doc_ctrl = _fake_uia_ctrl("", "DocumentControl", 0, 100, 1920, 900, auto_id="RootWebArea", value="https://example.com/")
        top_ctrl = MagicMock()
        top_ctrl.Exists.return_value = True

        with patch("core.perception.perception.list_visible_windows", return_value=mock_windows), \
             patch("core.actions.is_forbidden_input_target", return_value=False), \
             patch.object(win32gui, "IsWindow", return_value=False), \
             patch("uiautomation.ControlFromHandle", return_value=top_ctrl), \
             patch("uiautomation.WalkControl", side_effect=lambda *a, **k: [(edit_ctrl, 1), (doc_ctrl, 2)]):
            nav = verifier.verify_browser_navigation(
                expected_url="https://example.com",
                expected_heading="Example Domain",
                browser_name="chrome",
                target_hwnd=328788,
                timeout=0.1,
            )

        self.assertFalse(nav["verified"])
        self.assertFalse(nav["heading_verified"])

        # Even if expected_heading happened to equal the domain string while only bare URL is in title/address bar
        with patch("core.perception.perception.list_visible_windows", return_value=mock_windows), \
             patch("core.actions.is_forbidden_input_target", return_value=False), \
             patch.object(win32gui, "IsWindow", return_value=False), \
             patch("uiautomation.ControlFromHandle", return_value=top_ctrl), \
             patch("uiautomation.WalkControl", side_effect=lambda *a, **k: [(edit_ctrl, 1), (doc_ctrl, 2)]):
            nav_url_only = verifier.verify_browser_navigation(
                expected_url="https://example.com",
                expected_heading="example.com",
                browser_name="chrome",
                target_hwnd=328788,
                timeout=0.1,
            )
        self.assertFalse(nav_url_only["verified"])
        self.assertFalse(nav_url_only["heading_verified"])

    def test_G_hwnd_ownership_protected_windows_and_safety_intact(self):
        """G. Protected windows, invalid HWNDs, and PID ownership checks remain strictly enforced."""
        # 1. Protected HWND aborted by inspect_window_elements and marked failed by OutcomeReasoner
        with patch.object(win32gui, "IsWindow", return_value=True), \
             patch("core.actions.is_forbidden_input_target", return_value=True), \
             patch("core.perception.WindowsPerception.get_window_info", return_value={"hwnd": 196810, "title": "Antigravity"}), \
             tool_dispatcher.test_bypass_scope():
            res_prot = tool_dispatcher.execute("inspect_window_elements", {"hwnd": 196810}, bypass_authorization=True)

        self.assertFalse(res_prot["success"])
        self.assertFalse(res_prot["verified"])
        self.assertFalse(res_prot["observation_success"])
        self.assertIn("protected", res_prot["error"].lower())
        recs, inv = OutcomeReasoner.build_execution_observations(["inspect_window_elements"], [res_prot])
        self.assertTrue(recs[0]["failed"])
        self.assertTrue(inv["any_failed_tool"])

        # 2. Zero/missing HWND never falls back to foreground
        with patch.object(perception, "get_foreground_window") as mock_fg, \
             tool_dispatcher.test_bypass_scope():
            res_zero = tool_dispatcher.execute("inspect_window_elements", {"hwnd": 0}, bypass_authorization=True)
        mock_fg.assert_not_called()
        self.assertFalse(res_zero["success"])
        self.assertFalse(res_zero["observation_success"])

        # 3. _refresh_window_title_for_hwnd refuses protected window and mismatched PID
        with patch("core.actions.is_forbidden_input_target", return_value=True):
            self.assertEqual(_refresh_window_title_for_hwnd(196810, current_title="Fallback", expected_pid=100), "Fallback")

        with patch("core.actions.is_forbidden_input_target", return_value=False), \
             patch.object(win32gui, "IsWindow", return_value=False), \
             patch("core.perception.perception.list_visible_windows", return_value=[
                 {"hwnd": 328788, "title": "Wrong PID Window", "pid": 99999}
             ]):
            self.assertEqual(_refresh_window_title_for_hwnd(328788, current_title="Initial", expected_pid=14144), "Initial")


if __name__ == "__main__":
    unittest.main(verbosity=2)
