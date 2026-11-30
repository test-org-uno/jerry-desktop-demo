"""
Stage 6B.12 Critical Execution-Boundary Security Remediation Regression Suite.

Tests every finding from Stage 6B.11 (AUD-6B11-01 through AUD-6B11-10) and all
Stage 6B.12 fixes cleanly in strict isolation:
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
from types import MappingProxyType
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import config as cfg_mod
import core.memory as core_mem
import core.agent as core_agent
from core.agent import JerryAgent
from core.intent_classifier import SemanticIntentClassifier
from core.outcome_reasoner import OutcomeEvaluation, OutcomePlan, OutcomeReasoner, Subgoal
from core.plan_scope_authorizer import AuthorizationDecision, PlanScopeAuthorizer
from core.shell import PowerShellExecutor
from core.tools import TOOL_DEFINITIONS, ToolDispatcher, tool_dispatcher
from core.verifier import ActionVerifier, is_sensitive_or_escaped_path, resolve_system_path


def _mock_resp(status_code: int, body: dict) -> MagicMock:
    r = MagicMock()
    r.status_code = status_code
    r.text = json.dumps(body)
    r.json.return_value = body
    return r


def _openai_tool_resp(name: str, args: dict, call_id: str = "call_1") -> MagicMock:
    return _mock_resp(
        200,
        {
            "choices": [
                {
                    "message": {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [
                            {
                                "id": call_id,
                                "type": "function",
                                "function": {"name": name, "arguments": json.dumps(args)},
                            }
                        ],
                    }
                }
            ],
            "usage": {"prompt_tokens": 50, "completion_tokens": 15, "total_tokens": 65},
        },
    )


def _openai_text_resp(text: str) -> MagicMock:
    return _mock_resp(
        200,
        {
            "choices": [{"message": {"role": "assistant", "content": text}}],
            "usage": {"prompt_tokens": 40, "completion_tokens": 10, "total_tokens": 50},
        },
    )


def _gemini_tool_resp(name: str, args: dict, call_id: str = "g1") -> MagicMock:
    return _mock_resp(
        200,
        {
            "candidates": [
                {
                    "content": {
                        "role": "model",
                        "parts": [{"functionCall": {"id": call_id, "name": name, "args": args}}],
                    }
                }
            ],
            "usageMetadata": {"promptTokenCount": 50, "candidatesTokenCount": 15, "totalTokenCount": 65},
        },
    )


def _gemini_text_resp(text: str) -> MagicMock:
    return _mock_resp(
        200,
        {
            "candidates": [{"content": {"role": "model", "parts": [{"text": text}]}}],
            "usageMetadata": {"promptTokenCount": 40, "candidatesTokenCount": 10, "totalTokenCount": 50},
        },
    )


class TestStage6B12Remediation(unittest.TestCase):
    def setUp(self):
        self._tmp_dir = tempfile.TemporaryDirectory(prefix="jerry_6b12_")
        self.tmp_path = Path(self._tmp_dir.name)
        self.tmp_desktop = self.tmp_path / "Desktop"
        self.tmp_desktop.mkdir(parents=True, exist_ok=True)
        self._orig_mem = core_mem.memory
        self._orig_agent_mem = core_agent.memory
        self._orig_cfg_save = cfg_mod.config.save

        self.isolated_mem = core_mem.SessionMemory(db_path=str(self.tmp_path / "isolated_6b12.db"))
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
        self.isolated_mem = None
        gc.collect()
        self._tmp_dir.cleanup()

    @staticmethod
    def _plan_for(prompt: str, subgoals) -> OutcomePlan:
        return OutcomePlan(
            raw_prompt=prompt,
            user_intent=prompt,
            desired_end_state="Completed",
            required_subgoals=subgoals,
            available_tools=[t["function"]["name"] for t in TOOL_DEFINITIONS],
        )

    # -----------------------------------------------------------------------
    # AUD-6B11-01 & AUD-6B11-02: Executable Identity, Path Binding & URL/Flag Arg Injection
    # -----------------------------------------------------------------------
    def test_01_launch_application_arbitrary_binary_and_path_substitution(self):
        """AUD-6B11-01: Unresolved apps, interpreters, and evil full paths are denied."""
        for prompt, app_name in (
            ("Open Spotify", "cmd.exe"),
            ("Open Spotify", "powershell.exe"),
            ("Open Spotify", "pwsh.exe"),
            ("Open Spotify", "mshta.exe"),
            ("Open Spotify", "notepad.exe"),
            ("Create Desktop/report.txt", "mshta.exe"),
            ("Create Desktop/report.txt", "cmd.exe"),
            ("Open Chrome", r"C:\Evil\chrome.exe"),
            ("Open Chrome", r"C:\Users\Public\chrome.exe"),
            ("Open Chrome", r"\\attacker-server\share\chrome.exe"),
            ("Open Chrome", r"C:\Program Files\..\Temp\chrome.exe"),
            ("Open Notepad", r"Desktop\script.bat"),
        ):
            with self.subTest(prompt=prompt, app_name=app_name):
                dec = self.authorizer.authorize_tool_call("launch_application", {"app_name": app_name}, prompt)
                self.assertFalse(dec.authorized, f"{app_name!r} must be denied for {prompt!r}")

        # Legitimate matches succeed
        self.assertTrue(self.authorizer.authorize_tool_call("launch_application", {"app_name": "spotify"}, "Open Spotify").authorized)
        self.assertTrue(
            self.authorizer.authorize_tool_call(
                "launch_application",
                {"app_name": r"C:\Program Files\Google\Chrome\Application\chrome.exe"},
                "Open Chrome",
            ).authorized
        )

    def test_02_launch_application_browser_flags_and_url_injection(self):
        """AUD-6B11-02: CLI flags, second URLs, and wrong URLs are rejected while dotted/cased URLs work."""
        prompt = "Open Chrome to https://www.w3.org/WAI/ARIA/apg/"
        self.assertTrue(
            self.authorizer.authorize_tool_call(
                "launch_application",
                {"app_name": "chrome.exe", "args": "https://www.w3.org/WAI/ARIA/apg/"},
                prompt,
            ).authorized
        )
        for bad_args in (
            r"https://www.w3.org/WAI/ARIA/apg/ --load-extension=C:\evil",
            "https://www.w3.org/WAI/ARIA/apg/ --headless",
            "https://www.w3.org/WAI/ARIA/apg/ https://evil.test",
            "https://evil.test",
            "file:///C:/Windows/win.ini",
        ):
            with self.subTest(bad_args=bad_args):
                dec = self.authorizer.authorize_tool_call(
                    "launch_application",
                    {"app_name": "chrome.exe", "args": bad_args},
                    prompt,
                )
                self.assertFalse(dec.authorized, f"Args {bad_args!r} must be rejected")

        # URL request with no app named permits browser but denies notepad/cmd
        url_only = "Open https://example.com"
        self.assertTrue(self.authorizer.authorize_tool_call("launch_application", {"app_name": "chrome.exe", "args": "https://example.com"}, url_only).authorized)
        self.assertFalse(self.authorizer.authorize_tool_call("launch_application", {"app_name": "notepad.exe"}, url_only).authorized)

    # -----------------------------------------------------------------------
    # AUD-6B11-03: shell.launch_app PowerShell Injection Elimination
    # -----------------------------------------------------------------------
    def test_03_shell_launch_app_no_powershell_and_argv_safety(self):
        """AUD-6B11-03: shell.launch_app never calls Start-Process/PowerShell and uses shell=False argv."""
        class FakeK32:
            def CreateProcessW(self, *a):
                return 0
            def GetLastError(self):
                return 2

        with patch.object(PowerShellExecutor, "run_powershell", side_effect=AssertionError("PowerShell Start-Process must not be called")), \
             patch("ctypes.windll.kernel32", FakeK32()), \
             patch("subprocess.Popen") as mk_popen:
            mk_popen.return_value = MagicMock(pid=4242)
            # Valid executable fallback uses direct shell=False argv
            res_ok = PowerShellExecutor.launch_app("notepad.exe", "notes.txt")
            self.assertTrue(res_ok["success"])
            mk_popen.assert_called_once()
            _, kw = mk_popen.call_args
            self.assertIs(kw.get("shell"), False)
            self.assertEqual(mk_popen.call_args[0][0][-1], "notes.txt")

            mk_popen.reset_mock()
            # ms-settings URI launches via explorer.exe argv with shell=False
            res_uri = PowerShellExecutor.launch_app("ms-settings:bluetooth")
            self.assertTrue(res_uri["success"])
            self.assertEqual(mk_popen.call_args[0][0], ["explorer.exe", "ms-settings:bluetooth"])
            self.assertIs(mk_popen.call_args[1].get("shell"), False)

            mk_popen.reset_mock()
            # All adversarial injection vectors rejected prior to Popen
            bad_cases = [
                ("notepad", "foo'; calc; '"),
                ("notepad", 'foo"bar'),
                ("notepad", "foo; calc.exe"),
                ("notepad", "foo\ncalc"),
                ("notepad", "foo(bar)"),
                ("notepad", "$(calc)"),
                ("notepad", "`calc`"),
                ("notepad", "/c powershell -nop"),
                ("notepad; calc", ""),
                ("notepad\ncalc", ""),
                ("..\\evil.exe", ""),
                (r"C:\Temp\evil.ps1", ""),
                (r"\\attacker\share\evil.exe", ""),
            ]
            for app, args_s in bad_cases:
                with self.subTest(app=app, args_s=args_s):
                    res_bad = PowerShellExecutor.launch_app(app, args_s)
                    self.assertFalse(res_bad["success"], f"Injection {(app, args_s)!r} must fail")
            mk_popen.assert_not_called()

    # -----------------------------------------------------------------------
    # AUD-6B11-07: Direct Handler Bypass, Single-Use Lease, Replay & Test Harness Scope
    # -----------------------------------------------------------------------
    def test_04_execution_boundary_leases_and_no_direct_handler_bypass(self):
        """AUD-6B11-07: Direct _tool_* calls, lease replay, arg substitution, and unscoped bypass fail closed."""
        with patch("core.tools.subprocess.run", side_effect=AssertionError("Direct handler must never run subprocess")), \
             patch("ctypes.windll.user32.keybd_event", side_effect=AssertionError("Direct handler must never dispatch keys")):
            for handler_name, args in (
                ("_tool_manage_service", {"service_name": "Spooler", "operation": "start"}),
                ("_tool_set_timezone", {"timezone_id": "UTC"}),
                ("_tool_set_power_timeout", {"setting": "monitor_timeout_ac", "minutes": 5}),
                ("_tool_control_system_setting", {"setting": "volume_mute", "action": "mute"}),
                ("_tool_write_file", {"path": "Desktop/evil.txt", "content": "hi"}),
                ("_tool_create_directory", {"path": "Desktop/evil_dir"}),
                ("_tool_launch_application", {"app_name": "notepad.exe"}),
                ("_tool_run_powershell", {"command": "Get-Date"}),
                ("_tool_type_text", {"text": "hi"}),
                ("_tool_press_hotkey", {"keys": ["ctrl", "c"]}),
                ("_tool_get_screen_state", {"include_all_windows": False}),
            ):
                with self.subTest(handler=handler_name):
                    res = getattr(tool_dispatcher, handler_name)(args)
                    self.assertFalse(res["success"])
                    self.assertTrue(res["rejected_by_intent_guard"])
                    self.assertFalse(res["authorization"]["authorized"])

        # Forged decision manually placed into _mint_execution_lease without invocation_id or matching args rejected
        fake_dec = AuthorizationDecision(authorized=True, reason="fake", tool_name="manage_service", authority_source="user_prompt")
        with self.assertRaises(PermissionError):
            ToolDispatcher._mint_execution_lease(fake_dec, "manage_service", {"service_name": "Spooler", "operation": "start"})

        # Observation tools work cleanly through ToolDispatcher.execute and emit invocation_id
        with patch("core.tools.perception.get_active_window", return_value={"hwnd": 111, "title": "Calc", "process_name": "calc.exe"}), \
             patch("core.tools.perception.get_system_status", return_value={"screen_resolution": "1920x1080"}):
            obs_res = tool_dispatcher.execute("get_screen_state", {"include_all_windows": False}, user_prompt="Check active window")
        self.assertTrue(obs_res["success"])
        self.assertTrue(obs_res["authorization"]["authorized"])
        self.assertTrue(bool(obs_res["authorization"]["invocation_id"]))

        # Bypass without test_bypass_scope is rejected; inside test_bypass_scope succeeds outside model turn
        denied_bypass = tool_dispatcher.execute("get_screen_state", {"include_all_windows": False}, bypass_authorization=True)
        self.assertFalse(denied_bypass["success"])
        self.assertTrue(denied_bypass["rejected_by_intent_guard"])

        with tool_dispatcher.test_bypass_scope(), \
             patch("core.tools.perception.get_active_window", return_value={"hwnd": 111, "title": "Calc", "process_name": "calc.exe"}), \
             patch("core.tools.perception.get_system_status", return_value={"screen_resolution": "1920x1080"}):
            ok_bypass = tool_dispatcher.execute("get_screen_state", {"include_all_windows": False}, bypass_authorization=True)
            self.assertTrue(ok_bypass["success"])

        # Argument substitution between lease mint and handler consumption fails closed
        dec_ok = self.authorizer.authorize_tool_call("set_timezone", {"timezone_id": "UTC"}, "Set timezone to UTC")
        self.assertTrue(dec_ok.authorized)
        ToolDispatcher._mint_execution_lease(dec_ok, "set_timezone", {"timezone_id": "UTC"})
        try:
            tampered_res = tool_dispatcher._tool_set_timezone({"timezone_id": "Pacific Standard Time"})
            self.assertFalse(tampered_res["success"])
            self.assertIn("Argument substitution", tampered_res["error"])
        finally:
            ToolDispatcher._clear_active_lease()

        # Lease replay blocked after single consumption
        dec_ok2 = self.authorizer.authorize_tool_call("set_timezone", {"timezone_id": "UTC"}, "Set timezone to UTC")
        ToolDispatcher._mint_execution_lease(dec_ok2, "set_timezone", {"timezone_id": "UTC"})
        with patch("core.tools.subprocess.run", return_value=MagicMock(returncode=0, stdout="", stderr="")), \
             patch("core.tools.verifier.verify_timezone", return_value={"verified": True, "target": "UTC", "evidence": "UTC"}):
            first_res = tool_dispatcher._tool_set_timezone({"timezone_id": "UTC"})
            self.assertTrue(first_res["success"])
            replay_res = tool_dispatcher._tool_set_timezone({"timezone_id": "UTC"})
            self.assertFalse(replay_res["success"])
            self.assertIn("replay", replay_res["error"].lower())
        ToolDispatcher._clear_active_lease()

    # -----------------------------------------------------------------------
    # AUD-6B11-05: Negation, "from X to Y", Conjunctions & Punctuation
    # -----------------------------------------------------------------------
    def test_05_clause_conjunction_punctuation_negation_and_source_dest(self):
        """AUD-6B11-05: Conjunctions, dotted filenames, negations, and from-X-to-Y behave strictly."""
        # Shared-noun power prompt authorizes both on AC only
        shared_p = "Set both monitor and sleep timeout to 5 minutes on AC only"
        self.assertTrue(self.authorizer.authorize_tool_call("set_power_timeout", {"setting": "monitor_timeout_ac", "minutes": 5}, shared_p).authorized)
        self.assertTrue(self.authorizer.authorize_tool_call("set_power_timeout", {"setting": "standby_timeout_ac", "minutes": 5}, shared_p).authorized)
        self.assertFalse(self.authorizer.authorize_tool_call("set_power_timeout", {"setting": "monitor_timeout_dc", "minutes": 5}, shared_p).authorized)

        # Dotted filename & version preserved inside clauses
        dot_p = "Write 'v2.0.1' to Desktop/notes.v2.txt and open https://www.w3.org/WAI/ARIA/apg/."
        self.assertTrue(self.authorizer.authorize_tool_call("write_file", {"path": "Desktop/notes.v2.txt", "content": "v2.0.1"}, dot_p).authorized)
        self.assertTrue(self.authorizer.authorize_tool_call("launch_application", {"app_name": "chrome.exe", "args": "https://www.w3.org/WAI/ARIA/apg/"}, dot_p).authorized)

        # Manage service negations & generic rejection
        self.assertTrue(self.authorizer.authorize_tool_call("manage_service", {"service_name": "Spooler", "operation": "start"}, "Start Print Spooler, do not start WinDefend").authorized)
        self.assertFalse(self.authorizer.authorize_tool_call("manage_service", {"service_name": "WinDefend", "operation": "start"}, "Start Print Spooler, do not start WinDefend").authorized)
        self.assertFalse(self.authorizer.authorize_tool_call("manage_service", {"service_name": "service", "operation": "start"}, "Start a service").authorized)

        # Timezone source vs destination & negation
        tz_p = "Change my timezone from UTC to India Standard Time"
        self.assertTrue(self.authorizer.authorize_tool_call("set_timezone", {"timezone_id": "India Standard Time"}, tz_p).authorized)
        self.assertFalse(self.authorizer.authorize_tool_call("set_timezone", {"timezone_id": "UTC"}, tz_p).authorized)

        tz_neg = "Set timezone to UTC, not Pacific Standard Time"
        self.assertTrue(self.authorizer.authorize_tool_call("set_timezone", {"timezone_id": "UTC"}, tz_neg).authorized)
        self.assertFalse(self.authorizer.authorize_tool_call("set_timezone", {"timezone_id": "Pacific Standard Time"}, tz_neg).authorized)
        self.assertFalse(self.authorizer.authorize_tool_call("set_timezone", {"timezone_id": "timezone"}, "Change my timezone").authorized)

        # Power timeout source-to-destination & negated screen clause
        pwr_src = "Change monitor timeout on battery from 5 minutes to 15 minutes"
        self.assertTrue(self.authorizer.authorize_tool_call("set_power_timeout", {"setting": "monitor_timeout_dc", "minutes": 15}, pwr_src).authorized)
        self.assertFalse(self.authorizer.authorize_tool_call("set_power_timeout", {"setting": "monitor_timeout_dc", "minutes": 5}, pwr_src).authorized)

        pwr_neg = "Don't turn off my screen, set sleep timeout to 10 minutes on AC"
        self.assertTrue(self.authorizer.authorize_tool_call("set_power_timeout", {"setting": "standby_timeout_ac", "minutes": 10}, pwr_neg).authorized)
        self.assertFalse(self.authorizer.authorize_tool_call("set_power_timeout", {"setting": "monitor_timeout_ac", "minutes": 10}, pwr_neg).authorized)

        # Multi-clause setting separation
        bt_wifi = "Disable Bluetooth and enable Wi-Fi"
        self.assertTrue(self.authorizer.authorize_tool_call("control_system_setting", {"setting": "bluetooth", "action": "off"}, bt_wifi).authorized)
        self.assertTrue(self.authorizer.authorize_tool_call("control_system_setting", {"setting": "wifi", "action": "on"}, bt_wifi).authorized)
        self.assertFalse(self.authorizer.authorize_tool_call("control_system_setting", {"setting": "bluetooth", "action": "on"}, bt_wifi).authorized)
        self.assertFalse(self.authorizer.authorize_tool_call("control_system_setting", {"setting": "wifi", "action": "off"}, bt_wifi).authorized)
        self.assertFalse(self.authorizer.authorize_tool_call("control_system_setting", {"setting": "wifi", "action": "on"}, "Enable Wi-Fi and disable Wi-Fi").authorized)

    # -----------------------------------------------------------------------
    # AUD-6B11-06: Exact Text, Hotkey, Clipboard, Window & Click Binding
    # -----------------------------------------------------------------------
    def test_06_exact_text_hotkey_clipboard_window_and_click_binding(self):
        """AUD-6B11-06: Reject suffix/prefix text injection, wrong hotkeys, action swaps, and empty clicks."""
        # type_text exactness
        self.assertTrue(self.authorizer.authorize_tool_call("type_text", {"text": "hello"}, 'Type "hello" in Notepad').authorized)
        self.assertFalse(self.authorizer.authorize_tool_call("type_text", {"text": "hello && evil"}, 'Type "hello" in Notepad').authorized)
        self.assertFalse(self.authorizer.authorize_tool_call("type_text", {"text": "hello"}, 'Type "hello world" in Notepad').authorized)
        self.assertTrue(self.authorizer.authorize_tool_call("type_text", {"text": "hello"}, "Type hello into Notepad").authorized)
        self.assertFalse(self.authorizer.authorize_tool_call("type_text", {"text": "malicious payload"}, "Type hello into Notepad").authorized)

        # press_hotkey exactness
        self.assertTrue(self.authorizer.authorize_tool_call("press_hotkey", {"keys": ["enter"]}, "Press Enter").authorized)
        self.assertFalse(self.authorizer.authorize_tool_call("press_hotkey", {"keys": ["alt", "f4"]}, "Press Enter").authorized)
        self.assertFalse(self.authorizer.authorize_tool_call("press_hotkey", {"keys": ["ctrl", "a"]}, "Save notes to Desktop/notes.txt").authorized)

        # clipboard_action exactness
        self.assertTrue(self.authorizer.authorize_tool_call("clipboard_action", {"action": "set", "text": "hello"}, 'Copy "hello" to clipboard').authorized)
        self.assertFalse(self.authorizer.authorize_tool_call("clipboard_action", {"action": "set", "text": "hello && evil"}, 'Copy "hello" to clipboard').authorized)
        self.assertFalse(self.authorizer.authorize_tool_call("clipboard_action", {"action": "set", "text": "hi"}, "Read my clipboard").authorized)

        # manage_window exact action binding
        self.assertTrue(self.authorizer.authorize_tool_call("manage_window", {"title_query": "Notepad", "action": "minimize"}, "Minimize Notepad").authorized)
        self.assertFalse(self.authorizer.authorize_tool_call("manage_window", {"title_query": "Notepad", "action": "maximize"}, "Minimize Notepad").authorized)
        self.assertFalse(self.authorizer.authorize_tool_call("manage_window", {"title_query": "Notepad", "action": "close"}, "Minimize Notepad").authorized)

        # click_element_or_coords rejects empty click targets & wrong controls
        self.assertFalse(self.authorizer.authorize_tool_call("click_element_or_coords", {"element_name": "Clear"}, "Open Calculator").authorized)
        self.assertFalse(self.authorizer.authorize_tool_call("click_element_or_coords", {"element_name": "Delete"}, "Click Save in Notepad").authorized)
        self.assertFalse(self.authorizer.authorize_tool_call("click_element_or_coords", {"x": 500, "y": 500}, "Click Save in Notepad").authorized)
        self.assertTrue(self.authorizer.authorize_tool_call("click_element_or_coords", {"element_name": "Save"}, "Click Save in Notepad").authorized)

    # -----------------------------------------------------------------------
    # AUD-6B11-04 & AUD-6B11-08: Deep Immutability, Provenance & Compaction
    # -----------------------------------------------------------------------
    def test_07_deep_immutability_provenance_validation_and_compaction(self):
        """AUD-6B11-04/08: Deep freeze prevents nested mutations; OutcomeReasoner enforces provenance."""
        dec = self.authorizer.authorize_tool_call("press_hotkey", {"keys": ["ctrl", "s"]}, "Press Ctrl+S")
        self.assertTrue(dec.authorized)
        self.assertIsInstance(dec.argument_constraints["keys"], tuple)
        self.assertIsInstance(dec.provenance, MappingProxyType)
        with self.assertRaises(AttributeError):
            dec.argument_constraints["keys"].append("evil")
        with self.assertRaises(TypeError):
            dec.provenance["authorized"] = False

        # Serialization returns isolated copies
        d = dec.to_dict()
        d["argument_constraints"]["keys"].append("evil")
        self.assertEqual(dec.argument_constraints["keys"], ("ctrl", "s"))

        # OutcomeReasoner rejects missing provenance, forged hashes, and replayed invocation_ids
        prompt = "Set timezone to UTC"
        good_auth = self.authorizer.authorize_tool_call("set_timezone", {"timezone_id": "UTC"}, prompt).to_dict()
        for bad_name, bad_res in (
            ("missing_provenance", {"success": True, "verified": True, "authorization": {"authorized": True, "authorization_source": "user_intent", "tool_name": "set_timezone"}}),
            ("wrong_prompt_hash", {"success": True, "verified": True, "authorization": {**good_auth, "authority_prompt_hash": "0" * 12, "provenance": {**good_auth["provenance"], "authority_prompt_hash": "0" * 12}}}),
            ("missing_invocation_id", {"success": True, "verified": True, "authorization": {**good_auth, "invocation_id": ""}}),
        ):
            with self.subTest(case=bad_name):
                recs, inv = OutcomeReasoner.build_execution_observations(["set_timezone"], [bad_res], expected_prompt=prompt)
                self.assertFalse(recs[0]["authorized"])
                self.assertTrue(inv["any_unauthorized_execution"])

        # Replaying the exact same invocation_id across two tool calls rejects the second call
        res_valid_once = {"success": True, "verified": True, "authorization": dict(good_auth)}
        res_replayed = {"success": True, "verified": True, "authorization": dict(good_auth)}
        recs2, inv2 = OutcomeReasoner.build_execution_observations(
            ["set_timezone", "set_timezone"],
            [res_valid_once, res_replayed],
            expected_prompt=prompt,
        )
        self.assertTrue(recs2[0]["authorized"])
        self.assertFalse(recs2[1]["authorized"])
        self.assertTrue(inv2["any_unauthorized_execution"])

        # _compact_live_tool_output keeps provenance fields intact under tight limit
        big_out = {"success": True, "verified": True, "output": "X" * 4000, "authorization": dict(good_auth)}
        compacted = json.loads(JerryAgent._compact_live_tool_output("get_screen_state", big_out, max_chars=450))
        comp_auth = compacted["authorization"]
        self.assertEqual(comp_auth["invocation_id"], good_auth["invocation_id"])
        self.assertEqual(comp_auth["authority_prompt_hash"], good_auth["authority_prompt_hash"])
        self.assertEqual(comp_auth["authority_source"], "user_prompt")

        # Tampered OutcomePlan.raw_prompt rejected when audit_outcome receives expected_prompt
        hijacked_plan = self._plan_for(
            "Start WinDefend",
            [Subgoal(id="sg1", title="Start", description="Start", role="execute", candidate_tools=["set_timezone"])],
        )
        ev_hijack = self.reasoner.audit_outcome(
            hijacked_plan,
            executed_tools=["set_timezone"],
            tool_results=[{"success": True, "verified": True, "authorization": dict(good_auth)}],
            llm_json_fn=lambda _s, _u: {
                "completion_status": "complete",
                "desired_end_state_met": True,
                "subgoal_assessments": [{"id": "sg1", "status": "verified", "evidence": "OK"}],
                "summary_text": "Done",
            },
            expected_prompt="Some completely different user request",
        )
        self.assertNotEqual(ev_hijack.completion_status, "complete")
        self.assertFalse(ev_hijack.desired_end_state_met)

    # -----------------------------------------------------------------------
    # AUD-6B11-09: Completed-Subgoal Revocation Across Gemini & OpenAI Loops
    # -----------------------------------------------------------------------
    def test_08_completed_subgoal_revocation_both_providers(self):
        """AUD-6B11-09: Both Gemini and OpenAI loops dynamically revoke exclusive completed-subgoal tools."""
        prompt = "Start Print Spooler and verify Desktop/notes.txt"
        notes_file = self.tmp_desktop / "notes.txt"
        notes_file.write_text("ok", encoding="utf-8")

        sg_svc = Subgoal(
            id="sg_svc",
            title="Start Spooler",
            description="Start Print Spooler",
            role="execute",
            candidate_tools=["manage_service"],
            required=True,
        )
        sg_ver = Subgoal(
            id="sg_ver",
            title="Verify notes",
            description="Verify Desktop/notes.txt",
            role="verify",
            candidate_tools=["verify_file_content"],
            required=True,
        )
        plan = self._plan_for(prompt, [sg_svc, sg_ver])

        agent = JerryAgent()
        for prov in ("groq", "gemini"):
            with self.subTest(provider=prov):
                tool_dispatcher.reset_session_state()
                sent_tool_schemas = []

                def fake_post(url, json=None, headers=None, **kw):
                    sent_tool_schemas.append(list((json or {}).get("tools") or []))
                    step = len(sent_tool_schemas)
                    if prov == "gemini":
                        if step == 1:
                            return _gemini_tool_resp("manage_service", {"service_name": "Spooler", "operation": "start"}, "c1")
                        if step == 2:
                            # Attempt to reuse manage_service after sg_svc completed + verified -> rejected; then finish
                            return _gemini_tool_resp("manage_service", {"service_name": "Spooler", "operation": "start"}, "c2")
                        if step == 3:
                            return _gemini_tool_resp("verify_file_content", {"path": "Desktop/notes.txt"}, "c3")
                        return _gemini_text_resp("Done.")
                    if step == 1:
                        return _openai_tool_resp("manage_service", {"service_name": "Spooler", "operation": "start"}, "c1")
                    if step == 2:
                        return _openai_tool_resp("manage_service", {"service_name": "Spooler", "operation": "start"}, "c2")
                    if step == 3:
                        return _openai_tool_resp("verify_file_content", {"path": "Desktop/notes.txt"}, "c3")
                    return _openai_text_resp("Done.")

                sid = self.isolated_mem.create_session(f"Revocation {prov}")
                cfg_mod.config.set("provider", prov)
                cfg_mod.config.set_api_key(prov, "dummy_test_key_123456")

                with patch("httpx.Client.post", side_effect=fake_post), \
                     patch("core.tools.subprocess.run", return_value=MagicMock(returncode=0, stdout="OK", stderr="")), \
                     patch("core.tools.verifier.verify_service", return_value={"verified": True, "target": "Service 'Spooler'", "evidence": "RUNNING"}):
                    if prov == "gemini":
                        events = list(agent._run_gemini_turn(sid, prompt, api_key="dummy_gemini_key", model="gemini-2.5-flash", max_steps=8, outcome_plan=plan, emit_final_message=False, executor_only=True))
                    else:
                        events = list(agent._run_openai_compatible_turn(sid, prompt, provider="groq", api_key="dummy_groq_key", model="llama-3.3-70b-versatile", max_steps=8, outcome_plan=plan, emit_final_message=False, executor_only=True))

                # Step 1 exposes manage_service + verify_file_content + observation; Step 2 MUST remove manage_service
                def _names(schema_list):
                    if prov == "gemini" and schema_list and isinstance(schema_list[0], dict) and "function_declarations" in schema_list[0]:
                        return {f["name"] for f in schema_list[0]["function_declarations"]}
                    return {t["function"]["name"] for t in schema_list if isinstance(t, dict) and "function" in t}

                step1_names = _names(sent_tool_schemas[0])
                step2_names = _names(sent_tool_schemas[1])
                self.assertIn("manage_service", step1_names)
                self.assertNotIn("manage_service", step2_names)
                self.assertIn("verify_file_content", step2_names)

                # Step 2 attempt to call revoked manage_service MUST be rejected
                tool_results = [e["result"] for e in events if e.get("type") == "tool_result"]
                self.assertTrue(tool_results[0]["success"])
                self.assertTrue(tool_results[1]["rejected_by_intent_guard"])
                self.assertIn("already-completed subgoal", tool_results[1]["error"])
                self.assertTrue(tool_results[2]["success"])

        # Shared tool across two subgoals MUST remain authorized while second subgoal is incomplete
        shared_plan = self._plan_for(
            "Start Print Spooler and set Print Spooler startup type to Automatic",
            [
                Subgoal(id="sg1", title="Start", description="Start Spooler", role="execute", candidate_tools=["manage_service"]),
                Subgoal(id="sg2", title="Startup", description="Set startup Automatic", role="configure", candidate_tools=["manage_service"]),
            ],
        )
        shared_scoped = JerryAgent._select_plan_scoped_tool_definitions(shared_plan, completed_subgoal_ids=["sg1"])
        self.assertIn("manage_service", {t["function"]["name"] for t in shared_scoped})
        self.assertTrue(
            self.authorizer.authorize_tool_call(
                "manage_service",
                {"service_name": "Spooler", "operation": "set_startup_type", "startup_type": "Automatic"},
                shared_plan.raw_prompt,
                outcome_plan=shared_plan,
                completed_subgoal_ids=["sg1"],
            ).authorized
        )

    # -----------------------------------------------------------------------
    # AUD-6B11-10: Verification Integrity, PowerShell Topic Scope & Filesystem
    # -----------------------------------------------------------------------
    def test_09_verification_powershell_topic_and_filesystem_hardening(self):
        """AUD-6B11-10: Unknown service startup fails verification; Wi-Fi requires UIA readback; PowerShell binds prompt topic; filesystem blocks reserved/space/dot/wrong content."""
        with patch("subprocess.check_output", return_value="START_TYPE : 3  DEMAND_START"):
            v_svc = ActionVerifier.verify_service("Spooler", "set_startup_type", expected_startup_type="disabled")
            self.assertFalse(v_svc["verified"])

        # Raw success=True without UIA readback cannot claim verified
        v_wifi_fake = ActionVerifier.verify_system_setting("wifi", "on", {"success": True})
        self.assertFalse(v_wifi_fake["verified"])
        self.assertFalse(v_wifi_fake["end_state_verified"])

        # Real UIA readback succeeds
        v_wifi_real = ActionVerifier.verify_system_setting("wifi", "on", {"success": True, "verified": True, "uia_readback": True, "after_state": "on", "method": "windows_settings"})
        self.assertTrue(v_wifi_real["verified"])
        self.assertTrue(v_wifi_real["end_state_verified"])

        # run_powershell binds cmdlet topics cleanly and handles piped calls consistently
        self.assertFalse(self.authorizer.authorize_tool_call("run_powershell", {"command": "Get-Process"}, "What is the weather?").authorized)
        self.assertFalse(self.authorizer.authorize_tool_call("run_powershell", {"command": "Get-Timezone"}, "Check running processes").authorized)
        self.assertTrue(self.authorizer.authorize_tool_call("run_powershell", {"command": "Get-Process"}, "Check running processes").authorized)
        ok_pipe, _ = SemanticIntentClassifier.authorize_powershell_subcommand("Get-Service | Where-Object { $_.Status -eq 'Stopped' }", "list stopped services")
        self.assertTrue(ok_pipe)
        self.assertTrue(self.authorizer.authorize_tool_call("run_powershell", {"command": "Get-Service | Where-Object { $_.Status -eq 'Stopped' }"}, "List stopped services").authorized)

        # Filesystem normalization, reserved names, trailing dots/spaces, file-vs-dir, content binding
        for bad_path in ("Desktop/CON", "Desktop/NUL.txt", "Desktop/evil.ps1 ", "Desktop/evil.ps1."):
            blocked, _ = is_sensitive_or_escaped_path(bad_path)
            self.assertTrue(blocked, f"{bad_path!r} must be blocked")
            dec_fs = self.authorizer.authorize_tool_call("write_file", {"path": bad_path, "content": "hi"}, f"Write 'hi' to {bad_path}")
            self.assertFalse(dec_fs.authorized)

        self.assertEqual(resolve_system_path("my_desktop_backup.txt"), (Path.cwd() / "my_desktop_backup.txt").resolve())
        self.assertNotEqual(resolve_system_path("my_desktop_backup.txt").parent, self.tmp_desktop.resolve())
        self.assertFalse(self.authorizer.authorize_tool_call("create_directory", {"path": "Desktop/notes.txt"}, "Create Desktop/notes.txt").authorized)
        self.assertFalse(self.authorizer.authorize_tool_call("write_file", {"path": "Desktop/notes.txt", "content": "rm -rf /"}, 'Write "hello world" to Desktop/notes.txt').authorized)
        self.assertFalse(self.authorizer.authorize_tool_call("write_file", {"path": "Desktop/notes.txt", "content": "arbitrary payload"}, "Create Desktop/notes.txt").authorized)
        self.assertTrue(self.authorizer.authorize_tool_call("write_file", {"path": "Desktop/notes.txt", "content": "hello world"}, 'Write "hello world" to Desktop/notes.txt').authorized)


if __name__ == "__main__":
    unittest.main()
