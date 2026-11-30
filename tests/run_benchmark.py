import sys
import os
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import json
from core.agent import agent
from core.memory import memory

def main():
    session_id = memory.create_session("User Benchmark Full")
    prompt = "1. Open Notepad. 2. Maximize it and verify. 3. Minimize it and verify. 4. Restore it and verify that it is neither minimized nor maximized."

    print("=== BENCHMARK EXECUTION START ===")
    for event in agent.run_turn(session_id, prompt):
        ev_type = event.get("type")
        if ev_type == "user_message":
            print(f"[USER]: {event.get('content')}")
        elif ev_type == "status":
            print(f"[STATUS]: {event.get('message')}")
        elif ev_type == "thought":
            print(f"[THOUGHT]: {event.get('content')}")
        elif ev_type == "tool_start":
            print(f"[ACTION]: Calling {event.get('name')} with args: {json.dumps(event.get('args'))}")
        elif ev_type == "verification":
            passed = event.get("passed")
            status_str = "PASSED" if passed else "FAILED"
            print(f"[VERIFICATION - {status_str}]: Target: {event.get('target')} | Evidence: {event.get('evidence')}")
        elif ev_type == "tool_result":
            res = event.get("result", {})
            print(f"[RESULT]: {event.get('name')} -> success: {res.get('success', True)}")
        elif ev_type == "assistant_message":
            print(f"[ASSISTANT]: {event.get('content')}")
        elif ev_type == "error":
            print(f"[ERROR]: {event.get('message')}")
    print("=== BENCHMARK EXECUTION COMPLETE ===")

if __name__ == "__main__":
    main()
