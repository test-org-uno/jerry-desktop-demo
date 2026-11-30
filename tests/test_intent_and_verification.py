import os
import sys
import time
import json
import subprocess
import unittest
from unittest.mock import patch, MagicMock

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from config import config
from core.agent import agent, is_tool_call_aligned
from core.actions import actions
from core.verifier import verifier
from core.tools import tool_dispatcher
from core.memory import memory
import win32gui
import win32con
import uiautomation as auto

class TestIntentAndVerification(unittest.TestCase):
    """
    Regression tests for Intent Accuracy and Verification Improvements:
    1. Power-settings-only requests do not launch Notepad.
    2. Jerry does not invent unrelated tasks (rejects unrequested actions).
    3. Every typing operation verifies the correct expected text.
    4. Power scheme verification is separate from timeout verification.
    5. Multi-step execution remains functional.
    """

    @classmethod
    def setUpClass(cls):
        cls._orig_provider = config.get("provider", "groq")
        cls._orig_key = config.get_api_key("groq")
        config.set("provider", "groq")
        if not config.get_api_key("groq"):
            config.set_api_key("groq", "gsk_testdummykey12345678901234567890")

    @classmethod
    def tearDownClass(cls):
        config.set("provider", cls._orig_provider)
        if cls._orig_key:
            config.set_api_key("groq", cls._orig_key)

    def setUp(self):
        time.sleep(0.5)

    def test_01_power_settings_only_does_not_launch_notepad(self):
        """1. Power-settings-only requests do not launch Notepad or invent tasks."""
        power_prompt = "Turn my settings from power-saving mode to Balanced mode and set my screen timer to never sleep."
        session_id = memory.create_session("Power Settings Intent Test")

        # Simulate LLM turn where an unrequested notepad launch is attempted first, followed by powercfg
        r1 = MagicMock()
        r1.status_code = 200
        r1.json.return_value = {
            "choices": [{
                "message": {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [{
                        "id": "call_1",
                        "type": "function",
                        "function": {"name": "launch_application", "arguments": json.dumps({"app_name": "notepad.exe"})}
                    }]
                }
            }]
        }

        r2 = MagicMock()
        r2.status_code = 200
        r2.json.return_value = {
            "choices": [{
                "message": {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [{
                        "id": "call_2",
                        "type": "function",
                        "function": {"name": "run_powershell", "arguments": json.dumps({"command": "powercfg -setactive 381b4222-f694-41f0-9685-ff5bb260df2e"})}
                    }]
                }
            }]
        }

        r3 = MagicMock()
        r3.status_code = 200
        r3.json.return_value = {
            "choices": [{
                "message": {
                    "role": "assistant",
                    "content": "Power settings updated: power plan set to Balanced mode.",
                    "tool_calls": None
                }
            }]
        }

        with patch("httpx.Client.post", side_effect=[r1, r2, r3]):
            events = list(agent.run_turn(session_id, power_prompt))

        tool_starts = [e.get("name") for e in events if e.get("type") == "tool_start"]
        tool_results = [e.get("result", {}) for e in events if e.get("type") == "tool_result"]
        verifications = [e for e in events if e.get("type") == "verification"]

        # Ensure Notepad attempt was intercepted and rejected
        notepad_verif = [v for v in verifications if "launch_application" in v.get("target", "")]
        self.assertGreater(len(notepad_verif), 0, "Intent guardrail must record verification check on launch_application")
        self.assertFalse(notepad_verif[0].get("passed"), "Guardrail must reject launching Notepad on power prompt")
        self.assertIn("not requested", notepad_verif[0].get("evidence", ""))

        # Ensure Notepad was NOT executed successfully
        for name, res in zip(tool_starts, tool_results):
            if name == "launch_application":
                self.assertFalse(res.get("success"), "Unrequested launch_application must fail")
                self.assertFalse(res.get("verified"), "Unrequested launch_application must not be verified")
            self.assertNotEqual(name, "type_text", "Must NOT call type_text on power settings request")

        # Ensure powercfg succeeded and turn concluded
        power_results = [res for name, res in zip(tool_starts, tool_results) if name == "run_powershell"]
        self.assertGreater(len(power_results), 0, "Must execute powercfg command")
        self.assertTrue(power_results[0].get("success"), "Powercfg command must succeed")

        assistant_msgs = [e for e in events if e.get("type") == "assistant_message"]
        self.assertGreater(len(assistant_msgs), 0, "Assistant must provide completion confirmation")

    def test_02_jerry_does_not_invent_unrelated_tasks(self):
        """2. Intent guardrail rejects unrequested tool calls."""
        power_prompt = "Turn my settings from power-saving mode to Balanced mode and set my screen timer to never sleep."

        # Notepad launch must be rejected
        aligned, reason = is_tool_call_aligned("launch_application", {"app_name": "notepad.exe"}, power_prompt)
        self.assertFalse(aligned, "Launching Notepad on power prompt must be rejected")
        self.assertIn("not requested", reason)

        # Typing text must be rejected
        aligned, reason = is_tool_call_aligned("type_text", {"text": "I woke up early"}, power_prompt)
        self.assertFalse(aligned, "Typing text on power prompt must be rejected")
        self.assertIn("not requested", reason)

        # Managing Notepad must be rejected
        aligned, reason = is_tool_call_aligned("manage_window", {"action": "maximize", "title_query": "Notepad"}, power_prompt)
        self.assertFalse(aligned, "Window management on Notepad on power prompt must be rejected")

        # Powercfg PowerShell command must be aligned
        aligned, reason = is_tool_call_aligned("run_powershell", {"command": "powercfg /s balanced"}, power_prompt)
        self.assertTrue(aligned, "Powercfg command must be accepted for power prompt")

        # In contrast, when user DOES request notepad, it must be aligned
        note_prompt = "Open Notepad and write down my notes"
        aligned, _ = is_tool_call_aligned("launch_application", {"app_name": "notepad.exe"}, note_prompt)
        self.assertTrue(aligned, "Launching Notepad must be accepted when user explicitly requests it")

    def test_03_every_typing_operation_verifies_correct_text(self):
        """3. Every typing operation verifies its own expected text and prior preservation."""
        tool_dispatcher.reset_typing_history()

        # Clean up any lingering notepad instances
        subprocess.run(["powershell", "-NoProfile", "-Command", "Stop-Process -Name notepad -Force -ErrorAction SilentlyContinue"])
        time.sleep(0.3)

        # Launch Notepad via desktop-aware shell.launch_app on WinSta0\Default
        from core.shell import shell
        from core.actions import run_on_interactive_desktop
        from core.perception import perception

        launch_res = shell.launch_app("notepad.exe")
        self.assertTrue(launch_res.get("success"), f"Launch failed: {launch_res}")

        v = verifier.verify_app_launch("notepad.exe", max_wait=4.0)
        self.assertTrue(v.get("verified"), f"Notepad launch failed verification: {v}")
        hwnd = v["hwnd"]

        try:
            act_res = actions.activate_and_focus_window(hwnd)
            self.assertTrue(act_res["success"], f"Activation failed: {act_res}")

            def run_test_typing():
                top = auto.ControlFromHandle(hwnd)
                doc = top.DocumentControl(searchDepth=3)
                doc.SetFocus()
                time.sleep(0.15)
                self.assertTrue(doc.Exists(0, 0), "Notepad document control must exist")

                # 1. Type First Line
                doc.GetValuePattern().SetValue("First sentence of report\n")
                res1 = verifier.verify_text_input(expected_text="First sentence of report")
                self.assertTrue(res1["verified"], f"Line 1 verification failed: {res1}")
                self.assertIn("First sentence of report", res1["evidence"], "Evidence must reference the first sentence")

                # 2. Type Second Line
                doc.GetValuePattern().SetValue("First sentence of report\nSecond distinct sentence\n")
                res2 = verifier.verify_text_input(expected_text="Second distinct sentence", prior_texts=["First sentence of report"])
                self.assertTrue(res2["verified"], f"Line 2 verification failed: {res2}")
                # CRITICAL REQUIREMENT: Line 2 evidence must reference 'Second distinct sentence', NOT 'First sentence'
                self.assertIn("Second distinct sentence", res2["evidence"], "Line 2 evidence must reference its own text, NOT line 1")
                self.assertIn("prior", res2["evidence"], "Line 2 evidence must confirm prior text preserved")

                # 3. Test verification failure when expected text is missing
                res3 = verifier.verify_text_input(expected_text="This sentence was never typed")
                self.assertFalse(res3["verified"], "Verification must fail when text is absent")
                self.assertIn("not found", res3["evidence"])

                # 4. Test failure when prior text was overwritten / deleted
                doc.GetValuePattern().SetValue("Overwritten content without first sentence\nSecond distinct sentence\n")
                res4 = verifier.verify_text_input(expected_text="Second distinct sentence", prior_texts=["First sentence of report"])
                self.assertFalse(res4["verified"], "Verification must fail when prior text is missing")
                self.assertIn("overwritten or missing", res4["evidence"])

                # 5. Test honest reporting when no expected text provided
                res5 = verifier.verify_text_input(expected_text="")
                self.assertFalse(res5["verified"], "Verification must report failure when no text provided")

            run_on_interactive_desktop(run_test_typing)

        finally:
            subprocess.run(["powershell", "-NoProfile", "-Command", "Stop-Process -Name notepad -Force -ErrorAction SilentlyContinue"])

    def test_04_power_scheme_verification_separate_from_timeout_verification(self):
        """4. Power scheme verification is completely separate from timeout verification."""
        # 1. Test scheme verification independently
        v_scheme = verifier.verify_power_scheme("Balanced")
        self.assertEqual(v_scheme["target"], "Power Scheme")
        self.assertIn("scheme", v_scheme["details"])
        self.assertIn("guid", v_scheme["details"])
        self.assertNotIn("standby_ac", v_scheme["details"], "Scheme verification must not include timeout fields")

        # 2. Test timeout verification independently
        v_timeouts = verifier.verify_power_timeouts(standby_ac=0, standby_dc=0, monitor_ac=0, monitor_dc=0)
        self.assertEqual(v_timeouts["target"], "Power Timeouts")
        self.assertIn("standby_ac", v_timeouts["details"])
        self.assertIn("standby_dc", v_timeouts["details"])
        self.assertIn("monitor_ac", v_timeouts["details"])
        self.assertIn("monitor_dc", v_timeouts["details"])
        self.assertNotIn("guid", v_timeouts["details"], "Timeout verification must not include scheme fields")

        # Verify exact numerical readback
        self.assertEqual(v_timeouts["details"]["standby_ac"], 0, "AC standby timeout must be verified as 0")
        self.assertEqual(v_timeouts["details"]["standby_dc"], 0, "DC standby timeout must be verified as 0")
        self.assertEqual(v_timeouts["details"]["monitor_ac"], 0, "AC monitor timeout must be verified as 0")
        self.assertEqual(v_timeouts["details"]["monitor_dc"], 0, "DC monitor timeout must be verified as 0")

    def test_05_multistep_execution_remains_functional(self):
        """5. Multi-step execution remains fully functional."""
        prompt = "1. Check current power scheme. 2. Verify monitor timeout."
        session_id = memory.create_session("Multi-step Power Verification Test")

        r1 = MagicMock()
        r1.status_code = 200
        r1.json.return_value = {
            "choices": [{
                "message": {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [{
                        "id": "c1",
                        "type": "function",
                        "function": {"name": "run_powershell", "arguments": json.dumps({"command": "powercfg /getactivescheme"})}
                    }]
                }
            }]
        }

        r2 = MagicMock()
        r2.status_code = 200
        r2.json.return_value = {
            "choices": [{
                "message": {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [{
                        "id": "c2",
                        "type": "function",
                        "function": {"name": "run_powershell", "arguments": json.dumps({"command": "powercfg /q 381b4222-f694-41f0-9685-ff5bb260df2e SUB_VIDEO VIDEOIDLE"})}
                    }]
                }
            }]
        }

        r3 = MagicMock()
        r3.status_code = 200
        r3.json.return_value = {
            "choices": [{
                "message": {
                    "role": "assistant",
                    "content": "Power scheme is Balanced and monitor timeout is 0 (never sleep).",
                    "tool_calls": None
                }
            }]
        }

        with patch("httpx.Client.post", side_effect=[r1, r2, r3]):
            events = list(agent.run_turn(session_id, prompt))

        tool_starts = [e.get("name") for e in events if e.get("type") == "tool_start"]
        tool_results = [e.get("result", {}) for e in events if e.get("type") == "tool_result"]
        assistant_msgs = [e for e in events if e.get("type") == "assistant_message"]

        self.assertEqual(len(tool_starts), 2, "Must execute both steps in multi-step workflow")
        self.assertEqual(tool_starts, ["run_powershell", "run_powershell"])
        self.assertTrue(all(res.get("success") for res in tool_results), "All multi-step actions must succeed")
        self.assertEqual(len(assistant_msgs), 1, "Must conclude with assistant completion message")
        self.assertIn("Balanced", assistant_msgs[0]["content"])

if __name__ == "__main__":
    unittest.main(verbosity=2)
