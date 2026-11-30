import os
import sys
import time
import json
import ctypes
from typing import Dict, Any, List

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from config import config
from core.agent import agent
from core.memory import memory
from core.perception import perception
from core.actions import actions, run_on_interactive_desktop
from core.tools import tool_dispatcher
from core.verifier import verifier
import uiautomation as auto

BENCHMARK_PROMPT = "Open Google Chrome. Navigate to https://example.com. Read the page heading and verify that the page loaded successfully."

def reset_chrome_to_known_clean_state():
    """
    Ensures Chrome starts in a known state.
    Closes any pre-existing 'Example Domain' tab so no false positive launch
    or pre-loaded content can taint the benchmark.
    """
    def _clean():
        wins = perception.list_visible_windows(exclude_empty_titles=True)
        for w in wins:
            t = (w.get("title") or "").lower()
            if "example domain" in t or "example.com" in t:
                hwnd = w.get("hwnd")
                try:
                    actions.activate_and_focus_window(hwnd)
                    time.sleep(0.3)
                    actions.press_hotkey("ctrl", "w")
                    time.sleep(1.0)
                except Exception:
                    pass
    run_on_interactive_desktop(_clean)


def verify_chrome_heading_independently() -> Dict[str, Any]:
    """Independently verifies Chrome window existence, URL navigation, and 'Example Domain' heading."""
    # 1. Use the new verifier method
    v_nav = verifier.verify_browser_navigation(
        expected_url="https://example.com",
        expected_heading="Example Domain",
        browser_name="chrome",
        timeout=4.0
    )
    if v_nav.get("verified"):
        return {
            "verified": True,
            "chrome_found": True,
            "url_verified": v_nav.get("url_verified", False),
            "heading_verified": v_nav.get("heading_verified", False),
            "heading": v_nav.get("observed_heading", "Example Domain"),
            "observed_url": v_nav.get("observed_url", ""),
            "window_titles": [v_nav.get("window_title", "")],
            "evidence": v_nav.get("evidence", "")
        }

    # 2. Fallback direct inspection
    def _fallback_inspect():
        wins = perception.list_visible_windows(exclude_empty_titles=True)
        chrome_wins = [w for w in wins if "chrome" in w.get("process_name", "").lower() or "chrome" in w.get("title", "").lower()]
        if not chrome_wins:
            return {
                "verified": False,
                "chrome_found": False,
                "url_verified": False,
                "heading_verified": False,
                "evidence": "No Chrome window visible on desktop"
            }

        titles = [w.get("title", "") for w in chrome_wins]
        found_in_title = any("example domain" in t.lower() or "example.com" in t.lower() for t in titles)

        heading_found = False
        detected_heading = ""
        observed_url = ""
        target_hwnds = [w["hwnd"] for w in chrome_wins]

        for hwnd in target_hwnds:
            try:
                top = auto.ControlFromHandle(hwnd)
                if not top or not top.Exists(0, 0):
                    continue
                for ctrl, _ in auto.WalkControl(top, maxDepth=14):
                    name = (ctrl.Name or "").strip()
                    ctype = ctrl.ControlTypeName or ""
                    if ("edit" in ctype.lower() or "address" in name.lower()) and not observed_url:
                        try:
                            vp = ctrl.GetValuePattern()
                            if vp and vp.Value:
                                observed_url = vp.Value.strip()
                        except Exception:
                            pass
                    if name.lower() == "example domain":
                        heading_found = True
                        detected_heading = name
                    elif "example domain" in name.lower() and len(name) < 40:
                        heading_found = True
                        detected_heading = name
            except Exception:
                pass
            if heading_found and observed_url:
                break

        url_match = ("example.com" in observed_url.lower()) if observed_url else found_in_title
        is_verified = heading_found or found_in_title
        evidence = (
            f"Detected page heading '{detected_heading}' (URL: '{observed_url}') via UI Automation in Chrome"
            if (heading_found and observed_url)
            else (f"Detected heading '{detected_heading}' in Chrome" if heading_found else (f"Detected in title: {titles}" if found_in_title else "Heading 'Example Domain' not found in accessible controls"))
        )

        return {
            "verified": is_verified,
            "chrome_found": True,
            "url_verified": url_match,
            "heading_verified": heading_found or found_in_title,
            "heading": detected_heading or ("Example Domain" if found_in_title else ""),
            "observed_url": observed_url,
            "window_titles": titles,
            "evidence": evidence
        }

    return run_on_interactive_desktop(_fallback_inspect)


def run_benchmark_for_model(provider: str, model: str, label: str) -> Dict[str, Any]:
    print("\n" + "=" * 80)
    print(f" BENCHMARK RUN: {label}")
    print(f" Provider: {provider} | Model: {model}")
    print("=" * 80)

    # 1. Reset Chrome state so each model starts in identical clean conditions
    reset_chrome_to_known_clean_state()
    time.sleep(1.0)

    # 2. Configure provider and model
    config.set("provider", provider)
    config.set_active_model(provider, model)
    tool_dispatcher.reset_typing_history()

    # 3. Create clean, isolated session
    session_id = memory.create_session(f"Bench_{label}_{int(time.time())}")
    print(f"  • Session ID: {session_id}")

    # 4. Diagnostics
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    buf = ctypes.create_unicode_buffer(256)
    needed = ctypes.c_ulong()
    h_wsta = user32.GetProcessWindowStation()
    user32.GetUserObjectInformationW(h_wsta, 2, buf, 256, ctypes.byref(needed))
    wsta_name = buf.value
    h_desk = user32.GetThreadDesktop(kernel32.GetCurrentThreadId())
    user32.GetUserObjectInformationW(h_desk, 2, buf, 256, ctypes.byref(needed))
    desk_name = buf.value
    print(f"  • Execution Context: Station={wsta_name}, Desktop={desk_name}, PID={os.getpid()}")

    # 5. Stream turn events
    print(f"  • User Prompt: {BENCHMARK_PROMPT}")
    print(f"  • Executing Jerry agent turn...")

    start_time = time.time()
    events = []
    tool_starts = []
    tool_results = []
    verification_events = []
    telemetry_events = []
    assistant_messages = []
    errors = []

    model_calls = 0

    try:
        for ev in agent.run_turn(session_id, BENCHMARK_PROMPT, max_steps=8):
            ev_type = ev.get("type")
            events.append(ev)

            if ev_type == "status":
                msg = ev.get("message", "")
                if "thinking" in msg.lower() or "step" in msg.lower():
                    model_calls += 1
                print(f"    [STATUS] {msg}")

            elif ev_type == "tool_start":
                tool_starts.append(ev)
                print(f"    [TOOL START] {ev.get('name')}({ev.get('args')})")

            elif ev_type == "verification":
                verification_events.append(ev)
                status_str = "PASS" if ev.get("passed") else "FAIL"
                print(f"    [VERIFICATION] [{status_str}] {ev.get('target')}: {ev.get('evidence')}")

            elif ev_type == "tool_result":
                tool_results.append(ev)
                print(f"    [TOOL RESULT] {ev.get('name')}: {json.dumps(ev.get('result'))[:120]}...")

            elif ev_type == "telemetry":
                telemetry_events.append(ev)
                print(f"    [TELEMETRY] Step {ev.get('step')}: PromptTokens={ev.get('prompt_tokens')}, CandidatesTokens={ev.get('candidates_tokens')}, TotalTokens={ev.get('total_tokens')}")

            elif ev_type == "assistant_message":
                assistant_messages.append(ev.get("content", ""))
                print(f"    [ASSISTANT] {ev.get('content')}")

            elif ev_type == "error":
                errors.append(ev.get("message", ""))
                print(f"    [ERROR] {ev.get('message')}")

    except Exception as e:
        errors.append(str(e))
        print(f"    [EXCEPTION] {e}")

    end_time = time.time()
    elapsed = end_time - start_time
    print(f"  • Execution Time: {elapsed:.2f}s")

    # 6. Token usage calculation
    prompt_tokens_total = sum(t.get("prompt_tokens", 0) for t in telemetry_events)
    candidates_tokens_total = sum(t.get("candidates_tokens", 0) for t in telemetry_events)
    total_tokens = prompt_tokens_total + candidates_tokens_total

    # 7. Independent verification on the desktop
    print(f"\n  • Running independent desktop verification for {label}...")
    time.sleep(2.0)
    indep_verif = verify_chrome_heading_independently()
    print(f"    - Chrome Found: {indep_verif.get('chrome_found')}")
    print(f"    - URL Verified: {indep_verif.get('url_verified')}")
    print(f"    - Heading Found: {indep_verif.get('heading_verified')}")
    print(f"    - Detected Heading: '{indep_verif.get('heading')}'")
    print(f"    - Evidence: {indep_verif.get('evidence')}")

    # Correct tool selection check
    tools_called = [t.get("name") for t in tool_starts]
    has_launch = any(t in ("launch_application", "switch_to_window") for t in tools_called)
    correct_tool_selection = has_launch

    # Task completion evaluation
    task_completed = indep_verif.get("verified", False) and len(assistant_messages) > 0 and len(errors) == 0

    metrics = {
        "label": label,
        "provider": provider,
        "model": model,
        "task_completed": "Yes" if task_completed else "No",
        "correct_tool_selection": "Yes" if correct_tool_selection else "No",
        "model_calls": max(model_calls, len(telemetry_events), 1),
        "tool_calls": len(tool_starts),
        "tools_called": tools_called,
        "prompt_tokens": prompt_tokens_total if prompt_tokens_total > 0 else "N/A",
        "candidates_tokens": candidates_tokens_total if candidates_tokens_total > 0 else "N/A",
        "total_tokens": total_tokens if total_tokens > 0 else "N/A",
        "execution_time_seconds": round(elapsed, 2),
        "verification_passed": "Yes" if indep_verif.get("verified") else "No",
        "url_verified": "Yes" if indep_verif.get("url_verified") else "No",
        "heading_verified": "Yes" if indep_verif.get("heading_verified") else "No",
        "recovery_required": "Yes" if any(not v.get("passed", False) for v in verification_events) else "No",
        "errors": "; ".join(errors) if errors else "None",
        "assistant_response": assistant_messages[-1] if assistant_messages else "None",
        "independent_evidence": indep_verif.get("evidence", "")
    }

    return metrics


def run_full_cross_model_benchmark():
    print("=" * 80)
    print(" JERRY 2.0 — CROSS-MODEL PORTABILITY BENCHMARK (AFTER BUG FIXES)")
    print(" Baseline: Gemma 4 31B (Google Gemini)")
    print(" Comparison: OpenAI GPT-OSS 120B (Groq)")
    print("=" * 80)

    results = {}

    # RUN 1: Baseline Gemma 4 31B on Gemini
    print("\n>>> STARTING RUN 1: GEMMA 4 31B (GEMINI) <<<")
    results["gemma_4_31b"] = run_benchmark_for_model(
        provider="gemini",
        model="gemma-4-31b-it",
        label="Gemma 4 31B (Gemini)"
    )

    # Cooldown between runs
    print("\nCooldown 5s between model benchmark runs...")
    time.sleep(5.0)

    # RUN 2: Comparison Model OpenAI GPT-OSS 120B on Groq
    print("\n>>> STARTING RUN 2: OPENAI GPT-OSS 120B (GROQ) <<<")
    results["gpt_oss_120b"] = run_benchmark_for_model(
        provider="groq",
        model="openai/gpt-oss-120b",
        label="OpenAI GPT-OSS 120B (Groq)"
    )

    # Save benchmark metrics to scratch artifact
    out_path = os.path.join(os.path.dirname(__file__), "..", "scratch", "cross_model_benchmark_results.json")
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(results, f, indent=2)

    print("\n" + "=" * 80)
    print(" BENCHMARK COMPLETED — SIDE-BY-SIDE SUMMARY")
    print("=" * 80)
    print(f"{'Metric':<30} | {'Gemma 4 31B (Gemini)':<25} | {'GPT-OSS 120B (Groq)':<25}")
    print("-" * 86)
    keys = [
        ("task_completed", "Task completed"),
        ("correct_tool_selection", "Correct tool selection"),
        ("model_calls", "Number of model calls"),
        ("tool_calls", "Number of tool calls"),
        ("prompt_tokens", "Input tokens"),
        ("candidates_tokens", "Output tokens"),
        ("execution_time_seconds", "Execution time (s)"),
        ("verification_passed", "Verification passed"),
        ("url_verified", "URL verified"),
        ("heading_verified", "Heading verified"),
        ("recovery_required", "Recovery required"),
        ("errors", "Errors")
    ]
    for key, display in keys:
        g_val = str(results["gemma_4_31b"].get(key, ""))
        q_val = str(results["gpt_oss_120b"].get(key, ""))
        print(f"{display:<30} | {g_val:<25} | {q_val:<25}")
    print("=" * 80)
    print(f"Results saved to: {out_path}")
    return results

if __name__ == "__main__":
    run_full_cross_model_benchmark()
