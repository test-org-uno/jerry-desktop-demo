import os
import sys
import time
import json
import subprocess
import unittest
import win32gui
import win32con
import ctypes
from unittest.mock import patch, MagicMock

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from config import config
from core.agent import agent, is_single_action_request
from core.verifier import verifier
from core.tools import tool_dispatcher
from core.memory import memory

user32 = ctypes.windll.user32

def make_llm_tool_response(name: str, args: dict, tool_call_id: str = "call_1"):
    mock = MagicMock()
    mock.status_code = 200
    mock.json.return_value = {
        "choices": [{
            "message": {
                "role": "assistant",
                "content": None,
                "tool_calls": [{
                    "id": tool_call_id,
                    "type": "function",
                    "function": {"name": name, "arguments": json.dumps(args)}
                }]
            }
        }]
    }
    return mock

def make_llm_message_response(content: str):
    mock = MagicMock()
    mock.status_code = 200
    mock.json.return_value = {
        "choices": [{
            "message": {
                "role": "assistant",
                "content": content,
                "tool_calls": None
            }
        }]
    }
    return mock

class TestMultiStepRegression(unittest.TestCase):
    """
    Regression test suite ensuring verified actions do not prematurely
    terminate multi-step workflows, while preserving zero-LLM fast-path
    for single-action tasks.
    """

    @classmethod
    def setUpClass(cls):
        cls._orig_provider = config.get("provider", "groq")
        cls._orig_key = config.get_api_key("groq")
        config.set("provider", "groq")
        if not config.get_api_key("groq"):
            config.set_api_key("groq", "gsk_testdummykey12345678901234567890")

        # Start a notepad instance for window testing
        cls.process = subprocess.Popen(["notepad.exe"])
        cls.hwnd = None
        start = time.time()
        while time.time() - start < 5.0:
            def enum_cb(h, _):
                if win32gui.IsWindowVisible(h):
                    t = win32gui.GetWindowText(h).strip().lower()
                    if "notepad" in t or "untitled" in t:
                        cls.hwnd = h
            win32gui.EnumWindows(enum_cb, None)
            if cls.hwnd:
                break
            time.sleep(0.2)

        if not cls.hwnd:
            raise RuntimeError("Failed to spawn Notepad for regression tests")

        win32gui.ShowWindow(cls.hwnd, win32con.SW_RESTORE)
        time.sleep(0.3)

    @classmethod
    def tearDownClass(cls):
        config.set("provider", cls._orig_provider)
        if cls._orig_key:
            config.set_api_key("groq", cls._orig_key)
        if cls.hwnd and win32gui.IsWindow(cls.hwnd):
            try:
                win32gui.PostMessage(cls.hwnd, win32con.WM_CLOSE, 0, 0)
            except Exception:
                pass
        if cls.process and cls.process.poll() is None:
            try:
                cls.process.terminate()
            except Exception:
                pass

    def setUp(self):
        if self.hwnd and win32gui.IsWindow(self.hwnd):
            win32gui.ShowWindow(self.hwnd, win32con.SW_RESTORE)
            time.sleep(0.4)

    def tearDown(self):
        time.sleep(0.5)

    def test_01_single_verified_action_terminates(self):
        """1. A single verified action terminates successfully (fast-path optimization)."""
        prompt = "minimize notepad"
        self.assertTrue(is_single_action_request(prompt), "Should be classified as single-action request")

        session_id = memory.create_session("Test Single Action")
        r1 = make_llm_tool_response("manage_window", {"action": "minimize", "hwnd": self.hwnd})

        with patch("httpx.Client.post", return_value=r1):
            events = list(agent.run_turn(session_id, prompt))

        # Collect event types and verification outcomes
        ev_types = [e.get("type") for e in events]
        self.assertIn("user_message", ev_types)
        self.assertIn("tool_start", ev_types)
        self.assertIn("verification", ev_types)
        self.assertIn("tool_result", ev_types)
        self.assertIn("assistant_message", ev_types)

        verif_events = [e for e in events if e.get("type") == "verification"]
        self.assertTrue(any(v.get("passed") is True for v in verif_events))

        # Win32 double check
        self.assertTrue(bool(user32.IsIconic(self.hwnd)), "Window must be minimized")

    def test_02_two_verified_actions_execute_sequentially(self):
        """2. Two verified actions execute sequentially in a multi-step request."""
        prompt = "1. Maximize notepad. 2. Minimize notepad."
        self.assertFalse(is_single_action_request(prompt), "Multi-step request must not be single-action")

        session_id = memory.create_session("Test Two Actions")
        r1 = make_llm_tool_response("manage_window", {"action": "maximize", "hwnd": self.hwnd}, "call_1")
        r2 = make_llm_tool_response("manage_window", {"action": "minimize", "hwnd": self.hwnd}, "call_2")
        r3 = make_llm_message_response("Notepad maximized and minimized successfully.")

        with patch("httpx.Client.post", side_effect=[r1, r2, r3]):
            events = list(agent.run_turn(session_id, prompt))

        tool_starts = [e.get("name") for e in events if e.get("type") == "tool_start"]
        verif_events = [e for e in events if e.get("type") == "verification"]

        # Ensure both actions ran
        self.assertGreaterEqual(len(tool_starts), 2, f"Expected at least 2 tool calls, got: {tool_starts}")
        self.assertGreaterEqual(len(verif_events), 2, f"Expected at least 2 verification events, got: {verif_events}")
        self.assertTrue(all(v.get("passed") for v in verif_events[:2]))

        # Final state should be minimized
        self.assertTrue(bool(user32.IsIconic(self.hwnd)))

    def test_03_three_verified_actions_execute_sequentially(self):
        """3. Three verified actions execute sequentially without premature termination."""
        prompt = "Step 1: Maximize notepad. Step 2: Minimize notepad. Step 3: Restore notepad."
        self.assertFalse(is_single_action_request(prompt))

        session_id = memory.create_session("Test Three Actions")
        r1 = make_llm_tool_response("manage_window", {"action": "maximize", "hwnd": self.hwnd}, "c1")
        r2 = make_llm_tool_response("manage_window", {"action": "minimize", "hwnd": self.hwnd}, "c2")
        r3 = make_llm_tool_response("manage_window", {"action": "restore", "hwnd": self.hwnd}, "c3")
        r4 = make_llm_message_response("Notepad maximized, minimized, and restored.")

        with patch("httpx.Client.post", side_effect=[r1, r2, r3, r4]):
            events = list(agent.run_turn(session_id, prompt))

        verif_events = [e for e in events if e.get("type") == "verification"]
        self.assertGreaterEqual(len(verif_events), 3, f"Expected at least 3 verifications, got: {len(verif_events)}")

        # All 3 verifications should pass
        for v in verif_events[:3]:
            self.assertTrue(v.get("passed"), f"Verification failed: {v}")

        # In the end, window should be restored (neither iconic nor zoomed)
        self.assertFalse(bool(user32.IsIconic(self.hwnd)))
        self.assertFalse(bool(user32.IsZoomed(self.hwnd)))

    def test_04_failed_verification_handled_correctly(self):
        """4. A failed verification is handled correctly without crashing."""
        # Attempt to manage an invalid HWND
        res = tool_dispatcher.execute("manage_window", {"action": "minimize", "hwnd": 99999999})
        self.assertFalse(res["success"])
        self.assertFalse(res["verified"])
        self.assertEqual(res["verification"]["error"], "Window not found")
        self.assertIn("does not reference an active window", res["evidence"])

    def test_05_multi_step_request_does_not_terminate_after_first_verified_action(self):
        """5. Multi-step request does not terminate after its first verified action."""
        prompt = "1. Maximize notepad. 2. Minimize notepad. 3. Restore it."
        self.assertFalse(is_single_action_request(prompt))

        session_id = memory.create_session("Test Benchmark MultiStep")
        r1 = make_llm_tool_response("manage_window", {"action": "maximize", "hwnd": self.hwnd}, "m1")
        r2 = make_llm_tool_response("manage_window", {"action": "minimize", "hwnd": self.hwnd}, "m2")
        r3 = make_llm_tool_response("manage_window", {"action": "restore", "hwnd": self.hwnd}, "m3")
        r4 = make_llm_message_response("All steps completed.")

        with patch("httpx.Client.post", side_effect=[r1, r2, r3, r4]):
            events = list(agent.run_turn(session_id, prompt))

        tool_calls = [e.get("name") for e in events if e.get("type") == "tool_start"]
        verif_targets = [e.get("target") for e in events if e.get("type") == "verification"]

        # Confirm that execution did NOT stop after the first action
        self.assertGreater(len(tool_calls), 1, "Agent must not stop after 1st action in a multi-step request")
        self.assertGreater(len(verif_targets), 1, "Agent must have multiple verified actions")

        # Confirm the final assistant message was yielded
        assistant_msgs = [e for e in events if e.get("type") == "assistant_message"]
        self.assertTrue(len(assistant_msgs) > 0, "Assistant message must conclude the turn")

if __name__ == "__main__":
    unittest.main(verbosity=2)
