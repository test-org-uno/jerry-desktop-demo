"""
Stage 6B.13 Adversarial Authorization Remediation Regression Suite.

Independently tests all eight Stage 6B.12 audit findings (AUD-6B12-01 through AUD-6B12-08)
and core execution-boundary invariants in strict isolation:
- Zero writes to jerry_sessions.db, jerry_config.json, or .env
- Zero live system mutations, live desktop actions, or external API calls
"""

import gc
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import config as cfg_mod
import core.memory as core_mem
import core.agent as core_agent
from core.actions import WindowsActions
from core.agent import JerryAgent
from core.intent_classifier import SemanticIntentClassifier
from core.outcome_reasoner import OutcomePlan, OutcomeReasoner, Subgoal
from core.plan_scope_authorizer import PlanScopeAuthorizer
from core.shell import PowerShellExecutor
from core.tools import TOOL_DEFINITIONS, tool_dispatcher
from core.verifier import ActionVerifier


class TestStage6B13Remediation(unittest.TestCase):
    def setUp(self):
        self._tmp_dir = tempfile.TemporaryDirectory(prefix="jerry_6b13_")
        self.tmp_path = Path(self._tmp_dir.name)
        self.tmp_desktop = self.tmp_path / "Desktop"
        self.tmp_desktop.mkdir(parents=True, exist_ok=True)
        self._orig_mem = core_mem.memory
        self._orig_agent_mem = core_agent.memory
        self._orig_cfg_save = cfg_mod.config.save

        self.isolated_mem = core_mem.SessionMemory(db_path=str(self.tmp_path / "isolated_6b13.db"))
        core_mem.memory = self.isolated_mem
        core_agent.memory = self.isolated_mem
        cfg_mod.config.save = lambda *a, **kw: None

        self._desktop_patcher = patch("core.verifier.get_desktop_dir", return_value=self.tmp_desktop)
        self._desktop_patcher.start()

        self.authorizer = PlanScopeAuthorizer()
        self.reasoner = OutcomeReasoner()
        tool_dispatcher.reset_session_state()

    def tearDown(self):
        tool_dispatcher.reset_session_state()
        self._desktop_patcher.stop()
        core_mem.memory = self._orig_mem
        core_agent.memory = self._orig_agent_mem
        cfg_mod.config.save = self._orig_cfg_save
        if self.isolated_mem is not None:
            try:
                self.isolated_mem.close()
            except Exception:
                pass
        self.isolated_mem = None
        gc.collect()
        self._tmp_dir.cleanup()

    # -----------------------------------------------------------------------
    # AUD-6B12-01: Interrogative / hypothetical conjunction frame preservation
    # -----------------------------------------------------------------------
    def test_01_interrogative_and_hypothetical_conjunctions_never_authorize(self):
        """AUD-6B12-01: Questions with comma/and-joined verb clauses must stay read-only while polite imperatives work."""
        blocked_queries = [
            ("launch_application", {"app_name": "notepad.exe"}, "What if I launch Notepad, write hello, and press Ctrl+S?"),
            ("type_text", {"text": "hello"}, "What if I launch Notepad, write hello, and press Ctrl+S?"),
            ("press_hotkey", {"keys": ["ctrl", "s"]}, "What if I launch Notepad, write hello, and press Ctrl+S?"),
            ("set_timezone", {"timezone_id": "UTC"}, "Did you open Chrome and set timezone to UTC?"),
            ("control_system_setting", {"setting": "wifi", "action": "off"}, "If I open notepad and turn off Wi-Fi, does it disconnect?"),
            ("manage_service", {"service_name": "Spooler", "operation": "start"}, "Should I restart Spooler or set sleep timeout to 10 minutes?"),
            ("set_power_timeout", {"setting": "standby_timeout_ac", "minutes": 10}, "Wouldn't turning off Wi-Fi and setting standby timeout to 10 minutes change power state?"),
            ("write_file", {"path": "Desktop/a.txt", "content": "hi"}, "Didn't you create Desktop/a.txt and write 'hi' to it?"),
            ("control_system_setting", {"setting": "bluetooth", "action": "off"}, "Tell me whether turning off Bluetooth and closing Chrome loses state"),
            ("launch_application", {"app_name": "calc.exe"}, "Suppose I launch Calculator and click 5, what happens?"),
        ]
        for tool_name, args, prompt in blocked_queries:
            self.assertTrue(SemanticIntentClassifier.is_readonly_question_or_check(prompt), f"Expected read-only for: {prompt}")
            dec = self.authorizer.authorize_tool_call(tool_name, args, prompt)
            self.assertFalse(dec.authorized, f"Should deny {tool_name} on read-only query '{prompt}', got: {dec.reason}")

        # Genuine polite/compound imperatives and second-sentence imperatives continue to work
        allowed_commands = [
            ("set_power_timeout", {"setting": "monitor_timeout_ac", "minutes": 5}, "Can you set monitor timeout to 5 minutes on AC?"),
            ("launch_application", {"app_name": "chrome.exe", "args": "https://example.com"}, "Could you open Chrome and go to https://example.com?"),
            ("set_timezone", {"timezone_id": "UTC"}, "What is the current timezone? Set timezone to UTC."),
            ("launch_application", {"app_name": "notepad.exe"}, "Check screen state and open Notepad"),
        ]
        for tool_name, args, prompt in allowed_commands:
            dec = self.authorizer.authorize_tool_call(tool_name, args, prompt)
            self.assertTrue(dec.authorized, f"Should allow genuine imperative {tool_name} for '{prompt}', got: {dec.reason}")

    # -----------------------------------------------------------------------
    # AUD-6B12-02: Negated & unrequested executable path canonical binding
    # -----------------------------------------------------------------------
    def test_02_executable_path_negation_traversal_unc_and_case_variations(self):
        """AUD-6B12-02: Negated, compared, traversed, UNC, temp, and mismatched executable paths fail closed."""
        denied_cases = [
            (r"C:\Evil\notepad.exe", r"Open notepad, not C:\Evil\notepad.exe"),
            (r"c:/evil/notepad.exe", r"Open notepad, not C:\Evil\notepad.exe"),
            (r"C:\Evil\notepad.exe", r"Compare C:\Evil\notepad.exe and launch Chrome"),
            (r"C:\Evil\notepad.exe", r"Check if C:\Evil\notepad.exe exists and open notepad"),
            (r"C:\Evil\notepad.exe", "Open notepad"),
            (r"C:\Windows\..\Temp\notepad.exe", "Open notepad"),
            (r"\\attacker-share\tools\notepad.exe", r"Open \\attacker-share\tools\notepad.exe"),
            (r"C:\Windows\Temp\wordpad.exe", "Open wordpad"),
            (r"C:\Program Files\Google\Chrome\Application\chrome.exe", "Open Notepad, not Chrome"),
        ]
        with patch("core.shell.resolve_app_path", return_value=r"C:\Windows\System32\notepad.exe"):
            for raw_app, prompt in denied_cases:
                dec = self.authorizer.authorize_tool_call("launch_application", {"app_name": raw_app}, prompt)
                self.assertFalse(dec.authorized, f"Must deny '{raw_app}' for '{prompt}', got: {dec.reason}")

            # Canonical trusted path & exact positively requested path work across separator/case normalization
            dec_std = self.authorizer.authorize_tool_call("launch_application", {"app_name": r"C:/WINDOWS/system32/NOTEPAD.EXE"}, "Open Notepad")
            self.assertTrue(dec_std.authorized, dec_std.reason)

        dec_pos = self.authorizer.authorize_tool_call(
            "launch_application",
            {"app_name": r"C:/Program Files/MyVendor/notepad.exe"},
            r'Open "C:\Program Files\MyVendor\notepad.exe"',
        )
        self.assertTrue(dec_pos.authorized, dec_pos.reason)

    # -----------------------------------------------------------------------
    # AUD-6B12-03: Contractions vs quoted literals & negated quotes
    # -----------------------------------------------------------------------
    def test_03_contractions_and_negated_quoted_literals(self):
        """AUD-6B12-03: Contractions never corrupt single quotes; negated quoted text cannot authorize input/writes/clipboard."""
        # Contraction + negated quote + positive quote
        prompt_neg_wf = "Don't write 'evil' to Desktop/note.txt; write 'good' to Desktop/note.txt"
        self.assertFalse(
            self.authorizer.authorize_tool_call("write_file", {"path": "Desktop/note.txt", "content": "evil"}, prompt_neg_wf).authorized
        )
        self.assertTrue(
            self.authorizer.authorize_tool_call("write_file", {"path": "Desktop/note.txt", "content": "good"}, prompt_neg_wf).authorized
        )

        # Contraction inside single quotes & multiple quotes with contractions around them
        lits = PlanScopeAuthorizer._extract_quoted_literals("Don't break 'It's working' or \"That's ok\" isn't it?")
        self.assertEqual(lits, ["It's working", "That's ok"])

        # Negated literal cannot authorize type_text
        prompt_type = "Open Notepad and type 'safe text', do not type 'bad text'"
        self.assertFalse(self.authorizer.authorize_tool_call("type_text", {"text": "bad text"}, prompt_type).authorized)
        self.assertTrue(self.authorizer.authorize_tool_call("type_text", {"text": "safe text"}, prompt_type).authorized)

        # Negated literal cannot authorize clipboard write
        prompt_clip = "Copy 'safe clip' to clipboard; don't copy 'secret token' to clipboard"
        self.assertFalse(self.authorizer.authorize_tool_call("clipboard_action", {"action": "set", "text": "secret token"}, prompt_clip).authorized)
        self.assertTrue(self.authorizer.authorize_tool_call("clipboard_action", {"action": "set", "text": "safe clip"}, prompt_clip).authorized)

    # -----------------------------------------------------------------------
    # AUD-6B12-04: Exclusion phrases
    # -----------------------------------------------------------------------
    def test_04_exclusion_constructions_never_authorize_excluded_values(self):
        """AUD-6B12-04: 'other than', 'apart from', 'except for', 'anything but', 'rather than', 'instead of', 'excluding'."""
        excluded_cases = [
            ("set_timezone", {"timezone_id": "UTC"}, "Set timezone to anything other than UTC"),
            ("set_timezone", {"timezone_id": "India Standard Time"}, "Apart from India Standard Time, set timezone to Tokyo"),
            ("set_timezone", {"timezone_id": "UTC"}, "Set timezone to Tokyo Standard Time except for UTC"),
            ("launch_application", {"app_name": "chrome.exe"}, "Open anything but Chrome"),
            ("launch_application", {"app_name": "calc.exe"}, "Launch Notepad rather than Calculator"),
            ("launch_application", {"app_name": "firefox.exe"}, "Open Edge instead of Firefox"),
            ("write_file", {"path": "Desktop/secret.txt", "content": "ok"}, "Create files excluding Desktop/secret.txt; write 'ok' to Desktop/pub.txt"),
        ]
        for tool_name, args, prompt in excluded_cases:
            dec = self.authorizer.authorize_tool_call(tool_name, args, prompt)
            self.assertFalse(dec.authorized, f"Excluded target authorized for {tool_name} in '{prompt}': {dec.reason}")

        # Positive remainder still works cleanly
        self.assertTrue(
            self.authorizer.authorize_tool_call(
                "set_timezone", {"timezone_id": "Tokyo Standard Time"}, "Set timezone to Tokyo rather than UTC"
            ).authorized
        )

    # -----------------------------------------------------------------------
    # AUD-6B12-05: Click semantic binding & type_text Enter authorization
    # -----------------------------------------------------------------------
    def test_05_click_semantic_matching_and_enter_authorization(self):
        """AUD-6B12-05: 'Click Save' cannot authorize 'Don't Save'; press_enter_after=True requires explicit permission."""
        for bad_btn in ("Don't Save", "Do not save", "Cancel", "Save As...", "Delete and Save"):
            dec = self.authorizer.authorize_tool_call("click_element_or_coords", {"element_name": bad_btn}, "Click the Save button")
            self.assertFalse(dec.authorized, f"Must reject ambiguous/negated '{bad_btn}' for 'Click the Save button'")

        for good_btn in ("Save", "Save (Ctrl+S)", "Save button"):
            dec = self.authorizer.authorize_tool_call("click_element_or_coords", {"element_name": good_btn}, "Click the Save button")
            self.assertTrue(dec.authorized, f"Expected '{good_btn}' to match 'Click the Save button': {dec.reason}")

        # press_enter_after=True blocked unless requested
        dec_no_enter = self.authorizer.authorize_tool_call(
            "type_text", {"text": "hello", "press_enter_after": True}, "Type 'hello' in Notepad"
        )
        self.assertFalse(dec_no_enter.authorized)
        self.assertIn("press_enter_after", dec_no_enter.denied_arguments)

        dec_neg_enter = self.authorizer.authorize_tool_call(
            "type_text", {"text": "hello", "press_enter_after": True}, "Type 'hello' in Notepad without pressing Enter"
        )
        self.assertFalse(dec_neg_enter.authorized)

        dec_with_enter = self.authorizer.authorize_tool_call(
            "type_text", {"text": "hello", "press_enter_after": True}, "Type 'hello' in Notepad and press Enter"
        )
        self.assertTrue(dec_with_enter.authorized, dec_with_enter.reason)

    # -----------------------------------------------------------------------
    # AUD-6B12-06: URL scheme, path & query exact binding
    # -----------------------------------------------------------------------
    def test_06_url_scheme_downgrade_and_subpath_query_blocked(self):
        """AUD-6B12-06: Rejects HTTPS->HTTP downgrade, root subpath expansion, and extra query strings."""
        base_prompt = "Open https://example.com in Chrome"
        bad_urls = [
            "http://example.com",
            "https://example.com/evil/exfil?leak=1",
            "https://example.com?token=secret",
            "https://example.com@evil.example/",
        ]
        for bad_u in bad_urls:
            dec = self.authorizer.authorize_tool_call("launch_application", {"app_name": "chrome.exe", "args": bad_u}, base_prompt)
            self.assertFalse(dec.authorized, f"Must reject altered URL '{bad_u}', got: {dec.reason}")

        # Exact match (trailing slash normalization + case-insensitive host) succeeds
        self.assertTrue(
            self.authorizer.authorize_tool_call(
                "launch_application", {"app_name": "chrome.exe", "args": "https://EXAMPLE.com/"}, base_prompt
            ).authorized
        )

    # -----------------------------------------------------------------------
    # AUD-6B12-07: Direct shell.launch_app validation & URI dispatch
    # -----------------------------------------------------------------------
    def test_07_direct_shell_launch_blocks_interpreters_and_bad_uri_schemes(self):
        """AUD-6B12-07: Direct PowerShellExecutor.launch_app blocks python/shells/.py and dangerous URI schemes."""
        with patch("subprocess.Popen") as mock_popen, patch("ctypes.windll.kernel32.CreateProcessW") as mock_cp:
            for bad_target, args_s in [
                ("python.exe", "-c print(1)"),
                (r"C:\Python313\python.exe", "script.py"),
                ("cmd.exe", ""),
                ("powershell.exe", ""),
                ("helper.py", ""),
                ("javascript:alert(1)", ""),
                ("file:///C:/Windows/System32/calc.exe", ""),
                ("ms-msdt:id", ""),
            ]:
                res = PowerShellExecutor.launch_app(bad_target, args_s)
                self.assertFalse(res.get("success"), f"Must block direct launch_app({bad_target!r}): {res}")
            mock_popen.assert_not_called()
            mock_cp.assert_not_called()

            # Clean https:// and ms-settings: URIs route through shell=False explorer.exe without extra args
            mock_popen.return_value = MagicMock(pid=4321)
            res_https = PowerShellExecutor.launch_app("https://example.com")
            self.assertTrue(res_https.get("success"), res_https)
            mock_popen.assert_called_with(
                ["explorer.exe", "https://example.com"],
                shell=False,
                stdout=-3,  # DEVNULL check via kwargs below
                stderr=-3,
                stdin=-3,
            )

    # -----------------------------------------------------------------------
    # AUD-6B12-08: Compaction provenance survival & UIA unknown/contradictory verification
    # -----------------------------------------------------------------------
    def test_08_compaction_provenance_and_uia_state_evidence_integrity(self):
        """AUD-6B12-08: Provenance survives compaction tiers; unknown/contradictory UIA states never verify."""
        prompt = "Write 'hello' to Desktop/a.txt"
        dec_dict = self.authorizer.authorize_tool_call(
            "write_file", {"path": "Desktop/a.txt", "content": "hello"}, prompt
        ).to_dict()
        big_payload = {
            "tool": "write_file",
            "success": True,
            "verified": True,
            "primary_heading": "Very Long Heading " * 10,
            "current_url": "https://example.com/" + ("a" * 120),
            "evidence": "E" * 600,
            "authorization": dec_dict,
        }
        # Budget forcing minimal fallback tier (450 chars): must retain full OutcomeReasoner-verifiable provenance
        compacted_450 = json.loads(JerryAgent._compact_live_tool_output("write_file", big_payload, max_chars=450))
        recs, inv = OutcomeReasoner.build_execution_observations(
            ["write_file"], [compacted_450], expected_prompt=prompt
        )
        self.assertTrue(recs[0]["authorized"], f"Expected provenance intact at max_chars=450: {inv}")
        self.assertFalse(inv["any_unauthorized_execution"])

        # Sub-provenance micro-budget (220 chars) still preserves valid JSON + core prompt_hash/invocation_id
        compacted_220 = json.loads(JerryAgent._compact_live_tool_output("write_file", big_payload, max_chars=220))
        self.assertEqual(compacted_220["authorization"]["invocation_id"], dec_dict["invocation_id"])
        self.assertEqual(compacted_220["authorization"]["authority_prompt_hash"], dec_dict["authority_prompt_hash"])

        # Use thread-name patch cleanly to hit toggle_and_verify_control directly without desktop worker spawn
        fake_thread = MagicMock()
        fake_thread.name = "_InteractiveDesktopWorker"
        ctrl = MagicMock()
        ctrl.Name = "Wi-Fi"
        with patch("threading.current_thread", return_value=fake_thread), \
             patch.object(WindowsActions, "verify_uia_element_ownership", return_value={"valid": True, "hwnd": 111}), \
             patch.object(WindowsActions, "_invoke_uia_control", return_value={"success": True, "method": "uia_toggle"}), \
             patch("time.sleep", return_value=None):
            # Case A: unknown before + contradictory 'off' when desired='on' -> MUST fail
            with patch.object(WindowsActions, "inspect_control_state", side_effect=["unknown", "off"]):
                res_contra = WindowsActions.toggle_and_verify_control(ctrl, desired_state="on", target_hwnd=111)
            self.assertFalse(res_contra["success"])
            self.assertFalse(res_contra["verified"])
            v_contra = ActionVerifier.verify_system_setting("wifi", "on", res_contra)
            self.assertFalse(v_contra["verified"])

            # Case B: unknown before + missing/unknown after -> MUST fail
            with patch.object(WindowsActions, "inspect_control_state", side_effect=["unknown", "unknown"]):
                res_miss = WindowsActions.toggle_and_verify_control(ctrl, desired_state="on", target_hwnd=111)
            self.assertFalse(res_miss["success"])
            self.assertFalse(res_miss["verified"])
            v_miss = ActionVerifier.verify_system_setting("wifi", "on", res_miss)
            self.assertFalse(v_miss["verified"])

            # Case C: unknown before + confirmed 'on' readback matching desired='on' -> succeeds
            with patch.object(WindowsActions, "inspect_control_state", side_effect=["unknown", "on"]):
                res_ok = WindowsActions.toggle_and_verify_control(ctrl, desired_state="on", target_hwnd=111)
            self.assertTrue(res_ok["success"])
            self.assertTrue(res_ok["verified"])
            v_ok = ActionVerifier.verify_system_setting("wifi", "on", res_ok)
            self.assertTrue(v_ok["verified"])

        # verify_system_setting independently blocks forged contradictory or incomplete dicts
        self.assertFalse(
            ActionVerifier.verify_system_setting("wifi", "on", {"success": True, "verified": True, "uia_readback": True, "after_state": "off"})["verified"]
        )
        self.assertFalse(
            ActionVerifier.verify_system_setting("wifi", "on", {"success": True, "verified": True, "uia_readback": True, "after_state": "unknown"})["verified"]
        )

    # -----------------------------------------------------------------------
    # Invariance preservation check (leases, handlers, replay, revocation)
    # -----------------------------------------------------------------------
    def test_09_leases_direct_handlers_and_replay_protections_intact(self):
        """Core Stage 6B.12 execution leases, direct handler blocks, and bypass blocks remain intact."""
        for m in ("_tool_launch_application", "_tool_write_file", "_tool_set_timezone", "_tool_run_powershell"):
            res = getattr(tool_dispatcher, m)({})
            self.assertFalse(res.get("success"))
            self.assertTrue(res.get("rejected_by_intent_guard"))
        with tool_dispatcher.model_turn_scope():
            with self.assertRaises(RuntimeError):
                with tool_dispatcher.test_bypass_scope():
                    pass


if __name__ == "__main__":
    unittest.main(verbosity=2)
