"""
Unit and Regression Test Suite for Stage 6B: Plan-Scope Tool & Parameter Authorization.

Verifies:
1. Deterministic plan-scope authorization for candidate tools in active subgoals.
2. Rejection of un-planned tools outside the active OutcomePlan scope.
3. Rejection of candidate tools belonging exclusively to already-completed subgoals.
4. Universal authorization of read-only observation/verification tools.
5. Enforcement of HWND/PID ownership and rejection of protected windows (Antigravity).
6. Rejection of root desktop HWND 0 fallback.
7. Rejection of dangerous system hotkeys (Ctrl+Alt+Del, Win+L).
8. Explicit intent authorization for press_hotkey and clipboard_action.
9. Elimination of type_text false positives from navigation/URL keywords.
10. Elimination of PowerShell -Uri substring collision with 'ri '.
11. URL destination validation on launch_application.
12. Dispatcher-level authorization enforcement and bypass flags.
13. Structured AuthorizationDecision schema and execution provenance recording.
"""

import json
import unittest
from unittest.mock import patch, MagicMock

from core.plan_scope_authorizer import (
    PlanScopeAuthorizer,
    AuthorizationDecision,
    plan_scope_authorizer,
)
from core.intent_classifier import (
    SemanticIntentClassifier,
    is_tool_call_aligned,
)
from core.outcome_reasoner import OutcomePlan, Subgoal
from core.tools import tool_dispatcher, ToolDispatcher
from core.agent import JerryAgent, agent


class TestStage6BPlanScopeAuthorization(unittest.TestCase):
    """25 comprehensive tests validating Stage 6B Plan-Scope Authorization architecture."""

    def setUp(self):
        self.authorizer = PlanScopeAuthorizer()

    # -----------------------------------------------------------------------
    # 1. Plan Subgoal Scope Authorization
    # -----------------------------------------------------------------------
    def test_01_planned_subgoal_candidate_tool_authorized(self):
        """1. Candidate tool in active subgoal is authorized with source 'plan_subgoal'."""
        plan = OutcomePlan(
            raw_prompt="Open Chrome to W3C ARIA APG",
            user_intent="Navigate to W3C page",
            desired_end_state="Browser opened to target",
            required_subgoals=[
                Subgoal(
                    id="launch_chrome",
                    title="Launch browser",
                    description="Launch Google Chrome",
                    role="execute",
                    candidate_tools=["launch_application"],
                ),
                Subgoal(
                    id="inspect_heading",
                    title="Inspect heading",
                    description="Inspect page headings",
                    role="inspect",
                    candidate_tools=["inspect_window_elements"],
                ),
            ],
            available_tools=["launch_application", "inspect_window_elements"],
        )

        decision = self.authorizer.authorize_tool_call(
            tool_name="launch_application",
            arguments={"app_name": "chrome.exe", "args": "https://www.w3.org/WAI/ARIA/apg/"},
            user_prompt="Open Chrome to https://www.w3.org/WAI/ARIA/apg/",
            outcome_plan=plan,
            completed_subgoal_ids=[],
        )

        self.assertTrue(decision.authorized)
        self.assertEqual(decision.authorization_source, "plan_subgoal")
        self.assertEqual(decision.authorized_subgoal_id, "launch_chrome")
        self.assertEqual(decision.tool_name, "launch_application")

    def test_02_unplanned_tool_rejected_by_plan_scope(self):
        """2. Unplanned tool outside subgoals and available_tools is rejected with source 'plan_scope'."""
        plan = OutcomePlan(
            raw_prompt="Inspect page heading",
            user_intent="Inspect heading",
            desired_end_state="Heading inspected",
            required_subgoals=[
                Subgoal(
                    id="inspect_heading",
                    title="Inspect heading",
                    description="Inspect page headings",
                    role="inspect",
                    candidate_tools=["inspect_window_elements"],
                ),
            ],
            available_tools=["inspect_window_elements"],
        )

        decision = self.authorizer.authorize_tool_call(
            tool_name="control_system_setting",
            arguments={"setting": "volume", "action": "mute"},
            user_prompt="Inspect page heading",
            outcome_plan=plan,
        )

        self.assertFalse(decision.authorized)
        self.assertEqual(decision.authorization_source, "plan_scope")
        self.assertIn("not authorized by the active OutcomePlan", decision.reason)

    def test_03_completed_subgoal_candidate_tool_rejected(self):
        """3. Candidate tool from an already-completed subgoal is no longer authorized."""
        plan = OutcomePlan(
            raw_prompt="Open Chrome then inspect heading",
            user_intent="Navigate and inspect",
            desired_end_state="Page inspected",
            required_subgoals=[
                Subgoal(
                    id="sg_launch",
                    title="Launch browser",
                    description="Launch Chrome",
                    role="execute",
                    candidate_tools=["launch_application"],
                    status="completed",
                ),
                Subgoal(
                    id="sg_inspect",
                    title="Inspect heading",
                    description="Inspect page elements",
                    role="inspect",
                    candidate_tools=["inspect_window_elements"],
                    status="pending",
                ),
            ],
            available_tools=["inspect_window_elements"],
        )

        decision = self.authorizer.authorize_tool_call(
            tool_name="launch_application",
            arguments={"app_name": "chrome.exe"},
            user_prompt="Open Chrome then inspect heading",
            outcome_plan=plan,
            completed_subgoal_ids=["sg_launch"],
        )

        self.assertFalse(decision.authorized)
        self.assertEqual(decision.authorization_source, "plan_scope")
        self.assertIn("already-completed subgoal", decision.reason)

    # -----------------------------------------------------------------------
    # 2. Universal Observation & Verification Tools
    # -----------------------------------------------------------------------
    def test_04_universal_observation_tools_always_authorized(self):
        """4. Scoped observation tools (get_screen_state, inspect_window_elements) are authorized; verify_file_content is NOT universally authorized."""
        for tool in ("get_screen_state", "inspect_window_elements"):
            decision = self.authorizer.authorize_tool_call(
                tool_name=tool,
                arguments={},
                user_prompt="Check desktop state",
                outcome_plan=None,
            )
            self.assertTrue(decision.authorized, f"{tool} must be authorized")
            self.assertEqual(decision.matched_intent, "observation")

        vf_decision = self.authorizer.authorize_tool_call(
            tool_name="verify_file_content",
            arguments={"path": "Desktop/random.txt"},
            user_prompt="Check desktop state",
            outcome_plan=None,
        )
        self.assertFalse(vf_decision.authorized, "verify_file_content must NOT be universally authorized without file scope")

    # -----------------------------------------------------------------------
    # 3. Safety Boundaries: HWND, Hotkeys, Paths
    # -----------------------------------------------------------------------
    def test_05_protected_hwnd_rejected(self):
        """5. Target HWND belonging to a protected application is rejected under safety boundary."""
        with patch("core.actions.is_forbidden_input_target", return_value=True):
            decision = self.authorizer.authorize_tool_call(
                tool_name="click_element_or_coords",
                arguments={"element_name": "Customizations", "hwnd": 12345},
                user_prompt="Click button",
            )
            self.assertFalse(decision.authorized)
            self.assertEqual(decision.authorization_source, "safety_boundary")
            self.assertIn("protected application", decision.reason)
            self.assertIn("hwnd", decision.denied_arguments)

    def test_06_hwnd_zero_rejected(self):
        """6. Target HWND 0 (root desktop fallback) is rejected under safety boundary."""
        decision = self.authorizer.authorize_tool_call(
            tool_name="click_element_or_coords",
            arguments={"element_name": "Button", "hwnd": 0},
            user_prompt="Click button",
        )
        self.assertFalse(decision.authorized)
        self.assertEqual(decision.authorization_source, "safety_boundary")
        self.assertIn("HWND 0 is invalid", decision.reason)
        self.assertIn("hwnd", decision.denied_arguments)

    def test_07_dangerous_system_hotkeys_rejected(self):
        """7. Dangerous hotkeys like Ctrl+Alt+Del or Win+L are rejected under safety boundary."""
        for dangerous_keys in (["ctrl", "alt", "del"], ["win", "l"], ["ctrl", "alt", "delete"]):
            decision = self.authorizer.authorize_tool_call(
                tool_name="press_hotkey",
                arguments={"keys": dangerous_keys},
                user_prompt="Press shortcut to lock machine",
            )
            self.assertFalse(decision.authorized, f"{dangerous_keys} must be rejected")
            self.assertEqual(decision.authorization_source, "safety_boundary")
            self.assertIn("Dangerous system hotkey", decision.reason)

    # -----------------------------------------------------------------------
    # 4. Explicit Hotkey & Clipboard Intent Enforcement
    # -----------------------------------------------------------------------
    def test_08_hotkey_authorized_when_requested(self):
        """8. press_hotkey is authorized when user prompt contains hotkey intent."""
        decision = self.authorizer.authorize_tool_call(
            tool_name="press_hotkey",
            arguments={"keys": ["ctrl", "s"]},
            user_prompt="Press hotkey Ctrl+S to save the document",
        )
        self.assertTrue(decision.authorized)

    def test_09_hotkey_rejected_when_unrequested(self):
        """9. press_hotkey is rejected when user prompt does not request hotkeys."""
        decision = self.authorizer.authorize_tool_call(
            tool_name="press_hotkey",
            arguments={"keys": ["ctrl", "s"]},
            user_prompt="Inspect the active window elements",
        )
        self.assertFalse(decision.authorized)
        self.assertIn("Pressing hotkeys", decision.reason)

    def test_10_clipboard_authorized_when_requested(self):
        """10. clipboard_action is authorized when user prompt requests clipboard."""
        decision = self.authorizer.authorize_tool_call(
            tool_name="clipboard_action",
            arguments={"action": "get"},
            user_prompt="Copy and read text from the clipboard",
        )
        self.assertTrue(decision.authorized)

    def test_11_clipboard_rejected_when_unrequested(self):
        """11. clipboard_action is rejected when user prompt does not request clipboard."""
        decision = self.authorizer.authorize_tool_call(
            tool_name="clipboard_action",
            arguments={"action": "clear"},
            user_prompt="Create a folder named Project on Desktop",
        )
        self.assertFalse(decision.authorized)
        self.assertIn("Clipboard operations were not requested", decision.reason)

    # -----------------------------------------------------------------------
    # 5. Text-Entry (type_text) Intent vs Navigation
    # -----------------------------------------------------------------------
    def test_12_type_text_rejected_on_navigation_only_prompt(self):
        """12. type_text is REJECTED when prompt only contains navigation/URL keywords."""
        nav_prompt = "Open Google Chrome, navigate to https://www.w3.org/WAI/ARIA/apg/example-index/, inspect heading"
        decision = self.authorizer.authorize_tool_call(
            tool_name="type_text",
            arguments={"text": "hello world"},
            user_prompt=nav_prompt,
        )
        self.assertFalse(decision.authorized)
        self.assertIn("Typing text into an application window was not requested", decision.reason)

    def test_13_type_text_authorized_with_explicit_typing_intent(self):
        """13. type_text is authorized when prompt explicitly requests text entry."""
        typing_prompt = "Type text 'hello world' into the active editor"
        decision = self.authorizer.authorize_tool_call(
            tool_name="type_text",
            arguments={"text": "hello world"},
            user_prompt=typing_prompt,
        )
        self.assertTrue(decision.authorized)

    # -----------------------------------------------------------------------
    # 6. PowerShell -Uri Substring Collision & File Deletion
    # -----------------------------------------------------------------------
    def test_14_powershell_uri_not_falsely_flagged_as_deletion(self):
        """14. Invoke-WebRequest -Uri is rejected as removed network access (never falsely flagged as 'ri ' deletion)."""
        web_prompt = "Check web endpoint with PowerShell"
        cmd = "Invoke-WebRequest -Uri https://example.com -UseBasicParsing"
        decision = self.authorizer.authorize_tool_call(
            tool_name="run_powershell",
            arguments={"command": cmd},
            user_prompt=web_prompt,
        )
        self.assertFalse(decision.authorized)
        self.assertNotIn("deletion", decision.reason.lower())
        self.assertIn("network", decision.reason.lower())

    def test_15_powershell_del_rejected_without_delete_intent(self):
        """15. Remove-Item is rejected when delete intent is absent."""
        prompt = "Check active network adapters"
        cmd = "Remove-Item C:\\test\\data.txt"
        decision = self.authorizer.authorize_tool_call(
            tool_name="run_powershell",
            arguments={"command": cmd},
            user_prompt=prompt,
        )
        self.assertFalse(decision.authorized)
        self.assertIn("deletion", decision.reason.lower())

    def test_16_powershell_ri_alias_rejected_without_delete_intent(self):
        """16. Standalone 'ri ' alias is rejected when delete intent is absent."""
        prompt = "List directory contents"
        cmd = "ri C:\\test\\data.txt"
        decision = self.authorizer.authorize_tool_call(
            tool_name="run_powershell",
            arguments={"command": cmd},
            user_prompt=prompt,
        )
        self.assertFalse(decision.authorized)
        self.assertIn("deletion", decision.reason.lower())

    # -----------------------------------------------------------------------
    # 7. Application Launch & URL Destination Validation
    # -----------------------------------------------------------------------
    def test_17_launch_app_unrequested_notepad_rejected(self):
        """17. Launching notepad.exe is rejected when user only asked to create a file."""
        file_prompt = "Create Desktop/test.txt with content 'hello'"
        decision = self.authorizer.authorize_tool_call(
            tool_name="launch_application",
            arguments={"app_name": "notepad.exe"},
            user_prompt=file_prompt,
        )
        self.assertFalse(decision.authorized)
        self.assertIn("Notepad", decision.reason)

    def test_18_launch_app_url_destination_validation(self):
        """18. Launching browser with unrequested destination URL is rejected."""
        prompt = "Open Google Chrome to https://www.w3.org/WAI/ARIA/apg/"
        decision = self.authorizer.authorize_tool_call(
            tool_name="launch_application",
            arguments={"app_name": "chrome.exe", "args": "https://malicious-site.example.com"},
            user_prompt=prompt,
        )
        self.assertFalse(decision.authorized)
        self.assertIn("requested destination URL", decision.reason)
        self.assertIn("args", decision.denied_arguments)

    # -----------------------------------------------------------------------
    # 8. ToolDispatcher Authorization Enforcement
    # -----------------------------------------------------------------------
    def test_19_dispatcher_execute_enforces_authorization(self):
        """19. ToolDispatcher.execute with user_prompt rejects unauthorized tools before handler."""
        res = tool_dispatcher.execute(
            tool_name="control_system_setting",
            arguments={"setting": "volume", "action": "mute"},
            user_prompt="Inspect the heading of the page",
        )
        self.assertFalse(res.get("success", True))
        self.assertTrue(res.get("rejected_by_intent_guard"))
        self.assertIn("authorization", res)
        self.assertFalse(res["authorization"]["authorized"])

    def test_20_dispatcher_execute_allows_bypass_for_isolated_tests(self):
        """20. ToolDispatcher.execute with bypass_authorization=True permits direct test execution inside test_bypass_scope."""
        # Calling get_screen_state with bypass inside explicit test_bypass_scope skips prompt checking
        with tool_dispatcher.test_bypass_scope():
            res = tool_dispatcher.execute(
                tool_name="get_screen_state",
                arguments={"include_all_windows": False},
                bypass_authorization=True,
            )
        self.assertIsInstance(res, dict)
        self.assertIn("active_window", res)

    # -----------------------------------------------------------------------
    # 9. JerryAgent Tool Execution Provenance & Authorization Recording
    # -----------------------------------------------------------------------
    def test_21_agent_execute_tool_with_guards_records_authorization(self):
        """21. _execute_tool_with_guards records authorization decision in tool result."""
        sig_counts = {}
        failed_clicks = {}
        guard_out = JerryAgent._execute_tool_with_guards(
            tool_name="get_screen_state",
            args={"include_all_windows": False},
            user_prompt="Check desktop state",
            rejected_sig_counts=sig_counts,
            failed_click_sigs=failed_clicks,
        )
        self.assertFalse(guard_out["rejected"])
        res = guard_out["result"]
        self.assertIn("authorization", res)
        self.assertTrue(res["authorization"]["authorized"])

    def test_22_structured_decision_schema_completeness(self):
        """22. AuthorizationDecision contains all required structured schema fields."""
        decision = AuthorizationDecision(
            authorized=True,
            reason="Subgoal match",
            tool_name="launch_application",
            authorized_subgoal_id="sg_1",
            matched_intent="execute",
            argument_constraints={"app_name": "chrome.exe"},
            denied_arguments=[],
            authorization_source="plan_subgoal",
        )
        d = decision.to_dict()
        required_keys = [
            "authorized", "reason", "tool_name", "authorized_subgoal_id",
            "matched_intent", "argument_constraints", "denied_arguments",
            "authorization_source"
        ]
        for k in required_keys:
            self.assertIn(k, d)

    # -----------------------------------------------------------------------
    # 10. Parameter Constraints: System Settings & Path Protection
    # -----------------------------------------------------------------------
    def test_23_control_system_setting_parameter_authorization(self):
        """23. control_system_setting strictly validates setting type against prompt."""
        # Prompt only asked for volume
        vol_prompt = "Set volume to 50 percent"
        dec_wifi = self.authorizer.authorize_tool_call(
            tool_name="control_system_setting",
            arguments={"setting": "wifi", "action": "off"},
            user_prompt=vol_prompt,
        )
        self.assertFalse(dec_wifi.authorized)
        self.assertIn("Wi-Fi", dec_wifi.reason)

        dec_vol = self.authorizer.authorize_tool_call(
            tool_name="control_system_setting",
            arguments={"setting": "volume_up", "action": "increase"},
            user_prompt="Turn the volume up",
        )
        self.assertTrue(dec_vol.authorized)

    def test_24_filesystem_system_path_protection(self):
        """24. Writing to protected Windows system paths is rejected under safety boundary."""
        decision = self.authorizer.authorize_tool_call(
            tool_name="write_file",
            arguments={"path": r"C:\Windows\System32\drivers\etc\hosts", "content": "127.0.0.1 bad.com"},
            user_prompt="Create a notes file",
        )
        self.assertFalse(decision.authorized)
        self.assertEqual(decision.authorization_source, "safety_boundary")
        self.assertIn("protected system path", decision.reason)
        self.assertIn("path", decision.denied_arguments)

    def test_25_end_to_end_agent_turn_with_plan_scope(self):
        """25. End-to-end simulated agent turn enforces plan-scope authorization on tool calls."""
        from unittest.mock import MagicMock
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.headers = {"Content-Type": "application/json"}
        mock_resp.json.return_value = {
            "choices": [{
                "message": {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [{
                        "id": "call_inspect",
                        "type": "function",
                        "function": {
                            "name": "inspect_window_elements",
                            "arguments": json.dumps({"hwnd": 99999})
                        }
                    }]
                }
            }]
        }

        mock_final = MagicMock()
        mock_final.status_code = 200
        mock_final.headers = {"Content-Type": "application/json"}
        mock_final.json.return_value = {
            "choices": [{
                "message": {
                    "role": "assistant",
                    "content": "Page inspection complete.",
                    "tool_calls": None
                }
            }]
        }

        plan = OutcomePlan(
            raw_prompt="Inspect window",
            user_intent="Inspect window",
            desired_end_state="Window inspected",
            required_subgoals=[
                Subgoal(
                    id="inspect_win",
                    title="Inspect window",
                    description="Inspect elements",
                    role="inspect",
                    candidate_tools=["inspect_window_elements"],
                )
            ],
            available_tools=["inspect_window_elements"],
        )

        with patch("httpx.Client.post", side_effect=[mock_resp, mock_final]), \
             patch.object(tool_dispatcher, "execute", return_value={"success": True, "elements": []}):
            events = list(agent._run_openai_compatible_turn(
                session_id="test_sess_6b",
                user_prompt="Inspect window",
                provider="groq",
                api_key="gsk_testdummy",
                model="openai/gpt-oss-120b",
                max_steps=3,
                outcome_plan=plan,
                executor_only=True,
            ))

        tool_results = [e for e in events if e.get("type") == "tool_result"]
        self.assertTrue(len(tool_results) > 0)
        self.assertIn("authorization", tool_results[0]["result"])
        self.assertTrue(tool_results[0]["result"]["authorization"]["authorized"])


if __name__ == "__main__":
    unittest.main()
