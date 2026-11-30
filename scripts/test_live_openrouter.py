import sys
import os
import json

# Ensure project root is on sys.path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from config import config, mask_key_preview, redact_secrets
from core.agent import agent
from core.memory import memory

def main():
    print("=== Jerry 2.0 Live OpenRouter Verification ===")
    
    # 1. Credentials and Source
    prov = config.get("provider", "openrouter")
    key = config.get_api_key(prov)
    src = config.get_api_key_source(prov)
    model = config.get_active_model()
    
    print(f"Provider: {prov}")
    print(f"Model: {model}")
    print(f"Key Present: {bool(key)}")
    print(f"Source: {src}")
    print(f"Masked Key: {mask_key_preview(key)}")
    
    if not key:
        print("ERROR: No API key loaded.")
        return False
        
    # 2. Test Auth endpoint directly
    import httpx
    headers = {
        "Authorization": f"Bearer {key}",
        "HTTP-Referer": "https://github.com/jerry-ai",
        "X-Title": "Jerry 2.0 Desktop Agent"
    }
    
    try:
        r = httpx.get("https://openrouter.ai/api/v1/auth/key", headers=headers, timeout=10.0)
        print(f"Auth Endpoint HTTP Status: {r.status_code}")
        if r.status_code == 200:
            data = r.json().get("data", {})
            label = data.get("label", "Active")
            usage = data.get("usage", 0)
            limit = data.get("limit")
            print(f"Auth Success! Label: {label}, Usage: ${usage}, Limit: {limit}")
        elif r.status_code == 401:
            print("ERROR: Authentication 401 Unauthorized.")
            return False
        else:
            print(f"Auth returned status {r.status_code}: {redact_secrets(r.text)}")
    except Exception as e:
        print(f"Auth connection failed: {redact_secrets(str(e))}")
        return False

    # 3. Live text generation with agent
    print("\n--- Testing Live Text Generation ---")
    session_text = memory.create_session("Live OpenRouter Text Test")
    prompt_text = "Respond with exactly: 'Jerry 2.0 OpenRouter Integration Live Verified'"
    
    events_text = list(agent.run_turn(session_text, prompt_text))
    error_events = [e for e in events_text if e.get("type") == "error"]
    if error_events:
        print(f"Text Generation Error: {error_events[0].get('message')}")
        return False
        
    asst_msgs = [e for e in events_text if e.get("type") == "assistant_message"]
    print(f"Assistant Responses ({len(asst_msgs)}):")
    for msg in asst_msgs:
        print(f"  Content: {msg.get('content')}")
        
    # 4. Live tool calling test (safe read-only inspection)
    print("\n--- Testing Live Tool Calling ---")
    session_tool = memory.create_session("Live OpenRouter Tool Test")
    prompt_tool = "Check the active Windows power scheme using powershell."
    
    events_tool = list(agent.run_turn(session_tool, prompt_tool))
    tool_errors = [e for e in events_tool if e.get("type") == "error"]
    if tool_errors:
        print(f"Tool Calling Error: {tool_errors[0].get('message')}")
        return False
        
    tool_starts = [e for e in events_tool if e.get("type") == "tool_start"]
    print(f"Tools Dispatched ({len(tool_starts)}):")
    for t in tool_starts:
        print(f"  Tool: {t.get('name')}, Args: {t.get('args')}")
        
    verifications = [e for e in events_tool if e.get("type") == "verification"]
    print(f"Verifications ({len(verifications)}):")
    for v in verifications:
        print(f"  Target: {v.get('target')}, Passed: {v.get('passed')}, Evidence: {v.get('evidence')}")
        
    tool_asst = [e for e in events_tool if e.get("type") == "assistant_message"]
    for msg in tool_asst:
        print(f"  Final Response: {msg.get('content')}")

    print("\n=== Live Verification Complete ===")
    return True

if __name__ == "__main__":
    success = main()
    sys.exit(0 if success else 1)
