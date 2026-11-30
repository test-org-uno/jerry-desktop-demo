import os
import sys
import shutil
from pathlib import Path

# Ensure project root is on sys.path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from config import config
from core.memory import memory
from core.agent import agent
from core.verifier import resolve_system_path, verifier

def main():
    print("==================================================")
    print("      Jerry 2.0 Live OpenRouter Benchmark        ")
    print("==================================================")

    # Clean pre-existing benchmark directory if present
    target_dir = resolve_system_path("Desktop/Jerry_OpenRouter_Test")
    target_file = target_dir / "verification.txt"
    if target_dir.exists():
        shutil.rmtree(target_dir, ignore_errors=True)
    
    # 1. Verify clean session isolation
    session_id = memory.create_session("Live Benchmark Task")
    print(f"Session ID: {session_id}")
    print(f"Active Provider: {config.get('provider')}")
    print(f"Active Model: {config.get_active_model()}")

    benchmark_prompt = (
        "Create Desktop/Jerry_OpenRouter_Test/verification.txt containing exactly:\n"
        "Jerry is running on OpenRouter.\n"
        "Tool calling is operational.\n"
        "Independent verification is required."
    )
    print(f"\nPrompt Submitted:\n{benchmark_prompt}\n")

    events = []
    tool_calls = []
    rejections = []
    verifications = []
    asst_messages = []

    for event in agent.run_turn(session_id, benchmark_prompt):
        events.append(event)
        ev_type = event.get("type")
        if ev_type == "tool_start":
            tool_calls.append((event.get("name"), event.get("args")))
            print(f"⚙️ Tool Dispatched: {event.get('name')} with args {event.get('args')}")
        elif ev_type == "verification":
            verifications.append(event)
            passed_str = "PASSED" if event.get("passed") else "FAILED"
            print(f"🔍 Verification [{passed_str}]: {event.get('target')} - {event.get('evidence')}")
        elif ev_type == "tool_result":
            res = event.get("result", {})
            if isinstance(res, dict) and "error" in res and "rejected" in res["error"].lower():
                rejections.append(res["error"])
        elif ev_type == "assistant_message":
            asst_messages.append(event.get("content"))
            print(f"\n💬 Jerry Response:\n{event.get('content')}")
        elif ev_type == "error":
            print(f"⚠️ Error Event: {event.get('message')}")

    print("\n--- Independent Disk State Verification ---")
    print(f"Expected Directory: {target_dir}")
    print(f"Expected File: {target_file}")

    dir_exists = target_dir.exists() and target_dir.is_dir()
    file_exists = target_file.exists() and target_file.is_file()

    print(f"Directory Exists on Disk: {dir_exists}")
    print(f"File Exists on Disk: {file_exists}")

    if not file_exists:
        print("FAIL: File was not created at expected location!")
        return False

    # Read back exact contents from disk
    content_read = target_file.read_text(encoding="utf-8")
    expected_lines = [
        "Jerry is running on OpenRouter.",
        "Tool calling is operational.",
        "Independent verification is required."
    ]
    observed_lines = [l.strip() for l in content_read.replace("\r\n", "\n").split("\n") if l.strip()]

    print(f"\nRaw Content on Disk ({len(content_read.encode('utf-8'))} bytes):")
    print(repr(content_read))
    print(f"\nObserved Lines ({len(observed_lines)}):")
    for i, line in enumerate(observed_lines, 1):
        print(f"  {i}. {line}")

    # Byte / line comparison
    exact_match = (observed_lines == expected_lines)
    print(f"\nExact Line-by-Line Match: {exact_match}")

    # Check for unauthorized operations
    unrelated_tools = [name for name, _ in tool_calls if name in ("type_text", "launch_application", "manage_window")]
    powercfg_calls = [args for name, args in tool_calls if name == "run_powershell" and "powercfg" in str(args).lower()]

    print(f"Unrelated GUI Actions (Notepad/typing): {unrelated_tools}")
    print(f"Unrelated Powercfg Actions: {powercfg_calls}")

    success = dir_exists and file_exists and exact_match and not unrelated_tools and not powercfg_calls
    print(f"\nOverall Benchmark Success: {success}")
    return success

if __name__ == "__main__":
    ok = main()
    sys.exit(0 if ok else 1)
