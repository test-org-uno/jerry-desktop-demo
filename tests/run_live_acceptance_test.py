import os
import sys
import time
import ctypes
from pathlib import Path

# Ensure project root is on sys.path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from core.shell import shell
from core.actions import actions, run_on_interactive_desktop
from core.perception import perception
from core.tools import tool_dispatcher
from core.verifier import verifier, resolve_system_path
import win32gui
import uiautomation as auto

def run_acceptance_test():
    print("=" * 80)
    print(" JERRY 2.0 — LIVE GUI AUTOMATION ACCEPTANCE TEST")
    print("=" * 80)

    target_file = resolve_system_path("Desktop/Gemma_GUI_Test.txt")
    if target_file.exists():
        target_file.unlink()
        print(f"[PRE-TEST] Removed prior file: {target_file}")

    # Terminate any existing Notepad processes
    import subprocess
    subprocess.run(["powershell", "-NoProfile", "-Command", "Stop-Process -Name notepad -Force -ErrorAction SilentlyContinue"])
    time.sleep(0.5)

    tool_dispatcher.reset_typing_history()

    # Diagnostics
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    curr_pid = os.getpid()
    h_wsta = user32.GetProcessWindowStation()
    buf = ctypes.create_unicode_buffer(256)
    needed = ctypes.c_ulong()
    user32.GetUserObjectInformationW(h_wsta, 2, buf, 256, ctypes.byref(needed))
    wsta_name = buf.value
    h_desk = user32.GetThreadDesktop(kernel32.GetCurrentThreadId())
    user32.GetUserObjectInformationW(h_desk, 2, buf, 256, ctypes.byref(needed))
    desk_name = buf.value

    print(f"\n[DIAGNOSTICS]")
    print(f"  • Process PID: {curr_pid}")
    print(f"  • WindowStation: {wsta_name}")
    print(f"  • Thread Desktop: {desk_name}")

    # STEP 1: Launch Notepad on the interactive desktop
    print(f"\n[STEP 1] Launching Notepad on the interactive desktop (WinSta0\\Default)...")
    launch_res = tool_dispatcher.execute("launch_application", {"app_name": "notepad.exe"})
    print(f"  • Tool Result: {launch_res}")
    assert launch_res.get("success"), f"Launch failed: {launch_res}"
    assert launch_res.get("interactive"), "Process must be launched on interactive desktop"
    assert launch_res.get("desktop") == "WinSta0\\Default", "Target desktop must be WinSta0\\Default"
    time.sleep(1.5)

    # STEP 2: Confirm foreground window and focused document control
    print(f"\n[STEP 2] Confirming foreground window and focused document control...")
    visible_wins = perception.list_visible_windows(exclude_empty_titles=True)
    np_wins = [w for w in visible_wins if "notepad" in (w.get("title") or "").lower() or "notepad" in (w.get("class_name") or "").lower()]
    assert np_wins, "Notepad window must be visible on the desktop"
    np_hwnd = np_wins[0]["hwnd"]
    np_title = np_wins[0]["title"]
    print(f"  • Located Notepad HWND: {np_hwnd} ('{np_title}')")

    act_res = actions.activate_and_focus_window(np_hwnd)
    print(f"  • Window Activation Result: {act_res}")
    assert act_res["success"], f"Activation failed: {act_res}"

    # STEP 3: Enter the requested text
    expected_line1 = "Jerry GUI automation test."
    expected_line2 = "Gemma 4 31B completed a multi-step task."
    full_text = f"{expected_line1}\r\n{expected_line2}"

    print(f"\n[STEP 3] Entering text via closed-loop delivery...")
    print(f"  Text to Enter:\n{repr(full_text)}")
    type_res = tool_dispatcher.execute("type_text", {"text": full_text})
    print(f"  • Tool Result: {type_res}")
    assert type_res["success"], f"Typing failed: {type_res}"
    method_used = type_res.get("method")
    print(f"  • Input Method Used: {method_used}")
    time.sleep(0.5)

    # STEP 4: Read back actual document contents
    print(f"\n[STEP 4] Reading back actual document contents from UIA control...")
    v_text = verifier.verify_text_input(expected_text=full_text)
    print(f"  • UIA Readback Verification: {v_text}")
    assert v_text["verified"], f"Text readback verification failed: {v_text}"
    print(f"  • Control Readback Evidence: {v_text['evidence']}")

    # STEP 5: Save as Gemma_GUI_Test.txt on the Desktop using GUI automation
    print(f"\n[STEP 5] Saving file via GUI automation (Ctrl+S)...")
    # Ensure Notepad is active
    actions.activate_and_focus_window(np_hwnd)
    hotkey_res = tool_dispatcher.execute("press_hotkey", {"keys": ["ctrl", "s"]})
    print(f"  • Ctrl+S Result: {hotkey_res}")
    time.sleep(1.5)

    # Detect Save As dialog
    save_dialog_hwnd = 0
    def find_save_dialog():
        nonlocal save_dialog_hwnd
        wins = perception.list_visible_windows(exclude_empty_titles=True)
        for w in wins:
            t = (w.get("title") or "").lower()
            c = (w.get("class_name") or "").lower()
            if "save" in t or "#32770" in c:
                save_dialog_hwnd = w["hwnd"]
                break
    find_save_dialog()
    print(f"  • Save Dialog Located: HWND {save_dialog_hwnd}")

    # Enter path into Save As dialog
    save_path_str = str(target_file)
    print(f"  • Typing destination path into Save dialog: {save_path_str}")
    if save_dialog_hwnd:
        actions.activate_and_focus_window(save_dialog_hwnd)
    actions.type_text(save_path_str, delay=0.02)
    time.sleep(0.3)
    actions.press_key("enter")
    time.sleep(2.0)

    # STEP 6: Independently read the saved file from disk
    print(f"\n[STEP 6] Independently reading saved file from disk...")
    exists = target_file.exists() and target_file.is_file()
    print(f"  • Target File: {target_file}")
    print(f"  • Exists on Disk: {exists}")
    assert exists, f"Target file '{target_file}' was not created on disk!"

    actual_content = target_file.read_text(encoding="utf-8")
    actual_size = len(actual_content.encode("utf-8"))
    print(f"  • File Size on Disk: {actual_size} bytes")
    print(f"  • Raw Disk Content:\n{repr(actual_content)}")

    # STEP 7: Compare both lines character-for-character
    print(f"\n[STEP 7] Comparing lines character-for-character...")
    raw_lines = [l.strip() for l in actual_content.replace("\r\n", "\n").split("\n") if l.strip()]
    assert len(raw_lines) == 2, f"Expected exactly 2 lines, found {len(raw_lines)}: {raw_lines}"

    line1 = raw_lines[0]
    line2 = raw_lines[1]

    line1_match = (line1 == expected_line1)
    line2_match = (line2 == expected_line2)

    print(f"  Line 1:")
    print(f"    Expected: {repr(expected_line1)}")
    print(f"    Actual:   {repr(line1)}")
    print(f"    Match:    {line1_match}")

    print(f"  Line 2:")
    print(f"    Expected: {repr(expected_line2)}")
    print(f"    Actual:   {repr(line2)}")
    print(f"    Match:    {line2_match}")

    assert line1_match, f"Line 1 mismatch: expected '{expected_line1}', got '{line1}'"
    assert line2_match, f"Line 2 mismatch: expected '{expected_line2}', got '{line2}'"

    # Step 8: Closed-loop verifier tool verification
    print(f"\n[STEP 8] Tool-level verification via verify_file_content...")
    v_tool = tool_dispatcher.execute("verify_file_content", {
        "path": str(target_file),
        "expected_lines": [expected_line1, expected_line2]
    })
    print(f"  • verify_file_content Result: {v_tool}")
    assert v_tool["verified"], f"verify_file_content failed: {v_tool}"

    # Clean up notepad
    subprocess.run(["powershell", "-NoProfile", "-Command", "Stop-Process -Name notepad -Force -ErrorAction SilentlyContinue"])

    print("\n" + "=" * 80)
    print(" LIVE ACCEPTANCE TEST: 100% PASSED!")
    print("=" * 80)
    return {
        "success": True,
        "method_used": method_used,
        "file_exists": exists,
        "file_size": actual_size,
        "line1_match": line1_match,
        "line2_match": line2_match,
        "content": actual_content
    }

if __name__ == "__main__":
    run_acceptance_test()
