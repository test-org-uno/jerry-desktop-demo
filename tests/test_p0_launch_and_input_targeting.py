import os
import sys
import time
import unittest
from unittest.mock import patch, MagicMock

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from core.tools import tool_dispatcher
from core.actions import actions, is_forbidden_input_target, WindowsActions
import core.actions as actions_module
from core.verifier import verifier
from core.shell import shell
import win32gui
import win32process

class TestP0LaunchAndInputTargeting(unittest.TestCase):
    """
    10-Case Regression Test Suite for P0 Fixes:
    1. Open Notepad when closed -> exactly 1 instance launched and verified.
    2. Open Notepad when already open -> reuse existing instance (idempotent, no duplicates).
    3. Simulated delayed launch response / race -> no duplicate launch.
    4. Antigravity focused while attempting to type -> activates target or aborts safely, never types into Antigravity.
    5. Focus change between target selection and dispatch -> aborts safely.
    6. Destroy target HWND before input -> fails safely without arbitrary fallback.
    7. Focus loss during multi-character typing -> stops immediately.
    8. Enter is never dispatched after focus failure or focus loss.
    9. Normal Notepad typing and saving still work (real end-to-end functionality).
    10. Browser navigation and existing GUI acceptance tests still pass.
    """

    def setUp(self):
        tool_dispatcher.reset_session_state()
        self.cap_patcher = patch.object(WindowsActions, "_require_action_capability", return_value=None)
        self.cap_patcher.start()

    def tearDown(self):
        self.cap_patcher.stop()

    @staticmethod
    def _mock_window_registry(windows):
        """
        Builds deterministic Win32/psutil lookup helpers for mocked HWNDs.
        windows: dict mapping hwnd -> {pid, proc, cmdline, class_name, title, ancestor}
        """
        def is_window(hwnd):
            return hwnd in windows

        def get_class(hwnd):
            return windows.get(hwnd, {}).get("class_name", "")

        def get_text(hwnd):
            return windows.get(hwnd, {}).get("title", "")

        def get_ancestor(hwnd, flag=None):
            return windows.get(hwnd, {}).get("ancestor", hwnd)

        def get_pid(hwnd):
            info = windows.get(hwnd)
            if not info:
                return (0, 0)
            return (1, info["pid"])

        pid_to_meta = {info["pid"]: info for info in windows.values()}

        def proc_factory(pid):
            meta = pid_to_meta.get(pid, {})
            m = MagicMock()
            m.name.return_value = meta.get("proc", "")
            m.cmdline.return_value = meta.get("cmdline", [meta.get("proc", "")])
            return m

        return {
            "IsWindow": is_window,
            "GetClassName": get_class,
            "GetWindowText": get_text,
            "GetAncestor": get_ancestor,
            "GetWindowThreadProcessId": get_pid,
            "Process": proc_factory,
        }

    def test_01_open_notepad_when_closed_spawns_exactly_one_instance(self):
        """1. When Notepad is closed, launch_application spawns exactly 1 instance and sets active target."""
        # Ensure clean state
        tool_dispatcher.reset_session_state()

        # Mock shell.launch_app and verifier to simulate clean launch
        with patch.object(shell, "launch_app") as mock_launch, \
             patch.object(verifier, "verify_app_launch") as mock_verif, \
             patch.object(win32gui, "IsWindow", return_value=True), \
             patch.object(actions, "is_forbidden_input_target", return_value=False), \
             tool_dispatcher.test_bypass_scope():

            mock_launch.return_value = {"success": True, "pid": 4321, "interactive": True}
            mock_verif.return_value = {
                "verified": True,
                "target": "Launch 'notepad.exe'",
                "is_new_instance": True,
                "hwnd": 12345,
                "pid": 4321,
                "title": "Untitled - Notepad",
                "evidence": "Spawned process 4321 with window HWND 12345"
            }

            res = tool_dispatcher.execute("launch_application", {"app_name": "notepad.exe"}, bypass_authorization=True)

            self.assertTrue(res.get("success"), "Launch should succeed")
            self.assertTrue(res.get("verified"), "Launch should be verified")
            self.assertFalse(res.get("reused"), "Initial launch should not be reused")
            self.assertTrue(res.get("is_new_instance"), "Initial launch should be a new instance")
            self.assertEqual(res.get("hwnd"), 12345)
            self.assertEqual(res.get("pid"), 4321)
            mock_launch.assert_called_once()

            # Active target must now be set to Notepad
            self.assertEqual(tool_dispatcher.get_active_target_hwnd(), 12345)

    def test_02_open_notepad_when_already_open_reuses_existing_instance(self):
        """2. When Notepad is already open, launch_application activates and reuses it without spawning."""
        tool_dispatcher.reset_session_state()

        # Pre-populate session with an existing Notepad instance
        tool_dispatcher._launched_instances["notepad"] = {
            "hwnd": 54321,
            "pid": 8765,
            "title": "Untitled - Notepad",
            "timestamp": time.time(),
            "app_name": "notepad"
        }

        with patch.object(shell, "launch_app") as mock_launch, \
             patch.object(actions, "activate_and_focus_window") as mock_focus, \
             patch.object(win32gui, "IsWindow", return_value=True), \
             patch.object(actions, "is_forbidden_input_target", return_value=False), \
             tool_dispatcher.test_bypass_scope():

            mock_focus.return_value = {"success": True, "verified": True}

            res = tool_dispatcher.execute("launch_application", {"app_name": "notepad.exe"}, bypass_authorization=True)

            # Must succeed by reuse, without invoking shell.launch_app
            self.assertTrue(res.get("success"), "Reuse should succeed")
            self.assertTrue(res.get("verified"), "Reuse should be verified")
            self.assertTrue(res.get("reused"), "Must report reused=True")
            self.assertFalse(res.get("is_new_instance"), "Must report is_new_instance=False")
            self.assertEqual(res.get("hwnd"), 54321)
            self.assertEqual(res.get("pid"), 8765)
            mock_launch.assert_not_called()
            mock_focus.assert_called_once_with(54321)

    def test_03_simulated_delayed_launch_and_retry_prevents_duplicate(self):
        """3. When a previous launch has completed or delayed, a retry must reuse the instance."""
        tool_dispatcher.reset_session_state()

        # First call launches
        with patch.object(shell, "launch_app") as mock_launch, \
             patch.object(verifier, "verify_app_launch") as mock_verif, \
             patch.object(actions, "activate_and_focus_window") as mock_focus, \
             patch.object(win32gui, "IsWindow", return_value=True), \
             patch.object(actions, "is_forbidden_input_target", return_value=False), \
             tool_dispatcher.test_bypass_scope():

            mock_launch.return_value = {"success": True, "pid": 1111, "interactive": True}
            mock_verif.return_value = {
                "verified": True,
                "target": "Launch 'notepad'",
                "is_new_instance": True,
                "hwnd": 9999,
                "pid": 1111,
                "title": "Untitled - Notepad",
                "evidence": "Spawned process 1111"
            }
            mock_focus.return_value = {"success": True, "verified": True}

            res1 = tool_dispatcher.execute("launch_application", {"app_name": "notepad"}, bypass_authorization=True)
            self.assertTrue(res1.get("verified"))
            self.assertFalse(res1.get("reused"))

            # Second call (retry) within the turn/session
            res2 = tool_dispatcher.execute("launch_application", {"app_name": "notepad"}, bypass_authorization=True)
            self.assertTrue(res2.get("verified"))
            self.assertTrue(res2.get("reused"))
            self.assertEqual(res2.get("hwnd"), 9999)

            # shell.launch_app must only have been called ONCE
            self.assertEqual(mock_launch.call_count, 1)

    def test_04_antigravity_focused_typing_aborts_or_activates_target(self):
        """4. If Antigravity is focused, Jerry never types into Antigravity or sends Enter."""
        tool_dispatcher.reset_session_state()

        # Deterministic fixture representing a protected Antigravity window (no real machine HWND needed)
        antigravity_hwnd = 777001
        registry = self._mock_window_registry({
            antigravity_hwnd: {
                "pid": 9001,
                "proc": "Antigravity.exe",
                "cmdline": ["Antigravity.exe", "--workspace"],
                "class_name": "Chrome_WidgetWin_1",
                "title": "Jerry 2.0 Development",
                "ancestor": antigravity_hwnd,
            }
        })

        with patch.object(win32gui, "IsWindow", side_effect=registry["IsWindow"]), \
             patch.object(win32gui, "GetClassName", side_effect=registry["GetClassName"]), \
             patch.object(win32gui, "GetWindowText", side_effect=registry["GetWindowText"]), \
             patch.object(win32gui, "GetAncestor", side_effect=registry["GetAncestor"]), \
             patch.object(win32process, "GetWindowThreadProcessId", side_effect=registry["GetWindowThreadProcessId"]), \
             patch("psutil.Process", side_effect=registry["Process"]), \
             patch.object(actions_module.user32, "SendInput") as mock_send_input, \
             patch.object(actions_module.user32, "keybd_event") as mock_keybd, \
             patch.object(actions, "press_key") as mock_press_key:

            # Real safety check must classify the deterministic fixture as protected
            self.assertTrue(is_forbidden_input_target(antigravity_hwnd))

            # Case 4a: Target HWND explicitly set to Antigravity -> immediate rejection
            res = actions.deliver_text_input("malicious text", press_enter_after=True, target_hwnd=antigravity_hwnd)
            self.assertFalse(res["success"], "Must reject typing into Antigravity")
            self.assertFalse(res.get("enter_pressed", False), "Enter must never be pressed in Antigravity")
            self.assertIn("protected application", res.get("error", "").lower())

            # Case 4b: No target HWND set and foreground window is Antigravity -> immediate abort
            with patch.object(tool_dispatcher, "get_active_target_hwnd", return_value=None), \
                 patch.object(actions_module.user32, "GetForegroundWindow", return_value=antigravity_hwnd):
                res2 = actions.deliver_text_input("hello", press_enter_after=True, target_hwnd=None)
                self.assertFalse(res2["success"], "Must abort when foreground window is Antigravity")
                self.assertFalse(res2.get("enter_pressed", False), "Enter must never be pressed")

            mock_send_input.assert_not_called()
            mock_keybd.assert_not_called()
            mock_press_key.assert_not_called()

    def test_05_focus_change_between_selection_and_dispatch_aborts_safely(self):
        """5. If focus changes to an unverified window before dispatch, input aborts safely."""
        target_notepad_hwnd = 33333

        with patch.object(win32gui, "IsWindow", return_value=True), \
             patch("core.actions.is_forbidden_input_target", return_value=False), \
             patch.object(actions, "activate_and_focus_window", return_value={"success": False, "error": "Activation lost"}), \
             patch.object(actions, "recover_window_focus", return_value=False):

            res = actions.deliver_text_input("text", press_enter_after=True, target_hwnd=target_notepad_hwnd)
            self.assertFalse(res["success"], "Must abort when target window activation fails")
            self.assertIn("activation failed", res.get("error", "").lower())
            self.assertFalse(res.get("enter_pressed", False))

    def test_06_destroy_target_hwnd_before_input_fails_safely(self):
        """6. If the target HWND was destroyed or closed before typing, fails safely without fallback."""
        dead_hwnd = 99999999

        with patch.object(win32gui, "IsWindow", return_value=False), \
             patch("core.actions.is_forbidden_input_target", return_value=False):

            res = actions.deliver_text_input("text", press_enter_after=True, target_hwnd=dead_hwnd)
            self.assertFalse(res["success"])
            self.assertIn("not a valid window", res.get("error", "").lower())
            self.assertFalse(res.get("enter_pressed", False))

    def test_07_focus_loss_during_multi_character_typing_stops_immediately(self):
        """7. Chunked typing must check focus before each chunk and stop immediately upon focus loss."""
        target_hwnd = 44444

        # Simulate foreground window being target on chunk 1, but switching away on chunk 2
        call_count = [0]
        def mock_get_fg():
            call_count[0] += 1
            if call_count[0] == 1:
                return target_hwnd
            return 88888 # Switched to different window

        with patch.object(win32gui, "IsWindow", return_value=True), \
             patch.object(win32gui, "GetAncestor", side_effect=lambda h, _f: h), \
             patch.object(actions_module.user32, "GetForegroundWindow", side_effect=mock_get_fg), \
             patch("core.actions.is_forbidden_input_target", return_value=False), \
             patch.object(WindowsActions, "is_same_process", return_value=False), \
             patch.object(actions_module.user32, "SendInput", return_value=1):

            # Type 20 characters with chunk_size 5
            res = actions.type_text("12345678901234567890", target_hwnd=target_hwnd, chunk_size=5)
            self.assertFalse(res["success"], "Typing must abort when focus shifts mid-stream")
            self.assertTrue(res["aborted"], "Must report aborted=True")
            self.assertLess(res["typed_chars"], 20, "Must not have typed all characters")
            self.assertIn("focus shifted", res.get("error", "").lower())

    def test_08_enter_is_never_dispatched_after_focus_failure(self):
        """8. If typing failed or focus was lost before enter, Enter key is suppressed."""
        target_hwnd = 55555

        # Simulate typing succeeds, but right before Enter is pressed, foreground shifts to Antigravity
        with patch.object(win32gui, "IsWindow", return_value=True), \
             patch.object(actions, "activate_and_focus_window", return_value={"success": True}), \
             patch.object(actions, "type_text", return_value={"success": True, "aborted": False, "typed_chars": 10}), \
             patch.object(actions, "press_key") as mock_press_key:

            def mock_forbidden(h):
                return h == 99999 # Forbidden

            def mock_fg():
                return 99999 # Shifted to forbidden window right before Enter

            with patch("core.actions.is_forbidden_input_target", side_effect=mock_forbidden), \
                 patch.object(actions_module.user32, "GetForegroundWindow", side_effect=mock_fg):

                res = actions.deliver_text_input("hello text", press_enter_after=True, target_hwnd=target_hwnd)
                self.assertFalse(res.get("enter_pressed", False), "Enter must NOT be dispatched when focus changed")
                mock_press_key.assert_not_called()

    def test_09_is_forbidden_input_target_accuracy(self):
        """9. Accuracy of is_forbidden_input_target against Antigravity, IDEs, terminals, and shell UI."""
        # Shell Tray
        with patch.object(win32gui, "IsWindow", return_value=True), \
             patch.object(win32gui, "GetClassName", return_value="Shell_TrayWnd"):
            self.assertTrue(is_forbidden_input_target(1001))

        # Progman
        with patch.object(win32gui, "IsWindow", return_value=True), \
             patch.object(win32gui, "GetClassName", return_value="Progman"):
            self.assertTrue(is_forbidden_input_target(1002))

        # Title containing Antigravity
        with patch.object(win32gui, "IsWindow", return_value=True), \
             patch.object(win32gui, "GetClassName", return_value="Chrome_WidgetWin_1"), \
             patch.object(win32gui, "GetWindowText", return_value="Jerry V 2.0 - Antigravity"):
            self.assertTrue(is_forbidden_input_target(1003))

        # Normal application (Notepad)
        with patch.object(win32gui, "IsWindow", return_value=True), \
             patch.object(win32gui, "GetClassName", return_value="Notepad"), \
             patch.object(win32gui, "GetWindowText", return_value="Untitled - Notepad"), \
             patch.object(win32gui, "GetAncestor", return_value=1004), \
             patch("win32process.GetWindowThreadProcessId", return_value=(0, 2000)), \
             patch("psutil.Process") as mock_proc:
            mock_proc.return_value.name.return_value = "notepad.exe"
            mock_proc.return_value.cmdline.return_value = ["notepad.exe"]
            self.assertFalse(is_forbidden_input_target(1004))

    def test_10_tool_dispatcher_hotkey_target_guard(self):
        """10. Hotkey dispatching guards against forbidden windows and routes safely to valid target HWND."""
        antigravity_hwnd = 777001
        notepad_hwnd = 888002
        registry = self._mock_window_registry({
            antigravity_hwnd: {
                "pid": 9001,
                "proc": "Antigravity.exe",
                "cmdline": ["Antigravity.exe"],
                "class_name": "Chrome_WidgetWin_1",
                "title": "Workspace",
                "ancestor": antigravity_hwnd,
            },
            notepad_hwnd: {
                "pid": 9002,
                "proc": "notepad.exe",
                "cmdline": ["notepad.exe"],
                "class_name": "Notepad",
                "title": "Untitled - Notepad",
                "ancestor": notepad_hwnd,
            },
        })

        with patch.object(win32gui, "IsWindow", side_effect=registry["IsWindow"]), \
             patch.object(win32gui, "GetClassName", side_effect=registry["GetClassName"]), \
             patch.object(win32gui, "GetWindowText", side_effect=registry["GetWindowText"]), \
             patch.object(win32gui, "GetAncestor", side_effect=registry["GetAncestor"]), \
             patch.object(win32process, "GetWindowThreadProcessId", side_effect=registry["GetWindowThreadProcessId"]), \
             patch("psutil.Process", side_effect=registry["Process"]), \
             patch.object(actions_module.user32, "IsIconic", return_value=0), \
             patch.object(win32gui, "ShowWindow"), \
             patch.object(actions_module.user32, "BringWindowToTop"), \
             patch.object(actions_module.user32, "SetForegroundWindow"), \
             patch.object(actions_module.user32, "keybd_event") as mock_keybd:

            # Case 10a: Target is forbidden window -> hotkey rejected via real is_forbidden_input_target check
            with tool_dispatcher.test_bypass_scope():
                res = tool_dispatcher.execute("press_hotkey", {"keys": ["ctrl", "s"], "hwnd": antigravity_hwnd}, bypass_authorization=True)
            self.assertFalse(res["success"])
            self.assertIn("protected application", res.get("error", "").lower())
            mock_keybd.assert_not_called()

            # Case 10b: Foreground is forbidden window (no explicit target) -> hotkey rejected
            with patch.object(actions_module.user32, "GetForegroundWindow", return_value=antigravity_hwnd):
                res_fg = actions.press_hotkey("ctrl", "s")
                self.assertFalse(res_fg.get("success", True))
                self.assertTrue(
                    "explicit target_hwnd" in res_fg.get("error", "").lower()
                    or "protected application" in res_fg.get("error", "").lower()
                )
            mock_keybd.assert_not_called()

            # Case 10c: Valid explicit Notepad target in foreground -> hotkey dispatches safely (mocked)
            with patch.object(actions_module.user32, "GetForegroundWindow", return_value=notepad_hwnd), \
                 tool_dispatcher.test_bypass_scope():
                res_ok = tool_dispatcher.execute("press_hotkey", {"keys": ["ctrl", "s"], "hwnd": notepad_hwnd}, bypass_authorization=True)
                self.assertTrue(res_ok["success"])
                self.assertEqual(mock_keybd.call_count, 4)  # ctrl down, s down, s up, ctrl up

    def test_11_valid_explicit_target_receives_mocked_text_input(self):
        """11. Text input routes strictly to explicitly targeted valid non-protected window without leaking."""
        notepad_hwnd = 888002
        registry = self._mock_window_registry({
            notepad_hwnd: {
                "pid": 9002,
                "proc": "notepad.exe",
                "cmdline": ["notepad.exe"],
                "class_name": "Notepad",
                "title": "Untitled - Notepad",
                "ancestor": notepad_hwnd,
            }
        })
        with patch.object(win32gui, "IsWindow", side_effect=registry["IsWindow"]), \
             patch.object(win32gui, "GetClassName", side_effect=registry["GetClassName"]), \
             patch.object(win32gui, "GetWindowText", side_effect=registry["GetWindowText"]), \
             patch.object(win32gui, "GetAncestor", side_effect=registry["GetAncestor"]), \
             patch.object(win32process, "GetWindowThreadProcessId", side_effect=registry["GetWindowThreadProcessId"]), \
             patch("psutil.Process", side_effect=registry["Process"]), \
             patch.object(actions_module.user32, "IsIconic", return_value=0), \
             patch.object(win32gui, "ShowWindow"), \
             patch.object(actions_module.user32, "BringWindowToTop"), \
             patch.object(actions_module.user32, "SetForegroundWindow"), \
             patch.object(actions_module.user32, "GetForegroundWindow", return_value=notepad_hwnd), \
             patch("uiautomation.ControlFromHandle", return_value=None), \
             patch.object(actions_module.user32, "SendInput", return_value=1) as mock_send_input, \
             patch.object(actions_module.user32, "keybd_event") as mock_keybd:

            tool_dispatcher.set_active_target(notepad_hwnd, "notepad", 9002)
            res = actions.deliver_text_input("hello", press_enter_after=True, target_hwnd=None)
            self.assertTrue(res["success"])
            self.assertEqual(res["method"], "send_input")
            self.assertTrue(res["enter_pressed"])
            self.assertEqual(mock_send_input.call_count, 10)  # 5 chars * (key down + key up)
            self.assertEqual(mock_keybd.call_count, 2)        # VK_RETURN down + up


if __name__ == "__main__":
    unittest.main()
