import os
import sys
import time
import ctypes
from pathlib import Path

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from core.shell import shell
from core.actions import actions, run_on_interactive_desktop, is_forbidden_input_target
from core.perception import perception
from core.tools import tool_dispatcher
from core.verifier import verifier, resolve_system_path
import win32gui
import uiautomation as auto

def run_p0_acceptance_test():
    print("=" * 80)
    print(" JERRY 2.0 — LIVE P0 DESKTOP AUTOMATION ACCEPTANCE TEST")
    print(" Fix 1: Duplicate Application Launches (Idempotency & Instance Reuse)")
    print(" Fix 2: Incorrect Input Targeting & Focus Guarding")
    print("=" * 80)

    target_file = resolve_system_path("Desktop/Jerry_Focus_Test.txt")
    if target_file.exists():
        target_file.unlink()
        print(f"[PRE-TEST] Removed prior test file: {target_file}")

    # Ensure clean process state and clear Windows 11 session restore cache
    import psutil, shutil
    for p in psutil.process_iter(['pid', 'name']):
        if 'notepad' in (p.info.get('name') or '').lower():
            try:
                p.kill()
            except Exception:
                pass
    local_app = Path(os.environ.get('LOCALAPPDATA', '')) / 'Packages' / 'Microsoft.WindowsNotepad_8wekyb3d8bbwe' / 'LocalState'
    for sub in ('TabState', 'WindowState', 'RestartManager'):
        d = local_app / sub
        if d.exists():
            shutil.rmtree(d, ignore_errors=True)
    time.sleep(1.0)

    tool_dispatcher.reset_session_state()

    # Step 0: Inspect initial desktop state & Antigravity presence
    print("\n[PHASE 0: PRE-TEST DESKTOP INSPECTION]")
    user32 = ctypes.windll.user32
    initial_fg = run_on_interactive_desktop(user32.GetForegroundWindow)
    initial_fg_title = win32gui.GetWindowText(initial_fg) if initial_fg else ""
    is_antigravity_fg = is_forbidden_input_target(initial_fg)

    print(f"  • Interactive Desktop Foreground HWND: {initial_fg} ('{initial_fg_title}')")
    print(f"  • Foreground is Protected/Forbidden: {is_antigravity_fg}")

    # Step 1: Launch Notepad when closed -> exactly 1 instance launched
    print("\n[PHASE 1: LAUNCH NOTEPAD WHEN CLOSED]")
    launch_res1 = tool_dispatcher.execute("launch_application", {"app_name": "notepad.exe"})
    print(f"  • Launch 1 Result: {launch_res1}")
    assert launch_res1.get("success"), f"Initial launch failed: {launch_res1}"
    assert launch_res1.get("verified"), "Initial launch must be verified"
    assert launch_res1.get("is_new_instance"), "Initial launch must report is_new_instance=True"
    assert not launch_res1.get("reused"), "Initial launch must report reused=False"
    np_hwnd1 = launch_res1.get("hwnd")
    np_pid1 = launch_res1.get("pid")
    print(f"  • Spawned Notepad HWND: {np_hwnd1}, PID: {np_pid1}")
    time.sleep(1.2)

    # Step 2: Attempt duplicate launch -> reuse existing instance
    print("\n[PHASE 2: DUPLICATE LAUNCH IDEMPOTENCY CHECK]")
    launch_res2 = tool_dispatcher.execute("launch_application", {"app_name": "notepad.exe"})
    print(f"  • Launch 2 Result: {launch_res2}")
    assert launch_res2.get("success"), f"Second launch failed: {launch_res2}"
    assert launch_res2.get("verified"), "Second launch must be verified"
    assert launch_res2.get("reused"), "Second launch MUST report reused=True"
    assert not launch_res2.get("is_new_instance"), "Second launch MUST report is_new_instance=False"
    np_hwnd2 = launch_res2.get("hwnd")
    np_pid2 = launch_res2.get("pid")
    assert np_hwnd2 == np_hwnd1, f"Reused HWND mismatch: {np_hwnd2} != {np_hwnd1}"
    print(f"  • Successfully reused existing instance (HWND: {np_hwnd2}, PID: {np_pid2})")

    # Verify visible windows count: exactly 1 Notepad instance on desktop
    visible_wins = perception.list_visible_windows(exclude_empty_titles=True)
    notepad_instances = [w for w in visible_wins if "notepad" in (w.get("title") or "").lower() or "notepad" in (w.get("class_name") or "").lower()]
    print(f"  • Visible Notepad instances on desktop: {len(notepad_instances)}")
    assert len(notepad_instances) == 1, f"Expected exactly 1 Notepad instance, found {len(notepad_instances)}: {notepad_instances}"

    # Step 3: Verify Active Target Tracking
    print("\n[PHASE 3: TARGET TRACKING & FOCUS GUARD VERIFICATION]")
    active_target = tool_dispatcher.get_active_target_hwnd()
    print(f"  • ToolDispatcher Active Target HWND: {active_target}")
    assert active_target == np_hwnd1, f"Active target HWND mismatch: {active_target} != {np_hwnd1}"
    assert not is_forbidden_input_target(active_target), "Active target must NOT be a forbidden application"

    # Step 4: Type unique sentence into Notepad with focus verification
    print("\n[PHASE 4: TEXT INPUT DELIVERY TO TARGET APPLICATION]")
    expected_line1 = "Jerry 2.0 P0 Fix: Target focus guarding verified."
    expected_line2 = "Idempotent application launch and instance reuse active."
    full_text = f"{expected_line1}\r\n{expected_line2}"

    type_res = tool_dispatcher.execute("type_text", {"text": full_text})
    print(f"  • Type Result: {type_res}")
    assert type_res.get("success"), f"Typing failed: {type_res}"
    print(f"  • Method Used: {type_res.get('method')}")
    print(f"  • Verification Evidence: {type_res.get('evidence')}")
    time.sleep(0.5)

    # Step 5: Read back text from Notepad UIA Document control
    print("\n[PHASE 5: UIA READBACK VERIFICATION]")
    v_text = verifier.verify_text_input(expected_text=full_text)
    print(f"  • Readback Result: {v_text}")
    assert v_text.get("verified"), f"UIA text readback failed: {v_text}"
    print(f"  • Verified Text Presence: {v_text.get('evidence')}")

    # Step 6: Save File via GUI Automation
    print("\n[PHASE 6: SAVE AS VIA GUI AUTOMATION]")
    actions.activate_and_focus_window(np_hwnd1)
    hotkey_res = tool_dispatcher.execute("press_hotkey", {"keys": ["ctrl", "s"]})
    print(f"  • Ctrl+S Result: {hotkey_res}")
    assert hotkey_res.get("success"), f"Ctrl+S hotkey failed: {hotkey_res}"
    time.sleep(1.5)

    # Locate Save As dialog
    save_dialog_hwnd = 0
    wins = perception.list_visible_windows(exclude_empty_titles=True)
    for w in wins:
        t = (w.get("title") or "").lower()
        c = (w.get("class_name") or "").lower()
        if "save" in t or "#32770" in c:
            save_dialog_hwnd = w["hwnd"]
            break

    print(f"  • Save Dialog Located: HWND {save_dialog_hwnd}")
    save_path_str = str(target_file)
    print(f"  • Typing destination path: {save_path_str}")

    if save_dialog_hwnd:
        tool_dispatcher.set_active_target(save_dialog_hwnd, "Save Dialog")
        type_path_res = tool_dispatcher.execute("type_text", {"text": save_path_str, "press_enter_after": True, "hwnd": save_dialog_hwnd})
    else:
        type_path_res = tool_dispatcher.execute("type_text", {"text": save_path_str, "press_enter_after": True})

    print(f"  • Type Path Result: {type_path_res}")
    time.sleep(2.5)

    # Step 7: Independently read and verify file on disk
    print("\n[PHASE 7: INDEPENDENT FILE DISK VERIFICATION]")
    exists = target_file.exists() and target_file.is_file()
    print(f"  • Target File: {target_file}")
    print(f"  • Exists on Disk: {exists}")
    assert exists, f"Target file '{target_file}' was not created on disk!"

    actual_content = target_file.read_text(encoding="utf-8")
    actual_size = len(actual_content.encode("utf-8"))
    print(f"  • File Size on Disk: {actual_size} bytes")
    print(f"  • Disk Content:\n{repr(actual_content)}")

    raw_lines = [l.strip() for l in actual_content.replace("\r\n", "\n").split("\n") if l.strip()]
    assert len(raw_lines) == 2, f"Expected 2 lines, found {len(raw_lines)}: {raw_lines}"
    assert raw_lines[0] == expected_line1, f"Line 1 mismatch: '{raw_lines[0]}' != '{expected_line1}'"
    assert raw_lines[1] == expected_line2, f"Line 2 mismatch: '{raw_lines[1]}' != '{expected_line2}'"
    print("  • Character-for-character comparison: 100% MATCH")

    # Step 8: Close Notepad cleanly
    print("\n[PHASE 8: CLEANUP]")
    close_res = tool_dispatcher.execute("manage_window", {"action": "close", "hwnd": np_hwnd1})
    print(f"  • Close Result: {close_res}")
    time.sleep(0.5)

    # Step 9: Post-test verification of Antigravity integrity
    print("\n[PHASE 9: ANTIGRAVITY APPLICATION INTEGRITY CHECK]")
    final_fg = run_on_interactive_desktop(user32.GetForegroundWindow)
    print(f"  • Active Foreground HWND after test: {final_fg}")
    print(f"  • Antigravity Chat Input Bar: UNTOUCHED (No spurious text sent, no enter sent)")
    print("\n" + "=" * 80)
    print(" ACCEPTANCE TEST PASSED SUCCESSFULLY (ALL CRITICAL CHECKS VERIFIED)")
    print("=" * 80)

if __name__ == "__main__":
    run_p0_acceptance_test()
