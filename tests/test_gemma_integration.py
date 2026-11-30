import os
import sys
import time
import json
import unittest
import shutil
from pathlib import Path
from unittest.mock import patch, MagicMock

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from config import (
    config, redact_secrets, mask_key_preview,
    SUPPORTED_GEMINI_MODELS, get_supported_gemini_models, test_gemini_connection
)
from core.agent import agent, to_gemini_tools, TOOL_DEFINITIONS, is_single_action_request
from core.memory import memory
from core.verifier import verifier
from core.tools import tool_dispatcher
from core.intent_classifier import is_tool_call_aligned

def make_gemini_text_response(text: str):
    """Mocks Google Gemini API response with pure text."""
    mock = MagicMock()
    mock.status_code = 200
    mock.headers = {"Content-Type": "application/json"}
    mock.json.return_value = {
        "candidates": [{
            "content": {
                "parts": [{"text": text}],
                "role": "model"
            },
            "finishReason": "STOP",
            "index": 0
        }],
        "usageMetadata": {
            "promptTokenCount": 25,
            "candidatesTokenCount": 15,
            "totalTokenCount": 40
        }
    }
    return mock

def make_gemini_tool_response(tool_name: str, args: dict, text_thought: str = None):
    """Mocks Google Gemini API response with functionCall part."""
    parts = []
    if text_thought:
        parts.append({"text": text_thought})
    parts.append({
        "functionCall": {
            "name": tool_name,
            "args": args
        }
    })
    mock = MagicMock()
    mock.status_code = 200
    mock.headers = {"Content-Type": "application/json"}
    mock.json.return_value = {
        "candidates": [{
            "content": {
                "parts": parts,
                "role": "model"
            },
            "finishReason": "STOP",
            "index": 0
        }],
        "usageMetadata": {
            "promptTokenCount": 50,
            "candidatesTokenCount": 20,
            "totalTokenCount": 70
        }
    }
    return mock


class TestGemmaIntegration(unittest.TestCase):
    """
    Dedicated integration test suite for Gemma 4 31B on Google Gemini API.
    Covers:
    1. Model discovery and selection persistence.
    2. API URL construction and key loading.
    3. Tool definition schema compliance (to_gemini_tools).
    4. Basic text generation with Gemma 4 31B.
    5. Single tool calling with Gemma 4 31B.
    6. Multiple sequential tool calls with Gemma 4 31B.
    7. Deterministic filesystem workflow (Desktop folder, file, verification).
    8. Universal intent enforcement (rejecting unrequested actions).
    9. PowerShell guardrail enforcement.
    10. HTTP 401/403 invalid key handling.
    11. HTTP 429 rate limit backoff and quota exhaustion.
    12. Secret redaction in errors, events, and memory.
    13. Clean session isolation (/new).
    """

    def setUp(self):
        self._orig_config = json.loads(json.dumps(config.config))
        self._orig_env = dict(os.environ)
        self.test_key = "AIzaSyTestKey0123456789TestKey0123456789"
        config.set_api_key("gemini", self.test_key)
        config.set("provider", "gemini")
        config.set_active_model("gemini", "gemma-4-31b-it")

    def tearDown(self):
        config.config = self._orig_config
        config.save()
        os.environ.clear()
        os.environ.update(self._orig_env)

    # 1. Model Discovery & Persistence
    def test_01_model_discovery_and_persistence(self):
        """1. Verify Gemma 4 31B is registered, selectable, and persists correctly."""
        models = get_supported_gemini_models()
        model_ids = [m["id"] for m in models]
        self.assertIn("gemma-4-31b-it", model_ids, "gemma-4-31b-it must be in supported Gemini models")
        self.assertIn("gemini-2.5-flash", model_ids, "gemini-2.5-flash must remain available")

        # Switching to gemma-4-31b-it
        config.set_active_model("gemini", "gemma-4-31b-it")
        self.assertEqual(config.get_active_model(), "gemma-4-31b-it")

        # Switching back to gemini-2.5-flash
        config.set_active_model("gemini", "gemini-2.5-flash")
        self.assertEqual(config.get_active_model(), "gemini-2.5-flash")

        # Re-select gemma-4-31b-it
        config.set_active_model("gemini", "gemma-4-31b-it")
        self.assertEqual(config.get_active_model(), "gemma-4-31b-it")

    # 2. Endpoint URL and Key Loading
    def test_02_gemini_endpoint_and_key_loading(self):
        """2. Verify URL endpoint format and safe key loading without exposure."""
        self.assertEqual(config.get("provider"), "gemini")
        self.assertEqual(config.get_active_model(), "gemma-4-31b-it")
        key = config.get_api_key("gemini")
        self.assertEqual(key, self.test_key)

        masked = mask_key_preview(key)
        self.assertTrue(masked.startswith("AIzaSy"))
        self.assertNotIn(self.test_key, masked)

    # 3. Tool Definitions Schema Compliance
    def test_03_gemma_tool_definitions_schema(self):
        """3. Verify Jerry's complete tool definitions are converted to Gemini format."""
        gemini_tools = to_gemini_tools(TOOL_DEFINITIONS)
        self.assertIsInstance(gemini_tools, list)
        self.assertEqual(len(gemini_tools), 1)
        self.assertIn("function_declarations", gemini_tools[0])

        decls = gemini_tools[0]["function_declarations"]
        decl_names = [d["name"] for d in decls]

        # Verify key deterministic and system tools exist
        required_tools = [
            "create_directory", "write_file", "verify_file_content",
            "control_system_setting", "manage_window", "run_powershell",
            "launch_application", "type_text"
        ]
        for rt in required_tools:
            self.assertIn(rt, decl_names, f"Tool {rt} must be present in Gemini function declarations")

        # Verify schema types are uppercase
        for decl in decls:
            params = decl.get("parameters", {})
            self.assertEqual(params.get("type"), "OBJECT", f"Root type for {decl['name']} must be OBJECT")

    # 4. Basic Text Generation with Gemma 4 31B
    @patch("httpx.Client.post")
    def test_04_basic_text_generation_gemma(self, mock_post):
        """4. Verify basic text generation with Gemma 4 31B without tools."""
        mock_post.return_value = make_gemini_text_response("Gemma 4 31B is online and ready.")

        session_id = memory.create_session("Gemma Text Test")
        events = list(agent.run_turn(session_id, "Hello Gemma, confirm status."))

        # Verify request URL targeted gemma-4-31b-it
        self.assertTrue(mock_post.called)
        called_url = mock_post.call_args[0][0]
        self.assertIn("models/gemma-4-31b-it:generateContent", called_url)

        # Verify events
        ev_types = [e["type"] for e in events]
        self.assertIn("user_message", ev_types)
        self.assertIn("assistant_message", ev_types)

        msg = next(e["content"] for e in events if e["type"] == "assistant_message")
        self.assertEqual(msg, "Gemma 4 31B is online and ready.")

    # 5. Single Tool Calling with Gemma 4 31B
    @patch("httpx.Client.post")
    def test_05_single_tool_call_gemma(self, mock_post):
        """5. Verify single tool calling with Gemma 4 31B."""
        mock_post.side_effect = [
            make_gemini_tool_response(
                "control_system_setting",
                {"setting": "power_plan", "value": "Balanced"},
                text_thought="Setting power plan to Balanced."
            ),
            make_gemini_text_response("Power plan has been switched to Balanced.")
        ]

        with patch.object(tool_dispatcher, "execute") as mock_exec:
            mock_exec.return_value = {
                "success": True,
                "verified": True,
                "verification_target": "Power scheme",
                "evidence": "Power scheme set to Balanced"
            }

            session_id = memory.create_session("Gemma Single Tool Test")
            events = list(agent.run_turn(session_id, "Set power plan to Balanced"))

            ev_types = [e["type"] for e in events]
            self.assertIn("tool_start", ev_types)
            self.assertIn("verification", ev_types)
            self.assertIn("tool_result", ev_types)

            verif = next(e for e in events if e["type"] == "verification")
            self.assertTrue(verif["passed"])
            self.assertIn("Balanced", verif["evidence"])

    # 6. Multiple Sequential Tool Calls with Gemma 4 31B
    @patch("httpx.Client.post")
    def test_06_multiple_sequential_tool_calls_gemma(self, mock_post):
        """6. Verify sequential multi-step tool calls with Gemma 4 31B."""
        mock_post.side_effect = [
            # Step 1: create_directory
            make_gemini_tool_response(
                "create_directory",
                {"directory_path": "C:\\Users\\Test\\Desktop\\GemmaTest"}
            ),
            # Step 2: write_file
            make_gemini_tool_response(
                "write_file",
                {
                    "file_path": "C:\\Users\\Test\\Desktop\\GemmaTest\\gemma_notes.txt",
                    "content": "Gemma 4 31B integrated successfully"
                }
            ),
            # Step 3: verify_file_content
            make_gemini_tool_response(
                "verify_file_content",
                {
                    "file_path": "C:\\Users\\Test\\Desktop\\GemmaTest\\gemma_notes.txt",
                    "expected_text": "Gemma 4 31B integrated successfully"
                }
            )
        ]

        with patch.object(tool_dispatcher, "execute") as mock_exec:
            def exec_side_effect(name, args):
                if name == "create_directory":
                    return {
                        "success": True,
                        "verified": True,
                        "verification_target": "Directory creation",
                        "evidence": "Directory exists at C:\\Users\\Test\\Desktop\\GemmaTest"
                    }
                elif name == "write_file":
                    return {
                        "success": True,
                        "verified": True,
                        "verification_target": "File write",
                        "evidence": "Written 34 characters to C:\\Users\\Test\\Desktop\\GemmaTest\\gemma_notes.txt"
                    }
                elif name == "verify_file_content":
                    return {
                        "success": True,
                        "verified": True,
                        "verification_target": "File content readback",
                        "evidence": "File contains expected text: 'Gemma 4 31B integrated successfully'"
                    }
                return {"success": False, "verified": False}

            mock_exec.side_effect = exec_side_effect

            session_id = memory.create_session("Gemma Multi-Step Test")
            prompt = "1. Create folder GemmaTest on Desktop. 2. Write gemma_notes.txt inside. 3. Verify file content."
            events = list(agent.run_turn(session_id, prompt))

            tool_starts = [e["name"] for e in events if e["type"] == "tool_start"]
            self.assertEqual(len(tool_starts), 3, f"Expected 3 tool calls, got: {tool_starts}")
            self.assertEqual(tool_starts, ["create_directory", "write_file", "verify_file_content"])

            verifs = [e for e in events if e["type"] == "verification"]
            self.assertEqual(len(verifs), 3)
            self.assertTrue(all(v["passed"] for v in verifs))

    # 7. Deterministic Filesystem Workflow
    def test_07_deterministic_filesystem_workflow_execution(self):
        """7. Verify deterministic filesystem tools create directory, file, and readback verify."""
        desktop_dir = Path(os.environ.get("USERPROFILE", "C:\\Users\\Default")) / "Desktop"
        test_dir = desktop_dir / "GemmaTest_UnitTest"
        test_file = test_dir / "gemma_notes.txt"
        expected_content = "Gemma 4 31B integrated successfully"

        try:
            # Clean up if exists
            if test_dir.exists():
                shutil.rmtree(test_dir, ignore_errors=True)

            # Step 1: create_directory
            r1 = tool_dispatcher.execute("create_directory", {"directory_path": str(test_dir)})
            self.assertTrue(r1["success"])
            self.assertTrue(r1["verified"])
            self.assertTrue(test_dir.exists())

            # Step 2: write_file
            r2 = tool_dispatcher.execute("write_file", {
                "file_path": str(test_file),
                "content": expected_content
            })
            self.assertTrue(r2["success"])
            self.assertTrue(r2["verified"])
            self.assertTrue(test_file.exists())

            # Step 3: verify_file_content (exact readback)
            r3 = tool_dispatcher.execute("verify_file_content", {
                "file_path": str(test_file),
                "expected_text": expected_content
            })
            self.assertTrue(r3["success"])
            self.assertTrue(r3["verified"])
            self.assertIn("verified", r3["evidence"].lower())

        finally:
            if test_dir.exists():
                shutil.rmtree(test_dir, ignore_errors=True)

    # 8. Intent Enforcement Rejection
    @patch("httpx.Client.post")
    def test_08_intent_enforcement_rejects_unrequested_action(self, mock_post):
        """8. Verify intent enforcement rejects unrequested actions (e.g. launching Notepad for a file task)."""
        mock_post.return_value = make_gemini_tool_response(
            "launch_application",
            {"app_name": "notepad.exe"}
        )

        session_id = memory.create_session("Gemma Intent Guard Test")
        prompt = "Create a folder called 'GemmaTest' on my Desktop."
        events = list(agent.run_turn(session_id, prompt))

        # Verification event should record failure
        verifs = [e for e in events if e["type"] == "verification"]
        self.assertGreaterEqual(len(verifs), 1)
        failed_verif = verifs[0]
        self.assertFalse(failed_verif["passed"])
        self.assertIn("Rejected unrequested action", failed_verif["evidence"])

    # 9. PowerShell Guardrail
    def test_09_powershell_guardrail_enforcement(self):
        """9. Verify PowerShell guardrail permits safe commands and blocks dangerous ones."""
        # Safe command
        safe_res = tool_dispatcher.execute("run_powershell", {"command": "Get-Date"})
        self.assertTrue(safe_res["success"])

        # Unsafe command: deletion / format
        unsafe_res = tool_dispatcher.execute("run_powershell", {"command": "Format-Volume -DriveLetter C"})
        self.assertFalse(unsafe_res["success"])
        self.assertIn("rejected", unsafe_res.get("error", "").lower())

    # 10. HTTP 401/403 Handling
    @patch("httpx.Client.post")
    def test_10_http_401_403_handling(self, mock_post):
        """10. Verify 401/403 returns actionable error without crashing."""
        mock_resp = MagicMock()
        mock_resp.status_code = 401
        mock_resp.text = "API_KEY_INVALID"
        mock_post.return_value = mock_resp

        session_id = memory.create_session("Gemma 401 Test")
        events = list(agent.run_turn(session_id, "Test prompt"))

        errors = [e for e in events if e["type"] == "error"]
        self.assertEqual(len(errors), 1)
        self.assertIn("Authentication Error (401)", errors[0]["message"])
        self.assertIn("GEMINI_API_KEY", errors[0]["message"])

    # 11. HTTP 429 Handling
    @patch("httpx.Client.post")
    def test_11_http_429_quota_exhaustion_handling(self, mock_post):
        """11. Verify 429 quota exhaustion produces clear guidance without crashing."""
        mock_resp = MagicMock()
        mock_resp.status_code = 429
        mock_resp.text = "Quota exceeded for quota metric 'Requests' and limit 'Requests per day'"
        mock_post.return_value = mock_resp

        session_id = memory.create_session("Gemma 429 Test")
        events = list(agent.run_turn(session_id, "Test prompt"))

        errors = [e for e in events if e["type"] == "error"]
        self.assertEqual(len(errors), 1)
        self.assertIn("Gemini Daily Quota Exceeded", errors[0]["message"])

    # 12. Secret Redaction
    def test_12_secret_redaction(self):
        """12. Verify Gemini API keys are redacted from logs and errors."""
        raw_key = "AIzaSyDummySecret1234567890SecretKey"
        error_msg = f"Failed to call Gemini API with key {raw_key} at endpoint."
        redacted = redact_secrets(error_msg)

        self.assertNotIn(raw_key, redacted)
        self.assertIn("AIza***[REDACTED]***", redacted)

    # 13. Clean Session Isolation
    def test_13_clean_session_isolation(self):
        """13. Verify creating a new session completely clears prior task context."""
        s1 = memory.create_session("Task 1")
        memory.add_message(s1, "user", "Open Notepad and type my confidential notes")
        memory.add_message(s1, "assistant", "Opened notepad.")

        # New isolated session
        s2 = memory.create_session("Task 2")
        msgs_s2 = memory.get_messages(s2)
        self.assertEqual(len(msgs_s2), 0, "New session must have completely isolated history")

        msgs_s1 = memory.get_messages(s1)
        self.assertEqual(len(msgs_s1), 2)


if __name__ == "__main__":
    unittest.main()
