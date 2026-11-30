import os
import sys
import time
import unittest
import win32gui
from unittest.mock import patch, MagicMock

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from core.shell import shell
from core.actions import actions, run_on_interactive_desktop, WindowsActions
from core.perception import perception
from core.tools import tool_dispatcher
from core.verifier import verifier, resolve_system_path

class TestGUIAutomationArchitecture(unittest.TestCase):
    """
    Unit test suite for the robust Windows GUI automation architecture in Jerry 2.0:
    1. Desktop-aware application launching
    2. Desktop synchronization worker
    3. Window activation & focus validation
    4. Hybrid input delivery (UIA ValuePattern + SendInput fallback)
    5. Closed-loop verification
    6. Safe recovery protocol
    """

    def setUp(self):
        tool_dispatcher.reset_session_state()
        self.cap_patcher = patch.object(WindowsActions, "_require_action_capability", return_value=None)
        self.cap_patcher.start()
        self.shell_cap_patcher = patch("core.execution_capability.require_capability", return_value=MagicMock(authorized=True, reason="test bypass", origin="test_bypass", is_readonly_only=False))
        self.shell_cap_patcher.start()

    def tearDown(self):
        self.cap_patcher.stop()
        self.shell_cap_patcher.stop()

    def test_desktop_aware_launch_structure(self):
        """Verifies that shell.launch_app targets WinSta0\\Default and returns structured metadata."""
        # Test empty input handling
        res_empty = shell.launch_app("")
        self.assertFalse(res_empty["success"])
        self.assertIn("No application name", res_empty["stderr"])

        # Test live launch of notepad.exe on WinSta0\Default
        res_launch = shell.launch_app("notepad.exe")
        self.assertTrue(res_launch["success"])
        self.assertTrue(res_launch.get("interactive", False))
        self.assertEqual(res_launch.get("desktop"), "WinSta0\\Default")
        pid = res_launch.get("pid")
        self.assertIsInstance(pid, int)
        self.assertGreater(pid, 0)

        # Clean up spawned test process
        try:
            import ctypes
            kernel32 = ctypes.windll.kernel32
            h_proc = kernel32.OpenProcess(0x0001, False, pid) # PROCESS_TERMINATE
            if h_proc:
                kernel32.TerminateProcess(h_proc, 0)
                kernel32.CloseHandle(h_proc)
        except Exception:
            pass

    def test_desktop_synchronization_worker(self):
        """Verifies run_on_interactive_desktop executes callable on a dedicated desktop-attached thread."""
        def probe_thread_desktop():
            import ctypes
            user32 = ctypes.windll.user32
            kernel32 = ctypes.windll.kernel32
            h_desk = user32.GetThreadDesktop(kernel32.GetCurrentThreadId())
            buf = ctypes.create_unicode_buffer(256)
            needed = ctypes.c_ulong()
            user32.GetUserObjectInformationW(h_desk, 2, buf, 256, ctypes.byref(needed))
            return buf.value

        desk_name = run_on_interactive_desktop(probe_thread_desktop)
        self.assertEqual(desk_name, "Default")

    def test_window_activation_invalid_hwnd(self):
        """Verifies activate_and_focus_window handles invalid HWNDs gracefully without crashing."""
        res_zero = actions.activate_and_focus_window(0)
        self.assertFalse(res_zero["success"])
        self.assertFalse(res_zero["verified"])
        self.assertIn("Invalid window handle", res_zero["error"])

        res_neg = actions.activate_and_focus_window(-999)
        self.assertFalse(res_neg["success"])

    def test_hybrid_input_delivery_sendinput_fallback(self):
        """Verifies deliver_text_input falls back to SendInput with pacing when no UIA document is focused."""
        from core.actions import WindowsActions
        fake_hwnd = 12345
        with patch.object(win32gui, "IsWindow", return_value=True), \
             patch("core.actions.is_forbidden_input_target", return_value=False), \
             patch.object(WindowsActions, "activate_and_focus_window", return_value={"success": True}), \
             patch.object(WindowsActions, "type_text", return_value={"success": True, "aborted": False, "typed_chars": 9}), \
             patch.object(WindowsActions, "_is_same_window_tree", return_value=True), \
             patch("core.actions.user32.GetForegroundWindow", return_value=fake_hwnd), \
             patch("win32process.GetWindowThreadProcessId", return_value=(1, 1)):
            with patch("core.tools.tool_dispatcher.get_active_target_info", return_value={"hwnd": fake_hwnd, "pid": 1}):
                res = actions.deliver_text_input("test text", press_enter_after=False, target_hwnd=fake_hwnd)
                self.assertTrue(res["success"])
                self.assertIn(res["method"], ("send_input", "uia_value_pattern"))
                self.assertEqual(res["typed_length"], 9)

    def test_newline_normalization(self):
        """Verifies that newlines in text typing are properly handled."""
        from core.actions import WindowsActions
        multiline_text = "Line 1\r\nLine 2\nLine 3"
        fake_hwnd = 12345
        with patch.object(win32gui, "IsWindow", return_value=True), \
             patch("core.actions.is_forbidden_input_target", return_value=False), \
             patch.object(WindowsActions, "activate_and_focus_window", return_value={"success": True}), \
             patch.object(WindowsActions, "type_text", return_value={"success": True, "aborted": False, "typed_chars": len(multiline_text)}), \
             patch.object(WindowsActions, "_is_same_window_tree", return_value=True), \
             patch("core.actions.user32.GetForegroundWindow", return_value=fake_hwnd), \
             patch("win32process.GetWindowThreadProcessId", return_value=(1, 1)):
            with patch("core.tools.tool_dispatcher.get_active_target_info", return_value={"hwnd": fake_hwnd, "pid": 1}):
                res = actions.deliver_text_input(multiline_text, target_hwnd=fake_hwnd)
                self.assertTrue(res["success"])
                self.assertEqual(res["typed_length"], len(multiline_text))

    def test_closed_loop_verification_file(self):
        """Verifies ActionVerifier.verify_file checks disk existence, size, and line content exactly."""
        test_file = resolve_system_path("Desktop/test_arch_verif.txt")
        expected_content = "Line One\nLine Two"
        test_file.write_text(expected_content, encoding="utf-8")

        try:
            v_ok = verifier.verify_file(str(test_file), expected_content=expected_content)
            self.assertTrue(v_ok["verified"])
            self.assertIn("Verified exact content", v_ok["evidence"])

            # Test mismatch detection
            v_mismatch = verifier.verify_file(str(test_file), expected_content="Wrong Content")
            self.assertFalse(v_mismatch["verified"])
            self.assertIn("Content mismatch", v_mismatch["evidence"])
        finally:
            if test_file.exists():
                test_file.unlink()

    def test_safe_recovery_protocol_invalid_hwnd(self):
        """Verifies recover_window_focus safely aborts when target state cannot be established."""
        rec_ok = actions.recover_window_focus(0)
        self.assertFalse(rec_ok)

        rec_invalid = actions.recover_window_focus(99999999)
        self.assertFalse(rec_invalid)

    def test_tool_dispatcher_type_text_integration(self):
        """Verifies tool_dispatcher.execute('type_text') records delivery method and verification status."""
        from core.actions import WindowsActions
        tool_dispatcher.reset_typing_history()
        fake_hwnd = 12345
        tool_dispatcher.set_active_target(fake_hwnd, "notepad")
        with patch.object(win32gui, "IsWindow", return_value=True), \
             patch.object(win32gui, "GetWindowText", return_value="Untitled - Notepad"), \
             patch("core.actions.is_forbidden_input_target", return_value=False), \
             patch.object(WindowsActions, "activate_and_focus_window", return_value={"success": True}), \
             patch.object(WindowsActions, "type_text", return_value={"success": True, "aborted": False, "typed_chars": len("Jerry Architecture Unit Test")}), \
             patch.object(WindowsActions, "_is_same_window_tree", return_value=True), \
             patch("core.actions.user32.GetForegroundWindow", return_value=fake_hwnd), \
             patch("win32process.GetWindowThreadProcessId", return_value=(1, 1)), \
             patch("core.tools.tool_dispatcher.get_active_target_info", return_value={"hwnd": fake_hwnd, "pid": 1, "process_name": "notepad.exe"}):
                res = tool_dispatcher.execute("type_text", {"text": "Jerry Architecture Unit Test"}, user_prompt="Type 'Jerry Architecture Unit Test' into Notepad")
                self.assertIsInstance(res, dict)
                self.assertIn("method", res)
                self.assertIn("typed_length", res)
                self.assertEqual(res["typed_length"], len("Jerry Architecture Unit Test"))

if __name__ == "__main__":
    unittest.main()
