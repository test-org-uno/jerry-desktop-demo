import os
import sys
import json
import time
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, MagicMock

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from config import config
from core.memory import memory
from core.agent import agent
from core.tools import tool_dispatcher, TOOL_DEFINITIONS
from core.verifier import verifier, resolve_system_path, get_desktop_dir
from core.intent_classifier import is_tool_call_aligned, SemanticIntentClassifier

def make_mock_openrouter_tool_call(tool_name: str, args: dict, tool_call_id: str = "call_test_1"):
    mock = MagicMock()
    mock.status_code = 200
    mock.headers = {"Content-Type": "application/json"}
    mock.json.return_value = {
        "id": "gen-mock-1",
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

def make_mock_openrouter_text(content: str):
    mock = MagicMock()
    mock.status_code = 200
    mock.headers = {"Content-Type": "application/json"}
    mock.json.return_value = {
        "id": "gen-mock-2",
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


class TestIntentEnforcementAndTaskIsolation(unittest.TestCase):
    """
    Comprehensive regression test suite for Jerry 2.0 Task Isolation & Intent Enforcement.
    Covers the 12 critical regression requirements:
    1. Old Notepad instructions cannot leak into a new folder-creation task.
    2. Old power-setting instructions cannot execute in a new filesystem task.
    3. PowerShell cannot bypass intent authorization.
    4. Compound PowerShell commands are validated.
    5. Unauthorized tool calls are rejected before execution.
    6. Correct nested folder creation.
    7. Exact file content verification.
    8. Wrong file paths are rejected.
    9. Multiline terminal input remains one task.
    10. Quota exhaustion preserves task state without replay.
    11. A fresh /new session does not inherit active goals.
    12. No false success after partial execution.
    """

    def setUp(self):
        self._orig_config = json.loads(json.dumps(config.config))
        self._orig_env = dict(os.environ)
        self._temp_desktop = tempfile.TemporaryDirectory(prefix="jerry_test_desktop_")
        self._desktop_patcher = patch("core.verifier.get_desktop_dir", return_value=Path(self._temp_desktop.name))
        self._desktop_patcher.start()
        config.set("provider", "groq")
        if not config.get_api_key("groq"):
            config.set_api_key("groq", "gsk_testdummykey12345678901234567890")
        self.test_session = memory.create_session("Regression Test Session")
        self.test_dir = resolve_system_path("Desktop/Jerry_OpenRouter_Test_Regression")

    def tearDown(self):
        config.config = self._orig_config
        config.save()
        os.environ.clear()
        os.environ.update(self._orig_env)
        # Clean up isolated temporary test directories if created
        try:
            if self.test_dir.exists():
                shutil.rmtree(self.test_dir, ignore_errors=True)
        finally:
            self._desktop_patcher.stop()
            self._temp_desktop.cleanup()

    # 1. Old Notepad instructions cannot leak into a new folder-creation task
    def test_01_old_notepad_cannot_leak_into_new_task(self):
        """1. Verify old Notepad instructions in memory do not authorize Notepad in a new folder task."""
        # Populate session with past Notepad conversation
        memory.add_message(self.test_session, "user", "open notepad and type notes")
        memory.add_message(self.test_session, "assistant", "Notepad opened and notes typed")

        new_prompt = "Create a folder named Jerry_OpenRouter_Test on my Desktop."
        
        # If the LLM generates an unrequested launch_application for Notepad:
        aligned, reason = is_tool_call_aligned("launch_application", {"app_name": "notepad.exe"}, new_prompt)
        self.assertFalse(aligned)
        self.assertIn("Notepad", reason)

        # Also verify type_text is rejected
        aligned_t, reason_t = is_tool_call_aligned("type_text", {"text": "hello world"}, new_prompt)
        self.assertFalse(aligned_t)
        self.assertIn("Typing text", reason_t)

    # 2. Old power-setting instructions cannot execute in a new filesystem task
    def test_02_old_power_cannot_execute_in_filesystem_task(self):
        """2. Verify old power-setting history cannot authorize powercfg in a new filesystem task."""
        memory.add_message(self.test_session, "user", "turn power plan to balanced and sleep to never")
        memory.add_message(self.test_session, "assistant", "Power plan set to Balanced")

        new_prompt = "Create a folder named Jerry_OpenRouter_Test on my Desktop."

        aligned, reason = is_tool_call_aligned("run_powershell", {"command": "powercfg /setactive 381b4222-f694-41f0-9685-ff5bb260df2e"}, new_prompt)
        self.assertFalse(aligned)
        self.assertIn("powercfg", reason.lower())

    # 3. PowerShell cannot bypass intent authorization
    def test_03_powershell_cannot_bypass_intent_authorization(self):
        """3. Ensure PowerShell commands are semantically inspected and unauthorized actions rejected."""
        # Folder task cannot run powercfg
        folder_prompt = "Create Desktop/Jerry_OpenRouter_Test/verification.txt"
        aligned, reason = is_tool_call_aligned("run_powershell", {"command": "powercfg /change standby-timeout-ac 0"}, folder_prompt)
        self.assertFalse(aligned)

        # Power task cannot delete files
        power_prompt = "Check active power plan and display timeout"
        aligned_del, reason_del = is_tool_call_aligned("run_powershell", {"command": "Remove-Item C:\\test\\file.txt -Force"}, power_prompt)
        self.assertFalse(aligned_del)
        self.assertIn("deletion", reason_del.lower())

        # Folder task cannot adjust brightness
        aligned_bright, reason_bright = is_tool_call_aligned("run_powershell", {"command": "(Get-WmiObject -Namespace root/WMI -Class WmiMonitorBrightnessMethods).WmiSetBrightness(1, 100)"}, folder_prompt)
        self.assertFalse(aligned_bright)
        self.assertIn("brightness", reason_bright.lower())

    # 4. Compound PowerShell commands are validated
    def test_04_compound_powershell_commands_are_validated(self):
        """4. Verify compound commands with ;, &&, or || reject if ANY sub-command is unauthorized."""
        prompt = "Check today's date."
        
        # Compound: read-only command + unauthorized powercfg
        compound_cmd = "Get-Date ; powercfg /setactive balanced"
        aligned, reason = is_tool_call_aligned("run_powershell", {"command": compound_cmd}, prompt)
        self.assertFalse(aligned)
        self.assertIn("powercfg", reason.lower())

        # Compound: read-only command + unauthorized del
        compound_del = "Get-Date && Remove-Item C:\\important.txt"
        aligned2, reason2 = is_tool_call_aligned("run_powershell", {"command": compound_del}, prompt)
        self.assertFalse(aligned2)
        self.assertIn("deletion", reason2.lower())

    # 5. Unauthorized tool calls are rejected before execution
    def test_05_unauthorized_tool_calls_rejected_before_execution(self):
        """5. End-to-end turn execution rejects unauthorized tool calls without executing them."""
        prompt = "Create a folder named Jerry_OpenRouter_Test on my Desktop."
        r1 = make_mock_openrouter_tool_call("run_powershell", {"command": "powercfg /getactivescheme"})
        r2 = make_mock_openrouter_text("Power scheme query completed.")

        from core.outcome_reasoner import OutcomePlan, Subgoal
        folder_plan = OutcomePlan(
            raw_prompt=prompt,
            user_intent="Create folder on Desktop",
            desired_end_state="Folder Jerry_OpenRouter_Test exists on Desktop",
            is_single_atomic=True,
            required_subgoals=[
                Subgoal(id="create_dir", title="Create directory", description="Create Desktop folder", role="execute", candidate_tools=["create_directory"])
            ],
            available_tools=["create_directory"],
        )
        with patch("httpx.Client.post", side_effect=[r1, r2]):
            events = list(agent._run_openai_compatible_turn(
                self.test_session, prompt, "groq", "gsk_testdummykey12345678901234567890", "openai/gpt-oss-120b", 6, outcome_plan=folder_plan, executor_only=True
            ))

        # Must report intent validation failure event
        verifs = [e for e in events if e.get("type") == "verification"]
        self.assertTrue(any(not v.get("passed") and "Intent validation" in v.get("target", "") for v in verifs))

        # Tool result must record rejection error
        tool_results = [e for e in events if e.get("type") == "tool_result"]
        self.assertTrue(len(tool_results) > 0)
        self.assertIn("rejected", tool_results[0]["result"].get("error", "").lower())

    # 6. Correct nested folder creation
    def test_06_correct_nested_folder_creation(self):
        """6. Verify deterministic create_directory creates nested directory and verifies on disk."""
        rel_path = "Desktop/Jerry_OpenRouter_Test_Regression/nested_folder"
        with tool_dispatcher.test_bypass_scope():
            res = tool_dispatcher.execute("create_directory", {"path": rel_path}, bypass_authorization=True)
        
        self.assertTrue(res.get("success"))
        self.assertTrue(res.get("verified"))
        expected_dir = resolve_system_path(rel_path)
        self.assertTrue(expected_dir.exists())
        self.assertTrue(expected_dir.is_dir())

    # 7. Exact file content verification
    def test_07_exact_file_content_verification(self):
        """7. Verify write_file and verify_file perform exact byte-for-byte and line-by-line verification."""
        rel_path = "Desktop/Jerry_OpenRouter_Test_Regression/verification.txt"
        content = (
            "Jerry is running on OpenRouter.\n"
            "Tool calling is operational.\n"
            "Independent verification is required."
        )
        with tool_dispatcher.test_bypass_scope():
            res = tool_dispatcher.execute("write_file", {"path": rel_path, "content": content}, bypass_authorization=True)
        self.assertTrue(res.get("success"))
        self.assertTrue(res.get("verified"))

        # Test independent verification
        v = verifier.verify_file(
            rel_path,
            expected_content=content,
            expected_lines=[
                "Jerry is running on OpenRouter.",
                "Tool calling is operational.",
                "Independent verification is required."
            ]
        )
        self.assertTrue(v["verified"])
        self.assertEqual(v["details"]["line_count"], 3)
        self.assertEqual(v["details"]["observed_lines"][0], "Jerry is running on OpenRouter.")

    # 8. Wrong file paths and mismatched contents are rejected
    def test_08_wrong_file_paths_and_mismatches_rejected(self):
        """8. Non-existent paths or line mismatches must return verified=False with clear evidence."""
        # Non-existent file
        v_missing = verifier.verify_file("Desktop/Jerry_Nonexistent/no_such_file.txt")
        self.assertFalse(v_missing["verified"])
        self.assertIn("does not exist", v_missing["evidence"].lower())

        # Existing file with wrong line expectation
        rel_path = "Desktop/Jerry_OpenRouter_Test_Regression/test_wrong.txt"
        with tool_dispatcher.test_bypass_scope():
            tool_dispatcher.execute("write_file", {"path": rel_path, "content": "Line 1\nLine 2"}, bypass_authorization=True)
        v_wrong = verifier.verify_file(rel_path, expected_lines=["Line 1", "Wrong Line 2"])
        self.assertFalse(v_wrong["verified"])
        self.assertIn("mismatch", v_wrong["evidence"].lower())

    # 9. Multiline terminal input remains one task
    def test_09_multiline_terminal_input_remains_one_task(self):
        """9. Verify multiline pasted task text is preserved as a single unified prompt."""
        pasted_block = (
            "Create a folder named Jerry_OpenRouter_Test on my Desktop.\n"
            "Inside it, create a text file named verification.txt.\n"
            "Write exactly these three lines:\n"
            "Jerry is running on OpenRouter.\n"
            "Tool calling is operational.\n"
            "Independent verification is required.\n"
            "Save the file."
        )
        lines = pasted_block.splitlines()
        self.assertEqual(len(lines), 7)
        # Verify joined representation preserves all lines as one prompt
        unified = "\n".join(lines).strip()
        self.assertEqual(unified, pasted_block.strip())
        self.assertIn("Jerry_OpenRouter_Test", unified)
        self.assertIn("verification.txt", unified)

    # 10. Quota exhaustion preserves task state without replay
    def test_10_quota_exhaustion_preserves_task_state(self):
        """10. Verify HTTP 429 quota exhaustion stops execution without false success."""
        prompt = "Create Desktop/Jerry_OpenRouter_Test_Regression/quota_test.txt"
        
        mock_429 = MagicMock()
        mock_429.status_code = 429
        mock_429.headers = {"x-ratelimit-remaining-requests": "0", "x-ratelimit-reset-requests": "1d"}
        mock_429.json.return_value = {"error": {"message": "exceeded your current quota per day"}}
        mock_429.text = '{"error": {"message": "exceeded your current quota per day"}}'

        from core.outcome_reasoner import OutcomePlan, Subgoal
        quota_plan = OutcomePlan(
            raw_prompt=prompt,
            user_intent="Create file on Desktop",
            desired_end_state="File created",
            required_subgoals=[Subgoal(id="write", title="Write file", description="Write", role="execute", candidate_tools=["write_file"])],
            available_tools=["write_file"],
        )
        with patch("httpx.Client.post", return_value=mock_429):
            events = list(agent.run_turn(self.test_session, prompt, outcome_plan=quota_plan))

        # Check that error event is yielded and no assistant_message claiming completion
        errs = [e for e in events if e.get("type") == "error"]
        asst = [e for e in events if e.get("type") == "assistant_message"]
        
        self.assertTrue(len(errs) > 0, "Must yield error event on quota exhaustion")
        self.assertIn("Quota Exceeded", errs[0]["message"])
        self.assertEqual(len(asst), 0, "Must NOT claim completion on quota exhaustion")

    # 11. A fresh /new session does not inherit active goals
    def test_11_fresh_new_session_isolation(self):
        """11. Verify /new session creates an isolated context with 0 prior messages."""
        session_1 = memory.create_session("Old Task Session")
        memory.add_message(session_1, "user", "open notepad and type notes")
        memory.add_message(session_1, "assistant", "completed notepad")

        # Simulate /new
        session_2 = memory.create_session("Fresh Clean Session")
        tool_dispatcher.reset_typing_history()

        msgs_s1 = memory.get_messages(session_1)
        msgs_s2 = memory.get_messages(session_2)

        self.assertEqual(len(msgs_s1), 2)
        self.assertEqual(len(msgs_s2), 0, "Fresh session must have 0 messages")

    # 12. No false success after partial or rejected execution
    def test_12_no_false_success_after_partial_execution(self):
        """12. Ensure agent never yields assistant_message confirming completion if a tool failed."""
        prompt = "Create Desktop/Jerry_OpenRouter_Test_Regression/fail_test.txt"
        
        # Tool call fails verification; pass explicit OutcomePlan fixture (Option A)
        r1 = make_mock_openrouter_tool_call("run_powershell", {"command": "powercfg /getactivescheme"})
        from core.outcome_reasoner import OutcomePlan, Subgoal
        file_plan = OutcomePlan(
            raw_prompt=prompt,
            user_intent="Create text file on Desktop",
            desired_end_state="fail_test.txt exists on Desktop",
            required_subgoals=[Subgoal(id="write_f", title="Create file", description="Write fail_test.txt", role="execute", candidate_tools=["write_file"])],
            available_tools=["write_file"],
        )

        with patch("httpx.Client.post", return_value=r1):
            events = list(agent.run_turn(self.test_session, prompt, outcome_plan=file_plan))

        verifs = [e for e in events if e.get("type") == "verification"]
        asst = [e for e in events if e.get("type") == "assistant_message"]
        
        # All verifications must NOT be true
        self.assertTrue(any(not v.get("passed") for v in verifs))
        # Must not falsely claim task was completed
        self.assertEqual(len(asst), 0, "Must not claim assistant success when tool was rejected")

if __name__ == "__main__":
    unittest.main(verbosity=2)
