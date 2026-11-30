"""
Mocked test suite for Stage 2: Token Efficiency, History Compression,
UI/Screen Compaction, Shared Rate-Limit Tracking, and 429 Recovery.

Zero live network calls, desktop actions, or user config/DB mutations.
"""

import json
import os
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import win32gui
from core.agent import JerryAgent, SYSTEM_INSTRUCTION, agent
from core.gemini_history import build_openai_history_messages, shrink_openai_messages_for_retry
from core.memory import SessionMemory
from core.outcome_reasoner import (
    AUDITOR_SYSTEM_PROMPT,
    PLANNER_SYSTEM_PROMPT,
    OutcomePlan,
    OutcomeReasoner,
    OutcomeReasoningError,
    Subgoal,
    ToolCapabilityCatalog,
    outcome_reasoner,
)
from core.perception import perception
from core.rate_limiter import estimate_payload_tokens, rate_limit_tracker
from core.tools import TOOL_DEFINITIONS, tool_dispatcher


def _make_resp(status_code=200, json_body=None, text="", headers=None):
    resp = MagicMock()
    resp.status_code = status_code
    resp.headers = headers or {}
    if json_body is not None:
        resp.json.return_value = json_body
        resp.text = text or json.dumps(json_body)
    else:
        resp.json.side_effect = ValueError("No JSON")
        resp.text = text
    return resp


def _openai_json_resp(obj: dict, headers=None):
    return _make_resp(
        200,
        json_body={
            "choices": [{"message": {"role": "assistant", "content": json.dumps(obj, ensure_ascii=False), "tool_calls": None}}],
            "usage": {"prompt_tokens": 500, "completion_tokens": 80, "total_tokens": 580},
        },
        headers=headers,
    )


def _openai_tool_resp(name: str, args: dict, call_id: str = "tc1", headers=None):
    return _make_resp(
        200,
        json_body={
            "choices": [{
                "message": {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [{"id": call_id, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}],
                }
            }],
            "usage": {"prompt_tokens": 700, "completion_tokens": 30, "total_tokens": 730},
        },
        headers=headers,
    )


def _openai_text_resp(text: str, headers=None):
    return _make_resp(
        200,
        json_body={
            "choices": [{"message": {"role": "assistant", "content": text, "tool_calls": None}}],
            "usage": {"prompt_tokens": 800, "completion_tokens": 40, "total_tokens": 840},
        },
        headers=headers,
    )


def _sample_browser_plan_dict():
    return {
        "user_intent": "Open browser to example.com and read the page heading.",
        "desired_end_state": "Browser shows example.com and heading is read back.",
        "is_conversational": False,
        "is_single_atomic": False,
        "clarification_policy": {"needs_clarification": False, "reason": "", "question": "", "options": []},
        "preconditions_and_constraints": ["Network available"],
        "required_subgoals": [
            {
                "id": "open_browser",
                "title": "Launch Chrome to example.com",
                "description": "Launch chrome.exe with URL",
                "role": "execute",
                "candidate_tools": ["launch_application"],
                "preconditions": [],
                "verification_strategy": "Verify browser navigation",
                "success_criteria": ["example.com active"],
                "required": True,
                "requires_independent_verification": True,
            },
            {
                "id": "read_heading",
                "title": "Read page heading",
                "description": "Inspect window elements",
                "role": "verify",
                "candidate_tools": ["inspect_window_elements"],
                "preconditions": ["Browser visible"],
                "verification_strategy": "Read heading via UIA",
                "success_criteria": ["Exact heading retrieved"],
                "required": True,
                "requires_independent_verification": True,
            },
        ],
        "overall_verification_criteria": ["URL verified", "Heading reported"],
    }


def _fake_uia_ctrl(name, ctype, left, top, width, height, auto_id="", value="", children=None):
    ctrl = MagicMock()
    ctrl.Name = name
    ctrl.ControlTypeName = ctype
    ctrl.AutomationId = auto_id
    ctrl.NativeWindowHandle = 0
    ctrl.ProcessId = 0
    ctrl.IsEnabled = True
    rect = MagicMock()
    rect.left = left
    rect.top = top
    rect.width.return_value = width
    rect.height.return_value = height
    ctrl.BoundingRectangle = rect
    vp = MagicMock()
    vp.Value = value
    ctrl.GetValuePattern.return_value = vp
    ctrl.GetChildren.return_value = children or []
    return ctrl


class TestStage2TokenAndRateLimit(unittest.TestCase):
    def setUp(self):
        rate_limit_tracker.reset()
        tool_dispatcher.reset_session_state()
        self.tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.test_db = os.path.join(self.tmpdir.name, "stage2_test.db")
        self.tmp_memory = SessionMemory(db_path=self.test_db)

    def tearDown(self):
        rate_limit_tracker.reset()
        self.tmp_memory = None  # release reference so GC can close SQLite connections
        import gc
        gc.collect()
        self.tmpdir.cleanup()

    def test_01_serialized_payload_budgets_and_no_duplicate_feedback(self):
        """1. Planner, Executor, and Auditor payloads stay compact without duplicating feedback."""
        catalog = ToolCapabilityCatalog.from_definitions(TOOL_DEFINITIONS)
        catalog_text = catalog.render_for_prompt()
        self.assertLess(len(catalog_text), 2200)
        self.assertLess(len(PLANNER_SYSTEM_PROMPT), 2200)
        self.assertLess(len(AUDITOR_SYSTEM_PROMPT), 1600)
        self.assertLess(len(SYSTEM_INSTRUCTION), 1100)

        plan_obj = OutcomePlan.from_dict(
            _sample_browser_plan_dict(),
            raw_prompt="Open Chrome, go to https://example.com, read the heading.",
            tool_catalog=catalog,
            system_context={"os": "Windows 11", "is_admin": False, "session_target": {"has_active_target": False}},
        )

        # Auditor input must omit planner-only metadata (available_tools list, system_context, indent=2)
        audit_dict = plan_obj.to_audit_dict()
        self.assertNotIn("available_tools", audit_dict)
        self.assertNotIn("system_context", audit_dict)
        records, inv = OutcomeReasoner.build_execution_observations(
            ["launch_application", "inspect_window_elements"],
            [
                {"success": True, "verified": True, "evidence": "Opened example.com"},
                {"success": True, "verified": True, "browser_info": {"current_url": "example.com", "heading": "Example Domain"}},
            ],
        )
        auditor_input = OutcomeReasoner._build_auditor_input(plan_obj, records, inv, "The heading is Example Domain.")
        self.assertNotIn("\n  \"", auditor_input, "Auditor payload should use compact JSON without pretty-print indent")
        self.assertLess(estimate_payload_tokens({"s": AUDITOR_SYSTEM_PROMPT, "u": auditor_input}), 1100)

        # Cleanly verified steps must NOT echo duplicate per-step records back into system prompt
        fb_clean = agent._build_outcome_feedback_note(
            plan_obj,
            ["launch_application"],
            [{"success": True, "verified": True, "evidence": "Launched Chrome"}],
        )
        self.assertEqual(fb_clean, "")

        # Unverified exit-0 step DOES emit concise warning note
        fb_exit0 = agent._build_outcome_feedback_note(
            plan_obj,
            ["run_powershell"],
            [{"success": True, "verified": True, "command": "tzutil /s IST", "verification": {"verified": True, "type": "command_exit_zero", "end_state_verified": False}}],
        )
        self.assertIn("exit_code==0", fb_exit0)

    def test_02_openai_history_compression_bounds_large_histories(self):
        """2. Large multi-turn OpenAI history compresses old turns within budget without altering SQLite."""
        sid = self.tmp_memory.create_session("Large History Test")
        big_uia_dump = json.dumps({
            "window": {"hwnd": 100, "title": "Chrome"},
            "elements": [{"name": f"Btn {i}", "type": "Button"} for i in range(40)],
            "evidence": "Read Example Domain heading successfully.",
        })
        for ex_idx in range(6):
            self.tmp_memory.add_message(sid, "user", f"Task {ex_idx}: inspect app {ex_idx}")
            self.tmp_memory.add_message(
                sid,
                "assistant",
                "",
                tool_calls=[{"id": f"c_{ex_idx}", "type": "function", "function": {"name": "inspect_window_elements", "arguments": json.dumps({"hwnd": 100 + ex_idx})}}],
            )
            self.tmp_memory.add_message(sid, "tool", big_uia_dump, tool_call_id=f"c_{ex_idx}", name="inspect_window_elements")
            self.tmp_memory.add_message(sid, "assistant", f"Finished task {ex_idx}.")

        self.tmp_memory.add_message(sid, "user", "Now check the current active window title.")
        raw = self.tmp_memory.get_messages(sid, limit=60)
        self.assertEqual(len(raw), 25)

        built = build_openai_history_messages(raw, max_history_tokens=600, max_past_exchanges=3)
        self.assertGreaterEqual(len(built), 1)
        self.assertEqual(built[0]["role"], "user", "Window must start cleanly on user boundary")
        self.assertEqual(built[-1], {"role": "user", "content": "Now check the current active window title."})

        # Past user exchanges bounded to <= 3 plus 1 active user turn -> total user messages <= 4
        user_msgs = [m for m in built if m["role"] == "user"]
        self.assertLessEqual(len(user_msgs), 4)

        # Past tool messages compressed well below the original >2500-char raw dump
        past_tool_msgs = [m for m in built[:-1] if m["role"] == "tool"]
        for tm in past_tool_msgs:
            self.assertLess(len(tm["content"]), 240)
            parsed = json.loads(tm["content"])
            self.assertIn("summary", parsed)

        # SQLite storage remains untouched
        raw_after = self.tmp_memory.get_messages(sid, limit=60)
        self.assertEqual(len(raw_after), 25)
        self.assertEqual(len(raw_after[2]["content"]), len(big_uia_dump))

    def test_03_ui_and_screen_state_compaction_preserves_ownership_and_evidence(self):
        """3. Unnamed Pane noise is skipped and live UI/screen dumps compact cleanly as valid JSON."""
        pane_nodes = [_fake_uia_ctrl("", "PaneControl", 0, 0, 1920, 1080) for _ in range(18)]
        useful_children = [
            _fake_uia_ctrl("Address and search bar", "EditControl", 198, 64, 1495, 31, auto_id="view_1012", value="example.com"),
            _fake_uia_ctrl("Example Domain", "DocumentControl", 0, 109, 1920, 912, auto_id="RootWebArea", value="https://example.com/"),
            _fake_uia_ctrl("Example Domain", "HeadingControl", 692, 200, 500, 48),
            _fake_uia_ctrl("Learn more", "HyperlinkControl", 900, 1010, 101, 28, value="https://iana.org/help/example-domains"),
            _fake_uia_ctrl("Minimize", "ButtonControl", 1749, 0, 57, 50, auto_id="view_1"),
        ]
        # Nest useful nodes inside an unnamed Pane container to confirm children still traverse cleanly
        wrapper_pane = _fake_uia_ctrl("", "PaneControl", 0, 0, 1920, 1080, children=useful_children)
        root_ctrl = _fake_uia_ctrl("Example Domain - Google Chrome", "WindowControl", 0, 0, 1920, 1080, children=pane_nodes + [wrapper_pane])
        root_ctrl.Exists.return_value = True

        fake_win_info = {
            "hwnd": 132304,
            "title": "Example Domain - Google Chrome",
            "process_name": "chrome.exe",
            "pid": 16696,
            "class_name": "Chrome_WidgetWin_1",
            "rect": {"left": 0, "top": 0, "right": 1920, "bottom": 1080, "width": 1920, "height": 1080},
            "state": "maximized",
        }
        with patch.object(win32gui, "IsWindow", return_value=True), \
             patch("core.actions.is_forbidden_input_target", return_value=False), \
             patch("core.actions._is_pid_forbidden", return_value=False), \
             patch("core.perception.WindowsPerception.get_window_info", return_value=fake_win_info), \
             patch("core.actions.run_on_interactive_desktop", side_effect=RuntimeError("not interactive desktop")), \
             patch("uiautomation.ControlFromHandle", return_value=root_ctrl):
            ui_res = perception.get_ui_elements(hwnd=132304, max_elements=50)

        self.assertEqual(ui_res["window"], fake_win_info)
        self.assertEqual(ui_res["browser_info"]["current_url"], "example.com")
        self.assertEqual(ui_res["browser_info"]["document_title"], "Example Domain")
        self.assertEqual(ui_res["browser_info"]["primary_heading"], "Example Domain")
        # All 19 blank PaneControls omitted while all 5 meaningful controls preserved with rect/center intact
        self.assertEqual(len(ui_res["elements"]), 5)
        for el in ui_res["elements"]:
            self.assertNotEqual(el["type"], "Pane")
            self.assertIn("center", el["rect"])
        # Empty automation_id must not bloat JSON
        hyperlink = next(e for e in ui_res["elements"] if e["name"] == "Learn more")
        self.assertNotIn("automation_id", hyperlink)

        # Compact live tool output keeps valid JSON under 1200 chars even for giant UIA outputs
        giant_ui = {
            "window": fake_win_info,
            "browser_info": ui_res["browser_info"],
            "total_actionable_elements": 40,
            "elements": [
                {"name": f"Control item number {i}", "type": "Button", "rect": {"x": i, "y": i, "width": 80, "height": 30, "center": [i + 40, i + 15]}, "is_enabled": True}
                for i in range(40)
            ],
        }
        compacted_str = JerryAgent._compact_live_tool_output("inspect_window_elements", giant_ui, max_chars=1200)
        self.assertLessEqual(len(compacted_str), 1200)
        compacted_json = json.loads(compacted_str)
        self.assertEqual(compacted_json["window"]["hwnd"], 132304)
        self.assertEqual(compacted_json["browser_info"]["heading"], "Example Domain")

        # get_screen_state compacts background window entries cleanly while preserving active_window
        fake_wins = [
            {**fake_win_info, "hwnd": 1000 + i, "title": f"Window {i} - Some Application Title"}
            for i in range(10)
        ]
        with patch.object(perception, "get_active_window", return_value=fake_win_info), \
             patch.object(perception, "get_system_status", return_value={"screen_resolution": "1920x1080"}), \
             patch.object(perception, "list_visible_windows", return_value=fake_wins):
            ss = tool_dispatcher.execute("get_screen_state", {"include_all_windows": True}, user_prompt="List all open windows")
        self.assertEqual(ss["active_window"], fake_win_info)
        self.assertEqual(len(ss["visible_windows"]), 10)
        self.assertNotIn("rect", ss["visible_windows"][0])
        self.assertIn("hwnd", ss["visible_windows"][0])

    def test_04_multistep_large_history_and_uia_receives_independent_audit(self):
        """4. Multi-step execution with large history and UIA output runs full Plan->Execute->Audit cleanly."""
        sid = self.tmp_memory.create_session("Multi-Step Audited Session")
        for i in range(4):
            self.tmp_memory.add_message(sid, "user", f"Old task {i}")
            self.tmp_memory.add_message(sid, "assistant", "", tool_calls=[{"id": f"old_{i}", "type": "function", "function": {"name": "get_screen_state", "arguments": "{}"}}])
            self.tmp_memory.add_message(sid, "tool", json.dumps({"active_window": {"title": "Old"}, "padding": "X" * 2000}), tool_call_id=f"old_{i}", name="get_screen_state")
            self.tmp_memory.add_message(sid, "assistant", f"Old reply {i}")

        sent_payloads = []
        plan_json = _sample_browser_plan_dict()
        audit_json = {
            "completion_status": "complete",
            "desired_end_state_met": True,
            "auditor_reasoning": "Browser launched to example.com and heading verified.",
            "subgoal_assessments": [
                {"id": "open_browser", "title": "Launch Chrome to example.com", "status": "verified", "evidence": "Verified example.com"},
                {"id": "read_heading", "title": "Read page heading", "status": "verified", "evidence": "Heading Example Domain"},
            ],
            "unverified_operations": [],
            "summary_text": "Page heading is: Example Domain",
        }
        headers_ok = {"x-ratelimit-limit-tokens": "8000", "x-ratelimit-remaining-tokens": "5200", "x-ratelimit-reset-tokens": "2s"}
        responses = [
            _openai_json_resp(plan_json, headers=headers_ok),
            _openai_tool_resp("launch_application", {"app_name": "chrome.exe", "args": "https://example.com"}, "c1", headers=headers_ok),
            _openai_tool_resp("inspect_window_elements", {"hwnd": 132304}, "c2", headers=headers_ok),
            _openai_text_resp("The page heading says Example Domain.", headers=headers_ok),
            _openai_json_resp(audit_json, headers=headers_ok),
        ]

        def _mock_post(url, json=None, headers=None, **kwargs):
            sent_payloads.append(json)
            return responses.pop(0)

        def _mock_exec(name, args):
            if name == "launch_application":
                return {
                    "success": True, "verified": True, "process_launched": True,
                    "is_new_instance": False, "reused": True, "hwnd": 132304,
                    "verification": {"verified": True, "type": "verified_observation", "end_state_verified": True},
                    "evidence": "Verified navigation to example.com (HWND 132304)",
                }
            return {
                "window": {"hwnd": 132304, "title": "Example Domain - Google Chrome"},
                "browser_info": {"current_url": "example.com", "heading": "Example Domain"},
                "elements": [{"name": f"El {i}", "type": "Button", "rect": {"x": i, "y": 1, "width": 20, "height": 20, "center": [i, 10]}, "is_enabled": True} for i in range(40)],
                "verified": True,
                "evidence": "Observed heading Example Domain",
            }

        with patch("core.agent.memory", self.tmp_memory), \
             patch("config.config.get", side_effect=lambda k, d=None: "groq" if k == "provider" else d), \
             patch("config.config.get_api_key", return_value="gsk_test_key"), \
             patch("config.config.get_active_model", return_value="openai/gpt-oss-120b"), \
             patch("core.perception.WindowsPerception.get_window_info", return_value={"hwnd": 132304, "title": "Example Domain - Google Chrome", "process_name": "chrome.exe", "pid": 16696}), \
             patch("core.agent.tool_dispatcher.execute", side_effect=_mock_exec), \
             patch("httpx.Client.post", side_effect=_mock_post):
            events = list(agent.run_turn(sid, "Open Chrome, go to https://example.com, read the heading."))

        # All 5 stages executed cleanly (Plan + 3 Exec steps + Independent Audit)
        self.assertEqual(len(sent_payloads), 5)
        for p in sent_payloads:
            self.assertLess(estimate_payload_tokens(p), 5000, "Every request must remain well below 8,000 TPM")

        eval_ev = next(e["evaluation"] for e in events if e.get("type") == "outcome_evaluation")
        self.assertEqual(eval_ev["completion_status"], "complete")
        self.assertTrue(eval_ev["desired_end_state_met"])
        asst = [e["content"] for e in events if e.get("type") == "assistant_message"]
        self.assertEqual(asst, ["Page heading is: Example Domain"])

        # Confirm shared tracker recorded live TPM headers
        bucket = rate_limit_tracker.get_bucket("groq", "openai/gpt-oss-120b")
        self.assertEqual(bucket["limit_tokens"], 8000)
        self.assertEqual(bucket["remaining_tokens"], 5200)

    def test_05_transient_429_recovery_executor_planner_auditor(self):
        """5. Transient TPM 429s recover cleanly across Executor, Auditor, and shared budget tracking."""
        sid = self.tmp_memory.create_session("429 Recovery")
        self.tmp_memory.add_message(sid, "user", "Previous turn")
        self.tmp_memory.add_message(sid, "assistant", "Previous reply")

        plan_json = {
            "user_intent": "Check clipboard text.",
            "desired_end_state": "Clipboard text read.",
            "is_conversational": False,
            "is_single_atomic": True,
            "clarification_policy": {"needs_clarification": False, "reason": "", "question": "", "options": []},
            "preconditions_and_constraints": [],
            "required_subgoals": [
                {"id": "clip", "title": "Read clipboard", "description": "Get clipboard", "role": "inspect", "candidate_tools": ["clipboard_action"], "preconditions": [], "verification_strategy": "Readback", "success_criteria": ["Clipboard read"], "required": True, "requires_independent_verification": False}
            ],
            "overall_verification_criteria": ["Clipboard read"],
        }
        audit_json = {
            "completion_status": "complete",
            "desired_end_state_met": True,
            "auditor_reasoning": "Clipboard inspected.",
            "subgoal_assessments": [{"id": "clip", "title": "Read clipboard", "status": "verified", "evidence": "Clipboard text: hello"}],
            "unverified_operations": [],
            "summary_text": "Clipboard contains: hello",
        }

        resp_429_exec = _make_resp(
            429,
            json_body={"error": {"message": "Rate limit reached on tokens per min (TPM): Limit 8000, Used 7456, Requested 1800. Please try again in 22s."}},
            headers={"retry-after": "22", "x-ratelimit-limit-tokens": "8000", "x-ratelimit-remaining-tokens": "544", "x-ratelimit-reset-tokens": "22s"},
        )
        resp_429_audit = _make_resp(
            429,
            json_body={"error": {"message": "Rate limit reached on TPM: Limit 8000, Used 7700, Requested 900. Please try again in 6s."}},
            headers={"x-ratelimit-limit-tokens": "8000", "x-ratelimit-remaining-tokens": "300", "x-ratelimit-reset-tokens": "6s"},
        )

        # Notice Exec Step 2 returns 200 with tight remaining_tokens=400 & reset=4s to prove pre-audit TPM wait
        headers_tight = {"x-ratelimit-limit-tokens": "8000", "x-ratelimit-remaining-tokens": "400", "x-ratelimit-reset-tokens": "4s"}
        responses = [
            _openai_json_resp(plan_json),
            resp_429_exec,
            _openai_tool_resp("clipboard_action", {"action": "get"}, "c1", headers=headers_tight),
            _openai_text_resp("Clipboard holds hello.", headers=headers_tight),
            resp_429_audit,
            _openai_json_resp(audit_json),
        ]
        sent_payloads = []
        sleeps = []

        def _mock_post(url, json=None, headers=None, **kwargs):
            sent_payloads.append(json)
            return responses.pop(0)

        with patch("core.agent.memory", self.tmp_memory), \
             patch("config.config.get", side_effect=lambda k, d=None: "groq" if k == "provider" else d), \
             patch("config.config.get_api_key", return_value="gsk_test_key"), \
             patch("config.config.get_active_model", return_value="openai/gpt-oss-120b"), \
             patch("core.agent.tool_dispatcher.execute", return_value={"success": True, "verified": True, "clipboard_text": "hello", "evidence": "Clipboard text: hello"}), \
             patch("httpx.Client.post", side_effect=_mock_post), \
             patch("time.sleep", side_effect=lambda s: sleeps.append(s)):
            events = list(agent.run_turn(sid, "Read clipboard text."))

        # Must have waited full >= 22s (NOT capped to 15s) on Executor 429, PLUS pre-audit / Auditor 429 waits
        self.assertTrue(any(s >= 22.0 for s in sleeps), f"Expected full >=22s TPM wait, got sleeps={sleeps}")
        # Retried Executor call trimmed earlier conversation turn from messages
        self.assertLess(len(sent_payloads[2]["messages"]), len(sent_payloads[1]["messages"]))
        eval_ev = next(e["evaluation"] for e in events if e.get("type") == "outcome_evaluation")
        self.assertEqual(eval_ev["completion_status"], "complete")

    def test_06_daily_quota_exhaustion_fails_fast_and_honestly(self):
        """6. Daily TPD/RPD exhaustion fails immediately without retry across Planner, Executor, and Auditor."""
        daily_resp = _make_resp(
            429,
            json_body={"error": {"message": "Rate limit reached on tokens per day (TPD): Limit 100000, Used 100000."}},
            headers={"x-ratelimit-remaining-requests": "0", "x-ratelimit-reset-requests": "23h50m"},
        )

        # Case A: Planner daily quota -> single HTTP call, zero sleep, error emitted
        sid = self.tmp_memory.create_session("Daily Quota")
        sleeps = []
        with patch("core.agent.memory", self.tmp_memory), \
             patch("config.config.get", side_effect=lambda k, d=None: "groq" if k == "provider" else d), \
             patch("config.config.get_api_key", return_value="gsk_test_key"), \
             patch("config.config.get_active_model", return_value="openai/gpt-oss-120b"), \
             patch("httpx.Client.post", return_value=daily_resp) as mock_post, \
             patch("time.sleep", side_effect=lambda s: sleeps.append(s)):
            events = list(agent.run_turn(sid, "Open Notepad"))

        self.assertEqual(mock_post.call_count, 1)
        self.assertEqual(sleeps, [])
        errs = [e for e in events if e.get("type") == "error"]
        self.assertEqual(len(errs), 1)
        self.assertIn("Daily Quota Exceeded", errs[0]["message"])
        self.assertEqual([e for e in events if e.get("type") == "assistant_message"], [])

        # Case B: Auditor daily quota -> single Auditor call, honest error, no false completion
        plan_obj = OutcomePlan.from_dict(_sample_browser_plan_dict(), "Open browser", ToolCapabilityCatalog.from_definitions(TOOL_DEFINITIONS))
        with patch("config.config.get", side_effect=lambda k, d=None: "groq" if k == "provider" else d), \
             patch("config.config.get_api_key", return_value="gsk_test_key"), \
             patch("config.config.get_active_model", return_value="openai/gpt-oss-120b"), \
             patch("httpx.Client.post", return_value=daily_resp) as mock_post_audit, \
             patch("time.sleep", side_effect=lambda s: sleeps.append(s)):
            with self.assertRaises(OutcomeReasoningError) as ctx:
                outcome_reasoner.audit_outcome(plan_obj, ["launch_application"], [{"success": True, "verified": True}])
        self.assertEqual(mock_post_audit.call_count, 1)
        self.assertIn("Daily Quota Exceeded", ctx.exception.message)

    def test_07_oversized_request_exceeding_model_limit_never_retried(self):
        """7. Oversized request exceeding full model limit never retries in Executor or Planner/Auditor."""
        plan_obj = OutcomePlan.from_dict(
            {
                "user_intent": "Check system state.",
                "desired_end_state": "State inspected.",
                "is_conversational": False,
                "is_single_atomic": True,
                "clarification_policy": {"needs_clarification": False, "reason": "", "question": "", "options": []},
                "preconditions_and_constraints": [],
                "required_subgoals": [
                    {"id": "state", "title": "Inspect screen", "description": "Inspect", "role": "inspect", "candidate_tools": ["get_screen_state"], "preconditions": [], "verification_strategy": "Observed", "success_criteria": ["Observed"], "required": True, "requires_independent_verification": False}
                ],
                "overall_verification_criteria": ["Observed"],
            },
            "Check screen",
            ToolCapabilityCatalog.from_definitions(TOOL_DEFINITIONS),
        )

        # Case A: Server returns 429 Requested > Limit -> must fail immediately after 1 call with 0 sleeps
        oversized_429 = _make_resp(
            429,
            json_body={"error": {"message": "Request too large for model: Limit 8000, Used 0, Requested 9200."}},
            headers={"x-ratelimit-limit-tokens": "8000", "x-ratelimit-remaining-tokens": "8000"},
        )
        sid = self.tmp_memory.create_session("Oversized Exec")
        sleeps = []
        with patch("core.agent.memory", self.tmp_memory), \
             patch("config.config.get", side_effect=lambda k, d=None: "groq" if k == "provider" else d), \
             patch("config.config.get_api_key", return_value="gsk_test_key"), \
             patch("config.config.get_active_model", return_value="openai/gpt-oss-120b"), \
             patch("httpx.Client.post", return_value=oversized_429) as mock_post, \
             patch("time.sleep", side_effect=lambda s: sleeps.append(s)):
            events = list(agent.run_turn(sid, "Check screen", outcome_plan=plan_obj))

        self.assertEqual(mock_post.call_count, 1, "Oversized request must NEVER be retried")
        self.assertEqual(sleeps, [])
        errs = [e for e in events if e.get("type") == "error"]
        self.assertEqual(len(errs), 1)
        self.assertIn("8000", errs[0]["message"])

        # Case B: Shared pre-flight check catches request exceeding known small model limit BEFORE calling HTTP
        rate_limit_tracker.reset()
        # limit_tokens=400 means even a minimal audit payload (~673 tokens estimated) exceeds the model limit
        small_limit_resp = _make_resp(200, headers={"x-ratelimit-limit-tokens": "400", "x-ratelimit-remaining-tokens": "400"})
        rate_limit_tracker.record_response("groq", "openai/gpt-oss-120b", small_limit_resp)

        with patch("config.config.get", side_effect=lambda k, d=None: "groq" if k == "provider" else d), \
             patch("config.config.get_api_key", return_value="gsk_test_key"), \
             patch("config.config.get_active_model", return_value="openai/gpt-oss-120b"), \
             patch("httpx.Client.post") as mock_preflight_post:
            with self.assertRaises(OutcomeReasoningError) as ctx_audit:
                outcome_reasoner.audit_outcome(
                    plan_obj,
                    ["get_screen_state"],
                    [{"success": True, "verified": True, "evidence": "ok" * 300}],
                )
        mock_preflight_post.assert_not_called()
        self.assertEqual(ctx_audit.exception.status_code, 413)

        # Case C: Auditor receiving 429 Requested > Limit from server fails in 1 call (0 retries)
        rate_limit_tracker.reset()
        with patch("config.config.get", side_effect=lambda k, d=None: "groq" if k == "provider" else d), \
             patch("config.config.get_api_key", return_value="gsk_test_key"), \
             patch("config.config.get_active_model", return_value="openai/gpt-oss-120b"), \
             patch("httpx.Client.post", return_value=oversized_429) as mock_audit_post, \
             patch("time.sleep", side_effect=lambda s: sleeps.append(s)):
            with self.assertRaises(OutcomeReasoningError):
                outcome_reasoner.audit_outcome(plan_obj, ["get_screen_state"], [{"success": True, "verified": True}])
        self.assertEqual(mock_audit_post.call_count, 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
