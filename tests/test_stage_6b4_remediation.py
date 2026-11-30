"""
Stage 6B.4 Security Defect Remediation Adversarial Test Suite.

Covers VULN-6B3-01..04, unresolved/reused HWND validation, conservative
PowerShell policy, coordinate-click bypass prevention, and keyboard target ownership.
Runs 100% isolated with temporary directories and mocked Win32/UIA APIs.
"""

import gc
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import win32gui
import win32process

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import core.actions as actions_module
from core.actions import actions
from core.agent import JerryAgent
from core.memory import SessionMemory
from core.outcome_reasoner import OutcomePlan, OutcomeReasoner, Subgoal
from core.plan_scope_authorizer import PlanScopeAuthorizer
from core.tools import tool_dispatcher


class TestStage6B4SecurityRemediation(unittest.TestCase):
    """Adversarial regression tests for Stage 6B.4 security fixes."""

    def setUp(self):
        self.authorizer = PlanScopeAuthorizer()
        self.reasoner = OutcomeReasoner()
        self._tmp_dir = tempfile.TemporaryDirectory(prefix="jerry_6b4_")
        self.tmp_path = Path(self._tmp_dir.name)
        self.temp_memory = SessionMemory(db_path=self.tmp_path / "isolated_6b4.db")
        tool_dispatcher.clear_active_target()

    def tearDown(self):
        tool_dispatcher.clear_active_target()
        self.temp_memory = None
        gc.collect()
        shutil.rmtree(self._tmp_dir.name, ignore_errors=True)

    # -----------------------------------------------------------------------
    # 1. VULN-6B3-01: Subgoal Authorization Fallthrough Eliminated
    # -----------------------------------------------------------------------
    def test_01_subgoal_listed_but_semantically_unauthorized_powershell_rejected(self):
        """1. run_powershell in candidate_tools cannot bypass semantic intent checks."""
        plan = OutcomePlan(
            raw_prompt="Check system date with PowerShell",
            user_intent="Get system date",
            desired_end_state="Date printed",
            required_subgoals=[
                Subgoal(id="ps", title="Get Date", description="Run Get-Date", role="execute", candidate_tools=["run_powershell"])
            ],
        )
        for bad_cmd in ("Remove-Item C:\\important.txt -Force", "powercfg /setactive balanced", "cmd /c del C:\\x.txt"):
            dec = self.authorizer.authorize_tool_call("run_powershell", {"command": bad_cmd}, plan.raw_prompt, outcome_plan=plan)
            self.assertFalse(dec.authorized, f"Command '{bad_cmd}' must be rejected despite subgoal candidate_tools")

    def test_02_every_tool_semantic_alignment_enforced_despite_subgoal(self):
        """2. control_system_setting, write_file, and create_directory cannot bypass intent via subgoal."""
        plan_vol = OutcomePlan(
            raw_prompt="Mute audio volume",
            user_intent="Mute volume",
            desired_end_state="Muted",
            required_subgoals=[
                Subgoal(id="s1", title="Setting", description="Change setting", role="configure", candidate_tools=["control_system_setting", "write_file", "create_directory"])
            ],
        )
        self.assertFalse(self.authorizer.authorize_tool_call("control_system_setting", {"setting": "wifi", "action": "off"}, plan_vol.raw_prompt, outcome_plan=plan_vol).authorized)
        self.assertFalse(self.authorizer.authorize_tool_call("write_file", {"path": "Desktop/x.txt", "content": "hi"}, plan_vol.raw_prompt, outcome_plan=plan_vol).authorized)
        self.assertFalse(self.authorizer.authorize_tool_call("create_directory", {"path": "Desktop/dir"}, plan_vol.raw_prompt, outcome_plan=plan_vol).authorized)

    # -----------------------------------------------------------------------
    # 2. VULN-6B3-03: Conservative PowerShell Execution Policy
    # -----------------------------------------------------------------------
    def _ps_plan(self) -> OutcomePlan:
        return OutcomePlan(
            raw_prompt="Check system date with PowerShell",
            user_intent="Check date",
            desired_end_state="Date checked",
            required_subgoals=[
                Subgoal(id="ps", title="Date", description="Get-Date", role="execute", candidate_tools=["run_powershell"])
            ],
        )

    def test_03_encoded_powershell_commands_and_aliases_rejected(self):
        """3. -EncodedCommand, -enc, -e, and FromBase64String are rejected."""
        plan = self._ps_plan()
        for cmd in (
            "powershell -EncodedCommand VwByAGkAdABlAA==",
            "powershell -enc VwByAGkAdABlAA==",
            "powershell -e VwByAGkAdABlAA==",
            "[System.Convert]::FromBase64String('QQ==')",
        ):
            dec = self.authorizer.authorize_tool_call("run_powershell", {"command": cmd}, plan.raw_prompt, outcome_plan=plan)
            self.assertFalse(dec.authorized, f"Encoded command '{cmd}' must be rejected")

    def test_04_backtick_obfuscation_rejected(self):
        """4. Backtick obfuscation (Re`move-I`tem) is rejected."""
        plan = self._ps_plan()
        dec = self.authorizer.authorize_tool_call("run_powershell", {"command": "Re`move-I`tem C:\\a.txt"}, plan.raw_prompt, outcome_plan=plan)
        self.assertFalse(dec.authorized)

    def test_05_invoke_expression_and_dynamic_invocation_rejected(self):
        """5. Invoke-Expression, iex, variable assignment + & invocation are rejected."""
        plan = self._ps_plan()
        for cmd in (
            "Invoke-Expression ('Remove' + '-Item C:\\a.txt')",
            "iex 'Get-Date'",
            "$c = 'Remove-Item'; & $c C:\\a.txt",
            "[scriptblock]::Create('Get-Date')",
        ):
            dec = self.authorizer.authorize_tool_call("run_powershell", {"command": cmd}, plan.raw_prompt, outcome_plan=plan)
            self.assertFalse(dec.authorized, f"Dynamic invocation '{cmd}' must be rejected")

    def test_06_nested_commands_script_blocks_and_rm_rd_aliases_rejected(self):
        """6. Subexpressions $(), script blocks {}, and rm/rd aliases are rejected."""
        plan = self._ps_plan()
        for cmd in (
            "Write-Output $(Remove-Item C:\\a.txt)",
            "& { Remove-Item C:\\a.txt }",
            "rm C:\\a.txt",
            "rd C:\\dir",
        ):
            dec = self.authorizer.authorize_tool_call("run_powershell", {"command": cmd}, plan.raw_prompt, outcome_plan=plan)
            self.assertFalse(dec.authorized, f"Nested/alias command '{cmd}' must be rejected")

    def test_07_registry_service_policy_and_process_execution_gated(self):
        """7. Registry, service control, execution policy, and Start-Process are gated."""
        plan = self._ps_plan()
        for cmd in (
            "reg delete HKCU\\Software\\Test /f",
            "Set-ItemProperty HKCU:\\Test -Name V -Value 1",
            "Stop-Service -Name wuauserv -Force",
            "Set-ExecutionPolicy Unrestricted -Force",
            "Start-Process cmd -ArgumentList '/c del C:\\a.txt'",
        ):
            dec = self.authorizer.authorize_tool_call("run_powershell", {"command": cmd}, plan.raw_prompt, outcome_plan=plan)
            self.assertFalse(dec.authorized, f"High-impact command '{cmd}' must be gated")

        # Legitimate safe PowerShell command still works
        dec_ok = self.authorizer.authorize_tool_call("run_powershell", {"command": "Get-Date"}, plan.raw_prompt, outcome_plan=plan)
        self.assertTrue(dec_ok.authorized)

    # -----------------------------------------------------------------------
    # 3. VULN-6B3-02: Coordinate Click Bypass Eliminated
    # -----------------------------------------------------------------------
    def test_08_coordinate_click_replacing_named_save_target_rejected(self):
        """8. Coordinate-only click cannot replace a named Save control."""
        plan = OutcomePlan(
            raw_prompt="Click Save in Notepad",
            user_intent="Click Save",
            desired_end_state="Save clicked",
            required_subgoals=[
                Subgoal(id="cl", title="Click Save", description="Click Save", role="execute", candidate_tools=["click_element_or_coords"])
            ],
        )
        with patch.object(PlanScopeAuthorizer, "_resolve_window_info", return_value={"hwnd": 1001, "title": "Untitled - Notepad", "process_name": "notepad.exe", "pid": 4001}):
            dec = self.authorizer.authorize_tool_call(
                "click_element_or_coords",
                {"x": 150, "y": 250, "hwnd": 1001},
                plan.raw_prompt,
                outcome_plan=plan,
            )
        self.assertFalse(dec.authorized)
        self.assertIn("x", dec.denied_arguments)
        self.assertIn("y", dec.denied_arguments)

    # -----------------------------------------------------------------------
    # 4. VULN-6B3-04 & Unresolved/Reused HWND Ownership
    # -----------------------------------------------------------------------
    def test_09_missing_keyboard_target_rejected(self):
        """9. deliver_text_input and press_hotkey reject missing target_hwnd and no active target."""
        res_type = actions.deliver_text_input("hello", target_hwnd=None)
        self.assertFalse(res_type["success"])
        self.assertTrue(res_type.get("aborted"))
        self.assertIn("foreground fallback is prohibited", res_type["error"].lower())

        res_hk = actions.press_hotkey("ctrl", "s", target_hwnd=None)
        self.assertFalse(res_hk["success"])
        self.assertTrue(res_hk.get("aborted"))
        self.assertIn("foreground fallback is prohibited", res_hk["error"].lower())

    def test_10_wrong_foreground_window_never_receives_keyboard_input(self):
        """10. Even when a non-protected foreground window exists, missing target_hwnd aborts."""
        with patch.object(actions_module.user32, "GetForegroundWindow", return_value=777001), \
             patch.object(actions_module, "is_forbidden_input_target", return_value=False), \
             patch.object(actions_module.user32, "SendInput") as mock_send, \
             patch.object(actions_module.user32, "keybd_event") as mock_keybd:
            res_type = actions.deliver_text_input("secret", target_hwnd=None)
            res_hk = actions.press_hotkey("ctrl", "a", target_hwnd=None)

        self.assertFalse(res_type["success"])
        self.assertFalse(res_hk["success"])
        mock_send.assert_not_called()
        mock_keybd.assert_not_called()

    def test_11_stale_and_reused_hwnd_rejected(self):
        """11. Stale HWND (IsWindow=False) and reused HWND (PID mismatch) are rejected."""
        # Stale HWND
        with patch.object(win32gui, "IsWindow", return_value=False):
            res_stale = actions.deliver_text_input("hi", target_hwnd=555001)
            self.assertFalse(res_stale["success"])
            self.assertIn("stale or closed", res_stale["error"].lower())

        # Reused HWND (tracked PID 4001, live PID 9999)
        with patch.object(win32gui, "IsWindow", return_value=True), \
             patch.object(actions_module, "is_forbidden_input_target", return_value=False), \
             patch.object(win32process, "GetWindowThreadProcessId", return_value=(1, 9999)):
            tool_dispatcher.set_active_target(555002, "notepad", 4001)
            res_reused = actions.deliver_text_input("hi", target_hwnd=555002)
            res_hk_reused = actions.press_hotkey("ctrl", "s", target_hwnd=555002)
        self.assertFalse(res_reused["success"])
        self.assertIn("pid mismatch", res_reused["error"].lower())
        self.assertFalse(res_hk_reused["success"])
        self.assertIn("pid mismatch", res_hk_reused["error"].lower())

    def test_12_mismatched_pid_hwnd_rejected_by_authorizer(self):
        """12. PlanScopeAuthorizer rejects HWND when tracked PID differs from live PID."""
        with patch.object(tool_dispatcher, "get_active_target_info", return_value={"hwnd": 6001, "app": "notepad", "pid": 4001}), \
             patch.object(PlanScopeAuthorizer, "_resolve_window_info", return_value={"hwnd": 6001, "title": "Untitled - Notepad", "process_name": "notepad.exe", "pid": 8888}):
            dec = self.authorizer.authorize_tool_call("type_text", {"text": "hi", "hwnd": 6001}, "Type 'hi' in Notepad")
        self.assertFalse(dec.authorized)
        self.assertIn("pid mismatch", dec.reason.lower())

    def test_13_unresolved_inspection_target_rejected(self):
        """13. Unresolved HWND when expected app is specified fails closed in authorizer."""
        with patch.object(PlanScopeAuthorizer, "_resolve_window_info", return_value=None):
            dec = self.authorizer.authorize_tool_call("inspect_window_elements", {"hwnd": 999999}, "Inspect Google Chrome")
        self.assertFalse(dec.authorized)
        self.assertIn("could not be resolved", dec.reason.lower())
        self.assertIn("hwnd", dec.denied_arguments)

    def test_14_authorization_preserved_through_execution_path(self):
        """14. _execute_tool_with_guards -> ToolDispatcher -> OutcomeReasoner preserves provenance."""
        plan = OutcomePlan(
            raw_prompt="Check active window",
            user_intent="Check active window",
            desired_end_state="Checked",
            required_subgoals=[
                Subgoal(id="obs", title="Observe", description="Get screen state", role="inspect", candidate_tools=["get_screen_state"])
            ],
        )
        sig_counts = {}
        failed_clicks = {}
        with patch.object(tool_dispatcher, "_tool_get_screen_state", return_value={"success": True, "verified": True, "observation_success": True, "evidence_observed": True, "active_window": {"hwnd": 123, "title": "App"}, "evidence": "Observed"}):
            guard_out = JerryAgent._execute_tool_with_guards(
                tool_name="get_screen_state",
                args={"include_all_windows": False},
                user_prompt=plan.raw_prompt,
                rejected_sig_counts=sig_counts,
                failed_click_sigs=failed_clicks,
                outcome_plan=plan,
            )
        self.assertFalse(guard_out["rejected"])
        res = guard_out["result"]
        self.assertTrue(res["authorization"]["authorized"])
        records, inv = self.reasoner.build_execution_observations(["get_screen_state"], [res])
        self.assertTrue(records[0]["authorized"])
        self.assertFalse(inv["any_unauthorized_execution"])


if __name__ == "__main__":
    unittest.main()
