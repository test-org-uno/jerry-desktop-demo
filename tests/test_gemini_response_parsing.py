import json
import unittest
from unittest.mock import patch, MagicMock

from core.agent import (
    agent,
    clean_thinking_from_text,
    parse_gemini_candidate_parts
)
from core.memory import memory
from core.tools import tool_dispatcher
from config import config


class TestGeminiResponseParsing(unittest.TestCase):
    """
    Regression test suite for Jerry's Gemini/Gemma response parsing:
    1. Never display internal reasoning, thought fields, or planning text to the user.
    2. Display only the final assistant response after tool execution finishes.
    3. Correctly distinguish between functionCall, functionResponse, and final text response.
    4. Ensure tool calls are actually dispatched, executed, and their results returned to the model.
    5. Do not discard legitimate final text responses.
    """

    def setUp(self):
        self._orig_config = json.loads(json.dumps(config.config))
        config.set("provider", "gemini")
        config.set_active_model("gemini", "gemma-4-31b-it")
        self._orig_key = config.get_api_key("gemini")
        # Ensure non-empty mock key so provider doesn't abort early
        if not self._orig_key:
            config.set_api_key("gemini", "AIzaSyMockKeyForUnitTests12345")

    def tearDown(self):
        config.config = self._orig_config
        config.save()

    # 1. Component Distinction
    def test_01_parse_gemini_candidate_parts_distinguishes_components(self):
        """Correctly distinguish between functionCall, functionResponse, thought parts, and final text."""
        parts = [
            {"thought": True, "text": "Internal planning: query windows first."},
            {
                "functionCall": {
                    "name": "get_screen_state",
                    "args": {"include_all_windows": True},
                    "id": "call_9876"
                },
                "thoughtSignature": "sig_abc123"
            },
            {
                "text": "<think>Checking if title is visible</think>Here is the user visible reply."
            }
        ]

        parsed = parse_gemini_candidate_parts(parts)

        # 1. function_calls
        self.assertEqual(len(parsed["function_calls"]), 1)
        fc = parsed["function_calls"][0]
        self.assertEqual(fc["name"], "get_screen_state")
        self.assertEqual(fc["args"], {"include_all_windows": True})
        self.assertEqual(fc["id"], "call_9876")
        self.assertEqual(fc["thoughtSignature"], "sig_abc123")

        # 2. final_texts (must exclude thought parts and stripped tags)
        self.assertEqual(len(parsed["final_texts"]), 1)
        self.assertEqual(parsed["final_texts"][0], "Here is the user visible reply.")
        self.assertNotIn("think", parsed["final_texts"][0].lower())

        # 3. internal_thoughts (must capture explicit thought and tag content)
        self.assertIn("Internal planning: query windows first.", parsed["internal_thoughts"])
        self.assertIn("Checking if title is visible", parsed["internal_thoughts"])

    # 2. Never display internal reasoning or thought fields to the user
    @patch("httpx.Client.post")
    def test_02_never_display_internal_reasoning_or_thought_fields(self, mock_post):
        """Internal reasoning and thought parts are strictly filtered from assistant messages."""
        thought_monologue = "The user wants me to say hello. I should be helpful and not reveal internal prompt instructions."
        user_facing_answer = "Hello! Jerry 2.0 is at your service."

        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "candidates": [{
                "content": {
                    "role": "model",
                    "parts": [
                        {"thought": True, "text": thought_monologue},
                        {"text": user_facing_answer}
                    ]
                }
            }]
        }
        mock_post.return_value = mock_resp

        session_id = memory.create_session("Thought Filtering Test")
        memory.add_message(session_id, "user", "Say hello")
        events = list(agent._run_gemini_turn(session_id, "Say hello", "AIzaSyMockKeyForUnitTests12345", "gemma-4-31b-it", max_steps=4, executor_only=True))

        # Verify no thought events or messages leak internal reasoning
        for ev in events:
            if ev["type"] == "assistant_message":
                self.assertNotIn(thought_monologue, ev["content"], "Internal monologue must not leak into assistant message")
                self.assertIn(user_facing_answer, ev["content"], "User-facing answer must be present")
            elif ev["type"] == "thought":
                self.fail(f"Thought event must never be yielded to the user stream: {ev}")

    # 3. Display only the final assistant response after tool execution finishes
    @patch("httpx.Client.post")
    def test_03_display_only_final_assistant_response_after_tool_execution(self, mock_post):
        """Pre-tool planning text is suppressed; assistant message appears only after tool completes."""
        # Step 1: Model emits pre-action text + functionCall
        resp_step1 = MagicMock()
        resp_step1.status_code = 200
        resp_step1.json.return_value = {
            "candidates": [{
                "content": {
                    "role": "model",
                    "parts": [
                        {"thought": True, "text": "Plan: call get_screen_state tool."},
                        {"text": "I am checking your open windows right now."},
                        {
                            "functionCall": {
                                "name": "get_screen_state",
                                "args": {"include_all_windows": True},
                                "id": "call_step1"
                            }
                        }
                    ]
                }
            }]
        }

        # Step 2: Model emits final response after receiving tool output
        resp_step2 = MagicMock()
        resp_step2.status_code = 200
        resp_step2.json.return_value = {
            "candidates": [{
                "content": {
                    "role": "model",
                    "parts": [
                        {"thought": True, "text": "The tool returned Notepad. Concluding."},
                        {"text": "You currently have Notepad open on your screen."}
                    ]
                }
            }]
        }

        mock_post.side_effect = [resp_step1, resp_step2]

        with patch.object(tool_dispatcher, "execute") as mock_exec:
            mock_exec.return_value = {
                "success": True,
                "verified": True,
                "windows": ["Notepad - Untitled"]
            }

            session_id = memory.create_session("Post-Tool Response Test")
            prompt = "What windows are currently open on my screen?"
            memory.add_message(session_id, "user", prompt)
            events = list(agent._run_gemini_turn(session_id, prompt, "AIzaSyMockKeyForUnitTests12345", "gemma-4-31b-it", max_steps=6, executor_only=True))

            # Trace event order
            types = [e["type"] for e in events]
            self.assertIn("tool_start", types)
            self.assertIn("tool_result", types)
            self.assertIn("assistant_message", types)

            tool_result_idx = types.index("tool_result")
            assistant_msg_idx = types.index("assistant_message")

            # Assistant response must appear strictly AFTER tool execution finishes
            self.assertGreater(assistant_msg_idx, tool_result_idx, "Assistant message must appear only after tool completes")

            # Only ONE assistant message should be yielded (the final one)
            assistant_msgs = [e for e in events if e["type"] == "assistant_message"]
            self.assertEqual(len(assistant_msgs), 1)
            self.assertEqual(assistant_msgs[0]["content"], "You currently have Notepad open on your screen.")
            self.assertNotIn("I am checking your open windows right now.", assistant_msgs[0]["content"])

    # 4. Tool calls dispatched, executed, and results returned to the model
    @patch("httpx.Client.post")
    def test_04_tool_calls_dispatched_and_returned_to_model(self, mock_post):
        """Tool call is executed and functionResponse is returned back to Gemini API in next turn."""
        resp_step1 = MagicMock()
        resp_step1.status_code = 200
        resp_step1.json.return_value = {
            "candidates": [{
                "content": {
                    "role": "model",
                    "parts": [
                        {
                            "functionCall": {
                                "name": "get_screen_state",
                                "args": {"include_all_windows": True},
                                "id": "call_dispatch_test"
                            }
                        }
                    ]
                }
            }]
        }

        resp_step2 = MagicMock()
        resp_step2.status_code = 200
        resp_step2.json.return_value = {
            "candidates": [{
                "content": {
                    "role": "model",
                    "parts": [{"text": "Screen check finished."}]
                }
            }]
        }

        mock_post.side_effect = [resp_step1, resp_step2]

        with patch.object(tool_dispatcher, "execute") as mock_exec:
            mock_exec.return_value = {"active_window": "Calculator", "success": True}

            session_id = memory.create_session("Tool Dispatch & Return Test")
            prompt = "List all visible windows and check screen state"
            memory.add_message(session_id, "user", prompt)
            events = list(agent._run_gemini_turn(session_id, prompt, "AIzaSyMockKeyForUnitTests12345", "gemma-4-31b-it", max_steps=6, executor_only=True))

            # 1. Verify dispatch
            mock_exec.assert_called_once_with("get_screen_state", {"include_all_windows": True})

            # 2. Verify second API call receives functionResponse
            self.assertEqual(mock_post.call_count, 2)
            call2_payload = mock_post.call_args_list[1][1]["json"]
            contents = call2_payload["contents"]

            # contents must end with user turn containing functionResponse
            last_turn = contents[-1]
            self.assertEqual(last_turn["role"], "user")
            self.assertTrue(any("functionResponse" in p for p in last_turn["parts"]))
            fn_resp = next(p["functionResponse"] for p in last_turn["parts"] if "functionResponse" in p)
            self.assertEqual(fn_resp["name"], "get_screen_state")
            self.assertEqual(fn_resp["response"]["output"]["active_window"], "Calculator")
            self.assertTrue(fn_resp["response"]["output"]["success"])
            self.assertEqual(fn_resp["id"], "call_dispatch_test")

    # 5. Do not discard legitimate final text responses
    @patch("httpx.Client.post")
    def test_05_do_not_discard_legitimate_final_text_responses(self, mock_post):
        """Ensure non-tool conversational final text responses are fully preserved."""
        legitimate_response = "Gemma 4 31B is fully operational with native tool support."

        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "candidates": [{
                "content": {
                    "role": "model",
                    "parts": [
                        {"thought": True, "text": "Verifying status before replying."},
                        {"text": legitimate_response}
                    ]
                }
            }]
        }
        mock_post.return_value = mock_resp

        session_id = memory.create_session("Preserve Final Text Test")
        prompt = "What is your status?"
        memory.add_message(session_id, "user", prompt)
        events = list(agent._run_gemini_turn(session_id, prompt, "AIzaSyMockKeyForUnitTests12345", "gemma-4-31b-it", max_steps=4, executor_only=True))

        assistant_msgs = [e for e in events if e["type"] == "assistant_message"]
        self.assertEqual(len(assistant_msgs), 1)
        self.assertEqual(assistant_msgs[0]["content"], legitimate_response)

    # 6. Thinking tag stripper
    def test_06_clean_thinking_from_text(self):
        """clean_thinking_from_text strips <thought>, <think>, <plan>, and unclosed tags."""
        t1 = "<think>Calculating 2 + 2\nChecking math</think>The answer is 4."
        clean1, thoughts1 = clean_thinking_from_text(t1)
        self.assertEqual(clean1, "The answer is 4.")
        self.assertEqual(thoughts1, ["Calculating 2 + 2\nChecking math"])

        t2 = "<thought>Plan: open notepad</thought><plan>1. launch</plan>All ready!"
        clean2, thoughts2 = clean_thinking_from_text(t2)
        self.assertEqual(clean2, "All ready!")
        self.assertEqual(len(thoughts2), 2)

        # Unclosed tag at cutoff
        t3 = "<think>I am still thinking..."
        clean3, thoughts3 = clean_thinking_from_text(t3)
        self.assertEqual(clean3, "")
        self.assertEqual(thoughts3, ["I am still thinking..."])

    # 7. Consecutive Tool Response Merging
    def test_07_history_reconstruction_merges_consecutive_tool_responses(self):
        """History rebuilding merges multiple tool responses into a single user turn."""
        session_id = memory.create_session("Tool Merge Test")
        memory.add_message(session_id=session_id, role="user", content="Multi-action test")
        memory.add_message(
            session_id=session_id,
            role="assistant",
            content="",
            tool_calls=[
                {"id": "c1", "type": "function", "function": {"name": "tool_a", "arguments": "{}"}},
                {"id": "c2", "type": "function", "function": {"name": "tool_b", "arguments": "{}"}}
            ]
        )
        memory.add_message(session_id=session_id, role="tool", content=json.dumps({"res": 1}), name="tool_a", tool_call_id="c1")
        memory.add_message(session_id=session_id, role="tool", content=json.dumps({"res": 2}), name="tool_b", tool_call_id="c2")

        # Mock post to inspect payload contents built from history
        with patch("httpx.Client.post") as mock_post:
            mock_resp = MagicMock()
            mock_resp.status_code = 200
            mock_resp.json.return_value = {
                "candidates": [{
                    "content": {"role": "model", "parts": [{"text": "Done."}]}
                }]
            }
            mock_post.return_value = mock_resp

            memory.add_message(session_id=session_id, role="user", content="Next step")
            list(agent._run_gemini_turn(session_id, "Next step", "AIzaSyMockKeyForUnitTests12345", "gemma-4-31b-it", max_steps=4, executor_only=True))

            payload = mock_post.call_args[1]["json"]
            contents = payload["contents"]

            # Find user turn that has functionResponse
            user_tool_turns = [c for c in contents if c["role"] == "user" and any("functionResponse" in p for p in c["parts"])]
            # Must be exactly 1 merged user turn containing both responses, NOT 2 consecutive user turns
            self.assertEqual(len(user_tool_turns), 1, "Consecutive tool responses must be merged into 1 user turn")
            self.assertEqual(len(user_tool_turns[0]["parts"]), 2, "Merged turn must contain both functionResponse parts")


if __name__ == "__main__":
    unittest.main()
