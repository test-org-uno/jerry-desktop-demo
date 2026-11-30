import os
import sys
import json
import unittest
from unittest.mock import patch, MagicMock

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from core.intent_classifier import SemanticIntentClassifier, is_tool_call_aligned
from core.verifier import ActionVerifier
from core.agent import agent
from core.memory import memory
from config import config

class TestDisplayAndPowerIntentRegression(unittest.TestCase):
    """
    Regression test suite addressing false intent rejections for display and power settings:
    1. "Turn screen timeout to never."
    2. "Turn screen timeputs to never."
    3. "Keep my display on permanently."
    4. "Never let my laptop sleep."
    5. "Set my monitor timeout to 5 minutes."
    6. Sleep request must not authorize monitor timeout changes.
    7. Display request must not authorize unrelated hibernation changes.
    8. Correct verification of AC/DC monitor timeout (unrelated sleep timeouts ignored).
    9. Correct verification of AC/DC standby timeout (unrelated monitor timeouts ignored).
    10. Repeated rejected calls must not create an infinite retry loop (and 503 fast-fail).
    """

    @classmethod
    def setUpClass(cls):
        cls._orig_provider = config.get("provider", "groq")
        config.set("provider", "groq")
        if not config.get_api_key("groq"):
            config.set_api_key("groq", "gsk_dummykey_test_12345678901234567890")

    @classmethod
    def tearDownClass(cls):
        config.set("provider", cls._orig_provider)

    # 1. "Turn screen timeout to never."
    def test_01_turn_screen_timeout_to_never_authorized(self):
        prompt = "Turn screen timeout to never."
        self.assertTrue(SemanticIntentClassifier.is_display_timeout_intent(prompt))

        aligned_ac, reason_ac = is_tool_call_aligned("set_power_timeout", {"setting": "monitor_timeout_ac", "minutes": 0}, prompt)
        self.assertTrue(aligned_ac, f"monitor_timeout_ac rejected: {reason_ac}")

        aligned_dc, reason_dc = is_tool_call_aligned("set_power_timeout", {"setting": "monitor_timeout_dc", "minutes": 0}, prompt)
        self.assertTrue(aligned_dc, f"monitor_timeout_dc rejected: {reason_dc}")

        # Mutating powercfg in free-form PowerShell must remain rejected
        self.assertFalse(is_tool_call_aligned("run_powershell", {"command": "powercfg /change monitor-timeout-ac 0"}, prompt)[0])

    # 2. "Turn screen timeputs to never."
    def test_02_turn_screen_timeputs_to_never_typo_authorized(self):
        prompt = "turn screen timeputs to never"
        self.assertTrue(SemanticIntentClassifier.is_display_timeout_intent(prompt))

        aligned_ac, reason_ac = is_tool_call_aligned("set_power_timeout", {"setting": "monitor_timeout_ac", "minutes": 0}, prompt)
        self.assertTrue(aligned_ac, f"Typo 'timeputs' must authorize monitor_timeout_ac: {reason_ac}")

        aligned_dc, reason_dc = is_tool_call_aligned("set_power_timeout", {"setting": "monitor_timeout_dc", "minutes": 0}, prompt)
        self.assertTrue(aligned_dc, f"Typo 'timeputs' must authorize monitor_timeout_dc: {reason_dc}")

    # 3. "Keep my display on permanently."
    def test_03_keep_display_on_permanently_authorized(self):
        prompt = "Keep my display on permanently."
        self.assertTrue(SemanticIntentClassifier.is_display_timeout_intent(prompt))

        aligned, reason = is_tool_call_aligned("set_power_timeout", {"setting": "monitor_timeout_ac", "minutes": 0}, prompt)
        self.assertTrue(aligned, f"Must authorize monitor timeout: {reason}")

    # 4. "Never let my laptop sleep."
    def test_04_never_let_my_laptop_sleep_authorized(self):
        prompt = "Never let my laptop sleep."
        self.assertTrue(SemanticIntentClassifier.is_sleep_timeout_intent(prompt))
        self.assertFalse(SemanticIntentClassifier.is_display_timeout_intent(prompt))

        aligned_ac, reason_ac = is_tool_call_aligned("set_power_timeout", {"setting": "standby_timeout_ac", "minutes": 0}, prompt)
        self.assertTrue(aligned_ac, f"Must authorize standby_timeout_ac: {reason_ac}")

        aligned_dc, reason_dc = is_tool_call_aligned("set_power_timeout", {"setting": "standby_timeout_dc", "minutes": 0}, prompt)
        self.assertTrue(aligned_dc, f"Must authorize standby_timeout_dc: {reason_dc}")

    # 5. "Set my monitor timeout to 5 minutes."
    def test_05_set_monitor_timeout_to_5_minutes_authorized(self):
        prompt = "Set my monitor timeout to 5 minutes."
        self.assertTrue(SemanticIntentClassifier.is_display_timeout_intent(prompt))

        aligned_ac, reason_ac = is_tool_call_aligned("set_power_timeout", {"setting": "monitor_timeout_ac", "minutes": 5}, prompt)
        self.assertTrue(aligned_ac, f"Must authorize monitor timeout 5 mins: {reason_ac}")

        aligned_dc, reason_dc = is_tool_call_aligned("set_power_timeout", {"setting": "monitor_timeout_dc", "minutes": 5}, prompt)
        self.assertTrue(aligned_dc, f"Must authorize monitor timeout 5 mins: {reason_dc}")

    # 6. Sleep request must not authorize monitor timeout changes
    def test_06_sleep_request_must_not_authorize_monitor_timeout(self):
        prompt = "Never let my laptop sleep."

        aligned_ac, reason_ac = is_tool_call_aligned("set_power_timeout", {"setting": "monitor_timeout_ac", "minutes": 0}, prompt)
        self.assertFalse(aligned_ac, "Sleep request must NOT authorize monitor_timeout_ac changes")
        self.assertIn("Display timeout", reason_ac)

        aligned_dc, reason_dc = is_tool_call_aligned("set_power_timeout", {"setting": "monitor_timeout_dc", "minutes": 0}, prompt)
        self.assertFalse(aligned_dc, "Sleep request must NOT authorize monitor_timeout_dc changes")
        self.assertIn("Display timeout", reason_dc)

    # 7. Display request must not authorize unrelated hibernation changes
    def test_07_display_request_must_not_authorize_hibernation(self):
        prompt_1 = "Turn screen timeout to never."
        aligned_h1, reason_h1 = is_tool_call_aligned("run_powershell", {"command": "powercfg /change hibernate-timeout-ac 0"}, prompt_1)
        self.assertFalse(aligned_h1, "Display timeout request must NOT authorize hibernate-timeout-ac")
        self.assertIn("powercfg", reason_h1.lower())

        prompt_2 = "Keep my display on permanently."
        aligned_h2, reason_h2 = is_tool_call_aligned("run_powershell", {"command": "powercfg /hibernate on"}, prompt_2)
        self.assertFalse(aligned_h2, "Display timeout request must NOT authorize /hibernate on")
        self.assertIn("powercfg", reason_h2.lower())

        aligned_h3, reason_h3 = is_tool_call_aligned("run_powershell", {"command": "powercfg /h off"}, prompt_2)
        self.assertFalse(aligned_h3, "Display timeout request must NOT authorize /h off")
        self.assertIn("powercfg", reason_h3.lower())

    # 8. Correct verification of AC/DC monitor timeout
    def test_08_correct_verification_of_monitor_timeout_ignores_unrelated_sleep(self):
        """
        When setting monitor-timeout-ac to 0, verification must verify AC monitor=0.
        Even if AC standby is 300s (different), verification MUST PASS because standby was not changed.
        """
        def mock_powercfg_q(cmd_args, **kwargs):
            cmd_str = " ".join(cmd_args)
            if "SUB_VIDEO" in cmd_str:
                return (
                    "Power Setting GUID: 3c0bc021-c8a8-4e07-a973-6b14cbcb2b7e  (Turn off display after)\n"
                    "  Current AC Power Setting Index: 0x00000000\n"
                    "  Current DC Power Setting Index: 0x000000b4\n"
                )
            if "SUB_SLEEP" in cmd_str:
                return (
                    "Power Setting GUID: 29f6c1db-86da-48c5-9fdb-f2b67b1f44da  (Sleep after)\n"
                    "  Current AC Power Setting Index: 0x0000012c\n"  # 300 seconds
                    "  Current DC Power Setting Index: 0x0000012c\n"
                )
            return ""

        with patch("subprocess.check_output", side_effect=mock_powercfg_q):
            # Test AC monitor timeout verification
            res = ActionVerifier.verify_powershell_command(
                command="powercfg /change monitor-timeout-ac 0",
                raw_result={"exit_code": 0, "stdout": "", "stderr": ""}
            )
            self.assertTrue(res["verified"], f"Monitor timeout verification should pass: {res['evidence']}")
            self.assertIn("AC monitor=0s", res["evidence"])
            self.assertNotIn("AC standby timeout", res["evidence"], "Should not fail on unrelated AC standby")

            # Test AC & DC monitor timeout verification when both are 0
            def mock_powercfg_q_both_zero(cmd_args, **kwargs):
                cmd_str = " ".join(cmd_args)
                if "SUB_VIDEO" in cmd_str:
                    return (
                        "  Current AC Power Setting Index: 0x00000000\n"
                        "  Current DC Power Setting Index: 0x00000000\n"
                    )
                if "SUB_SLEEP" in cmd_str:
                    return (
                        "  Current AC Power Setting Index: 0x0000012c\n"
                        "  Current DC Power Setting Index: 0x0000012c\n"
                    )
                return ""

            with patch("subprocess.check_output", side_effect=mock_powercfg_q_both_zero):
                res_both = ActionVerifier.verify_powershell_command(
                    command="powercfg /change monitor-timeout-ac 0 ; powercfg /change monitor-timeout-dc 0",
                    raw_result={"exit_code": 0, "stdout": "", "stderr": ""}
                )
                self.assertTrue(res_both["verified"], f"Both monitor timeouts should verify: {res_both['evidence']}")
                self.assertIn("AC monitor=0s", res_both["evidence"])
                self.assertIn("DC monitor=0s", res_both["evidence"])

    # 9. Correct verification of AC/DC standby timeout
    def test_09_correct_verification_of_standby_timeout_ignores_unrelated_monitor(self):
        """
        When setting standby-timeout-ac to 0, verification must verify AC standby=0.
        Even if AC monitor is 300s (different), verification MUST PASS because monitor was not changed.
        """
        def mock_powercfg_q(cmd_args, **kwargs):
            cmd_str = " ".join(cmd_args)
            if "SUB_SLEEP" in cmd_str:
                return (
                    "Power Setting GUID: 29f6c1db-86da-48c5-9fdb-f2b67b1f44da  (Sleep after)\n"
                    "  Current AC Power Setting Index: 0x00000000\n"
                    "  Current DC Power Setting Index: 0x0000012c\n"
                )
            if "SUB_VIDEO" in cmd_str:
                return (
                    "Power Setting GUID: 3c0bc021-c8a8-4e07-a973-6b14cbcb2b7e  (Turn off display after)\n"
                    "  Current AC Power Setting Index: 0x0000012c\n"  # 300 seconds
                    "  Current DC Power Setting Index: 0x000000b4\n"
                )
            return ""

        with patch("subprocess.check_output", side_effect=mock_powercfg_q):
            res = ActionVerifier.verify_powershell_command(
                command="powercfg /change standby-timeout-ac 0",
                raw_result={"exit_code": 0, "stdout": "", "stderr": ""}
            )
            self.assertTrue(res["verified"], f"Standby timeout verification should pass: {res['evidence']}")
            self.assertIn("AC standby=0s", res["evidence"])
            self.assertNotIn("AC monitor timeout", res["evidence"], "Should not fail on unrelated AC monitor")

    # 10. Repeated rejected calls must not create an infinite retry loop
    def test_10_repeated_rejected_calls_do_not_create_infinite_loop(self):
        """
        When the model repeatedly sends the identical rejected tool call,
        the orchestration must detect the repetition and halt gracefully
        without running indefinitely up to max_steps.
        """
        prompt = "turn screen timeputs to never"
        session_id = memory.create_session("Test Infinite Loop Prevention")

        # Mock model returning an unrequested tool call (Notepad) repeatedly
        bad_tool_call_resp = MagicMock()
        bad_tool_call_resp.status_code = 200
        bad_tool_call_resp.json.return_value = {
            "choices": [{
                "message": {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [{
                        "id": "bad_call_1",
                        "type": "function",
                        "function": {
                            "name": "launch_application",
                            "arguments": json.dumps({"app_name": "notepad.exe"})
                        }
                    }]
                }
            }]
        }

        # Mock client to return the same bad call repeatedly; pass explicit OutcomePlan fixture (Option A)
        from core.outcome_reasoner import OutcomePlan, Subgoal
        explicit_plan = OutcomePlan(
            raw_prompt=prompt,
            user_intent="Keep display screen from turning off",
            desired_end_state="Display timeouts set to never and verified.",
            required_subgoals=[
                Subgoal(id="set_mon", title="Disable monitor timeout", description="Set monitor-timeout-ac/dc 0", role="configure", candidate_tools=["run_powershell"]),
            ],
            available_tools=["run_powershell"],
        )
        with patch("httpx.Client.post", return_value=bad_tool_call_resp):
            events = list(agent.run_turn(session_id, prompt, outcome_plan=explicit_plan))

        # Check that it stopped and did not loop 15 steps
        tool_starts = [e for e in events if e.get("type") == "tool_start"]
        # Step 1: initial bad call (rejected)
        # Step 2: repeated identical bad call detected -> halted!
        self.assertLessEqual(len(tool_starts), 2, "Agent must abort after detecting repeated rejected tool call")

        halt_errors = [e for e in events if e.get("type") == "error"]
        self.assertGreater(len(halt_errors), 0, "Agent must emit halting error")
        self.assertIn("halted", halt_errors[0]["message"].lower())

    def test_10b_provider_503_fails_fast_with_distinct_message(self):
        """
        When the provider returns HTTP 503, the agent must not perform excessive retries
        and must clearly distinguish provider failure from tool rejection.
        """
        prompt = "turn screen timeputs to never"
        session_id = memory.create_session("Test 503 Fast Fail")

        mock_503 = MagicMock()
        mock_503.status_code = 503
        mock_503.text = "Service Unavailable"

        call_count = [0]
        def mock_post(*args, **kwargs):
            call_count[0] += 1
            return mock_503

        from core.outcome_reasoner import OutcomePlan, Subgoal
        explicit_plan = OutcomePlan(
            raw_prompt=prompt,
            user_intent="Keep display screen from turning off",
            desired_end_state="Display timeouts set to never.",
            required_subgoals=[
                Subgoal(id="set_mon", title="Disable monitor timeout", description="Set monitor timeout", role="configure", candidate_tools=["run_powershell"]),
            ],
            available_tools=["run_powershell"],
        )
        with patch("httpx.Client.post", side_effect=mock_post), \
             patch("time.sleep", return_value=None):
            events = list(agent.run_turn(session_id, prompt, outcome_plan=explicit_plan))

        # Should only attempt at most 2 requests (attempt 0, attempt 1 retry)
        self.assertLessEqual(call_count[0], 2, "Must not perform excessive retries on 503")

        errors = [e for e in events if e.get("type") == "error"]
        self.assertEqual(len(errors), 1, "Must yield an error event")
        self.assertIn("503", errors[0]["message"])
        self.assertIn("Provider failure is distinct from tool rejection", errors[0]["message"])

if __name__ == "__main__":
    unittest.main(verbosity=2)
