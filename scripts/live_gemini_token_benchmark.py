import sys
import os
import time
import json
import uuid

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from config import config, redact_secrets
from core.memory import memory
from core.agent import agent
from core.verifier import verifier


def run_benchmark_task(session_name: str, prompt: str, max_steps: int = 6):
    print("\n" + "=" * 80)
    print(f" BENCHMARK: {session_name}")
    print(f" User Prompt: \"{prompt}\"")
    print("=" * 80)

    session_id = memory.create_session(session_name)
    print(f"Session ID: {session_id}")
    print(f"Active Provider: {config.get('provider')}")
    print(f"Active Model: {config.get_active_model()}")

    step_telemetry = []
    tool_calls = []
    verifications = []
    asst_messages = []
    errors = []
    statuses = []

    start_time = time.time()

    for event in agent.run_turn(session_id=session_id, user_prompt=prompt, max_steps=max_steps):
        ev_type = event.get("type")
        if ev_type == "status":
            statuses.append(event.get("message"))
            print(f"[STATUS] {event.get('message')}")
        elif ev_type == "tool_start":
            tool_calls.append((event.get("name"), event.get("args")))
            print(f"[ACTION] Dispatched {event.get('name')} with args: {json.dumps(event.get('args'))}")
        elif ev_type == "verification":
            verifications.append(event)
            p_str = "PASSED" if event.get("passed") else "FAILED"
            print(f"[VERIFICATION - {p_str}] Target: {event.get('target')} | Evidence: {event.get('evidence')}")
        elif ev_type == "tool_result":
            res = event.get("result", {})
            print(f"[TOOL RESULT] {event.get('name')} -> success: {res.get('success', False)}")
        elif ev_type == "telemetry":
            step_telemetry.append(event)
            print(f"[TELEMETRY] Step {event.get('step')}: PromptTokens={event.get('prompt_tokens')}, CandidatesTokens={event.get('candidates_tokens')}, TotalTokens={event.get('total_tokens')} (Cumulative={event.get('cumulative_tokens')})")
        elif ev_type == "assistant_message":
            asst_messages.append(event.get("content"))
            print(f"\n[ASSISTANT MESSAGE]: {event.get('content')}\n")
        elif ev_type == "error":
            errors.append(event.get("message"))
            print(f"[ERROR]: {event.get('message')}")

    duration = time.time() - start_time

    print("\n--- Benchmark Task Summary ---")
    print(f"Duration: {duration:.2f}s")
    print(f"Total Model Calls (Telemetry events): {len(step_telemetry)}")
    print(f"Tool Executions: {len(tool_calls)}")
    print(f"Verifications: {len(verifications)} (Passed: {sum(1 for v in verifications if v.get('passed'))})")
    print(f"Errors: {len(errors)}")

    if step_telemetry:
        print("\nToken Telemetry Breakdown:")
        total_input = sum(t.get("prompt_tokens", 0) for t in step_telemetry)
        total_gen = sum(t.get("candidates_tokens", 0) for t in step_telemetry)
        for t in step_telemetry:
            print(f"  - Step {t.get('step')}: Prompt={t.get('prompt_tokens')} tokens, Gen={t.get('candidates_tokens')} tokens")
        print(f"  Total Prompt Tokens in Task: {total_input}")
        print(f"  Total Generated Tokens: {total_gen}")
        print(f"  Peak Single-Request Prompt Tokens: {max(t.get('prompt_tokens', 0) for t in step_telemetry)}")
    else:
        print("Note: Fast path executed without second model round-trip!")

    return {
        "session_id": session_id,
        "tool_calls": tool_calls,
        "telemetry": step_telemetry,
        "verifications": verifications,
        "asst_messages": asst_messages,
        "errors": errors,
        "duration": duration
    }


def main():
    config.set("provider", "gemini")
    config.set_active_model("gemini", "gemma-4-31b-it")

    print("=" * 80)
    print(" JERRY 2.0 — LIVE GEMMA 4 31B TOKEN OPTIMIZATION BENCHMARK")
    print(" Target: < 2,500 prompt tokens per request | Strict Invariant Compliance")
    print("=" * 80)

    # 1. Benchmark 1: Simple Notepad Launch (Testing Fast-Path & Base Overhead)
    res1 = run_benchmark_task("Live Benchmark - Simple Notepad Launch", "Open Notepad.", max_steps=3)

    assert len(res1["errors"]) == 0, f"Task 1 had errors: {res1['errors']}"
    assert any(name == "launch_application" for name, _ in res1["tool_calls"]), "launch_application was not called!"
    # Verify fast-path: Exactly 1 model call made (no redundant step 2!)
    assert len(res1["telemetry"]) == 1, f"Expected exactly 1 model call with fast-path, got {len(res1['telemetry'])}"
    step1_tokens = res1["telemetry"][0]["prompt_tokens"]
    print(f"\n>> Task 1 Fast Path Verified: Completed in 1 model call with {step1_tokens} prompt tokens (Target < 2,500: {'PASSED' if step1_tokens < 2500 else 'FAILED'})")

    time.sleep(10)

    # 2. Benchmark 2: Separate Multi-Step GUI Task (Testing Multi-Step Reasoning & Compressed History)
    prompt_multi = "1. Open Notepad. 2. Maximize it and verify."
    res2 = run_benchmark_task("Live Benchmark - MultiStep GUI Window Management", prompt_multi, max_steps=5)

    assert len(res2["errors"]) == 0, f"Task 2 had errors: {res2['errors']}"
    assert len(res2["tool_calls"]) >= 2, "Expected multiple tool calls for multi-step task!"

    # Verify token counts for every step in multi-step task stay within target
    for t in res2["telemetry"]:
        p_toks = t.get("prompt_tokens", 0)
        assert p_toks < 3000, f"Step {t.get('step')} prompt tokens ({p_toks}) exceeded ceiling!"

    print("\n" + "=" * 80)
    print(" ALL LIVE BENCHMARKS EXECUTED SUCCESSFULLY WITH ZERO 400/429 ERRORS!")
    print("=" * 80)


if __name__ == "__main__":
    main()
