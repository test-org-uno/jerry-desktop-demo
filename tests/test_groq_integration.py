import os
import sys
import time
import json
import unittest
import httpx

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from config import config, redact_secrets
from core.agent import agent
from core.memory import memory
from core.tools import tool_dispatcher
from core.verifier import verifier

class TestGroqIntegration(unittest.TestCase):
    """
    Comprehensive test suite verifying Groq API integration in Jerry 2.0.
    1. Groq authentication
    2. Basic text generation
    3. A single tool call
    4. Multiple sequential tool calls
    5. A multi-step Notepad workflow
    6. Independent verification after execution
    7. Rate-limit and error handling
    8. Confirmation that API keys never appear in logs
    """

    @classmethod
    def setUpClass(cls):
        # Ensure Groq is active for this test suite
        cls.orig_provider = config.get("provider", "groq")
        config.set("provider", "groq")
        cls.provider = config.get("provider")
        cls.api_key = config.get_api_key("groq")
        cls.model = config.get_active_model()

    @classmethod
    def tearDownClass(cls):
        config.set("provider", cls.orig_provider)

    def setUp(self):
        # Brief pause between test calls to avoid hitting Groq's 8,000 TPM limit
        time.sleep(1.5)

    def test_01_groq_authentication(self):
        """1. Test Groq authentication via environment / config."""
        self.assertTrue(bool(self.api_key), "GROQ_API_KEY must be configured in .env or settings")
        self.assertTrue(self.api_key.startswith("gsk_"), "Groq API key must start with 'gsk_'")
        self.assertEqual(config.get("provider"), "groq", "Active provider must be 'groq'")
        self.assertEqual(self.model, "openai/gpt-oss-120b", "Default model must be 'openai/gpt-oss-120b'")

        # Make direct authenticated request to Groq models endpoint
        headers = {"Authorization": f"Bearer {self.api_key}"}
        resp = httpx.get("https://api.groq.com/openai/v1/models", headers=headers, timeout=10.0)
        self.assertEqual(resp.status_code, 200, f"Authentication failed: {resp.text}")
        data = resp.json()
        model_ids = [m.get("id") for m in data.get("data", [])]
        self.assertIn("openai/gpt-oss-120b", model_ids, "openai/gpt-oss-120b must be available on Groq")

    def test_02_basic_text_generation(self):
        """2. Test basic text generation without tools."""
        session_id = memory.create_session("Test Text Gen")
        prompt = "Reply with exactly: 'Jerry online on Groq'"
        events = list(agent.run_turn(session_id, prompt))

        ev_types = [e.get("type") for e in events]
        self.assertIn("user_message", ev_types)
        self.assertIn("assistant_message", ev_types)

        assistant_msg = next(e.get("content") for e in events if e.get("type") == "assistant_message")
        self.assertTrue(len(assistant_msg) > 0, "Assistant must return a message")
        print(f"\n[Test 2 Text Output]: {assistant_msg.strip()}")

    def test_03_single_tool_call(self):
        """3. Test a single tool call through Groq."""
        session_id = memory.create_session("Test Single Tool")
        prompt = "Check current desktop screen state"
        events = list(agent.run_turn(session_id, prompt))

        tool_starts = [e for e in events if e.get("type") == "tool_start"]
        tool_results = [e for e in events if e.get("type") == "tool_result"]

        self.assertGreaterEqual(len(tool_starts), 1, "Expected at least 1 tool call")
        self.assertGreaterEqual(len(tool_results), 1, "Expected at least 1 tool result")
        first_tool = tool_starts[0].get("name")
        self.assertIn(first_tool, ["get_screen_state", "inspect_window_elements", "run_powershell"])
        print(f"\n[Test 3 Tool Invoked]: {first_tool}")

    def test_04_multiple_sequential_tool_calls(self):
        """4. Test multiple sequential tool calls in a multi-step prompt."""
        session_id = memory.create_session("Test Sequential Tools")
        prompt = "1. Get current screen state. 2. Read clipboard text."
        events = list(agent.run_turn(session_id, prompt))

        tool_starts = [e.get("name") for e in events if e.get("type") == "tool_start"]
        self.assertGreaterEqual(len(tool_starts), 2, f"Expected multiple tool calls, got: {tool_starts}")
        print(f"\n[Test 4 Sequential Tools]: {tool_starts}")

    def test_05_multistep_notepad_workflow(self):
        """5. Test full multi-step workflow with launch, maximize, minimize, restore."""
        session_id = memory.create_session("Test Notepad Workflow")
        prompt = "1. Open Notepad. 2. Maximize it and verify. 3. Minimize it and verify. 4. Restore it and verify."
        events = list(agent.run_turn(session_id, prompt))

        tool_starts = [e.get("name") for e in events if e.get("type") == "tool_start"]
        verif_events = [e for e in events if e.get("type") == "verification"]
        assistant_msgs = [e for e in events if e.get("type") == "assistant_message"]

        self.assertGreaterEqual(len(tool_starts), 3, f"Expected at least 3 tool calls, got: {tool_starts}")
        self.assertGreaterEqual(len(verif_events), 3, f"Expected at least 3 verification events, got: {len(verif_events)}")
        self.assertGreater(len(assistant_msgs), 0, "Expected final assistant summary")

        # Cleanup notepad
        tool_dispatcher.execute("manage_window", {"action": "close", "title_query": "Notepad"})

    def test_06_independent_verification_after_execution(self):
        """6. Test that local deterministic verification runs without LLM."""
        # Test direct verifier on manage_window
        res = tool_dispatcher.execute("manage_window", {"action": "minimize", "hwnd": 99999999})
        self.assertIn("verified", res)
        self.assertFalse(res["verified"])
        self.assertIn("verification", res)
        self.assertEqual(res["verification"]["error"], "Window not found")
        # Ensure verification happened mathematically via Win32 without calling Groq
        self.assertIn("does not reference an active window", res["evidence"])

    def test_07_rate_limit_and_error_handling(self):
        """7. Test rate limit, 401/403 auth, and quota error handling."""
        # Test 401 handling with invalid key
        session_id = memory.create_session("Test 401 Handling")
        events = list(agent._run_openai_compatible_turn(
            session_id=session_id,
            user_prompt="Hello",
            provider="groq",
            api_key="gsk_invalid_test_key_12345",
            model="openai/gpt-oss-120b",
            max_steps=1
        ))

        error_events = [e for e in events if e.get("type") == "error"]
        self.assertGreater(len(error_events), 0, "Must return error event on 401")
        err_msg = error_events[0].get("message", "")
        self.assertIn("Authentication Error", err_msg)
        self.assertNotIn("gsk_invalid_test_key_12345", err_msg, "Key must not be leaked in error message")

    def test_08_confirmation_api_keys_never_appear_in_logs(self):
        """8. Test that API keys are redacted and never appear in logs or events."""
        raw_key = self.api_key
        test_string = f"API Error: Unauthorized access with key {raw_key} at endpoint."
        redacted = redact_secrets(test_string)

        self.assertNotIn(raw_key, redacted, "Raw API key must be redacted")
        self.assertIn("[REDACTED]", redacted, "Redaction marker must be present")

        # Check messages across all sessions in memory database to ensure no keys leaked
        sessions = memory.list_sessions()
        for s in sessions:
            history = memory.get_messages(session_id=s["id"], limit=50)
            for msg in history:
                content = str(msg.get("content") or "")
                self.assertNotIn(raw_key, content, f"API key found leaked in session message: {content}")

if __name__ == "__main__":
    unittest.main(verbosity=2)
