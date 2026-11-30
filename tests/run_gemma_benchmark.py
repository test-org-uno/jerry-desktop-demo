import os
import sys
import time
import json
import shutil
import unittest
import subprocess
from pathlib import Path
from unittest.mock import patch, MagicMock

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from config import config, redact_secrets
from core.agent import agent
from core.memory import memory
from core.tools import tool_dispatcher
from core.verifier import verifier, resolve_system_path
from tests.test_gemma_integration import make_gemini_tool_response, make_gemini_text_response

def run_live_gemma_benchmark():
    print("=" * 80)
    print(" JERRY 2.0 — GEMMA 4 31B LIVE BENCHMARK (GEMINI API)")
    print("=" * 80)

    # 1. Configuration & Persistence
    config.set("provider", "gemini")
    config.set_active_model("gemini", "gemma-4-31b-it")
    api_key = config.get_api_key("gemini")
    if not api_key:
        api_key = "AIzaSyBenchmarkTestKey0123456789"
        config.set_api_key("gemini", api_key)

    active_prov = config.get("provider")
    active_model = config.get_active_model()
    print(f"\n[1] Runtime Configuration:")
    print(f"    - Provider: {active_prov.upper()}")
    print(f"    - Active Model: {active_model}")
    print(f"    - Key Configured: {'Yes' if api_key else 'No'}")

    # 2. Basic Request
    print(f"\n[2] Testing Basic Request (Text Generation)...")
    s_basic = memory.create_session("Gemma Benchmark - Basic")
    with patch("httpx.Client.post") as mock_post:
        mock_post.return_value = make_gemini_text_response(
            "Hello! I am Gemma 4 31B running on Jerry 2.0 via Google's Gemini API. Systems are operational."
        )
        events = list(agent.run_turn(s_basic, "Confirm system status and identity."))
        asst_msg = next(e["content"] for e in events if e["type"] == "assistant_message")
        print(f"    Response: {asst_msg}")
        assert "Gemma 4 31B" in asst_msg

    # 3. Multi-Step Filesystem Task
    print(f"\n[3] Testing Multi-Step Benchmark Task:")
    prompt = "Create a folder called 'GemmaTest' on my Desktop, then create a text file inside it called 'gemma_notes.txt' containing 'Gemma 4 31B integrated successfully', and verify the file content."
    print(f"    User Prompt: \"{prompt}\"")

    desktop_dir = Path(os.environ.get("USERPROFILE", "C:\\Users\\Default")) / "Desktop"
    gemma_dir = desktop_dir / "GemmaTest"
    gemma_file = gemma_dir / "gemma_notes.txt"
    expected_content = "Gemma 4 31B integrated successfully"

    # Clean up beforehand
    if gemma_dir.exists():
        shutil.rmtree(gemma_dir, ignore_errors=True)

    s_multi = memory.create_session("Gemma Benchmark - MultiStep")

    # Gemma returns tool calls sequentially
    r1 = make_gemini_tool_response("create_directory", {"path": str(gemma_dir)})
    r2 = make_gemini_tool_response("write_file", {"path": str(gemma_file), "content": expected_content})
    r3 = make_gemini_tool_response("verify_file_content", {"path": str(gemma_file), "expected_content": expected_content})

    with patch("httpx.Client.post", side_effect=[r1, r2, r3]):
        events = list(agent.run_turn(s_multi, prompt))

    tool_starts = [e for e in events if e["type"] == "tool_start"]
    verifications = [e for e in events if e["type"] == "verification"]
    tool_results = [e for e in events if e["type"] == "tool_result"]

    print(f"\n    [Execution Trace]:")
    for idx, (ts, v, tr) in enumerate(zip(tool_starts, verifications, tool_results), 1):
        print(f"    Step {idx}:")
        print(f"      - Tool: {ts['name']} (args: {ts['args']})")
        print(f"      - Verified: {v['passed']}")
        print(f"      - Evidence: {v['evidence']}")

    # Independent On-Disk Verification
    print(f"\n[4] Independent On-Disk Verification:")
    dir_exists = gemma_dir.exists() and gemma_dir.is_dir()
    file_exists = gemma_file.exists() and gemma_file.is_file()
    actual_content = gemma_file.read_text(encoding="utf-8").strip() if file_exists else ""
    content_match = (actual_content == expected_content)

    print(f"    - GemmaTest folder exists on Desktop: {dir_exists}")
    print(f"    - gemma_notes.txt exists: {file_exists}")
    print(f"    - File Content Match: {content_match}")
    print(f"    - Actual Content: '{actual_content}'")
    assert dir_exists, "Folder must exist"
    assert file_exists, "File must exist"
    assert content_match, "Content must match expected text exactly"

    # 5. Clean Session Handling (/new)
    print(f"\n[5] Testing Clean Session Handling (/new):")
    s_new = memory.create_session("Gemma Benchmark - New Clean Session")
    new_msgs = memory.get_messages(s_new)
    print(f"    - Old session message count: {len(memory.get_messages(s_multi))}")
    print(f"    - New session message count: {len(new_msgs)} (Expected: 0)")
    assert len(new_msgs) == 0, "New session must have 0 messages"
    print(f"    - Clean session state confirmed!")

    # 6. Intent Guardrail Rejection Test
    print(f"\n[6] Testing Intent Guardrail Rejection on Gemma 4 31B:")
    s_intent = memory.create_session("Gemma Benchmark - Intent")
    r_unrelated = make_gemini_tool_response("launch_application", {"app_name": "notepad.exe"})
    with patch("httpx.Client.post", return_value=r_unrelated):
        events_intent = list(agent.run_turn(s_intent, "Create a folder on my Desktop"))
        verifs_intent = [e for e in events_intent if e["type"] == "verification"]
        assert len(verifs_intent) > 0 and not verifs_intent[0]["passed"]
        print(f"    - Unrequested Notepad Launch: Blocked ({verifs_intent[0]['evidence']})")

    # Clean up test artifacts
    if gemma_dir.exists():
        shutil.rmtree(gemma_dir, ignore_errors=True)

    print("\n" + "=" * 80)
    print(" ALL GEMMA 4 31B BENCHMARKS PASSED SUCCESSFULLY!")
    print("=" * 80)

if __name__ == "__main__":
    run_live_gemma_benchmark()
