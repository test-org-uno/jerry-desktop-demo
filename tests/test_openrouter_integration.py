import os
import sys
import time
import json
import unittest
import subprocess
import win32gui
import win32con
import ctypes
from unittest.mock import patch, MagicMock

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from config import (
    config, redact_secrets, discover_openrouter_free_models,
    test_openrouter_connection, mask_key_preview
)
from core.agent import agent, is_single_action_request
from core.memory import memory
from core.verifier import verifier
from core.tools import tool_dispatcher

user32 = ctypes.windll.user32

def make_openrouter_text_response(content: str):
    mock = MagicMock()
    mock.status_code = 200
    mock.headers = {"Content-Type": "application/json"}
    mock.json.return_value = {
        "id": "gen-123456",
        "model": "nvidia/nemotron-3.5-lightning:free",
        "choices": [{
            "message": {
                "role": "assistant",
                "content": content,
                "tool_calls": None
            }
        }]
    }
    return mock

def make_openrouter_tool_response(tool_name: str, args: dict, tool_call_id: str = "call_or_1"):
    mock = MagicMock()
    mock.status_code = 200
    mock.headers = {"Content-Type": "application/json"}
    mock.json.return_value = {
        "id": "gen-123456",
        "model": "nvidia/nemotron-3.5-lightning:free",
        "choices": [{
            "message": {
                "role": "assistant",
                "content": None,
                "tool_calls": [{
                    "id": tool_call_id,
                    "type": "function",
                    "function": {
                        "name": tool_name,
                        "arguments": json.dumps(args)
                    }
                }]
            }
        }]
    }
    return mock


class TestOpenRouterIntegration(unittest.TestCase):
    """
    Comprehensive regression and verification test suite for OpenRouter provider integration.
    Covers:
    1. OpenRouter authentication.
    2. Successful text generation.
    3. Tool/function calling.
    4. Invalid API key handling.
    5. Rate-limit handling.
    6. Model unavailable handling.
    7. Secret redaction.
    8. Provider switching.
    9. Multi-step Notepad benchmark.
    10. Free model discovery.
    """

    def setUp(self):
        self._orig_config = json.loads(json.dumps(config.config))
        self._orig_env = dict(os.environ)
        self.test_key = "sk-or-v1-testkey0123456789testkey0123456789testkey0123456789"
        config.set_api_key("openrouter", self.test_key)
        config.set("provider", "openrouter")
        config.set_active_model("openrouter", "nvidia/nemotron-3.5-lightning:free")

    def tearDown(self):
        config.config = self._orig_config
        config.save()
        os.environ.clear()
        os.environ.update(self._orig_env)

    # 1. OpenRouter Authentication
    def test_01_openrouter_authentication(self):
        """1. Verify OpenRouter authentication headers and connection test helper."""
        # Test success case
        mock_auth_ok = MagicMock()
        mock_auth_ok.status_code = 200
        mock_auth_ok.json.return_value = {
            "data": {
                "label": "My OpenRouter Key",
                "limit": 50.0,
                "usage": 0.125
            }
        }

        with patch("httpx.get", return_value=mock_auth_ok) as mock_get:
            res = test_openrouter_connection(self.test_key)
            self.assertTrue(res["success"])
            self.assertEqual(res["status_code"], 200)
            self.assertIn("My OpenRouter Key", res["message"])
            
            # Verify correct headers were dispatched
            _, kwargs = mock_get.call_args
            headers = kwargs.get("headers", {})
            self.assertEqual(headers.get("Authorization"), f"Bearer {self.test_key}")
            self.assertIn("HTTP-Referer", headers)
            self.assertIn("X-Title", headers)

        # Test invalid key case (401)
        mock_auth_fail = MagicMock()
        mock_auth_fail.status_code = 401
        with patch("httpx.get", return_value=mock_auth_fail):
            res_fail = test_openrouter_connection("invalid_key")
            self.assertFalse(res_fail["success"])
            self.assertEqual(res_fail["status_code"], 401)
            self.assertIn("Invalid OpenRouter API key", res_fail["message"])

    # 2. Successful Text Generation
    def test_02_successful_text_generation(self):
        """2. Verify OpenRouter chat completion text generation and endpoint targeting."""
        session_id = memory.create_session("OpenRouter Text Gen Test")
        expected_msg = "Hello! I am Jerry 2.0 running via OpenRouter."
        mock_resp = make_openrouter_text_response(expected_msg)

        with patch("httpx.Client.post", return_value=mock_resp) as mock_post:
            events = list(agent.run_turn(session_id, "Hello OpenRouter"))

            # Check that request targeted OpenRouter endpoint
            args, kwargs = mock_post.call_args
            endpoint_called = args[0]
            self.assertEqual(endpoint_called, "https://openrouter.ai/api/v1/chat/completions")
            
            # Check model in payload
            payload = kwargs.get("json", {})
            self.assertEqual(payload.get("model"), "nvidia/nemotron-3.5-lightning:free")

            # Check headers
            headers = kwargs.get("headers", {})
            self.assertEqual(headers.get("Authorization"), f"Bearer {self.test_key}")
            self.assertEqual(headers.get("HTTP-Referer"), "https://github.com/jerry-ai")

            # Check assistant message yielded
            asst_msgs = [e for e in events if e.get("type") == "assistant_message"]
            self.assertEqual(len(asst_msgs), 1)
            self.assertEqual(asst_msgs[0]["content"], expected_msg)

    # 3. Tool / Function Calling
    def test_03_tool_function_calling(self):
        """3. Verify OpenRouter tool calling dispatches tools and captures verification."""
        session_id = memory.create_session("OpenRouter Tool Call Test")
        r1 = make_openrouter_tool_response(
            "run_powershell",
            {"command": "powercfg /getactivescheme"}
        )
        r2 = make_openrouter_text_response("Current power scheme inspected successfully.")

        with patch("httpx.Client.post", side_effect=[r1, r2]) as mock_post:
            events = list(agent.run_turn(session_id, "Check power scheme"))

            # Verify tools schema passed in request payload
            first_call_kwargs = mock_post.call_args_list[0][1]
            payload = first_call_kwargs.get("json", {})
            self.assertIn("tools", payload)
            self.assertTrue(len(payload["tools"]) > 0)

            # Verify tool execution and deterministic verification
            tool_starts = [e for e in events if e.get("type") == "tool_start"]
            self.assertEqual(len(tool_starts), 1)
            self.assertEqual(tool_starts[0]["name"], "run_powershell")

            tool_results = [e for e in events if e.get("type") == "tool_result"]
            self.assertEqual(len(tool_results), 1)
            self.assertTrue(tool_results[0]["result"].get("success"))

            verifications = [e for e in events if e.get("type") == "verification"]
            self.assertTrue(len(verifications) > 0)
            self.assertTrue(verifications[0].get("passed"))

            asst_msgs = [e for e in events if e.get("type") == "assistant_message"]
            self.assertEqual(len(asst_msgs), 1)

    # 4. Invalid API Key Handling (401)
    def test_04_invalid_api_key_handling(self):
        """4. Verify HTTP 401 reports authentication error without retrying."""
        session_id = memory.create_session("OpenRouter 401 Test")
        mock_401 = MagicMock()
        mock_401.status_code = 401
        mock_401.text = '{"error": {"message": "Invalid API key"}}'

        with patch("httpx.Client.post", return_value=mock_401) as mock_post:
            events = list(agent.run_turn(session_id, "Test 401"))

            # Must NOT retry 401 indefinitely (must be called exactly once)
            self.assertEqual(mock_post.call_count, 1)

            errors = [e for e in events if e.get("type") == "error"]
            self.assertEqual(len(errors), 1)
            self.assertIn("Authentication Error (401)", errors[0]["message"])
            self.assertIn("OpenRouter", errors[0]["message"])

    # 5. Rate-Limit Handling (429)
    def test_05_rate_limit_handling(self):
        """5. Verify HTTP 429 parses rate limits and halts immediately on quota exhaustion."""
        session_id = memory.create_session("OpenRouter 429 Test")
        
        # Test quota exhaustion: stops immediately
        mock_quota_429 = MagicMock()
        mock_quota_429.status_code = 429
        mock_quota_429.headers = {"x-ratelimit-remaining-requests": "0", "x-ratelimit-reset-requests": "2h"}
        mock_quota_429.json.return_value = {"error": {"message": "Exceeded your current quota per day limit"}}
        mock_quota_429.text = '{"error": {"message": "Exceeded your current quota per day limit"}}'

        with patch("httpx.Client.post", return_value=mock_quota_429) as mock_post:
            events = list(agent.run_turn(session_id, "Test 429 Quota"))
            self.assertEqual(mock_post.call_count, 1, "Quota exhaustion must not retry")
            errors = [e for e in events if e.get("type") == "error"]
            self.assertEqual(len(errors), 1)
            self.assertIn("Quota Exceeded", errors[0]["message"])

    # 6. Model Unavailable (404) & Payment Required (402)
    def test_06_model_unavailable_and_payment_handling(self):
        """6. Verify HTTP 404 (model unavailable) and HTTP 402 (payment required) terminate cleanly."""
        session_id = memory.create_session("OpenRouter 404/402 Test")
        
        # 404: Model unavailable
        mock_404 = MagicMock()
        mock_404.status_code = 404
        mock_404.text = '{"error": {"message": "Model not found"}}'

        with patch("httpx.Client.post", return_value=mock_404) as mock_post:
            events = list(agent.run_turn(session_id, "Test 404"))
            self.assertEqual(mock_post.call_count, 1)
            errors = [e for e in events if e.get("type") == "error"]
            self.assertIn("Model Unavailable (404)", errors[0]["message"])

        # 402: Payment / credits required
        mock_402 = MagicMock()
        mock_402.status_code = 402
        mock_402.text = '{"error": {"message": "Insufficient credits"}}'

        with patch("httpx.Client.post", return_value=mock_402) as mock_post:
            events = list(agent.run_turn(session_id, "Test 402"))
            self.assertEqual(mock_post.call_count, 1)
            errors = [e for e in events if e.get("type") == "error"]
            self.assertIn("Payment / Credit Required (402)", errors[0]["message"])

    # 7. Secret Redaction
    def test_07_secret_redaction(self):
        """7. Verify API keys and Bearer tokens are strictly redacted from logs and errors."""
        raw_key = "sk-or-v1-abcdef0123456789abcdef0123456789abcdef0123456789"
        raw_error = f"Failed to authenticate with Bearer {raw_key} at https://openrouter.ai"
        
        redacted = redact_secrets(raw_error)
        self.assertNotIn(raw_key, redacted, "Raw OpenRouter key must NEVER appear in output")
        self.assertIn("REDACTED", redacted)

        # Test masked preview representation
        preview = mask_key_preview(raw_key)
        self.assertTrue(preview.startswith("sk-or-"))
        self.assertIn("••••••••", preview)
        self.assertNotIn("abcdef0123456789abcdef", preview)

    # 8. Provider Switching
    def test_08_provider_switching(self):
        """8. Verify switching seamlessly between OpenRouter, Groq, Gemini, OpenAI, Ollama."""
        # Switch to OpenRouter
        config.set("provider", "openrouter")
        self.assertEqual(config.get("provider"), "openrouter")
        self.assertEqual(config.get_active_model(), "nvidia/nemotron-3.5-lightning:free")

        # Switch to Groq
        config.set("provider", "groq")
        self.assertEqual(config.get("provider"), "groq")
        self.assertEqual(config.get_active_model(), "openai/gpt-oss-120b")

        # Switch to Gemini
        config.set("provider", "gemini")
        self.assertEqual(config.get("provider"), "gemini")

        # Switch to Ollama
        config.set("provider", "ollama")
        self.assertEqual(config.get("provider"), "ollama")

        # Check configured providers list
        provs = config.get_configured_providers()
        prov_ids = [p["id"] for p in provs]
        self.assertIn("openrouter", prov_ids)
        self.assertIn("groq", prov_ids)
        self.assertIn("gemini", prov_ids)
        self.assertIn("ollama", prov_ids)

    # 9. Multi-step Notepad Benchmark
    def test_09_multistep_notepad_benchmark(self):
        """9. Multi-step Notepad workflow benchmark executing via OpenRouter."""
        proc = subprocess.Popen(["notepad.exe"])
        hwnd = None
        start_wait = time.time()
        while time.time() - start_wait < 5.0:
            def cb(h, _):
                nonlocal hwnd
                if win32gui.IsWindowVisible(h):
                    t = win32gui.GetWindowText(h).strip().lower()
                    if "notepad" in t or "untitled" in t:
                        hwnd = h
            win32gui.EnumWindows(cb, None)
            if hwnd:
                break
            time.sleep(0.2)

        try:
            self.assertIsNotNone(hwnd, "Notepad must be spawned for benchmark")
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
            time.sleep(0.3)

            prompt = "1. Maximize notepad. 2. Minimize notepad. 3. Restore it."
            session_id = memory.create_session("OpenRouter Notepad Benchmark")

            # Sequence of actions returned by OpenRouter model
            r1 = make_openrouter_tool_response("manage_window", {"action": "maximize", "hwnd": hwnd}, "call_1")
            r2 = make_openrouter_tool_response("manage_window", {"action": "minimize", "hwnd": hwnd}, "call_2")
            r3 = make_openrouter_tool_response("manage_window", {"action": "restore", "hwnd": hwnd}, "call_3")
            r4 = make_openrouter_text_response("Notepad maximized, minimized, and restored successfully.")

            with patch("httpx.Client.post", side_effect=[r1, r2, r3, r4]):
                events = list(agent.run_turn(session_id, prompt))

            tool_starts = [e.get("name") for e in events if e.get("type") == "tool_start"]
            verifications = [e for e in events if e.get("type") == "verification"]
            asst_msgs = [e for e in events if e.get("type") == "assistant_message"]

            # Must execute all 3 sequential actions
            self.assertEqual(len(tool_starts), 3, f"Expected 3 tool calls, got: {tool_starts}")
            self.assertEqual(tool_starts, ["manage_window", "manage_window", "manage_window"])

            # Must verify all 3 actions deterministically with Win32
            self.assertEqual(len(verifications), 3)
            self.assertTrue(all(v.get("passed") for v in verifications))

            # Must conclude with assistant message
            self.assertEqual(len(asst_msgs), 1)

            # Win32 double check: restored means neither minimized nor maximized
            self.assertFalse(bool(user32.IsIconic(hwnd)))
            self.assertFalse(bool(user32.IsZoomed(hwnd)))

        finally:
            if proc.poll() is None:
                proc.terminate()
            if hwnd and win32gui.IsWindow(hwnd):
                win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)

    # 10. Free Model Discovery
    def test_10_free_model_discovery(self):
        """10. Verify discovery of free models supporting tool calling."""
        models = discover_openrouter_free_models(support_tools_only=True)
        self.assertIsInstance(models, list)
        self.assertTrue(len(models) > 0, "Must return at least 1 free tool-supporting model")

        # Check required fields
        for m in models:
            self.assertIn("id", m)
            self.assertIn("supports_tools", m)
            self.assertTrue(m["supports_tools"], "Only tool-supporting models must be returned")

if __name__ == "__main__":
    unittest.main(verbosity=2)
