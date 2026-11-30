import unittest
import json
import os
import tempfile
import sqlite3
from typing import List, Dict, Any

from core.gemini_history import (
    validate_gemini_contents,
    select_clean_history_window,
    reconstruct_gemini_contents_from_history,
    repair_gemini_contents
)
from core.agent import parse_gemini_candidate_parts, clean_thinking_from_text
from core.memory import SessionMemory


class TestGeminiHistoryInvariants(unittest.TestCase):
    """
    Exhaustive regression test suite verifying all Gemini turn invariants,
    history serialization, error repair, and multi-turn stability.
    """

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.temp_dir.name, "test_invariants.db")
        self.memory = SessionMemory(db_path=self.db_path)

    def tearDown(self):
        try:
            self.temp_dir.cleanup()
        except Exception:
            pass

    def test_a_successful_tool_call_followed_by_new_user_task(self):
        """Test A: Successful tool call followed by a new user task strictly alternates."""
        session_id = "test_a"
        self.memory.add_message(session_id, "user", "open google chrome")
        self.memory.add_message(
            session_id, "assistant", "",
            tool_calls=[{"id": "call_1", "type": "function", "function": {"name": "launch_application", "arguments": '{"app_name": "chrome"}'}}]
        )
        self.memory.add_message(session_id, "tool", json.dumps({"success": True}), name="launch_application", tool_call_id="call_1")
        self.memory.add_message(session_id, "assistant", "Google Chrome has been opened.")
        self.memory.add_message(session_id, "user", "switch to chrome")

        messages = self.memory.get_messages(session_id, limit=50)
        contents = reconstruct_gemini_contents_from_history(messages, session_id=session_id)

        is_valid, errors = validate_gemini_contents(contents)
        self.assertTrue(is_valid, f"Validation failed: {errors}")
        self.assertEqual(len(contents), 5)
        self.assertEqual(contents[0]["role"], "user")
        self.assertEqual(contents[1]["role"], "model")
        self.assertEqual(contents[2]["role"], "user")
        self.assertEqual(contents[3]["role"], "model")
        self.assertEqual(contents[4]["role"], "user")

    def test_b_multiple_tool_calls_in_one_assistant_turn(self):
        """Test B: Multiple tool calls in one assistant turn grouped into a single model turn."""
        session_id = "test_b"
        self.memory.add_message(session_id, "user", "maximize and type")
        self.memory.add_message(
            session_id, "assistant", "",
            tool_calls=[
                {"id": "c1", "type": "function", "function": {"name": "manage_window", "arguments": '{"action": "maximize"}'}},
                {"id": "c2", "type": "function", "function": {"name": "type_text", "arguments": '{"text": "hello"}'}}
            ]
        )
        self.memory.add_message(session_id, "tool", json.dumps({"success": True}), name="manage_window", tool_call_id="c1")
        self.memory.add_message(session_id, "tool", json.dumps({"success": True}), name="type_text", tool_call_id="c2")

        messages = self.memory.get_messages(session_id, limit=50)
        contents = reconstruct_gemini_contents_from_history(messages, session_id=session_id)

        is_valid, errors = validate_gemini_contents(contents)
        self.assertTrue(is_valid, f"Validation failed: {errors}")
        self.assertEqual(len(contents), 3)
        self.assertEqual(contents[1]["role"], "model")
        # Assert 2 function calls in turn 1
        self.assertEqual(len(contents[1]["parts"]), 2)
        self.assertEqual(contents[1]["parts"][0]["functionCall"]["name"], "manage_window")
        self.assertEqual(contents[1]["parts"][1]["functionCall"]["name"], "type_text")

    def test_c_multiple_function_responses_grouped_in_one_user_turn(self):
        """Test C: Multiple function responses grouped in one user turn without text."""
        session_id = "test_c"
        self.memory.add_message(session_id, "user", "do two things")
        self.memory.add_message(
            session_id, "assistant", "",
            tool_calls=[
                {"id": "c1", "type": "function", "function": {"name": "tool_a", "arguments": '{}'}},
                {"id": "c2", "type": "function", "function": {"name": "tool_b", "arguments": '{}'}}
            ]
        )
        self.memory.add_message(session_id, "tool", json.dumps({"res": "A"}), name="tool_a", tool_call_id="c1")
        self.memory.add_message(session_id, "tool", json.dumps({"res": "B"}), name="tool_b", tool_call_id="c2")

        messages = self.memory.get_messages(session_id, limit=50)
        contents = reconstruct_gemini_contents_from_history(messages, session_id=session_id)

        is_valid, errors = validate_gemini_contents(contents)
        self.assertTrue(is_valid, f"Validation failed: {errors}")
        self.assertEqual(len(contents), 3)
        # Turn 2 must be role 'user' and have 2 functionResponse parts
        self.assertEqual(contents[2]["role"], "user")
        self.assertEqual(len(contents[2]["parts"]), 2)
        self.assertIn("functionResponse", contents[2]["parts"][0])
        self.assertIn("functionResponse", contents[2]["parts"][1])
        # Invariant 9: No text mixed in functionResponse turn
        self.assertFalse(any("text" in p for p in contents[2]["parts"]))

    def test_d_tool_execution_failure_handled_cleanly(self):
        """Test D: Tool execution failure response conforms to schema and invariants."""
        session_id = "test_d"
        self.memory.add_message(session_id, "user", "close invalid window")
        self.memory.add_message(
            session_id, "assistant", "",
            tool_calls=[{"id": "c_fail", "type": "function", "function": {"name": "manage_window", "arguments": '{"action": "close"}'}}]
        )
        err_res = {"success": False, "verified": False, "error": "Window 'invalid' not found."}
        self.memory.add_message(session_id, "tool", json.dumps(err_res), name="manage_window", tool_call_id="c_fail")
        self.memory.add_message(session_id, "assistant", "I could not find that window.")

        messages = self.memory.get_messages(session_id, limit=50)
        contents = reconstruct_gemini_contents_from_history(messages, session_id=session_id)

        is_valid, errors = validate_gemini_contents(contents)
        self.assertTrue(is_valid, f"Validation failed: {errors}")
        self.assertEqual(contents[2]["parts"][0]["functionResponse"]["response"]["output"]["success"], False)

    def test_e_interrupted_tool_execution_repaired(self):
        """Test E: Interrupted tool execution without tool response is synthesized with failure."""
        session_id = "test_e"
        self.memory.add_message(session_id, "user", "start power task")
        # Assistant called tool, but process crashed / restarted before tool response was saved
        self.memory.add_message(
            session_id, "assistant", "",
            tool_calls=[{"id": "c_hang", "type": "function", "function": {"name": "run_powershell", "arguments": '{"command": "powercfg"}'}}]
        )
        # Next message is a new user prompt
        self.memory.add_message(session_id, "user", "status?")

        messages = self.memory.get_messages(session_id, limit=50)
        contents = reconstruct_gemini_contents_from_history(messages, session_id=session_id)

        is_valid, errors = validate_gemini_contents(contents)
        self.assertTrue(is_valid, f"Validation failed: {errors}")
        # Turn 0: user ('start power task')
        # Turn 1: model (functionCall: run_powershell)
        # Turn 2: user (synthesized functionResponse)
        # Turn 3: model ('Understood.')
        # Turn 4: user ('status?')
        self.assertEqual(contents[1]["parts"][0]["functionCall"]["name"], "run_powershell")
        self.assertEqual(contents[2]["role"], "user")
        self.assertEqual(contents[2]["parts"][0]["functionResponse"]["name"], "run_powershell")
        self.assertFalse(contents[2]["parts"][0]["functionResponse"]["response"]["output"]["success"])

    def test_f_new_user_prompt_after_successful_tool_cycle(self):
        """Test F: New user prompt after successful tool cycle maintains conversational isolation."""
        session_id = "test_f"
        self.memory.add_message(session_id, "user", "turn off bluetooth")
        self.memory.add_message(
            session_id, "assistant", "",
            tool_calls=[{"id": "c_bt", "type": "function", "function": {"name": "control_system_setting", "arguments": '{"setting": "bluetooth", "action": "off"}'}}]
        )
        self.memory.add_message(session_id, "tool", json.dumps({"success": True, "evidence": "Bluetooth disabled"}), name="control_system_setting", tool_call_id="c_bt")
        self.memory.add_message(session_id, "assistant", "Bluetooth is now turned off.")
        self.memory.add_message(session_id, "user", "what time is it?")

        messages = self.memory.get_messages(session_id, limit=50)
        contents = reconstruct_gemini_contents_from_history(messages, session_id=session_id)

        is_valid, errors = validate_gemini_contents(contents)
        self.assertTrue(is_valid, f"Validation failed: {errors}")
        self.assertEqual(contents[-1]["role"], "user")
        self.assertEqual(contents[-1]["parts"][0]["text"], "what time is it?")

    def test_g_assistant_final_response_recorded_as_model_turn(self):
        """Test G: Assistant final response recorded as model turn."""
        session_id = "test_g"
        self.memory.add_message(session_id, "user", "hello")
        self.memory.add_message(session_id, "assistant", "Hello! How can I assist you today?")

        messages = self.memory.get_messages(session_id, limit=50)
        contents = reconstruct_gemini_contents_from_history(messages, session_id=session_id)

        is_valid, errors = validate_gemini_contents(contents)
        self.assertTrue(is_valid, f"Validation failed: {errors}")
        self.assertEqual(len(contents), 2)
        self.assertEqual(contents[0]["role"], "user")
        self.assertEqual(contents[1]["role"], "model")
        self.assertEqual(contents[1]["parts"][0]["text"], "Hello! How can I assist you today?")

    def test_h_orphan_function_response_rejection_and_removal(self):
        """Test H: Orphan functionResponse at Turn 0 is detected and completely removed."""
        # Intentionally craft corrupted contents starting with an orphan functionResponse
        corrupted_contents = [
            {
                "role": "user",
                "parts": [{"functionResponse": {"name": "switch_to_window", "response": {"output": True}}}]
            },
            {
                "role": "model",
                "parts": [{"text": "Window switched."}]
            },
            {
                "role": "user",
                "parts": [{"text": "now type text"}]
            }
        ]

        is_valid, errors = validate_gemini_contents(corrupted_contents)
        self.assertFalse(is_valid)
        self.assertTrue(any("orphan functionResponse" in err for err in errors))

        # Repair must drop the leading orphan response turn
        repaired, rep_ok = repair_gemini_contents(corrupted_contents, session_id="test_h")
        self.assertTrue(rep_ok)
        is_valid_rep, errors_rep = validate_gemini_contents(repaired)
        self.assertTrue(is_valid_rep, f"Repaired failed: {errors_rep}")
        self.assertEqual(repaired[0]["role"], "user")
        self.assertEqual(repaired[0]["parts"][0]["text"], "now type text")

    def test_i_missing_function_response_rejection_and_repair(self):
        """Test I: Model functionCall without matching response is caught and repaired."""
        broken_contents = [
            {
                "role": "user",
                "parts": [{"text": "run test"}]
            },
            {
                "role": "model",
                "parts": [{"functionCall": {"name": "test_fn", "args": {}}}]
            },
            {
                "role": "user",
                "parts": [{"text": "next command"}]
            }
        ]

        is_valid, errors = validate_gemini_contents(broken_contents)
        self.assertFalse(is_valid)
        self.assertTrue(any("unfinished cycle" in err or "without functionResponse" in err for err in errors))

        repaired, rep_ok = repair_gemini_contents(broken_contents, session_id="test_i")
        self.assertTrue(rep_ok)
        is_valid_rep, errors_rep = validate_gemini_contents(repaired)
        self.assertTrue(is_valid_rep, f"Repaired failed: {errors_rep}")

    def test_j_namespace_prefix_stripping(self):
        """Test J: default_api:switch_to_window namespace prefix stripping."""
        candidate_parts = [
            {"functionCall": {"name": "default_api:switch_to_window", "args": {"window_title": "Chrome"}}}
        ]
        parsed = parse_gemini_candidate_parts(candidate_parts)
        self.assertEqual(len(parsed["function_calls"]), 1)
        self.assertEqual(parsed["function_calls"][0]["name"], "switch_to_window")

        session_id = "test_j"
        self.memory.add_message(session_id, "user", "switch")
        self.memory.add_message(
            session_id, "assistant", "",
            tool_calls=[{"id": "c_ns", "type": "function", "function": {"name": "default_api:switch_to_window", "arguments": '{"window_title": "Chrome"}'}}]
        )
        self.memory.add_message(session_id, "tool", json.dumps({"success": True}), name="default_api:switch_to_window", tool_call_id="c_ns")

        messages = self.memory.get_messages(session_id, limit=50)
        contents = reconstruct_gemini_contents_from_history(messages, session_id=session_id)
        is_valid, errors = validate_gemini_contents(contents)
        self.assertTrue(is_valid, f"Validation failed: {errors}")
        self.assertEqual(contents[1]["parts"][0]["functionCall"]["name"], "switch_to_window")
        self.assertEqual(contents[2]["parts"][0]["functionResponse"]["name"], "switch_to_window")

    def test_k_multiple_consecutive_user_tasks_in_one_session(self):
        """Test K: Multiple consecutive user prompts in SQLite reconstructed without role collisions."""
        session_id = "test_k"
        self.memory.add_message(session_id, "user", "task 1")
        self.memory.add_message(session_id, "user", "task 2")
        self.memory.add_message(session_id, "user", "task 3")
        self.memory.add_message(session_id, "user", "task 4")

        messages = self.memory.get_messages(session_id, limit=50)
        contents = reconstruct_gemini_contents_from_history(messages, session_id=session_id)

        is_valid, errors = validate_gemini_contents(contents)
        self.assertTrue(is_valid, f"Validation failed: {errors}")
        # Verify strict alternation: contents[i]['role'] != contents[i+1]['role']
        for i in range(len(contents) - 1):
            self.assertNotEqual(contents[i]["role"], contents[i+1]["role"])

    def test_l_session_restart_and_sqlite_history_reconstruction(self):
        """Test L: Session restart and SQLite reconstruction retains consistency across memory instances."""
        session_id = "test_l"
        self.memory.add_message(session_id, "user", "initial prompt")
        self.memory.add_message(session_id, "assistant", "initial response")

        # Simulate complete application restart by instantiating new SessionMemory
        new_memory = SessionMemory(db_path=self.db_path)
        new_messages = new_memory.get_messages(session_id=session_id, limit=50)
        self.assertEqual(len(new_messages), 2)

        contents = reconstruct_gemini_contents_from_history(new_messages, session_id=session_id)
        is_valid, errors = validate_gemini_contents(contents)
        self.assertTrue(is_valid, f"Validation failed: {errors}")
        self.assertEqual(len(contents), 2)

    def test_m_exact_three_message_sequence_reproduction(self):
        """
        Test M: Exact three-message sequence reproduction:
        1. User: 'open google chrome' -> launch_application executed & confirmed
        2. User: 'open google chrome with this email id [REDACTED_EMAIL]'
        3. User: 'hey'
        Validates no 400 errors, zero orphan responses, and strict alternation at each turn.
        """
        session_id = "test_m_chrome_repro"

        # Turn 1: open google chrome
        self.memory.add_message(session_id, "user", "open google chrome")
        self.memory.add_message(
            session_id, "assistant", "",
            tool_calls=[{"id": "call_chrome_1", "type": "function", "function": {"name": "launch_application", "arguments": '{"app_name": "chrome"}'}}]
        )
        self.memory.add_message(
            session_id, "tool",
            json.dumps({"success": True, "exit_code": 0, "verified": True, "evidence": "Google Chrome window verified."}),
            name="launch_application",
            tool_call_id="call_chrome_1"
        )
        self.memory.add_message(session_id, "assistant", "Google Chrome has been opened.")

        # Verify state after Turn 1
        msgs_turn1 = self.memory.get_messages(session_id, limit=50)
        c1 = reconstruct_gemini_contents_from_history(msgs_turn1, session_id=session_id)
        val1, errs1 = validate_gemini_contents(c1)
        self.assertTrue(val1, f"Turn 1 invalid: {errs1}")
        self.assertEqual(len(c1), 4)

        # Turn 2: User sends second prompt (redacting personal email in test verification)
        self.memory.add_message(session_id, "user", "open google chrome with this email id [REDACTED_USER_EMAIL]")

        # Verify state at beginning of Turn 2
        msgs_turn2 = self.memory.get_messages(session_id, limit=50)
        c2 = reconstruct_gemini_contents_from_history(msgs_turn2, session_id=session_id)
        val2, errs2 = validate_gemini_contents(c2)
        self.assertTrue(val2, f"Turn 2 start invalid: {errs2}")
        self.assertEqual(len(c2), 5)
        self.assertEqual(c2[-1]["role"], "user")
        self.assertEqual(c2[-1]["parts"][0]["text"], "open google chrome with this email id [REDACTED_USER_EMAIL]")

        # Turn 3: User sends third prompt ("hey")
        # Even if Turn 2 had failed before recording an assistant message:
        self.memory.add_message(session_id, "user", "hey")

        msgs_turn3 = self.memory.get_messages(session_id, limit=50)
        c3 = reconstruct_gemini_contents_from_history(msgs_turn3, session_id=session_id)
        val3, errs3 = validate_gemini_contents(c3)
        self.assertTrue(val3, f"Turn 3 invalid: {errs3}")

        # Assert no turn 0 orphan, strict role alternation throughout
        for idx in range(len(c3) - 1):
            self.assertNotEqual(c3[idx]["role"], c3[idx+1]["role"], f"Consecutive identical role at turn {idx} and {idx+1}")
        self.assertEqual(c3[0]["role"], "user")
        self.assertFalse(any("functionResponse" in p for p in c3[0]["parts"]))
        self.assertEqual(c3[-1]["role"], "user")
        self.assertEqual(c3[-1]["parts"][0]["text"], "hey")

    def test_n_large_historical_powershell_output_compression(self):
        """Test N: Large historical tool output (>10KB) is compressed to concise summary without altering SQLite."""
        session_id = "test_n_compress"
        large_stdout = "Power Scheme GUID: 381b4222-f694-41f0-9685-ff5bb260df2e  (Balanced)\n" + ("Subgroup GUID: " + "a" * 100 + "\n") * 120
        raw_tool_result = {
            "success": True,
            "exit_code": 0,
            "stdout": large_stdout,
            "verified": True,
            "evidence": "Power Scheme GUID: 381b4222-f694-41f0-9685-ff5bb260df2e (Balanced)"
        }
        self.memory.add_message(session_id, "user", "check power scheme")
        self.memory.add_message(
            session_id, "assistant", "",
            tool_calls=[{"id": "call_pwr", "type": "function", "function": {"name": "run_powershell", "arguments": '{"command": "powercfg /q"}'}}]
        )
        self.memory.add_message(session_id, "tool", json.dumps(raw_tool_result), name="run_powershell", tool_call_id="call_pwr")
        self.memory.add_message(session_id, "assistant", "Power scheme checked.")
        # New active prompt
        self.memory.add_message(session_id, "user", "Open Notepad.")

        msgs = self.memory.get_messages(session_id, limit=50)
        contents = reconstruct_gemini_contents_from_history(msgs, session_id=session_id)

        is_valid, errors = validate_gemini_contents(contents)
        self.assertTrue(is_valid, f"Validation failed: {errors}")

        # Turn 2 is the historical tool response
        fr_part = contents[2]["parts"][0]["functionResponse"]
        self.assertEqual(fr_part["name"], "run_powershell")
        compressed_output = fr_part["response"]["output"]

        # Assert concise summary <= 50 tokens (~200 chars)
        self.assertIn("summary", compressed_output)
        self.assertLess(len(compressed_output["summary"]), 200)
        self.assertNotIn("Subgroup GUID", compressed_output["summary"])
        self.assertTrue(compressed_output["success"])
        self.assertTrue(compressed_output["verified"])

        # Invariant: SQLite storage must remain completely uncompressed
        sqlite_tool_msg = next(m for m in msgs if m["role"] == "tool")
        self.assertGreater(len(sqlite_tool_msg["content"]), 10000)

    def test_o_token_budget_history_pruning(self):
        """Test O: History pruning strictly respects token budget and keeps recent context."""
        session_id = "test_o_budget"
        # Seed 8 historical completed exchanges
        for k in range(8):
            self.memory.add_message(session_id, "user", f"historical task {k}")
            self.memory.add_message(session_id, "assistant", f"completed historical task {k}")

        # Active prompt
        self.memory.add_message(session_id, "user", "active current task")

        msgs = self.memory.get_messages(session_id, limit=50)
        contents = reconstruct_gemini_contents_from_history(msgs, session_id=session_id, max_history_tokens=300)

        is_valid, errors = validate_gemini_contents(contents)
        self.assertTrue(is_valid, f"Validation failed: {errors}")

        # Budget should keep only the most recent exchanges, omitting distant tasks (task 0, task 1)
        contents_str = json.dumps(contents)
        self.assertIn("active current task", contents_str)
        self.assertNotIn("historical task 0", contents_str)
        self.assertEqual(contents[0]["role"], "user")
        self.assertEqual(contents[-1]["role"], "user")

    def test_p_active_function_call_cycle_preservation(self):
        """Test P: Tool outputs within the active task retain full detail for verification."""
        session_id = "test_p_active"
        self.memory.add_message(session_id, "user", "active file write task")
        full_res = {
            "success": True,
            "path": "C:\\Desktop\\test.txt",
            "bytes_written": 450,
            "verified": True,
            "evidence": "File verified on disk with exact 450 bytes."
        }
        self.memory.add_message(
            session_id, "assistant", "",
            tool_calls=[{"id": "call_w", "type": "function", "function": {"name": "write_file", "arguments": '{"path": "test.txt"}'}}]
        )
        self.memory.add_message(session_id, "tool", json.dumps(full_res), name="write_file", tool_call_id="call_w")

        msgs = self.memory.get_messages(session_id, limit=50)
        contents = reconstruct_gemini_contents_from_history(msgs, session_id=session_id)

        is_valid, errors = validate_gemini_contents(contents)
        self.assertTrue(is_valid, f"Validation failed: {errors}")
        fr = contents[2]["parts"][0]["functionResponse"]
        # Active tool response must preserve full output struct
        self.assertEqual(fr["response"]["output"]["bytes_written"], 450)

    def test_q_usagemetadata_telemetry_extraction(self):
        """Test Q: usageMetadata telemetry is extracted and emitted from Gemini 200 OK responses."""
        from unittest.mock import patch, MagicMock
        from core.agent import JerryAgent
        import httpx

        session_id = "test_q_telemetry"
        mock_resp = MagicMock(spec=httpx.Response)
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "candidates": [
                {
                    "content": {
                        "parts": [{"text": "Hello there!"}],
                        "role": "model"
                    }
                }
            ],
            "usageMetadata": {
                "promptTokenCount": 1850,
                "candidatesTokenCount": 25,
                "totalTokenCount": 1875
            }
        }

        agent = JerryAgent()
        with patch("httpx.Client.post", return_value=mock_resp):
            events = list(agent._run_gemini_turn(session_id, "Hello", "test_key", "gemma-4-31b-it", max_steps=1, executor_only=True))

        telemetry_events = [e for e in events if e.get("type") == "telemetry"]
        self.assertEqual(len(telemetry_events), 1)
        self.assertEqual(telemetry_events[0]["prompt_tokens"], 1850)
        self.assertEqual(telemetry_events[0]["candidates_tokens"], 25)
        self.assertEqual(telemetry_events[0]["total_tokens"], 1875)

    def test_r_verified_fast_path_completion(self):
        """Test R: Verified single-action task completes immediately without follow-up model round-trip."""
        import time
        from unittest.mock import patch, MagicMock
        from core.agent import JerryAgent
        import httpx

        session_id = f"test_r_fastpath_{time.time()}"
        mock_resp = MagicMock(spec=httpx.Response)
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {
                                "functionCall": {
                                    "name": "launch_application",
                                    "args": {"app_name": "notepad.exe"}
                                }
                            }
                        ],
                        "role": "model"
                    }
                }
            ],
            "usageMetadata": {"promptTokenCount": 1900, "candidatesTokenCount": 20, "totalTokenCount": 1920}
        }

        mock_tool_res = {
            "success": True,
            "exit_code": 0,
            "verified": True,
            "evidence": "Launched 'notepad.exe' and verified window appeared."
        }

        from core.outcome_reasoner import OutcomePlan, Subgoal
        single_plan = OutcomePlan(
            raw_prompt="Open Notepad.",
            user_intent="Open Notepad application",
            desired_end_state="Notepad window is visible.",
            is_single_atomic=True,
            required_subgoals=[
                Subgoal(
                    id="launch_notepad",
                    title="Launch Notepad",
                    description="Launch notepad.exe",
                    role="execute",
                    candidate_tools=["launch_application"],
                )
            ],
            available_tools=["launch_application"],
        )
        agent = JerryAgent()
        post_call_count = 0

        def counting_post(*args, **kwargs):
            nonlocal post_call_count
            post_call_count += 1
            return mock_resp

        with patch("httpx.Client.post", side_effect=counting_post), \
             patch("core.tools.tool_dispatcher.execute", return_value=mock_tool_res):
            events = list(
                agent._run_gemini_turn(
                    session_id,
                    "Open Notepad.",
                    "test_gemini_key",
                    "gemma-4-31b-it",
                    max_steps=6,
                    outcome_plan=single_plan,
                    executor_only=True,
                )
            )

        asst_events = [e for e in events if e.get("type") == "assistant_message"]
        self.assertEqual(len(asst_events), 1)
        self.assertIn("Launched 'notepad.exe'", asst_events[0]["content"])
        # Crucial: Must have made exactly ONE API post (skipping the redundant follow-up call)
        self.assertEqual(post_call_count, 1)

    def test_s_503_retry_backoff_and_jitter(self):
        """Test S: 503 server-busy triggers backoff with jitter and succeeds on retry."""
        from unittest.mock import patch, MagicMock
        from core.agent import JerryAgent
        import httpx

        session_id = "test_s_retry503"
        resp_503 = MagicMock(spec=httpx.Response)
        resp_503.status_code = 503
        resp_503.text = '{"error": {"code": 503, "message": "High demand"}}'

        resp_200 = MagicMock(spec=httpx.Response)
        resp_200.status_code = 200
        resp_200.json.return_value = {
            "candidates": [{"content": {"parts": [{"text": "Success after 503"}], "role": "model"}}],
            "usageMetadata": {"promptTokenCount": 1950, "candidatesTokenCount": 10, "totalTokenCount": 1960}
        }

        agent = JerryAgent()
        with patch("httpx.Client.post", side_effect=[resp_503, resp_200]), \
             patch("time.sleep") as mock_sleep:
            events = list(agent._run_gemini_turn(session_id, "Test 503", "test_key", "gemma-4-31b-it", max_steps=1, executor_only=True))

        asst_events = [e for e in events if e.get("type") == "assistant_message"]
        self.assertEqual(len(asst_events), 1)
        self.assertEqual(asst_events[0]["content"], "Success after 503")
        # Assert sleep was called with backoff > 3.0s
        self.assertTrue(mock_sleep.called)
        self.assertGreaterEqual(mock_sleep.call_args[0][0], 3.0)

    def test_t_429_retry_delay_handling(self):
        """Test T: 429 quota error with long retryDelay halts gracefully without gateway flooding."""
        from unittest.mock import patch, MagicMock
        from core.agent import JerryAgent
        import httpx

        session_id = "test_t_retry429"
        resp_429 = MagicMock(spec=httpx.Response)
        resp_429.status_code = 429
        resp_429.headers = {}
        resp_429.text = '{"error": {"code": 429, "details": [{"retryDelay": "45s"}]}}'
        resp_429.json.return_value = {
            "error": {
                "code": 429,
                "message": "Resource exhausted",
                "details": [{"retryDelay": "45s"}]
            }
        }

        agent = JerryAgent()
        with patch("httpx.Client.post", return_value=resp_429):
            events = list(agent._run_gemini_turn(session_id, "Test 429", "test_key", "gemma-4-31b-it", max_steps=1, executor_only=True))

        err_events = [e for e in events if e.get("type") == "error"]
        self.assertEqual(len(err_events), 1)
        self.assertIn("16,000 TPM limit", err_events[0]["message"])
        self.assertIn("45s", err_events[0]["message"])


if __name__ == "__main__":
    unittest.main()
