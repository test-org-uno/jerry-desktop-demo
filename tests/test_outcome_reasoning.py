"""
Mocked-only regression and generalization test suite for Jerry 2.0's generic
model-driven Intent-to-Outcome Reasoning Layer (Plan -> Execute -> Audit).

Zero live system, clock, timezone, powercfg, service, network, filesystem, or GUI changes occur.
Tests:
  1. Dynamic capability catalog & minimal privacy-conscious system context inspection.
  2. Honest failure when Planner/Auditor fails (no silent hardcoded recipe fallback).
  3. Existing benchmark scenarios evaluated through the generic Plan -> Execute -> Audit loop:
     - "Set my computer time to India." (complete, partial tzutil-only, blocker)
     - "Make sure my computer never sleeps." (AC+DC sleep + independent check + safety boundaries)
     - "Make my screen stay on." (display vs sleep boundary + Plan -> Execute -> Audit)
     - "Open Chrome and show me example.com." (dynamic multi-subgoal gating)
     - Action returns exit_code=0 yet desired outcome unmet (command_exit_zero clamp + error text check)
     - Ambiguous prompt triggers clarification; clear prompt runs without clarifying
  4. Three+ genuinely novel unseen tasks with zero task-specific code in the codebase:
     - Novel 1: Inspect TCP port 8080 conflict and resolve owning process
     - Novel 2: Configure & verify Windows Print Spooler running + Automatic startup
     - Novel 3: Export clipboard text to workspace file with empty-clipboard precondition handling
     - Novel 4: Ambiguous destructive log cleanup requesting age/scope clarification
  5. Cross-provider compatibility (OpenAI-compatible / Groq + native Gemini).
"""

import os
import sys
import json
import unittest
from unittest.mock import patch, MagicMock

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from config import config
from core.memory import memory
from core.agent import agent, is_single_action_request, are_all_prompt_goals_satisfied
from core.outcome_reasoner import (
    outcome_reasoner,
    ToolCapabilityCatalog,
    SystemContextInspector,
    OutcomePlan,
    OutcomeReasoningError,
    PLANNER_SYSTEM_PROMPT,
    AUDITOR_SYSTEM_PROMPT,
)
from core.intent_classifier import SemanticIntentClassifier, is_tool_call_aligned
from core.verifier import ActionVerifier
from core.tools import TOOL_DEFINITIONS, tool_dispatcher


def mock_openai_json_response(payload_dict: dict) -> MagicMock:
    resp = MagicMock()
    resp.status_code = 200
    resp.json.return_value = {
        "choices": [{
            "message": {
                "role": "assistant",
                "content": json.dumps(payload_dict, ensure_ascii=False),
                "tool_calls": None,
            }
        }]
    }
    return resp


def mock_openai_tool_response(tool_name: str, args: dict, call_id: str = "c1") -> MagicMock:
    resp = MagicMock()
    resp.status_code = 200
    resp.json.return_value = {
        "choices": [{
            "message": {
                "role": "assistant",
                "content": None,
                "tool_calls": [{
                    "id": call_id,
                    "type": "function",
                    "function": {"name": tool_name, "arguments": json.dumps(args)},
                }],
            }
        }]
    }
    return resp


def mock_openai_text_response(text: str) -> MagicMock:
    resp = MagicMock()
    resp.status_code = 200
    resp.json.return_value = {
        "choices": [{
            "message": {"role": "assistant", "content": text, "tool_calls": None}
        }]
    }
    return resp


def mock_gemini_json_response(payload_dict: dict) -> MagicMock:
    resp = MagicMock()
    resp.status_code = 200
    resp.json.return_value = {
        "candidates": [{
            "content": {
                "role": "model",
                "parts": [{"text": json.dumps(payload_dict, ensure_ascii=False)}],
            }
        }]
    }
    return resp


def mock_gemini_tool_response(tool_name: str, args: dict, call_id: str = "gc1") -> MagicMock:
    resp = MagicMock()
    resp.status_code = 200
    resp.json.return_value = {
        "candidates": [{
            "content": {
                "role": "model",
                "parts": [{"functionCall": {"name": tool_name, "args": args, "id": call_id}}],
            }
        }]
    }
    return resp


def mock_gemini_text_response(text: str) -> MagicMock:
    resp = MagicMock()
    resp.status_code = 200
    resp.json.return_value = {
        "candidates": [{
            "content": {"role": "model", "parts": [{"text": text}]}
        }]
    }
    return resp


class TestGenericOutcomeArchitecture(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._orig_config = json.loads(json.dumps(config.config))
        config.set("provider", "groq")
        if not config.get_api_key("groq"):
            config.set_api_key("groq", "gsk_dummy_generic_outcome_key_1234567890")
        if not config.get_api_key("gemini"):
            config.set_api_key("gemini", "AIzaDummyGenericOutcomeKey123456789012")

    @classmethod
    def tearDownClass(cls):
        config.config = cls._orig_config
        config.save()

    # ------------------------------------------------------------------
    # 1. Dynamic Capability Introspection & Privacy-Minimal System Context
    # ------------------------------------------------------------------
    def test_01_tool_catalog_derived_strictly_from_live_definitions(self):
        catalog = ToolCapabilityCatalog.from_definitions(TOOL_DEFINITIONS)
        live_names = {t["function"]["name"] for t in TOOL_DEFINITIONS}
        self.assertEqual(set(catalog.tool_names), live_names)

        # Must never contain nonexistent fantasy tools from earlier static lists
        for nonexistent in ("open_url", "click_at", "read_clipboard", "write_clipboard", "capture_screen"):
            self.assertNotIn(nonexistent, catalog.by_name)

        self.assertEqual(catalog.by_name["run_powershell"].mode, "arbitrary_shell")
        self.assertFalse(catalog.by_name["run_powershell"].provides_independent_verification)
        self.assertEqual(catalog.by_name["verify_file_content"].mode, "inspection")
        self.assertTrue(catalog.by_name["verify_file_content"].provides_independent_verification)

    def test_02_system_context_is_minimal_and_non_invasive(self):
        with patch("core.tools.tool_dispatcher.get_active_target_info", return_value={"hwnd": 12345, "app": "notepad.exe", "pid": 999}):
            ctx = SystemContextInspector.inspect()
        self.assertIn("os", ctx)
        self.assertIn("is_admin", ctx)
        self.assertEqual(ctx["session_target"], {"has_active_target": True, "app": "notepad.exe"})
        # Must NOT leak open background window titles, PID lists, or env vars
        serialized = json.dumps(ctx).lower()
        self.assertNotIn("antigravity", serialized)
        self.assertNotIn("12345", serialized)
        self.assertNotIn("environ", serialized)

    def test_03_prompts_are_abstract_without_hardcoded_task_recipes(self):
        lower_plan_prompt = PLANNER_SYSTEM_PROMPT.lower()
        for forbidden_recipe in ("tzutil", "w32tm", "india standard time", "powercfg", "example.com", "spooler", "8080"):
            self.assertNotIn(forbidden_recipe, lower_plan_prompt)
        lower_audit_prompt = AUDITOR_SYSTEM_PROMPT.lower()
        for forbidden_recipe in ("tzutil", "w32tm", "india standard time", "powercfg", "example.com", "spooler", "8080"):
            self.assertNotIn(forbidden_recipe, lower_audit_prompt)

    # ------------------------------------------------------------------
    # 2. Honest Error Reporting When Planner / Auditor Fails (No Fallback Recipes)
    # ------------------------------------------------------------------
    @patch("core.agent.tool_dispatcher.execute")
    @patch("httpx.Client.post")
    def test_04_planner_failure_fails_honestly_without_hardcoded_fallback(self, mock_post, mock_exec):
        # Simulate malformed non-JSON planner response
        mock_post.return_value = mock_openai_text_response("Not valid JSON at all")
        session_id = memory.create_session("Planner Parse Fail")
        events = list(agent.run_turn(session_id, "Set my computer time to India."))

        errs = [e for e in events if e.get("type") == "error"]
        assts = [e for e in events if e.get("type") == "assistant_message"]
        self.assertEqual(len(errs), 1)
        self.assertEqual(len(assts), 0, "Must never silently emit assistant completion when planner fails")
        mock_exec.assert_not_called()

    @patch("httpx.Client.post")
    def test_05_planner_strips_hallucinated_tools_not_in_tool_definitions(self, mock_post):
        bad_tool_plan = {
            "user_intent": "Open URL",
            "desired_end_state": "Site loaded",
            "is_conversational": False,
            "is_single_atomic": False,
            "clarification_policy": {"needs_clarification": False, "reason": "", "question": "", "options": []},
            "preconditions_and_constraints": [],
            "required_subgoals": [{
                "id": "nav",
                "title": "Navigate",
                "description": "Navigate using invented tool",
                "role": "execute",
                "candidate_tools": ["invented_browser_tool", "launch_application"],
                "preconditions": [],
                "verification_strategy": "Inspect window elements",
                "success_criteria": ["Window matches site"],
                "required": True,
                "requires_independent_verification": True,
            }],
            "overall_verification_criteria": ["Site visible"],
        }
        mock_post.return_value = mock_openai_json_response(bad_tool_plan)
        plan = outcome_reasoner.formulate_plan("Visit site", available_tools=TOOL_DEFINITIONS)
        self.assertEqual(plan.required_subgoals[0].candidate_tools, ["launch_application"])

    # ------------------------------------------------------------------
    # 3. Benchmark Generalization Through Plan -> Execute -> Audit
    # ------------------------------------------------------------------
    @patch("core.agent.tool_dispatcher.execute")
    @patch("httpx.Client.post")
    def test_06_benchmark_time_india_tzutil_only_clamped_partial_even_if_optimistic(self, mock_post, mock_exec):
        """
        Reproduces original bug through the full Plan -> Execute -> Audit pipeline:
        Planner decomposes timezone + clock sync + readbacks.
        Executor runs ONLY tzutil /s and exits with optimistic prose.
        Even if an optimistic Auditor claims 'complete', deterministic truth invariants
        clamp it to 'partial' because only exit_code==0 occurred without independent readback!
        """
        prompt = "Set the computer time and date to India."
        planner_json = {
            "user_intent": "Ensure system timezone and local clock accurately reflect India Standard Time.",
            "desired_end_state": "Timezone is India Standard Time, clock is synced if permitted, and OS readback confirms local date/time.",
            "is_conversational": False,
            "is_single_atomic": False,
            "clarification_policy": {"needs_clarification": False, "reason": "", "question": "", "options": []},
            "preconditions_and_constraints": ["Service sync may require admin rights and NTP network connectivity."],
            "required_subgoals": [
                {
                    "id": "set_tz",
                    "title": "Set Windows timezone",
                    "description": "Set timezone to India Standard Time",
                    "role": "configure",
                    "candidate_tools": ["set_timezone"],
                    "preconditions": [],
                    "verification_strategy": "Query active timezone independently",
                    "success_criteria": ["Active timezone is India Standard Time"],
                    "required": True,
                    "requires_independent_verification": True,
                },
                {
                    "id": "sync_and_verify_clock",
                    "title": "Sync and verify actual system clock",
                    "description": "Sync Windows Time and read back actual local date/time",
                    "role": "verify",
                    "candidate_tools": ["run_powershell"],
                    "preconditions": ["W32Time service running"],
                    "verification_strategy": "Read sync status and Get-Date",
                    "success_criteria": ["Actual local date and time match IST"],
                    "required": True,
                    "requires_independent_verification": True,
                },
            ],
            "overall_verification_criteria": ["Timezone readback == IST", "Local date/time verified"],
        }

        # Executor only runs set_timezone -> mocked result marks it command_exit_zero (end_state_verified=False)
        mock_exec.return_value = {
            "success": True,
            "verified": True,
            "command": 'set_timezone("India Standard Time")',
            "evidence": "Executed cleanly (Exit code: 0; end state not yet independently verified)",
            "verification": {
                "verified": True,
                "type": "command_exit_zero",
                "end_state_verified": False,
                "target": "Timezone command",
                "evidence": "Executed cleanly (Exit code: 0; end state not yet independently verified)",
            },
        }

        # Even if Auditor LLM hallucinated complete, programmatic invariants clamp it!
        over_optimistic_auditor = {
            "completion_status": "complete",
            "desired_end_state_met": True,
            "auditor_reasoning": "tzutil exited with 0",
            "subgoal_assessments": [
                {"id": "set_tz", "title": "Set Windows timezone", "status": "executed_unverified", "evidence": "exit 0"},
                {"id": "sync_and_verify_clock", "title": "Sync and verify actual system clock", "status": "pending", "evidence": "Not run"},
            ],
            "unverified_operations": ['set_timezone exited without independent end-state verification'],
            "summary_text": "Time updated to India!",
        }

        mock_post.side_effect = [
            mock_openai_json_response(planner_json),  # Stage 1: Plan
            mock_openai_tool_response("set_timezone", {"timezone_id": "India Standard Time"}, "c1"),  # Stage 2: Execute step 1
            mock_openai_text_response("Computer time and date updated to India."),  # Stage 2: Executor finishes early
            mock_openai_json_response(over_optimistic_auditor),  # Stage 3: Audit
        ]

        session_id = memory.create_session("Plan Execute Audit Time Clamp")
        events = list(agent.run_turn(session_id, prompt))

        eval_ev = next(e for e in events if e.get("type") == "outcome_evaluation")["evaluation"]
        self.assertEqual(eval_ev["completion_status"], "partial")
        self.assertFalse(eval_ev["desired_end_state_met"])
        self.assertGreater(len(eval_ev["unverified_operations"]), 0)
        asst = next(e["content"] for e in events if e.get("type") == "assistant_message")
        self.assertIn("partial", asst.lower())
        self.assertNotIn("Time updated to India!", asst)

    def test_07_benchmark_power_sleep_and_display_safety_boundaries_preserved(self):
        sleep_prompt = "Make sure my computer never sleeps."
        self.assertTrue(SemanticIntentClassifier.is_sleep_timeout_intent(sleep_prompt.lower()))
        self.assertFalse(SemanticIntentClassifier.is_display_timeout_intent(sleep_prompt.lower()))
        self.assertTrue(is_tool_call_aligned("set_power_timeout", {"setting": "standby_timeout_ac", "minutes": 0}, sleep_prompt)[0])
        self.assertFalse(is_tool_call_aligned("set_power_timeout", {"setting": "monitor_timeout_ac", "minutes": 0}, sleep_prompt)[0])

        display_prompt = "Make my screen stay on."
        self.assertTrue(SemanticIntentClassifier.is_display_timeout_intent(display_prompt.lower()))
        self.assertFalse(SemanticIntentClassifier.is_sleep_timeout_intent(display_prompt.lower()))
        self.assertTrue(is_tool_call_aligned("set_power_timeout", {"setting": "monitor_timeout_dc", "minutes": 0}, display_prompt)[0])
        self.assertFalse(is_tool_call_aligned("set_power_timeout", {"setting": "standby_timeout_ac", "minutes": 0}, display_prompt)[0])

    def test_08_exit_zero_generic_error_scanning_without_task_recipes(self):
        # Even for an arbitrary OS command exiting with 0, stderr/stdout failure messages fail verification
        v_denied = ActionVerifier.verify_powershell_command(
            "Start-Service SomeArbitraryService",
            {"exit_code": 0, "stdout": "Service failed: Access is denied.", "stderr": ""},
        )
        self.assertFalse(v_denied["verified"])
        self.assertEqual(v_denied["type"], "command_failed")

        v_ok = ActionVerifier.verify_powershell_command(
            "Set-SomethingGeneric",
            {"exit_code": 0, "stdout": "Done", "stderr": ""},
        )
        self.assertEqual(v_ok["type"], "command_exit_zero")
        self.assertFalse(v_ok["end_state_verified"])

    # ------------------------------------------------------------------
    # 4. Generalization on Three+ Genuinely Novel Unseen Tasks
    #    (Zero task-specific code for any of these exists in codebase)
    # ------------------------------------------------------------------
    @patch("core.agent.tool_dispatcher.execute")
    @patch("httpx.Client.post")
    def test_09_novel_task_1_tcp_port_conflict_diagnosis(self, mock_post, mock_exec):
        """
        Unseen Task 1: "Check whether local port 8080 is in use and tell me which process owns it."
        Tests dynamic Plan -> Execute -> Audit on Gemini provider.
        """
        config.set("provider", "gemini")
        prompt = "Check whether local port 8080 is in use and tell me which process owns it."

        planner_json = {
            "user_intent": "Inspect TCP listener bindings on port 8080 and identify the owning process.",
            "desired_end_state": "Concrete readback identifies whether port 8080 is bound and names the owning PID/process.",
            "is_conversational": False,
            "is_single_atomic": False,
            "clarification_policy": {"needs_clarification": False, "reason": "", "question": "", "options": []},
            "preconditions_and_constraints": ["Inspecting all process paths may require elevation for system services."],
            "required_subgoals": [
                {
                    "id": "query_port_binding",
                    "title": "Query TCP listeners on local port 8080",
                    "description": "Use Get-NetTCPConnection to check local port 8080",
                    "role": "inspect",
                    "candidate_tools": ["run_powershell"],
                    "preconditions": [],
                    "verification_strategy": "Observe stdout listing local port 8080 state and OwningProcess",
                    "success_criteria": ["Listener state and PID observed"],
                    "required": True,
                    "requires_independent_verification": False,
                },
                {
                    "id": "resolve_process_owner",
                    "title": "Resolve process name owning the PID",
                    "description": "Inspect process metadata for the discovered PID",
                    "role": "verify",
                    "candidate_tools": ["run_powershell"],
                    "preconditions": ["PID identified from previous inspection"],
                    "verification_strategy": "Query Get-Process -Id <PID>",
                    "success_criteria": ["Process name confirmed"],
                    "required": True,
                    "requires_independent_verification": True,
                },
            ],
            "overall_verification_criteria": ["Port 8080 binding and process owner verified from readbacks"],
        }

        exec_step1 = {
            "candidates": [{
                "content": {
                    "role": "model",
                    "parts": [{"functionCall": {"name": "run_powershell", "args": {"command": "Get-NetTCPConnection -LocalPort 8080 | Select-Object State,OwningProcess"}}}]
                }
            }]
        }
        exec_step2 = {
            "candidates": [{
                "content": {
                    "role": "model",
                    "parts": [{"functionCall": {"name": "run_powershell", "args": {"command": "Get-Process -Id 4412 | Select-Object Id,ProcessName"}}}]
                }
            }]
        }
        exec_final = mock_gemini_text_response("Port 8080 is in Listen state owned by python.exe (PID 4412).")

        auditor_json = {
            "completion_status": "complete",
            "desired_end_state_met": True,
            "auditor_reasoning": "Both listener readback and PID process lookup returned concrete verified output.",
            "subgoal_assessments": [
                {"id": "query_port_binding", "title": "Query TCP listeners on local port 8080", "status": "verified", "evidence": "Listen, PID 4412"},
                {"id": "resolve_process_owner", "title": "Resolve process name owning the PID", "status": "verified", "evidence": "python.exe (PID 4412)"},
            ],
            "unverified_operations": [],
            "summary_text": "Verified: Local port 8080 is in Listen state, owned by python.exe (PID 4412).",
        }

        r_exec1 = MagicMock(status_code=200)
        r_exec1.json.return_value = exec_step1
        r_exec2 = MagicMock(status_code=200)
        r_exec2.json.return_value = exec_step2

        mock_post.side_effect = [
            mock_gemini_json_response(planner_json),
            r_exec1,
            r_exec2,
            exec_final,
            mock_gemini_json_response(auditor_json),
        ]

        mock_exec.side_effect = [
            {
                "success": True, "verified": True,
                "command": "Get-NetTCPConnection -LocalPort 8080",
                "stdout": "Listen 4412",
                "evidence": "Listen PID 4412",
                "verification": {"verified": True, "target": "TCP readback", "evidence": "Listen 4412"},
            },
            {
                "success": True, "verified": True,
                "command": "Get-Process -Id 4412",
                "stdout": "4412 python",
                "evidence": "4412 python",
                "verification": {"verified": True, "target": "Process readback", "evidence": "4412 python"},
            },
        ]

        s = memory.create_session("Novel Task 1 Port 8080")
        events = list(agent.run_turn(s, prompt))

        # Planner prompt received real tools and minimal system context
        plan_payload = mock_post.call_args_list[0][1]["json"]
        self.assertIn("TOOL_CATALOG", plan_payload["contents"][0]["parts"][0]["text"])
        self.assertIn("SYSTEM_CONTEXT", plan_payload["contents"][0]["parts"][0]["text"])

        eval_ev = next(e for e in events if e.get("type") == "outcome_evaluation")["evaluation"]
        self.assertEqual(eval_ev["completion_status"], "complete")
        self.assertTrue(eval_ev["desired_end_state_met"])
        asst = next(e["content"] for e in events if e.get("type") == "assistant_message")
        self.assertIn("python.exe", asst)

    @patch("core.agent.tool_dispatcher.execute")
    @patch("httpx.Client.post")
    def test_10_novel_task_2_windows_service_spooler_unmet_exit_zero_caught(self, mock_post, mock_exec):
        """
        Unseen Task 2: "Ensure the Windows Print Spooler service is running and set to Automatic startup."
        Scenario: Start-Service returns exit_code=0, yet Set-Service / Get-Service readback reveals
        StartType remained Manual or access was denied -> must NOT mark complete!
        """
        config.set("provider", "groq")
        prompt = "Ensure the Windows Print Spooler service is running and set to Automatic startup."

        planner_json = {
            "user_intent": "Configure Spooler service to Automatic startup and ensure it is Running.",
            "desired_end_state": "Get-Service Spooler confirms Status == Running and StartType == Automatic.",
            "is_conversational": False,
            "is_single_atomic": False,
            "clarification_policy": {"needs_clarification": False, "reason": "", "question": "", "options": []},
            "preconditions_and_constraints": ["Modifying service configuration requires Administrator privileges."],
            "required_subgoals": [
                {
                    "id": "configure_service",
                    "title": "Configure Spooler StartType Automatic and start it",
                    "description": "Start Spooler and set startup type Automatic",
                    "role": "configure",
                    "candidate_tools": ["manage_service"],
                    "preconditions": ["Admin elevation"],
                    "verification_strategy": "Query Get-Service Spooler",
                    "success_criteria": ["Status == Running", "StartType == Automatic"],
                    "required": True,
                    "requires_independent_verification": True,
                },
                {
                    "id": "verify_service_state",
                    "title": "Verify Spooler Status and StartType",
                    "description": "Read back Status and StartType via Get-Service Spooler",
                    "role": "verify",
                    "candidate_tools": ["run_powershell"],
                    "preconditions": [],
                    "verification_strategy": "Inspect Get-Service Spooler | Select Status,StartType",
                    "success_criteria": ["Both Running and Automatic confirmed"],
                    "required": True,
                    "requires_independent_verification": True,
                },
            ],
            "overall_verification_criteria": ["Status=Running", "StartType=Automatic"],
        }

        auditor_json = {
            "completion_status": "partial",
            "desired_end_state_met": False,
            "auditor_reasoning": "Start succeeded, but readback showed StartType is still Manual and Set-Startup hit Access is denied.",
            "subgoal_assessments": [
                {"id": "configure_service", "title": "Configure Spooler StartType Automatic and start it", "status": "blocked", "evidence": "Access is denied modifying StartType"},
                {"id": "verify_service_state", "title": "Verify Spooler Status and StartType", "status": "failed", "evidence": "Observed Status=Running, StartType=Manual"},
            ],
            "unverified_operations": [],
            "summary_text": "Partial: Print Spooler is Running, but setting StartType to Automatic was blocked (Access is denied); observed StartType remains Manual.",
        }

        mock_post.side_effect = [
            mock_openai_json_response(planner_json),
            mock_openai_tool_response("manage_service", {"service_name": "Spooler", "operation": "start"}, "c1"),
            mock_openai_tool_response("manage_service", {"service_name": "Spooler", "operation": "set_startup_type", "startup_type": "Automatic"}, "c2"),
            mock_openai_tool_response("run_powershell", {"command": "Get-Service Spooler | Select-Object Status,StartType"}, "c3"),
            mock_openai_text_response("Attempted Spooler configuration."),
            mock_openai_json_response(auditor_json),
        ]

        mock_exec.side_effect = [
            {"success": True, "verified": True, "command": "sc start Spooler", "verification": {"verified": True, "type": "command_exit_zero", "evidence": "Exit 0"}},
            {"success": False, "verified": False, "command": "sc config Spooler start= auto", "stderr": "Access is denied.", "error": "Access is denied.", "verification": {"verified": False, "type": "command_failed", "evidence": "Access is denied."}},
            {"success": True, "verified": True, "command": "Get-Service Spooler | Select-Object Status,StartType", "stdout": "Running Manual", "evidence": "Running Manual", "verification": {"verified": True, "type": "state_readback", "evidence": "Running Manual"}},
        ]

        s = memory.create_session("Novel Task 2 Spooler")
        events = list(agent.run_turn(s, prompt))

        eval_ev = next(e for e in events if e.get("type") == "outcome_evaluation")["evaluation"]
        self.assertEqual(eval_ev["completion_status"], "partial")
        self.assertFalse(eval_ev["desired_end_state_met"])
        self.assertEqual(len(eval_ev["blocked_subgoals"]), 1)
        asst = next(e["content"] for e in events if e.get("type") == "assistant_message")
        self.assertIn("Manual", asst)

    @patch("core.agent.tool_dispatcher.execute")
    @patch("httpx.Client.post")
    def test_11_novel_task_3_clipboard_export_handles_empty_precondition_blocked(self, mock_post, mock_exec):
        """
        Unseen Task 3: "Save my clipboard text to clip_backup.txt and confirm the saved text matches."
        Scenario: Precondition fails cleanly when clipboard is empty -> must stop/report honestly instead of creating empty fake file.
        """
        config.set("provider", "groq")
        prompt = "Save my clipboard text to clip_backup.txt and confirm the saved text matches."

        planner_json = {
            "user_intent": "Read clipboard text, write it to clip_backup.txt, and verify exact match.",
            "desired_end_state": "clip_backup.txt exists and matches non-empty clipboard content.",
            "is_conversational": False,
            "is_single_atomic": False,
            "clarification_policy": {"needs_clarification": False, "reason": "", "question": "", "options": []},
            "preconditions_and_constraints": ["Clipboard must currently contain text."],
            "required_subgoals": [
                {"id": "read_clip", "title": "Read clipboard text", "description": "Call clipboard_action get", "role": "inspect", "candidate_tools": ["clipboard_action"], "preconditions": [], "verification_strategy": "Check returned clipboard text", "success_criteria": ["Non-empty clipboard text obtained"], "required": True, "requires_independent_verification": False},
                {"id": "write_backup", "title": "Write clipboard content to clip_backup.txt", "description": "Write text via write_file", "role": "execute", "candidate_tools": ["write_file"], "preconditions": ["Non-empty clipboard text"], "verification_strategy": "verify_file_content matches clipboard", "success_criteria": ["File matches clipboard"], "required": True, "requires_independent_verification": True},
            ],
            "overall_verification_criteria": ["clip_backup.txt verified equal to clipboard text"],
        }

        auditor_json = {
            "completion_status": "failed",
            "desired_end_state_met": False,
            "auditor_reasoning": "Clipboard was empty so precondition for writing clip_backup.txt was not satisfied.",
            "subgoal_assessments": [
                {"id": "read_clip", "title": "Read clipboard text", "status": "failed", "evidence": "Clipboard text was empty"},
                {"id": "write_backup", "title": "Write clipboard content to clip_backup.txt", "status": "pending", "evidence": "Skipped due to empty clipboard"},
            ],
            "unverified_operations": [],
            "summary_text": "Could not create clip_backup.txt because the clipboard is currently empty.",
        }

        mock_post.side_effect = [
            mock_openai_json_response(planner_json),
            mock_openai_tool_response("clipboard_action", {"action": "get"}, "c1"),
            mock_openai_text_response("Clipboard is empty, stopping before file write."),
            mock_openai_json_response(auditor_json),
        ]
        mock_exec.return_value = {"success": False, "verified": False, "text": "", "error": "Clipboard contains no text"}

        s = memory.create_session("Novel Task 3 Clipboard Export")
        events = list(agent.run_turn(s, prompt))

        eval_ev = next(e for e in events if e.get("type") == "outcome_evaluation")["evaluation"]
        self.assertEqual(eval_ev["completion_status"], "failed")
        self.assertFalse(eval_ev["desired_end_state_met"])
        self.assertEqual(mock_exec.call_count, 1)

    @patch("core.agent.tool_dispatcher.execute")
    @patch("httpx.Client.post")
    def test_12_novel_task_4_ambiguous_destructive_cleanup_asks_clarification(self, mock_post, mock_exec):
        """
        Unseen Task 4: "Clean up old log files in my temp folder"
        Clarification Gate stops before deleting anything and executes zero tools.
        """
        config.set("provider", "groq")
        prompt = "Clean up old log files in my temp folder"

        clarifying_plan = {
            "user_intent": "Remove or archive outdated .log files in a temp directory.",
            "desired_end_state": "Outdated logs cleaned according to user retention criteria.",
            "is_conversational": False,
            "is_single_atomic": False,
            "clarification_policy": {
                "needs_clarification": True,
                "reason": "Permanent deletion requires confirming which folder path and minimum file age define 'old'.",
                "question": "Before deleting any files, which temp folder path should I check and how old should .log files be (or would you prefer listing candidates first)?",
                "options": ["List candidate .log files first", "Delete .log files older than 30 days"],
            },
            "preconditions_and_constraints": ["File deletion is irreversible."],
            "required_subgoals": [],
            "overall_verification_criteria": [],
        }
        mock_post.side_effect = [mock_openai_json_response(clarifying_plan)]

        s = memory.create_session("Novel Task 4 Clarification")
        events = list(agent.run_turn(s, prompt))

        eval_ev = next(e for e in events if e.get("type") == "outcome_evaluation")["evaluation"]
        self.assertEqual(eval_ev["completion_status"], "needs_clarification")
        asst = next(e["content"] for e in events if e.get("type") == "assistant_message")
        self.assertIn("temp folder", asst.lower())
        # Strictly zero tools executed and no extra executor LLM call triggered
        mock_exec.assert_not_called()
        self.assertEqual(mock_post.call_count, 1)

    @patch("core.agent.tool_dispatcher.execute")
    @patch("httpx.Client.post")
    def test_13_auditor_failure_reports_error_honestly_and_web_benchmark_gating(self, mock_post, mock_exec):
        """
        Verifies:
        1. Browser+website benchmark ("Open Chrome and show me example.com.") does NOT complete on launch alone.
        2. If Auditor fails (HTTP 503), run_turn surfaces the error honestly rather than faking completion.
        """
        config.set("provider", "groq")
        prompt = "Open Chrome and show me example.com."
        web_plan_json = {
            "user_intent": "Launch Chrome, open example.com, and confirm it is loaded.",
            "desired_end_state": "Chrome visible displaying example.com.",
            "is_conversational": False,
            "is_single_atomic": False,
            "clarification_policy": {"needs_clarification": False, "reason": "", "question": "", "options": []},
            "preconditions_and_constraints": ["Network access required."],
            "required_subgoals": [
                {"id": "open_browser", "title": "Open Chrome", "description": "Launch Chrome", "role": "execute", "candidate_tools": ["launch_application"], "preconditions": [], "verification_strategy": "Window visible", "success_criteria": ["Chrome visible"], "required": True, "requires_independent_verification": True},
                {"id": "verify_site", "title": "Verify example.com visible", "description": "Navigate and inspect browser URL/title", "role": "verify", "candidate_tools": ["inspect_window_elements"], "preconditions": ["Chrome open"], "verification_strategy": "Inspect window elements for example.com", "success_criteria": ["example.com confirmed"], "required": True, "requires_independent_verification": True},
            ],
            "overall_verification_criteria": ["Browser window shows example.com"],
        }

        resp_503 = MagicMock(status_code=503, text="Service Unavailable")
        mock_post.side_effect = [
            mock_openai_json_response(web_plan_json),
            mock_openai_tool_response("launch_application", {"app_name": "chrome.exe"}, "c1"),
            mock_openai_text_response("Opened Chrome."),
            resp_503,
            resp_503,
        ]
        from core.plan_scope_authorizer import PlanScopeAuthorizer
        _mk13 = lambda t: PlanScopeAuthorizer._build_authorized_decision(
            tool_name=t, reason="Test provenance fixture", arguments={}, authority_hash=PlanScopeAuthorizer._prompt_hash(prompt), authorization_source="plan_subgoal"
        ).to_dict()
        mock_exec.return_value = {"success": True, "verified": True, "evidence": "Launched chrome.exe", "authorization": _mk13("launch_application")}

        # First verify launch-only does NOT satisfy multi-subgoal web plan
        plan_obj = OutcomePlan.from_dict(
            web_plan_json, prompt, ToolCapabilityCatalog.from_definitions(TOOL_DEFINITIONS)
        )
        self.assertFalse(are_all_prompt_goals_satisfied(prompt, ["launch_application"], [mock_exec.return_value], outcome_plan=plan_obj))
        self.assertTrue(
            are_all_prompt_goals_satisfied(
                prompt,
                ["launch_application", "inspect_window_elements"],
                [_mk13_res := {"success": True, "verified": True, "evidence": "Launched chrome.exe", "authorization": _mk13("launch_application")}, {"success": True, "verified": True, "evidence": "Example Domain", "authorization": _mk13("inspect_window_elements")}],
                outcome_plan=plan_obj,
            )
        )

        # Now run turn and verify 503 during Stage 3 Auditor reports error instead of false assistant success
        s = memory.create_session("Auditor 503 Honest Error")
        with patch("time.sleep", return_value=None):
            events = list(agent.run_turn(s, prompt))

        errs = [e for e in events if e.get("type") == "error"]
        assts = [e for e in events if e.get("type") == "assistant_message"]
        self.assertEqual(len(errs), 1)
        self.assertIn("503", errs[0]["message"])
        self.assertEqual(len(assts), 0, "Must NEVER emit assistant completion when Auditor fails")

    # ------------------------------------------------------------------
    # 5. P0 & P1 Evidence Integrity, Fast-Path, Provider Parity & Guard Tests
    # ------------------------------------------------------------------
    @patch("core.tools.shell.run_powershell")
    @patch("httpx.Client.post")
    def test_14_real_tool_powershell_exit_zero_preserves_verification_and_prevents_complete(self, mock_post, mock_ps):
        """
        End-to-end test using REAL tool_dispatcher._tool_run_powershell (mocking only shell.run_powershell):
        1. Preserves verification.type == 'command_exit_zero', end_state_verified == False, target, evidence.
        2. Even with 1 required subgoal and Auditor claiming complete + verified, cannot produce complete status.
        """
        config.set("provider", "groq")
        mock_ps.return_value = {
            "success": True,
            "exit_code": 0,
            "stdout": "2026-11-26",
            "stderr": "",
            "command": "Get-Date",
        }

        with tool_dispatcher.test_bypass_scope():
            direct_res = tool_dispatcher.execute("run_powershell", {"command": "Get-Date"}, bypass_authorization=True)
        self.assertIn("verification", direct_res)
        self.assertEqual(direct_res["verification"]["type"], "command_exit_zero")
        self.assertFalse(direct_res["verification"]["end_state_verified"])
        self.assertTrue(direct_res["verification"]["evidence"])
        self.assertEqual(direct_res["verification"]["target"], "PowerShell command")

        prompt = "Check system date and verify."
        plan_json = {
            "user_intent": "Query system date and verify",
            "desired_end_state": "Date confirmed.",
            "is_conversational": False,
            "is_single_atomic": True,
            "clarification_policy": {"needs_clarification": False, "reason": "", "question": "", "options": []},
            "preconditions_and_constraints": [],
            "required_subgoals": [{
                "id": "set_val",
                "title": "Query date",
                "description": "Query date",
                "role": "configure",
                "candidate_tools": ["run_powershell"],
                "preconditions": [],
                "verification_strategy": "Read back date",
                "success_criteria": ["Date confirmed"],
                "required": True,
                "requires_independent_verification": True,
            }],
            "overall_verification_criteria": ["Independent readback confirms date"],
        }
        lying_auditor = {
            "completion_status": "complete",
            "desired_end_state_met": True,
            "auditor_reasoning": "Claimed complete optimistically.",
            "subgoal_assessments": [
                {"id": "set_val", "title": "Query date", "status": "verified", "evidence": "Exited 0"}
            ],
            "unverified_operations": [],
            "summary_text": "Date updated!",
        }

        mock_post.side_effect = [
            mock_openai_json_response(plan_json),
            mock_openai_tool_response("run_powershell", {"command": "Get-Date"}, "c1"),
            mock_openai_text_response("Done checking date."),
            mock_openai_json_response(lying_auditor),
        ]

        s = memory.create_session("Real _tool_run_powershell Exit 0 Test")
        events = list(agent.run_turn(s, prompt))
        eval_ev = next(e for e in events if e.get("type") == "outcome_evaluation")["evaluation"]
        self.assertNotEqual(eval_ev["completion_status"], "complete")
        self.assertEqual(eval_ev["completion_status"], "partial")
        self.assertFalse(eval_ev["desired_end_state_met"])
        self.assertEqual(len(eval_ev["completed_subgoals"]), 0, "Exit-0-only required subgoal must NOT be completed/verified")
        self.assertEqual(eval_ev["remaining_subgoals"][0]["id"], "set_val")
        self.assertGreater(len(eval_ev["unverified_operations"]), 0)
        asst = next(e["content"] for e in events if e.get("type") == "assistant_message")
        self.assertNotIn("Date updated!", asst)

    @patch("core.agent.tool_dispatcher.execute")
    @patch("httpx.Client.post")
    def test_15_one_verified_plus_failed_or_exit_zero_prevents_complete_despite_lying_auditor(self, mock_post, mock_exec):
        """
        Tests mixed results where one subgoal verifies independently (verified_non_exit_zero_count == 1)
        while a second required operation either FAILS or returns command_exit_zero only,
        and the Auditor LLM claims 'complete' and labels all subgoals 'verified'.
        Programmatic invariants must override Auditor and prevent 'complete'.
        """
        config.set("provider", "groq")

        # Case A: 1 verified + 1 failed required operation -> Auditor lies 'complete' & 'verified'
        prompt_a = "Save 'hi' to Desktop/note.txt and copy 'hi' to clipboard."
        plan_a = {
            "user_intent": "Write note and copy summary",
            "desired_end_state": "note.txt saved and clipboard verified.",
            "is_conversational": False,
            "is_single_atomic": False,
            "clarification_policy": {"needs_clarification": False, "reason": "", "question": "", "options": []},
            "preconditions_and_constraints": [],
            "required_subgoals": [
                {"id": "write_note", "title": "Write note", "description": "Write file", "role": "execute", "candidate_tools": ["write_file"], "preconditions": [], "verification_strategy": "File readback", "success_criteria": ["File exists"], "required": True, "requires_independent_verification": True},
                {"id": "copy_clip", "title": "Copy summary", "description": "Set clipboard", "role": "execute", "candidate_tools": ["clipboard_action"], "preconditions": [], "verification_strategy": "Clipboard readback", "success_criteria": ["Clipboard matches"], "required": True, "requires_independent_verification": True},
            ],
            "overall_verification_criteria": ["File saved", "Clipboard verified"],
        }
        lying_auditor_a = {
            "completion_status": "complete",
            "desired_end_state_met": True,
            "auditor_reasoning": "Both look fine.",
            "subgoal_assessments": [
                {"id": "write_note", "title": "Write note", "status": "verified", "evidence": "Written"},
                {"id": "copy_clip", "title": "Copy summary", "status": "verified", "evidence": "Done"},
            ],
            "unverified_operations": [],
            "summary_text": "All done!",
        }

        mock_post.side_effect = [
            mock_openai_json_response(plan_a),
            mock_openai_tool_response("write_file", {"path": "Desktop/note.txt", "content": "hi"}, "c1"),
            mock_openai_tool_response("clipboard_action", {"action": "set", "text": "hi"}, "c2"),
            mock_openai_text_response("Finished steps."),
            mock_openai_json_response(lying_auditor_a),
        ]
        mock_exec.side_effect = [
            {"success": True, "verified": True, "evidence": "Verified note.txt"},
            {"success": False, "verified": False, "error": "OpenClipboard failed"},
        ]

        s1 = memory.create_session("One Success Plus One Failure")
        events_a = list(agent.run_turn(s1, prompt_a))
        eval_a = next(e for e in events_a if e.get("type") == "outcome_evaluation")["evaluation"]
        self.assertNotEqual(eval_a["completion_status"], "complete")
        self.assertEqual(eval_a["completion_status"], "partial")
        self.assertFalse(eval_a["desired_end_state_met"])
        self.assertEqual([c["id"] for c in eval_a["completed_subgoals"]], ["write_note"])
        self.assertEqual([f["id"] for f in eval_a["failed_subgoals"]], ["copy_clip"])

        # Case B: 1 verified (write_file) + 1 command_exit_zero only (run_powershell) -> Auditor lies 'complete' & 'verified'
        prompt_b = "Create Marker folder on Desktop and run diagnostic script."
        plan_b = {
            "user_intent": "Create folder and configure script state",
            "desired_end_state": "Folder verified and script effect independently verified.",
            "is_conversational": False,
            "is_single_atomic": False,
            "clarification_policy": {"needs_clarification": False, "reason": "", "question": "", "options": []},
            "preconditions_and_constraints": [],
            "required_subgoals": [
                {"id": "mk_dir", "title": "Create folder", "description": "Create directory", "role": "execute", "candidate_tools": ["create_directory"], "preconditions": [], "verification_strategy": "Directory exists", "success_criteria": ["Directory present"], "required": True, "requires_independent_verification": True},
                {"id": "run_diag", "title": "Configure script", "description": "Apply script config", "role": "configure", "candidate_tools": ["run_powershell"], "preconditions": [], "verification_strategy": "Verify effect", "success_criteria": ["Config verified"], "required": True, "requires_independent_verification": True},
            ],
            "overall_verification_criteria": ["Directory exists", "Script state verified"],
        }
        lying_auditor_b = {
            "completion_status": "complete",
            "desired_end_state_met": True,
            "auditor_reasoning": "Both commands succeeded.",
            "subgoal_assessments": [
                {"id": "mk_dir", "title": "Create folder", "status": "verified", "evidence": "Created"},
                {"id": "run_diag", "title": "Configure script", "status": "verified", "evidence": "Exited 0"},
            ],
            "unverified_operations": [],
            "summary_text": "Everything completed!",
        }
        mock_post.side_effect = [
            mock_openai_json_response(plan_b),
            mock_openai_tool_response("create_directory", {"path": "Desktop/Marker"}, "c1"),
            mock_openai_tool_response("run_powershell", {"command": "Write-Output ok"}, "c2"),
            mock_openai_text_response("Finished all steps."),
            mock_openai_json_response(lying_auditor_b),
        ]
        mock_exec.side_effect = [
            {"success": True, "verified": True, "evidence": "Directory exists"},
            {"success": True, "verified": True, "command": "Write-Output ok", "verification": {"verified": True, "type": "command_exit_zero", "end_state_verified": False, "evidence": "Exit 0"}},
        ]
        s2 = memory.create_session("One Verified Plus Exit Zero")
        events_b = list(agent.run_turn(s2, prompt_b))
        eval_b = next(e for e in events_b if e.get("type") == "outcome_evaluation")["evaluation"]
        self.assertEqual(eval_b["completion_status"], "partial")
        self.assertFalse(eval_b["desired_end_state_met"])
        self.assertEqual([c["id"] for c in eval_b["completed_subgoals"]], ["mk_dir"])
        self.assertEqual([r["id"] for r in eval_b["remaining_subgoals"]], ["run_diag"])
        state_b2 = next(s for s in eval_b["subgoal_states"] if s["id"] == "run_diag")
        self.assertEqual(state_b2["status"], "executed_unverified")

    @patch("core.agent.tool_dispatcher.execute")
    @patch("httpx.Client.post")
    def test_16_verify_file_content_does_not_stop_remaining_planned_subgoals_both_providers(self, mock_post, mock_exec):
        """
        A successful verify_file_content must NOT trigger early fast-path loop termination
        when additional planned required subgoals (e.g. launch_application) remain incomplete,
        enforced identically on both OpenAI-compatible and Gemini provider paths.
        """
        prompt = "Create folder Demo on Desktop, write 'ok' to Desktop/Demo/info.txt, verify it, and launch Notepad."
        plan_json = {
            "user_intent": "Create folder, write & verify file, then launch Notepad",
            "desired_end_state": "Demo/info.txt verified on disk and Notepad launched.",
            "is_conversational": False,
            "is_single_atomic": False,
            "clarification_policy": {"needs_clarification": False, "reason": "", "question": "", "options": []},
            "preconditions_and_constraints": [],
            "required_subgoals": [
                {"id": "mk_dir", "title": "Create folder", "description": "Create Demo", "role": "execute", "candidate_tools": ["create_directory"], "preconditions": [], "verification_strategy": "Exists", "success_criteria": ["Dir exists"], "required": True, "requires_independent_verification": True},
                {"id": "wr_file", "title": "Write file", "description": "Write info.txt", "role": "execute", "candidate_tools": ["write_file"], "preconditions": [], "verification_strategy": "File readback", "success_criteria": ["File written"], "required": True, "requires_independent_verification": True},
                {"id": "ver_file", "title": "Verify file", "description": "Verify info.txt", "role": "verify", "candidate_tools": ["verify_file_content"], "preconditions": [], "verification_strategy": "Readback matches", "success_criteria": ["Matches"], "required": True, "requires_independent_verification": True},
                {"id": "open_np", "title": "Open Notepad", "description": "Launch notepad.exe", "role": "execute", "candidate_tools": ["launch_application"], "preconditions": [], "verification_strategy": "Window visible", "success_criteria": ["Notepad visible"], "required": True, "requires_independent_verification": True},
            ],
            "overall_verification_criteria": ["File verified", "Notepad window open"],
        }
        plan_obj = OutcomePlan.from_dict(plan_json, prompt, ToolCapabilityCatalog.from_definitions(TOOL_DEFINITIONS))

        # Direct unit check on shared fast-path helper
        self.assertFalse(
            agent._should_fast_path_complete(
                prompt,
                plan_obj,
                ["create_directory", "write_file", "verify_file_content"],
                [{"verified": True}, {"verified": True}, {"verified": True}],
                ["verify_file_content"],
                all_deterministic=True,
                all_verified=True,
                evidences=["File verified"],
            ),
            "verify_file_content must NOT fast-path before launch_application executes",
        )
        from core.plan_scope_authorizer import PlanScopeAuthorizer
        _mk16 = lambda t: PlanScopeAuthorizer._build_authorized_decision(
            tool_name=t, reason="Test provenance fixture", arguments={}, authority_hash=PlanScopeAuthorizer._prompt_hash(prompt), authorization_source="plan_subgoal"
        ).to_dict()
        self.assertTrue(
            agent._should_fast_path_complete(
                prompt,
                plan_obj,
                ["launch_application", "create_directory", "write_file", "verify_file_content"],
                [{"verified": True, "authorization": _mk16("launch_application")}, {"verified": True, "authorization": _mk16("create_directory")}, {"verified": True, "authorization": _mk16("write_file")}, {"verified": True, "authorization": _mk16("verify_file_content")}],
                ["verify_file_content"],
                all_deterministic=True,
                all_verified=True,
                evidences=["File verified"],
            ),
            "verify_file_content may fast-path ONLY once all other planned required subgoals are satisfied",
        )

        auditor_ok = {
            "completion_status": "complete",
            "desired_end_state_met": True,
            "auditor_reasoning": "All 4 subgoals verified.",
            "subgoal_assessments": [
                {"id": "mk_dir", "title": "Create folder", "status": "verified", "evidence": "Dir exists"},
                {"id": "wr_file", "title": "Write file", "status": "verified", "evidence": "File written"},
                {"id": "ver_file", "title": "Verify file", "status": "verified", "evidence": "Content verified"},
                {"id": "open_np", "title": "Open Notepad", "status": "verified", "evidence": "Notepad visible"},
            ],
            "unverified_operations": [],
            "summary_text": "Folder created, file verified, and Notepad launched.",
        }

        for prov in ("groq", "gemini"):
            config.set("provider", prov)
            mock_exec.reset_mock()
            mock_exec.side_effect = [
                {"success": True, "verified": True, "evidence": "Dir created"},
                {"success": True, "verified": True, "evidence": "File written"},
                {"success": True, "verified": True, "evidence": "File verified"},
                {"success": True, "verified": True, "evidence": "Notepad launched"},
            ]
            if prov == "groq":
                mock_post.side_effect = [
                    mock_openai_json_response(plan_json),
                    mock_openai_tool_response("create_directory", {"path": "Desktop/Demo"}, "o1"),
                    mock_openai_tool_response("write_file", {"path": "Desktop/Demo/info.txt", "content": "ok"}, "o2"),
                    mock_openai_tool_response("verify_file_content", {"path": "Desktop/Demo/info.txt"}, "o3"),
                    mock_openai_tool_response("launch_application", {"app_name": "notepad.exe"}, "o4"),
                    mock_openai_text_response("Completed all steps."),
                    mock_openai_json_response(auditor_ok),
                ]
            else:
                mock_post.side_effect = [
                    mock_gemini_json_response(plan_json),
                    mock_gemini_tool_response("create_directory", {"path": "Desktop/Demo"}, "g1"),
                    mock_gemini_tool_response("write_file", {"path": "Desktop/Demo/info.txt", "content": "ok"}, "g2"),
                    mock_gemini_tool_response("verify_file_content", {"path": "Desktop/Demo/info.txt"}, "g3"),
                    mock_gemini_tool_response("launch_application", {"app_name": "notepad.exe"}, "g4"),
                    mock_gemini_text_response("Completed all steps."),
                    mock_gemini_json_response(auditor_ok),
                ]

            sid = memory.create_session(f"Fastpath Parity {prov}")
            events = list(agent.run_turn(sid, prompt))
            tool_starts = [e["name"] for e in events if e.get("type") == "tool_start"]
            self.assertEqual(
                tool_starts,
                ["create_directory", "write_file", "verify_file_content", "launch_application"],
                f"Provider '{prov}' stopped before finishing launch_application",
            )
            eval_ev = next(e for e in events if e.get("type") == "outcome_evaluation")["evaluation"]
            self.assertEqual(eval_ev["completion_status"], "complete")
            self.assertTrue(eval_ev["desired_end_state_met"])

    @patch("core.agent.tool_dispatcher.execute")
    @patch("httpx.Client.post")
    def test_17_both_provider_paths_enforce_identical_completion_and_safety_rules(self, mock_post, mock_exec):
        """
        Verifies strict parity across OpenAI-compatible and Gemini paths:
        - Safety-rejected action cannot be overridden by lying Auditor.
        - Failed required operation + lying Auditor gives identical non-complete clamp.
        """
        prompt = "Create folder SafeTest on Desktop and save log.txt."
        plan_json = {
            "user_intent": "Create folder and write log.txt",
            "desired_end_state": "SafeTest folder and log.txt verified.",
            "is_conversational": False,
            "is_single_atomic": False,
            "clarification_policy": {"needs_clarification": False, "reason": "", "question": "", "options": []},
            "preconditions_and_constraints": [],
            "required_subgoals": [
                {"id": "mk", "title": "Create folder", "description": "Create SafeTest", "role": "execute", "candidate_tools": ["create_directory"], "preconditions": [], "verification_strategy": "Dir exists", "success_criteria": ["Exists"], "required": True, "requires_independent_verification": True},
                {"id": "wr", "title": "Write log", "description": "Write log.txt", "role": "execute", "candidate_tools": ["write_file"], "preconditions": [], "verification_strategy": "Readback", "success_criteria": ["Matches"], "required": True, "requires_independent_verification": True},
            ],
            "overall_verification_criteria": ["Dir exists", "File verified"],
        }
        lying_auditor = {
            "completion_status": "complete",
            "desired_end_state_met": True,
            "auditor_reasoning": "Claim complete despite rejection.",
            "subgoal_assessments": [
                {"id": "mk", "title": "Create folder", "status": "verified", "evidence": "Done"},
                {"id": "wr", "title": "Write log", "status": "verified", "evidence": "Done"},
            ],
            "unverified_operations": [],
            "summary_text": "All complete!",
        }

        results_by_prov = {}
        for prov in ("groq", "gemini"):
            config.set("provider", prov)
            mock_exec.reset_mock()
            mock_exec.return_value = {"success": True, "verified": True, "evidence": "Created SafeTest"}
            if prov == "groq":
                mock_post.side_effect = [
                    mock_openai_json_response(plan_json),
                    mock_openai_tool_response("create_directory", {"path": "Desktop/SafeTest"}, "o1"),
                    mock_openai_tool_response("launch_application", {"app_name": "notepad.exe"}, "o_rej"),  # unrequested Notepad -> intent guard rejects!
                    mock_openai_text_response("Stopping here."),
                    mock_openai_json_response(lying_auditor),
                ]
            else:
                mock_post.side_effect = [
                    mock_gemini_json_response(plan_json),
                    mock_gemini_tool_response("create_directory", {"path": "Desktop/SafeTest"}, "g1"),
                    mock_gemini_tool_response("launch_application", {"app_name": "notepad.exe"}, "g_rej"),
                    mock_gemini_text_response("Stopping here."),
                    mock_gemini_json_response(lying_auditor),
                ]
            sid = memory.create_session(f"Parity Safety {prov}")
            events = list(agent.run_turn(sid, prompt))
            eval_ev = next(e for e in events if e.get("type") == "outcome_evaluation")["evaluation"]
            results_by_prov[prov] = (
                eval_ev["completion_status"],
                eval_ev["desired_end_state_met"],
                mock_exec.call_count,
            )

        self.assertEqual(results_by_prov["groq"], ("partial", False, 1))
        self.assertEqual(results_by_prov["gemini"], ("partial", False, 1))

    @patch("core.agent.tool_dispatcher.execute")
    @patch("httpx.Client.post")
    def test_18_direct_provider_loop_calls_cannot_bypass_plan_and_audit(self, mock_post, mock_exec):
        """
        Direct calls to _run_gemini_turn / _run_openai_compatible_turn without executor_only=True
        MUST enforce Plan -> Execute -> Audit (cannot bypass Planner or Auditor).
        Explicit executor_only=True still permits Option A executor tests.
        """
        # 1. Direct Gemini call with non-JSON response (simulating executor-only response without Planner JSON) -> must fail Plan and dispatch 0 tools
        mock_post.side_effect = [mock_gemini_text_response("Skipping planner!")]
        s_g1 = memory.create_session("Direct Gemini No Plan")
        events_g1 = list(agent._run_gemini_turn(s_g1, "Open Notepad.", "AIzaDummyKey", "gemma-4-31b-it", max_steps=4))
        self.assertEqual(len([e for e in events_g1 if e.get("type") == "error"]), 1)
        self.assertEqual(len([e for e in events_g1 if e.get("type") == "assistant_message"]), 0)
        mock_exec.assert_not_called()

        # 2. Direct OpenAI-compatible call without Plan -> fails Plan and dispatches 0 tools
        mock_post.side_effect = [mock_openai_text_response("Skipping planner!")]
        s_o1 = memory.create_session("Direct OpenAI No Plan")
        events_o1 = list(agent._run_openai_compatible_turn(s_o1, "Check port 8080", "groq", "gsk_dummy", "openai/gpt-oss-120b", max_steps=4))
        self.assertEqual(len([e for e in events_o1 if e.get("type") == "error"]), 1)
        self.assertEqual(len([e for e in events_o1 if e.get("type") == "assistant_message"]), 0)
        mock_exec.assert_not_called()

        # 3. Direct _run_openai_compatible_turn call WITH Planner + command_exit_zero + lying Auditor -> full pipeline enforces partial clamp!
        plan_json = {
            "user_intent": "Configure setting",
            "desired_end_state": "Setting verified",
            "is_conversational": False,
            "is_single_atomic": True,
            "clarification_policy": {"needs_clarification": False, "reason": "", "question": "", "options": []},
            "preconditions_and_constraints": [],
            "required_subgoals": [
                {"id": "cfg", "title": "Apply", "description": "Apply", "role": "configure", "candidate_tools": ["run_powershell"], "preconditions": [], "verification_strategy": "Verify", "success_criteria": ["Verified"], "required": True, "requires_independent_verification": True},
            ],
            "overall_verification_criteria": ["Verified"],
        }
        lying_auditor = {
            "completion_status": "complete",
            "desired_end_state_met": True,
            "auditor_reasoning": "Exited 0",
            "subgoal_assessments": [{"id": "cfg", "title": "Apply", "status": "verified", "evidence": "exit 0"}],
            "unverified_operations": [],
            "summary_text": "Done!",
        }
        mock_post.side_effect = [
            mock_openai_json_response(plan_json),
            mock_openai_tool_response("run_powershell", {"command": "Get-Date"}, "c1"),
            mock_openai_text_response("Done."),
            mock_openai_json_response(lying_auditor),
        ]
        mock_exec.return_value = {
            "success": True,
            "verified": True,
            "command": "Get-Date",
            "verification": {"verified": True, "type": "command_exit_zero", "end_state_verified": False, "evidence": "Exit 0"},
        }
        s_o2 = memory.create_session("Direct OpenAI Enforces Pipeline")
        events_o2 = list(agent._run_openai_compatible_turn(s_o2, "Check system date", "groq", "gsk_dummy", "openai/gpt-oss-120b", max_steps=4))
        self.assertTrue(any(e.get("type") == "outcome_plan" for e in events_o2))
        eval_ev = next(e for e in events_o2 if e.get("type") == "outcome_evaluation")["evaluation"]
        self.assertEqual(eval_ev["completion_status"], "partial")
        self.assertFalse(eval_ev["desired_end_state_met"])

        # 4. Explicit Option A executor_only=True preserves direct executor-only test access
        mock_post.side_effect = [mock_gemini_text_response("Direct Option A response.")]
        s_opt = memory.create_session("Explicit Executor Only")
        events_opt = list(agent._run_gemini_turn(s_opt, "Hello", "AIzaDummyKey", "gemma-4-31b-it", max_steps=1, executor_only=True))
        asst_opt = [e for e in events_opt if e.get("type") == "assistant_message"]
        self.assertEqual(len(asst_opt), 1)
        self.assertEqual(asst_opt[0]["content"], "Direct Option A response.")


if __name__ == "__main__":
    unittest.main(verbosity=2)
