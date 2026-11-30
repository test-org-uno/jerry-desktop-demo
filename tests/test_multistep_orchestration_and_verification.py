import os
import sys
import unittest
from unittest.mock import patch, MagicMock

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from core.agent import is_single_action_request, are_all_prompt_goals_satisfied
from core.outcome_reasoner import OutcomePlan, Subgoal
from core.verifier import verifier
from core.shell import resolve_app_path

class TestMultiStepOrchestrationAndVerification(unittest.TestCase):
    """
    Regression test suite for Multi-Step Orchestration and Browser Verification:
    1. Multiple sentences separated by periods.
    2. Multiple actions separated by conjunctions.
    3. Numbered multi-step tasks.
    4. Genuine single-action fast-path completion.
    5. Existing Chrome process before launch.
    6. Newly launched Chrome instance.
    7. Existing browser window with wrong URL.
    8. Correct URL but missing expected heading.
    9. Multi-step task continuing after successful application launch.
    10. No false completion before all requested outcomes are verified.
    """

    def test_01_multiple_sentences_separated_by_periods(self):
        """1. Prompts with multiple sentences separated by periods must NOT be classified as single-action."""
        p1 = "Open Google Chrome. Navigate to https://example.com. Read the page heading and verify that the page loaded successfully."
        self.assertFalse(is_single_action_request(p1), "Period-delimited multi-sentence prompt must be multi-step")

        p2 = "Launch Notepad. Type Jerry GUI automation test. Save the file."
        self.assertFalse(is_single_action_request(p2), "Three distinct sentences must be multi-step")

        p3 = "Open Chrome! Go to example.com? Read the heading."
        self.assertFalse(is_single_action_request(p3), "Exclamation/question-mark separated sentences must be multi-step")

    def test_02_multiple_actions_separated_by_conjunctions(self):
        """2. Prompts with multiple action verbs separated by conjunctions must NOT be single-action."""
        p1 = "Open Chrome then go to https://example.com and read the heading"
        self.assertFalse(is_single_action_request(p1), "Actions joined by 'then' and 'and' must be multi-step")

        p2 = "Open Notepad and type hello world"
        self.assertFalse(is_single_action_request(p2), "Actions joined by 'and' must be multi-step")

        p3 = "Launch Chrome, navigate to https://example.com"
        self.assertFalse(is_single_action_request(p3), "Actions separated by comma must be multi-step")

        p4 = "Open Chrome after that check the website"
        self.assertFalse(is_single_action_request(p4), "Actions joined by 'after that' must be multi-step")

    def test_03_numbered_multi_step_tasks(self):
        """3. Numbered and bulleted tasks must NOT be classified as single-action."""
        p1 = "1. Open Chrome. 2. Navigate to https://example.com. 3. Read heading."
        self.assertFalse(is_single_action_request(p1))

        p2 = "Step 1: Open Notepad. Step 2: Minimize it."
        self.assertFalse(is_single_action_request(p2))

        p3 = "1) Launch Calculator 2) Click 5"
        self.assertFalse(is_single_action_request(p3))

    def test_04_genuine_single_action_fast_path(self):
        """4. Genuinely single-action tasks must be identified for the verified fast path."""
        self.assertTrue(is_single_action_request("Open Notepad"))
        self.assertTrue(is_single_action_request("Launch Calculator"))
        self.assertTrue(is_single_action_request("Minimize Notepad"))
        self.assertTrue(is_single_action_request("Turn off Wi-Fi"))
        self.assertTrue(is_single_action_request("Set power scheme to Balanced"))
        self.assertTrue(is_single_action_request("Close Google Chrome"))

        # Check goal satisfaction for genuine single action
        from core.plan_scope_authorizer import PlanScopeAuthorizer
        _mk_auth_4 = PlanScopeAuthorizer._build_authorized_decision(
            tool_name="launch_application",
            reason="Test provenance fixture",
            arguments={},
            authority_hash=PlanScopeAuthorizer._prompt_hash("Open Notepad"),
            authorization_source="plan_subgoal",
        ).to_dict()
        satisfied = are_all_prompt_goals_satisfied(
            "Open Notepad",
            ["launch_application"],
            [{"success": True, "verified": True, "authorization": _mk_auth_4}]
        )
        self.assertTrue(satisfied, "Single-action task must be satisfied when its tool executes")

    def test_05_existing_chrome_process_before_launch(self):
        """5. Verifying app launch with pre-existing window must distinguish existing instance."""
        existing_windows = [
            {"hwnd": 11111, "title": "Token Cost Assessment - Google Chrome", "process_name": "chrome.exe", "pid": 5000}
        ]
        with patch("core.perception.perception.list_visible_windows", return_value=existing_windows):
            res = verifier.verify_app_launch(
                "chrome.exe",
                max_wait=0.2,
                pre_launch_hwnds={11111}
            )
            self.assertTrue(res["verified"])
            self.assertFalse(res.get("is_new_instance", True), "Must report is_new_instance=False for pre-existing instance")
            self.assertIn("Existing instance", res["evidence"])

    def test_06_newly_launched_chrome_instance(self):
        """6. Newly created window instance must be detected and verified."""
        windows_with_new = [
            {"hwnd": 11111, "title": "Old Window", "process_name": "chrome.exe", "pid": 5000},
            {"hwnd": 22222, "title": "New Tab - Google Chrome", "process_name": "chrome.exe", "pid": 6000}
        ]
        with patch("core.perception.perception.list_visible_windows", return_value=windows_with_new):
            res = verifier.verify_app_launch(
                "chrome.exe",
                max_wait=0.2,
                pre_launch_hwnds={11111},
                target_pid=6000
            )
            self.assertTrue(res["verified"])
            self.assertTrue(res.get("is_new_instance"), "Must report is_new_instance=True for new window")
            self.assertIn("Newly created window", res["evidence"])

    def test_07_existing_browser_window_with_wrong_url(self):
        """7. Pre-existing browser window with wrong URL must NOT falsely verify URL launch."""
        existing_windows = [
            {"hwnd": 11111, "title": "Unrelated Website - Google Chrome", "process_name": "chrome.exe", "pid": 5000}
        ]
        with patch("core.perception.perception.list_visible_windows", return_value=existing_windows):
            # When expected_args is a URL, existing window with different title must fail URL launch verification
            res = verifier.verify_app_launch(
                "chrome.exe",
                max_wait=0.2,
                pre_launch_hwnds={11111},
                expected_args="https://example.com"
            )
            self.assertFalse(res["verified"], "Launch verification must fail if expected URL did not navigate on existing window")
            self.assertIn("did not navigate", res["evidence"])

    def test_08_correct_url_but_missing_expected_heading(self):
        """8. Browser navigation verification must fail if expected heading is absent."""
        mock_windows = [
            {"hwnd": 33333, "title": "example.com - Google Chrome", "process_name": "chrome.exe", "pid": 7000}
        ]
        with patch("core.perception.perception.list_visible_windows", return_value=mock_windows), \
             patch("uiautomation.ControlFromHandle", side_effect=Exception("UIA not found")):
            res = verifier.verify_browser_navigation(
                expected_url="https://example.com",
                expected_heading="Completely Nonexistent Heading 9999",
                browser_name="chrome",
                timeout=0.2
            )
            self.assertFalse(res["verified"], "Navigation verification must fail when required heading is missing")

    def test_09_multistep_task_continuing_after_successful_app_launch(self):
        """9. Multi-step task must NOT terminate after only launching the application."""
        user_prompt = "Open Google Chrome. Navigate to https://example.com. Read the page heading and verify that the page loaded successfully."
        web_plan = OutcomePlan(
            raw_prompt=user_prompt,
            user_intent="Open Chrome, navigate to example.com, and verify heading",
            desired_end_state="Chrome visible on example.com and page heading verified",
            is_single_atomic=False,
            required_subgoals=[
                Subgoal(id="launch_browser", title="Open browser", description="Open Chrome", role="execute", candidate_tools=["launch_application"]),
                Subgoal(id="inspect_page", title="Navigate and verify heading", description="Verify page heading", role="verify", candidate_tools=["inspect_window_elements"]),
            ],
            available_tools=["launch_application", "inspect_window_elements"],
        )

        # Case A: Only launch_application has been executed
        satisfied_after_launch_only = are_all_prompt_goals_satisfied(
            user_prompt,
            executed_tools=["launch_application"],
            tool_results=[{"success": True, "verified": True, "command": "chrome.exe"}],
            outcome_plan=web_plan,
        )
        self.assertFalse(
            satisfied_after_launch_only,
            "Prompt goals MUST NOT be satisfied after only launching the browser; navigation and heading remain pending"
        )

        # Case B: Launch application AND inspect_window_elements executed
        from core.plan_scope_authorizer import PlanScopeAuthorizer
        _mk9 = lambda t: PlanScopeAuthorizer._build_authorized_decision(
            tool_name=t, reason="Test provenance fixture", arguments={}, authority_hash=PlanScopeAuthorizer._prompt_hash(user_prompt), authorization_source="plan_subgoal"
        ).to_dict()
        satisfied_after_inspection = are_all_prompt_goals_satisfied(
            user_prompt,
            executed_tools=["launch_application", "inspect_window_elements"],
            tool_results=[
                {"success": True, "verified": True, "authorization": _mk9("launch_application")},
                {"success": True, "verified": True, "browser_info": {"current_url": "example.com", "heading": "Example Domain"}, "authorization": _mk9("inspect_window_elements")}
            ],
            outcome_plan=web_plan,
        )
        self.assertTrue(
            satisfied_after_inspection,
            "Prompt goals must be satisfied once browser launch and page inspection/read have both executed"
        )

    def test_10_no_false_completion_before_all_requested_outcomes_verified(self):
        """10. Prevents false completion across diverse multi-outcome OutcomePlans."""
        # 1. Typing workflow
        type_prompt = "Open Notepad and type Jerry GUI test"
        type_plan = OutcomePlan(
            raw_prompt=type_prompt,
            user_intent="Open Notepad and type text",
            desired_end_state="Notepad contains typed text",
            is_single_atomic=False,
            required_subgoals=[
                Subgoal(id="s1", title="Launch Notepad", description="Launch", role="execute", candidate_tools=["launch_application"]),
                Subgoal(id="s2", title="Type text", description="Type", role="execute", candidate_tools=["type_text"]),
            ],
            available_tools=["launch_application", "type_text"],
        )
        from core.plan_scope_authorizer import PlanScopeAuthorizer
        _mk10 = lambda t, p: PlanScopeAuthorizer._build_authorized_decision(
            tool_name=t, reason="Test provenance fixture", arguments={}, authority_hash=PlanScopeAuthorizer._prompt_hash(p), authorization_source="plan_subgoal"
        ).to_dict()
        self.assertFalse(
            are_all_prompt_goals_satisfied(type_prompt, ["launch_application"], [{"verified": True, "authorization": _mk10("launch_application", type_prompt)}], outcome_plan=type_plan),
            "Typing prompt must not complete before type_text executes"
        )
        self.assertTrue(
            are_all_prompt_goals_satisfied(type_prompt, ["launch_application", "type_text"], [{"verified": True, "authorization": _mk10("launch_application", type_prompt)}, {"verified": True, "authorization": _mk10("type_text", type_prompt)}], outcome_plan=type_plan),
            "Typing prompt completes once type_text has executed"
        )

        # 2. Window management workflow
        win_prompt = "Launch Notepad and minimize it"
        win_plan = OutcomePlan(
            raw_prompt=win_prompt,
            user_intent="Launch Notepad and minimize window",
            desired_end_state="Notepad is minimized",
            is_single_atomic=False,
            required_subgoals=[
                Subgoal(id="w1", title="Launch", description="Launch", role="execute", candidate_tools=["launch_application"]),
                Subgoal(id="w2", title="Minimize", description="Minimize", role="execute", candidate_tools=["manage_window"]),
            ],
            available_tools=["launch_application", "manage_window"],
        )
        self.assertFalse(
            are_all_prompt_goals_satisfied(win_prompt, ["launch_application"], [{"verified": True, "authorization": _mk10("launch_application", win_prompt)}], outcome_plan=win_plan),
            "Window prompt must not complete before manage_window executes"
        )
        self.assertTrue(
            are_all_prompt_goals_satisfied(win_prompt, ["launch_application", "manage_window"], [{"verified": True, "authorization": _mk10("launch_application", win_prompt)}, {"verified": True, "authorization": _mk10("manage_window", win_prompt)}], outcome_plan=win_plan),
            "Window prompt completes once manage_window has executed"
        )

        # 3. File saving workflow
        save_prompt = "Open Notepad. Type text. Save the file on Desktop as test.txt"
        save_plan = OutcomePlan(
            raw_prompt=save_prompt,
            user_intent="Open Notepad, type text, save and verify file",
            desired_end_state="File verified on disk",
            is_single_atomic=False,
            required_subgoals=[
                Subgoal(id="f1", title="Launch", description="Launch", role="execute", candidate_tools=["launch_application"]),
                Subgoal(id="f2", title="Type", description="Type", role="execute", candidate_tools=["type_text"]),
                Subgoal(id="f3", title="Verify save", description="Verify file", role="verify", candidate_tools=["verify_file_content"]),
            ],
            available_tools=["launch_application", "type_text", "verify_file_content"],
        )
        self.assertFalse(
            are_all_prompt_goals_satisfied(save_prompt, ["launch_application", "type_text"], [{"verified": True, "authorization": _mk10("launch_application", save_prompt)}, {"verified": True, "authorization": _mk10("type_text", save_prompt)}], outcome_plan=save_plan),
            "Save prompt must not complete before saving tool executes"
        )
        self.assertTrue(
            are_all_prompt_goals_satisfied(save_prompt, ["launch_application", "type_text", "verify_file_content"], [{"verified": True, "authorization": _mk10("launch_application", save_prompt)}, {"verified": True, "authorization": _mk10("type_text", save_prompt)}, {"verified": True, "authorization": _mk10("verify_file_content", save_prompt)}], outcome_plan=save_plan),
            "Save prompt completes once file verification executes"
        )

    def test_11_verify_app_launch_refreshes_stale_window_and_reconciles_uia(self):
        """11. Stale poll-0 title must refresh and reconcile existing browser instance via UIA address bar."""
        polls = [
            [{"hwnd": 132304, "title": "Token Cost Assessment - Google Chrome", "process_name": "chrome.exe", "pid": 16696}],
            [{"hwnd": 132304, "title": "Example Domain - Google Chrome", "process_name": "chrome.exe", "pid": 16696}],
        ]
        poll_idx = {"i": 0}

        def _poll_windows(**kwargs):
            idx = min(poll_idx["i"], len(polls) - 1)
            poll_idx["i"] += 1
            return polls[idx]

        fake_edit = MagicMock()
        fake_edit.ControlTypeName = "EditControl"
        fake_edit.Name = "Address and search bar"
        fake_vp = MagicMock()
        fake_vp.Value = "example.com"
        fake_edit.GetValuePattern.return_value = fake_vp

        fake_top = MagicMock()
        fake_top.Exists.return_value = True

        def _walk(ctrl, maxDepth=14):
            yield (fake_edit, 1)

        with patch("core.perception.perception.list_visible_windows", side_effect=_poll_windows), \
             patch("core.actions.is_forbidden_input_target", return_value=False), \
             patch("uiautomation.ControlFromHandle", return_value=fake_top), \
             patch("uiautomation.WalkControl", side_effect=_walk):
            # Poll 0 has old title & URL navigation could settle on poll 1; verify fresh title + UIA reconcile
            res = verifier.verify_app_launch(
                "chrome.exe",
                max_wait=0.5,
                pre_launch_hwnds={132304},
                target_pid=12176,
                expected_args="https://example.com",
            )
            self.assertTrue(res["verified"])
            self.assertFalse(res["is_new_instance"])
            self.assertTrue(res["reused"])
            self.assertEqual(res["title"], "Example Domain - Google Chrome")
            self.assertEqual(res["hwnd"], 132304)
            self.assertTrue(res["browser_navigation"]["verified"])

    def test_12_launch_application_reconciles_existing_browser_and_audit(self):
        """12. launch_application must reconcile existing browser delegation + verified navigation cleanly."""
        from core.tools import tool_dispatcher
        from core.shell import shell
        from core.outcome_reasoner import OutcomeReasoner
        import win32gui

        tool_dispatcher.reset_session_state()
        pre_wins = [{"hwnd": 132304, "title": "Token Cost Assessment - Google Chrome", "process_name": "chrome.exe", "pid": 16696}]

        with patch("core.perception.perception.list_visible_windows", return_value=pre_wins), \
             patch("core.actions.is_forbidden_input_target", return_value=False), \
             patch.object(shell, "launch_app", return_value={"success": True, "exit_code": 0, "pid": 12176}), \
             patch.object(verifier, "verify_app_launch", return_value={
                 "verified": False,
                 "target": "Launch 'chrome.exe'",
                 "is_new_instance": False,
                 "hwnd": 132304,
                 "pid": 16696,
                 "title": "Token Cost Assessment - Google Chrome",
                 "evidence": "Existing instance of 'chrome.exe' is running ('Token Cost Assessment - Google Chrome'), but did not navigate to requested 'https://example.com'",
             }), \
             patch.object(verifier, "verify_browser_navigation", return_value={
                 "verified": True,
                 "type": "verified_observation",
                 "end_state_verified": True,
                 "target": "Browser navigation to 'https://example.com'",
                 "url_verified": True,
                 "heading_verified": False,
                 "observed_url": "example.com",
                 "observed_heading": "",
                 "window_title": "Example Domain - Google Chrome",
                 "hwnd": 132304,
                 "evidence": "Verified browser navigation (URL: 'example.com'; Window: 'Example Domain - Google Chrome' (HWND 132304))",
             }), \
             patch.object(win32gui, "IsWindow", return_value=False):
            res = tool_dispatcher.execute("launch_application", {
                "app_name": "chrome.exe",
                "args": "https://example.com",
                "force_new": True,
            }, user_prompt="Open Chrome to https://example.com")

            self.assertTrue(res["process_launched"])
            self.assertFalse(res["is_new_instance"])
            self.assertTrue(res["reused"])
            self.assertTrue(res["verified"])
            self.assertTrue(res["success"])
            self.assertTrue(res["verification"]["end_state_verified"])
            self.assertNotIn("did not navigate", res["evidence"])

            records, inv = OutcomeReasoner.build_execution_observations(["launch_application"], [res])
            self.assertTrue(records[0]["end_state_verified"])
            self.assertFalse(records[0]["failed"])
            self.assertEqual(inv["verified_non_exit_zero_count"], 1)

    def test_13_launch_application_failed_navigation_aligns_success_and_verified(self):
        """13. When process spawns but URL navigation fails, process_launched=True while success/verified=False."""
        from core.tools import tool_dispatcher
        from core.shell import shell
        import win32gui

        tool_dispatcher.reset_session_state()

        with patch("core.perception.perception.list_visible_windows", return_value=[]), \
             patch("core.actions.is_forbidden_input_target", return_value=False), \
             patch.object(shell, "launch_app", return_value={"success": True, "exit_code": 0, "pid": 12176}), \
             patch.object(verifier, "verify_app_launch", return_value={
                 "verified": False,
                 "target": "Launch 'chrome.exe'",
                 "is_new_instance": False,
                 "hwnd": 132304,
                 "pid": 16696,
                 "title": "Unrelated Page - Google Chrome",
                 "evidence": "Existing instance of 'chrome.exe' is running ('Unrelated Page - Google Chrome'), but did not navigate to requested 'https://example.com'",
             }), \
             patch.object(verifier, "verify_browser_navigation", return_value={
                 "verified": False,
                 "type": "verification_failed",
                 "end_state_verified": False,
                 "target": "Browser navigation to 'https://example.com'",
                 "url_verified": False,
                 "heading_verified": False,
                 "observed_url": "",
                 "observed_heading": "",
                 "evidence": "Could not verify navigation to 'https://example.com' within 3.5s",
             }), \
             patch.object(win32gui, "IsWindow", return_value=False), \
             tool_dispatcher.test_bypass_scope():
            res = tool_dispatcher.execute("launch_application", {
                "app_name": "chrome.exe",
                "args": "https://example.com",
            },
    bypass_authorization=True
)

            self.assertTrue(res["process_launched"])
            self.assertFalse(res["is_new_instance"])
            self.assertFalse(res["verified"])
            self.assertFalse(res["success"])
            self.assertFalse(res["verification"]["end_state_verified"])
            self.assertEqual(res["verification"]["type"], "launch_verification_failed")

    def test_14_launch_application_preserves_url_args_when_reusing_browser(self):
        """14. URL args must not be dropped when Chrome is already running with force_new=False."""
        from core.tools import tool_dispatcher
        from core.shell import shell
        import win32gui

        tool_dispatcher.reset_session_state()
        tool_dispatcher._launched_instances["chrome"] = {
            "hwnd": 132304,
            "pid": 16696,
            "title": "New Tab - Google Chrome",
            "timestamp": 1.0,
            "app_name": "chrome",
        }

        with patch("core.perception.perception.list_visible_windows", return_value=[{"hwnd": 132304, "title": "Example Domain - Google Chrome", "process_name": "chrome.exe", "pid": 16696}]), \
             patch("core.actions.is_forbidden_input_target", return_value=False), \
             patch.object(shell, "launch_app", return_value={"success": True, "exit_code": 0, "pid": 22222}) as mock_launch, \
             patch.object(verifier, "verify_app_launch", return_value={
                 "verified": True,
                 "target": "Launch 'chrome.exe'",
                 "is_new_instance": False,
                 "reused": True,
                 "hwnd": 132304,
                 "pid": 16696,
                 "title": "Example Domain - Google Chrome",
                 "browser_navigation": {
                     "verified": True,
                     "target": "Browser navigation to 'https://example.com'",
                     "url_verified": True,
                     "heading_verified": False,
                     "observed_url": "example.com",
                     "observed_heading": "",
                     "window_title": "Example Domain - Google Chrome",
                     "hwnd": 132304,
                     "evidence": "Verified browser navigation (URL: 'example.com'; Window: 'Example Domain - Google Chrome' (HWND 132304))",
                 },
                 "evidence": "Verified browser navigation (URL: 'example.com')",
             }), \
             patch.object(win32gui, "IsWindow", return_value=True), \
             tool_dispatcher.test_bypass_scope():
            res = tool_dispatcher.execute("launch_application", {
                "app_name": "chrome.exe",
                "args": "https://example.com",
                "force_new": False,
            },
    bypass_authorization=True
)

            mock_launch.assert_called_once_with("chrome.exe", args="https://example.com")
            self.assertTrue(res["process_launched"])
            self.assertFalse(res["is_new_instance"])
            self.assertTrue(res["reused"])
            self.assertTrue(res["verified"])
            self.assertTrue(res["success"])

    def test_15_protected_chromium_window_never_matched_as_chrome(self):
        """15. Protected Antigravity/IDE Chrome_WidgetWin_1 window must not satisfy Chrome launch checks."""
        from core.verifier import _matches_app_window

        antigravity_win = {
            "hwnd": 196810,
            "title": "Jerry 2.0 Development",
            "process_name": "Antigravity.exe",
            "class_name": "Chrome_WidgetWin_1",
            "pid": 13832,
        }
        chrome_win = {
            "hwnd": 132304,
            "title": "Example Domain - Google Chrome",
            "process_name": "chrome.exe",
            "class_name": "Chrome_WidgetWin_1",
            "pid": 16696,
        }
        self.assertFalse(_matches_app_window(antigravity_win, ["chrome", "google chrome"]))
        self.assertTrue(_matches_app_window(chrome_win, ["chrome", "google chrome"]))

        with patch("core.perception.perception.list_visible_windows", return_value=[antigravity_win]), \
             patch("core.actions.is_forbidden_input_target", return_value=True):
            res = verifier.verify_app_launch("chrome.exe", max_wait=0.05)
            self.assertFalse(res["verified"])

if __name__ == "__main__":
    unittest.main()
