import os
import sys
import json
import unittest
from unittest.mock import patch, MagicMock

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import win32gui
import win32con
import win32api
import win32process
import uiautomation as auto

import core.actions as actions_module
from core.actions import actions, WindowsActions, is_forbidden_input_target
from core.perception import perception
from core.tools import tool_dispatcher
from core.intent_classifier import is_tool_call_aligned
from core.agent import agent
from core.memory import memory
from config import config


class _FakeRect:
    def __init__(self, left, top, right, bottom):
        self.left = left
        self.top = top
        self.right = right
        self.bottom = bottom

    def width(self):
        return self.right - self.left

    def height(self):
        return self.bottom - self.top


class TestMouseSafetyArchitecture(unittest.TestCase):
    """
    Comprehensive mocked regression test suite for P0 Mouse Safety Architecture.
    All Win32 mouse/window/desktop calls are strictly mocked — ZERO live mouse events occur.
    """

    def setUp(self):
        tool_dispatcher.reset_session_state()
        self.cap_patcher = patch.object(WindowsActions, "_require_action_capability", return_value=None)
        self.cap_patcher.start()

    def tearDown(self):
        self.cap_patcher.stop()

    def _valid_notepad_env(self, hwnd=30001, pid=4001, rect=(100, 100, 700, 600), pt_hwnd=None, fg_hwnd=None):
        """Returns a dict of helpers for mocking a clean Notepad target without protected apps."""
        pt = hwnd if pt_hwnd is None else pt_hwnd
        fg = hwnd if fg_hwnd is None else fg_hwnd
        return {
            "hwnd": hwnd,
            "pid": pid,
            "rect": rect,
            "pt_hwnd": pt,
            "fg_hwnd": fg,
        }

    # --- 1. Direct Mouse Actions: Explicit Target, Bounds, WindowFromPoint, Focus Changes ---

    def test_01_click_at_requires_explicit_target_hwnd(self):
        """click_at, right_click_at, move_to, and scroll must abort without target_hwnd."""
        with patch.object(actions_module.win32api, "SetCursorPos") as mock_cursor, \
             patch.object(actions_module.user32, "mouse_event") as mock_mouse:

            r1 = actions.click_at(200, 200)
            r2 = actions.click_at(200, 200, target_hwnd=0)
            r3 = actions.right_click_at(200, 200, target_hwnd=None)
            r4 = actions.move_to(200, 200, target_hwnd=0)
            r5 = actions.scroll(3, "down", target_hwnd=None)

            for r in (r1, r2, r3, r4, r5):
                self.assertFalse(r["success"])
                self.assertTrue(r.get("aborted"))
                self.assertIn("target_hwnd is required", r["error"])

            mock_cursor.assert_not_called()
            mock_mouse.assert_not_called()

    def test_02_click_at_rejects_stale_or_invalid_hwnd(self):
        """Stale/destroyed HWNDs must abort before cursor move or mouse_event."""
        with patch.object(win32gui, "IsWindow", return_value=False), \
             patch.object(actions_module.win32api, "SetCursorPos") as mock_cursor, \
             patch.object(actions_module.user32, "mouse_event") as mock_mouse:

            res = actions.click_at(200, 200, target_hwnd=999888)
            self.assertFalse(res["success"])
            self.assertTrue(res["aborted"])
            self.assertIn("stale or closed", res["error"])
            mock_cursor.assert_not_called()
            mock_mouse.assert_not_called()

    def test_03_click_at_rejects_protected_target_and_antigravity_cursor_target(self):
        """Protected targets (Antigravity/IDEs/Terminals) must be rejected both as target and under cursor."""
        with patch.object(actions_module.win32api, "SetCursorPos") as mock_cursor, \
             patch.object(actions_module.user32, "mouse_event") as mock_mouse:

            # 3a. target_hwnd itself is Antigravity (even when window title doesn't mention Antigravity, detected by exe)
            ag_hwnd = 196810
            with patch.object(win32gui, "IsWindow", return_value=True), \
                 patch.object(win32gui, "GetClassName", return_value="Chrome_WidgetWin_1"), \
                 patch.object(win32gui, "GetWindowText", return_value="Jerry 2.0 Development"), \
                 patch.object(win32gui, "GetAncestor", return_value=ag_hwnd), \
                 patch.object(win32process, "GetWindowThreadProcessId", return_value=(1, 13832)), \
                 patch("psutil.Process") as mock_proc:
                mock_proc.return_value.name.return_value = "Antigravity.exe"
                mock_proc.return_value.cmdline.return_value = ["Antigravity.exe"]

                self.assertTrue(is_forbidden_input_target(ag_hwnd))
                res = actions.click_at(300, 300, target_hwnd=ag_hwnd)
                self.assertFalse(res["success"])
                self.assertIn("protected application", res["error"])

            # 3b. target_hwnd is valid Notepad, foreground is Notepad, coords in Notepad rect,
            # BUT Antigravity pane overlaps at WindowFromPoint -> MUST ABORT!
            notepad_hwnd = 30001
            ag_child_hwnd = 196999

            def mock_proc_factory(pid):
                m = MagicMock()
                m.name.return_value = "Antigravity.exe" if pid == 13832 else "notepad.exe"
                m.cmdline.return_value = ["Antigravity.exe"] if pid == 13832 else ["notepad.exe"]
                return m

            def mock_pid(h):
                return (1, 13832) if h in (ag_hwnd, ag_child_hwnd) else (2, 4001)

            def mock_ancestor(h, flag=None):
                if h == ag_child_hwnd:
                    return ag_hwnd
                return h

            with patch.object(win32gui, "IsWindow", return_value=True), \
                 patch.object(win32gui, "GetClassName", side_effect=lambda h: "Chrome_WidgetWin_1" if h in (ag_hwnd, ag_child_hwnd) else "Notepad"), \
                 patch.object(win32gui, "GetWindowText", side_effect=lambda h: "Workspace" if h in (ag_hwnd, ag_child_hwnd) else "Untitled - Notepad"), \
                 patch.object(win32gui, "GetAncestor", side_effect=mock_ancestor), \
                 patch.object(win32process, "GetWindowThreadProcessId", side_effect=mock_pid), \
                 patch("psutil.Process", side_effect=mock_proc_factory), \
                 patch.object(actions_module.user32, "IsIconic", return_value=0), \
                 patch.object(actions_module.user32, "GetForegroundWindow", return_value=notepad_hwnd), \
                 patch.object(win32gui, "GetWindowRect", return_value=(100, 100, 700, 600)), \
                 patch.object(win32gui, "WindowFromPoint", return_value=ag_child_hwnd):

                res2 = actions.click_at(250, 250, target_hwnd=notepad_hwnd)
                self.assertFalse(res2["success"])
                self.assertTrue(res2["aborted"])
                self.assertIn("protected application", res2["error"])

            mock_cursor.assert_not_called()
            mock_mouse.assert_not_called()

    def test_04_click_at_rejects_wrong_window_and_out_of_bounds_coords(self):
        """Wrong-window clicks (outside rect OR unrelated WindowFromPoint) must abort."""
        notepad_hwnd = 30001
        other_hwnd = 50002

        with patch.object(win32gui, "IsWindow", return_value=True), \
             patch("core.actions.is_forbidden_input_target", return_value=False), \
             patch.object(actions_module.user32, "IsIconic", return_value=0), \
             patch.object(actions_module.user32, "GetForegroundWindow", return_value=notepad_hwnd), \
             patch.object(win32gui, "GetWindowRect", return_value=(100, 100, 500, 500)), \
             patch.object(win32gui, "GetAncestor", side_effect=lambda h, f=None: h), \
             patch.object(WindowsActions, "is_same_process", return_value=False), \
             patch.object(actions_module.win32api, "SetCursorPos") as mock_cursor, \
             patch.object(actions_module.user32, "mouse_event") as mock_mouse:

            # Outside bounds
            r_oob = actions.click_at(50, 50, target_hwnd=notepad_hwnd)
            self.assertFalse(r_oob["success"])
            self.assertIn("outside target HWND", r_oob["error"])

            # Inside bounds, wrong window on top at (250, 250)
            with patch.object(win32gui, "WindowFromPoint", return_value=other_hwnd):
                r_wrong = actions.click_at(250, 250, target_hwnd=notepad_hwnd)
                self.assertFalse(r_wrong["success"])
                self.assertIn("wrong window", r_wrong["error"])

            mock_cursor.assert_not_called()
            mock_mouse.assert_not_called()

    def test_05_click_at_aborts_on_focus_change_before_and_after_move(self):
        """If foreground focus changes before click OR between SetCursorPos and mouse_event, abort immediately."""
        notepad_hwnd = 30001
        antigravity_hwnd = 196810
        other_hwnd = 60006

        # 5a. Focus already shifted away from notepad_hwnd before move
        with patch.object(win32gui, "IsWindow", return_value=True), \
             patch("core.actions.is_forbidden_input_target", side_effect=lambda h: h == antigravity_hwnd), \
             patch.object(actions_module.user32, "IsIconic", return_value=0), \
             patch.object(actions_module.user32, "GetForegroundWindow", return_value=other_hwnd), \
             patch.object(WindowsActions, "is_same_process", return_value=False), \
             patch.object(win32gui, "GetAncestor", side_effect=lambda h, f=None: h), \
             patch.object(actions_module.win32api, "SetCursorPos") as mock_cursor, \
             patch.object(actions_module.user32, "mouse_event") as mock_mouse:

            r = actions.click_at(250, 250, target_hwnd=notepad_hwnd)
            self.assertFalse(r["success"])
            self.assertIn("foreground focus shifted", r["error"])
            mock_cursor.assert_not_called()
            mock_mouse.assert_not_called()

        # 5b. Focus is valid initially, cursor moves, then focus shifts to Antigravity before mouse_event!
        fg_calls = [notepad_hwnd, antigravity_hwnd]

        def mock_fg():
            return fg_calls.pop(0) if fg_calls else antigravity_hwnd

        with patch.object(win32gui, "IsWindow", return_value=True), \
             patch("core.actions.is_forbidden_input_target", side_effect=lambda h: h == antigravity_hwnd), \
             patch.object(actions_module.user32, "IsIconic", return_value=0), \
             patch.object(actions_module.user32, "GetForegroundWindow", side_effect=mock_fg), \
             patch.object(win32gui, "GetWindowRect", return_value=(100, 100, 500, 500)), \
             patch.object(win32gui, "WindowFromPoint", return_value=notepad_hwnd), \
             patch.object(win32gui, "GetAncestor", side_effect=lambda h, f=None: h), \
             patch.object(WindowsActions, "is_same_process", return_value=False), \
             patch.object(actions_module.win32api, "SetCursorPos") as mock_cursor, \
             patch.object(actions_module.user32, "mouse_event") as mock_mouse:

            r = actions.click_at(250, 250, target_hwnd=notepad_hwnd)
            self.assertFalse(r["success"])
            self.assertIn("protected application", r["error"])
            mock_cursor.assert_called_once_with((250, 250))
            mock_mouse.assert_not_called()

    def test_06_click_at_valid_relative_and_double_click_guard(self):
        """Relative coordinate translation and valid click succeed; second click aborts if cursor shifts."""
        notepad_hwnd = 30001
        fg_seq = [notepad_hwnd, notepad_hwnd, 77777]  # Shifts before second double-click!

        with patch.object(win32gui, "IsWindow", return_value=True), \
             patch("core.actions.is_forbidden_input_target", return_value=False), \
             patch.object(actions_module.user32, "IsIconic", return_value=0), \
             patch.object(win32gui, "ClientToScreen", return_value=(220, 240)), \
             patch.object(actions_module.user32, "GetForegroundWindow", side_effect=lambda: fg_seq.pop(0) if fg_seq else 77777), \
             patch.object(win32gui, "GetWindowRect", return_value=(100, 100, 600, 600)), \
             patch.object(win32gui, "WindowFromPoint", return_value=notepad_hwnd), \
             patch.object(win32gui, "GetAncestor", side_effect=lambda h, f=None: h), \
             patch.object(WindowsActions, "is_same_process", return_value=False), \
             patch.object(actions_module.win32api, "SetCursorPos") as mock_cursor, \
             patch.object(actions_module.user32, "mouse_event") as mock_mouse:

            # Relative single click succeeds once
            fg_seq_single = [notepad_hwnd, notepad_hwnd]
            with patch.object(actions_module.user32, "GetForegroundWindow", side_effect=lambda: fg_seq_single.pop(0)):
                r_ok = actions.click_at(120, 140, target_hwnd=notepad_hwnd, relative=True)
                self.assertTrue(r_ok["success"])
                self.assertEqual((r_ok["x"], r_ok["y"]), (220, 240))
                self.assertEqual(mock_mouse.call_count, 2)  # down + up

            mock_mouse.reset_mock()
            # Double click aborts before second click when focus shifts
            r_dc = actions.click_at(120, 140, double_click=True, target_hwnd=notepad_hwnd, relative=True)
            self.assertFalse(r_dc["success"])
            self.assertIn("Second click aborted", r_dc["error"])
            self.assertEqual(mock_mouse.call_count, 2)  # Only 1st down+up occurred, 2nd suppressed

    # --- 2. Indirect Fallbacks & Activation Recovery ---

    def test_07_activation_and_recovery_never_click_mouse(self):
        """activate_and_focus_window & recover_window_focus must reject protected targets and never dispatch blind mouse clicks."""
        notepad_hwnd = 30001
        ag_hwnd = 196810

        with patch.object(actions, "click_at") as mock_click_at, \
             patch.object(actions_module.user32, "mouse_event") as mock_mouse:

            # Protected handle rejected immediately
            with patch("core.actions.is_forbidden_input_target", return_value=True), \
                 patch.object(win32gui, "IsWindow", return_value=True):
                res_act = actions.activate_and_focus_window(ag_hwnd)
                self.assertFalse(res_act["success"])
                self.assertIn("protected application", res_act["error"])
                self.assertFalse(actions.recover_window_focus(ag_hwnd))

            # Non-protected target where SetForegroundWindow fails -> MUST NOT call click_at!
            with patch("core.actions.is_forbidden_input_target", return_value=False), \
                 patch.object(win32gui, "IsWindow", return_value=True), \
                 patch.object(actions_module.user32, "IsIconic", return_value=0), \
                 patch.object(win32gui, "ShowWindow"), \
                 patch.object(actions_module.user32, "BringWindowToTop"), \
                 patch.object(actions_module.user32, "SetForegroundWindow"), \
                 patch.object(actions_module.user32, "AttachThreadInput", return_value=0), \
                 patch.object(actions_module.user32, "GetForegroundWindow", return_value=99999), \
                 patch.object(auto, "ControlFromHandle", return_value=None):
                res_fail = actions.activate_and_focus_window(notepad_hwnd)
                self.assertFalse(res_fail["success"])
                self.assertFalse(actions.recover_window_focus(notepad_hwnd))

            mock_click_at.assert_not_called()
            mock_mouse.assert_not_called()

    # --- 3. UIA Search, Ownership, Stale Elements & Blind Fallback Elimination ---

    def test_08_find_element_eliminates_desktop_root_and_cross_app_leakage(self):
        """find_element must refuse window_hwnd=0 (no GetRootControl) and reject foreign/protected UIA controls."""
        with patch.object(auto, "GetRootControl") as mock_root_ctrl:
            self.assertIsNone(actions.find_element(window_hwnd=0, name_query="Customizations"))
            self.assertIsNone(actions.find_element(window_hwnd=None, name_query="Customizations"))
            mock_root_ctrl.assert_not_called()

        # Protected window rejected immediately
        with patch.object(win32gui, "IsWindow", return_value=True), \
             patch("core.actions.is_forbidden_input_target", return_value=True), \
             patch.object(auto, "ControlFromHandle") as mock_cfh:
            self.assertIsNone(actions.find_element(window_hwnd=196810, name_query="Customizations"))
            mock_cfh.assert_not_called()

        # Child element with foreign PID (e.g. Antigravity PID 13832) inside tree is ignored
        notepad_hwnd = 30001
        foreign_child = MagicMock()
        foreign_child.Name = "Customizations"
        foreign_child.ControlTypeName = "ButtonControl"
        foreign_child.NativeWindowHandle = 0
        foreign_child.ProcessId = 13832
        foreign_child.Exists.return_value = True
        foreign_child.GetChildren.return_value = []

        root_ctrl = MagicMock()
        root_ctrl.Exists.return_value = True
        root_ctrl.ProcessId = 4001
        root_ctrl.GetChildren.return_value = [foreign_child]

        with patch.object(win32gui, "IsWindow", return_value=True), \
             patch("core.actions.is_forbidden_input_target", return_value=False), \
             patch("core.actions._is_pid_forbidden", side_effect=lambda p: p == 13832), \
             patch.object(win32gui, "GetAncestor", return_value=notepad_hwnd), \
             patch.object(auto, "ControlFromHandle", return_value=root_ctrl):

            found = actions.find_element(window_hwnd=notepad_hwnd, name_query="Customizations")
            self.assertIsNone(found, "Foreign/protected UIA child element must never be returned")

    def test_09_uia_ownership_and_no_blind_retry_on_pattern_failure(self):
        """
        invoke_element_by_name and toggle_and_verify_control must reject stale/wrong-PID elements
        and must NOT fall through to coordinate clicks when Toggle/Invoke fails.
        """
        notepad_hwnd = 30001

        # 9a. Stale element (Exists returns False)
        stale_ctrl = MagicMock()
        stale_ctrl.Exists.return_value = False
        with patch.object(win32gui, "IsWindow", return_value=True), \
             patch("core.actions.is_forbidden_input_target", return_value=False):
            own = actions.verify_uia_element_ownership(stale_ctrl, notepad_hwnd)
            self.assertFalse(own["valid"])
            self.assertIn("stale UIA element", own["error"])

        # 9b. Wrong process ID (e.g. Calc PID 5005 instead of Notepad PID 4001)
        wrong_pid_ctrl = MagicMock()
        wrong_pid_ctrl.Exists.return_value = True
        wrong_pid_ctrl.NativeWindowHandle = 0
        wrong_pid_ctrl.ProcessId = 5005

        with patch.object(win32gui, "IsWindow", return_value=True), \
             patch("core.actions.is_forbidden_input_target", return_value=False), \
             patch("core.actions._is_pid_forbidden", return_value=False), \
             patch.object(win32process, "GetWindowThreadProcessId", return_value=(1, 4001)), \
             patch.object(WindowsActions, "_get_process_name", side_effect=lambda p: "notepad.exe" if p == 4001 else "calc.exe"):
            own2 = actions.verify_uia_element_ownership(wrong_pid_ctrl, notepad_hwnd)
            self.assertFalse(own2["valid"])
            self.assertIn("does not match target HWND", own2["error"])

        # 9c. Supported InvokePattern raises exception -> MUST abort without falling back to click_at!
        failing_ctrl = MagicMock()
        failing_ctrl.Exists.return_value = True
        failing_ctrl.NativeWindowHandle = notepad_hwnd
        failing_ctrl.ProcessId = 4001
        failing_ctrl.IsEnabled = True
        failing_ctrl.GetTogglePattern.return_value = None
        inv_pat = MagicMock()
        inv_pat.Invoke.side_effect = RuntimeError("COM Invoke error")
        failing_ctrl.GetInvokePattern.return_value = inv_pat
        failing_ctrl.BoundingRectangle = _FakeRect(150, 150, 250, 190)

        with patch.object(win32gui, "IsWindow", return_value=True), \
             patch("core.actions.is_forbidden_input_target", return_value=False), \
             patch("core.actions._is_pid_forbidden", return_value=False), \
             patch.object(win32process, "GetWindowThreadProcessId", return_value=(1, 4001)), \
             patch.object(win32gui, "GetAncestor", return_value=notepad_hwnd), \
             patch.object(actions_module.user32, "GetForegroundWindow", return_value=notepad_hwnd), \
             patch.object(WindowsActions, "find_element", return_value=failing_ctrl), \
             patch.object(actions, "click_at") as mock_click:

            res_inv = actions.invoke_element_by_name(notepad_hwnd, "Save")
            self.assertFalse(res_inv["success"])
            self.assertTrue(res_inv["aborted"])
            self.assertIn("Invoke() failed", res_inv["error"])
            mock_click.assert_not_called()

            # Also toggle_and_verify_control without target_hwnd must abort!
            res_tog = actions.toggle_and_verify_control(failing_ctrl, "off", target_hwnd=None)
            self.assertFalse(res_tog["success"])
            self.assertTrue(res_tog["aborted"])
            mock_click.assert_not_called()

    # --- 4. Tool Layer & Perception Foreground Confusion Prevention ---

    def test_10_tools_and_perception_never_default_to_antigravity_foreground(self):
        """
        click_element_or_coords and inspect_window_elements must NEVER fall back
        to perception.get_foreground_window() when no explicit target exists.
        """
        tool_dispatcher.reset_session_state()
        ag_hwnd = 196810

        with patch.object(perception, "get_foreground_window", return_value=ag_hwnd) as mock_fg, \
             patch.object(win32gui, "IsWindow", return_value=True), \
             patch("core.actions.is_forbidden_input_target", return_value=True), \
             patch.object(actions, "click_at") as mock_click, \
             patch.object(actions, "invoke_element_by_name") as mock_invoke, \
             tool_dispatcher.test_bypass_scope():

            # No active target set -> must abort immediately without touching Antigravity!
            res1 = tool_dispatcher.execute("click_element_or_coords", {"element_name": "Customizations"}, bypass_authorization=True)
            self.assertFalse(res1["success"])
            self.assertTrue(res1["aborted"])
            self.assertIn("explicit target_hwnd is required", res1["error"])

            res2 = tool_dispatcher.execute("click_element_or_coords", {"x": 200, "y": 200}, bypass_authorization=True)
            self.assertFalse(res2["success"])
            self.assertTrue(res2["aborted"])

            res3 = tool_dispatcher.execute("inspect_window_elements", {"hwnd": 0}, bypass_authorization=True)
            self.assertIn("error", res3)
            self.assertIn("foreground fallback is disabled", res3["error"])

            mock_click.assert_not_called()
            mock_invoke.assert_not_called()
            mock_fg.assert_not_called()

        # Element failure with x,y also passed must NEVER silently fall through to coordinate click!
        notepad_hwnd = 30001
        tool_dispatcher.set_active_target(notepad_hwnd, "notepad", 4001)
        with patch.object(win32gui, "IsWindow", return_value=True), \
             patch("core.actions.is_forbidden_input_target", return_value=False), \
             patch.object(actions_module.user32, "IsIconic", return_value=0), \
             patch.object(actions, "invoke_element_by_name", return_value={"success": False, "aborted": True, "error": "Not found"}), \
             patch.object(actions, "click_at") as mock_coord_click:

            res_no_fallthrough = tool_dispatcher.execute("click_element_or_coords", {
                "element_name": "Customizations",
                "x": 300,
                "y": 300
            },
    bypass_authorization=True
)
            self.assertFalse(res_no_fallthrough["success"])
            mock_coord_click.assert_not_called()

    def test_11_manage_window_and_system_settings_respect_safety_boundaries(self):
        """
        manage_window must reject protected applications; control_system_setting
        for Bluetooth/Wi-Fi must target explicit Windows Settings HWND without GetRootControl().
        """
        ag_hwnd = 196810
        with patch.object(win32gui, "IsWindow", return_value=True), \
             patch("core.actions.is_forbidden_input_target", return_value=True), \
             patch.object(actions, "close_window") as mock_close, \
             tool_dispatcher.test_bypass_scope():
            res_mw = tool_dispatcher.execute("manage_window", {"action": "close", "hwnd": ag_hwnd}, bypass_authorization=True)
            self.assertFalse(res_mw["success"])
            self.assertIn("protected application", res_mw["error"])
            mock_close.assert_not_called()

        # Bluetooth via explicit Windows Settings HWND (no GetRootControl scan!)
        settings_hwnd = 394462
        bt_ctrl = MagicMock()
        bt_ctrl.Name = "Bluetooth"
        bt_ctrl.Exists.return_value = True
        bt_ctrl.NativeWindowHandle = settings_hwnd
        bt_ctrl.ProcessId = 14312

        with patch("core.shell.shell.launch_app", return_value={"success": True}), \
             patch("time.sleep", return_value=None), \
             patch.object(perception, "list_visible_windows", return_value=[
                 {"hwnd": ag_hwnd, "title": "Workspace", "process_name": "Antigravity.exe", "class_name": "Chrome_WidgetWin_1"},
                 {"hwnd": settings_hwnd, "title": "Settings", "process_name": "ApplicationFrameHost.exe", "class_name": "ApplicationFrameWindow"},
             ]), \
             patch("core.actions.is_forbidden_input_target", side_effect=lambda h: h == ag_hwnd), \
             patch.object(actions, "activate_and_focus_window", return_value={"success": True}), \
             patch.object(actions, "find_element", return_value=bt_ctrl) as mock_find, \
             patch.object(actions, "toggle_and_verify_control", return_value={"success": True, "verified": True, "state": "off"}) as mock_tog, \
             patch.object(actions, "close_window", return_value=True) as mock_close_win, \
             patch.object(auto, "GetRootControl") as mock_desktop_root, \
             tool_dispatcher.test_bypass_scope():

            res_bt = tool_dispatcher.execute("control_system_setting", {"setting": "bluetooth", "action": "off"}, bypass_authorization=True)
            self.assertTrue(res_bt["success"])
            mock_find.assert_called()
            # Must pass explicit settings_hwnd, never 0!
            self.assertEqual(mock_find.call_args.kwargs["window_hwnd"], settings_hwnd)
            self.assertEqual(mock_tog.call_args.kwargs["target_hwnd"], settings_hwnd)
            mock_close_win.assert_called_once_with(settings_hwnd)
            mock_desktop_root.assert_not_called()

    # --- 5. Intent Classifier & Orchestration No-Retry Guards ---

    def test_12_intent_classifier_gates_click_calls_and_agent_blocks_repeated_failed_clicks(self):
        """
        SemanticIntentClassifier rejects unrequested Customizations/protected clicks while
        allowing requested clicks; JerryAgent disables blind retries of failing clicks.
        """
        # Protected/unrequested click rejected
        ok1, r1 = is_tool_call_aligned("click_element_or_coords", {"element_name": "Customizations"}, "Open Calculator and click 5")
        self.assertFalse(ok1)
        self.assertIn("Customizations", r1)

        ok2, _ = is_tool_call_aligned("click_element_or_coords", {"x": 100, "y": 100}, "Create a folder on Desktop")
        self.assertFalse(ok2)

        # Requested UI click allowed
        ok3, r3 = is_tool_call_aligned("click_element_or_coords", {"element_name": "5"}, "Open Calculator and click 5")
        self.assertTrue(ok3, r3)

        # Agent orchestration must stop repeated failed/aborted mouse clicks without retrying
        orig_prov = config.get("provider", "groq")
        try:
            config.set("provider", "groq")
            if not config.get_api_key("groq"):
                config.set_api_key("groq", "gsk_testdummykey12345678901234567890")
            sess = memory.create_session("Mouse Retry Guard Test")
            click_resp = MagicMock()
            click_resp.status_code = 200
            click_resp.json.return_value = {
                "choices": [{
                    "message": {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [{
                            "id": "c_click_1",
                            "type": "function",
                            "function": {
                                "name": "click_element_or_coords",
                                "arguments": json.dumps({"element_name": "Save", "hwnd": 30001})
                            }
                        }]
                    }
                }]
            }

            exec_calls = [0]

            def fake_exec(name, args):
                exec_calls[0] += 1
                return {"success": False, "aborted": True, "verified": False, "error": "Wrong window under cursor"}

            from core.outcome_reasoner import OutcomePlan, Subgoal
            click_plan = OutcomePlan(
                raw_prompt="Open Notepad and click Save",
                user_intent="Open Notepad and click Save button",
                desired_end_state="Notepad open and Save clicked cleanly",
                required_subgoals=[
                    Subgoal(id="click_save", title="Click Save", description="Click Save", role="execute", candidate_tools=["click_element_or_coords"]),
                ],
                available_tools=["launch_application", "click_element_or_coords"],
            )
            from core.plan_scope_authorizer import PlanScopeAuthorizer
            with patch("httpx.Client.post", return_value=click_resp), \
                 patch.object(PlanScopeAuthorizer, "_resolve_window_info", return_value={"hwnd": 30001, "title": "Untitled - Notepad", "process_name": "notepad.exe", "pid": 4001}), \
                 patch.object(tool_dispatcher, "execute", side_effect=fake_exec):
                events = list(agent.run_turn(sess, "Open Notepad and click Save", outcome_plan=click_plan))

            # First failing click executes once; second identical attempt is blocked before execute and halts loop!
            self.assertEqual(exec_calls[0], 1, "Failed mouse click must NEVER be retried via tool_dispatcher")
            errs = [e for e in events if e.get("type") == "error"]
            self.assertEqual(len(errs), 1)
            self.assertIn("halted", errs[0]["message"].lower())
        finally:
            config.set("provider", orig_prov)

    def test_13_manage_window_never_guesses_target_window(self):
        """
        manage_window must require explicit hwnd, title_query, or tracked session target.
        It must NEVER fall back to foreground window or top visible window.
        """
        tool_dispatcher.reset_session_state()

        with patch.object(perception, "get_foreground_window", return_value=55555) as mock_fg, \
             patch.object(perception, "list_visible_windows", return_value=[
                 {"hwnd": 66666, "title": "Untitled - Notepad", "process_name": "notepad.exe", "class_name": "Notepad", "rect": {"width": 800, "height": 600}},
             ]) as mock_list, \
             patch("core.actions.is_forbidden_input_target", return_value=False), \
             patch.object(actions, "minimize_window") as mock_min, \
             patch.object(actions, "close_window") as mock_close, \
             tool_dispatcher.test_bypass_scope():

            res_min = tool_dispatcher.execute("manage_window", {"action": "minimize"}, bypass_authorization=True)
            self.assertFalse(res_min["success"])
            self.assertTrue(res_min["aborted"])
            self.assertFalse(res_min["verified"])
            self.assertIn("fallback", res_min["error"].lower())

            res_close = tool_dispatcher.execute("manage_window", {"action": "close", "hwnd": None}, bypass_authorization=True)
            self.assertFalse(res_close["success"])
            self.assertTrue(res_close["aborted"])

            # Invalid explicit HWND 0 must fail directly without falling back to tracked target
            tool_dispatcher.set_active_target(66666, "notepad", 4001)
            res_zero = tool_dispatcher.execute("manage_window", {"action": "minimize", "hwnd": 0}, bypass_authorization=True)
            self.assertFalse(res_zero["success"])
            self.assertTrue(res_zero["aborted"])

            mock_fg.assert_not_called()
            mock_list.assert_not_called()
            mock_min.assert_not_called()
            mock_close.assert_not_called()

        # title_query matching ONLY a protected window must reject without guessing another window
        with patch.object(perception, "list_visible_windows", return_value=[
                 {"hwnd": 196810, "title": "Jerry v-- 2.0 - Antigravity", "process_name": "Antigravity.exe", "class_name": "Chrome_WidgetWin_1"},
                 {"hwnd": 66666, "title": "Untitled - Notepad", "process_name": "notepad.exe", "class_name": "Notepad"},
             ]), \
             patch("core.actions.is_forbidden_input_target", side_effect=lambda h: int(h) == 196810), \
             patch.object(actions, "close_window") as mock_close2, \
             tool_dispatcher.test_bypass_scope():

            res_prot = tool_dispatcher.execute("manage_window", {"action": "close", "title_query": "Antigravity"}, bypass_authorization=True)
            self.assertFalse(res_prot["success"])
            self.assertTrue(res_prot["aborted"])
            self.assertIn("protected", res_prot["error"].lower())
            mock_close2.assert_not_called()

            res_missing = tool_dispatcher.execute("manage_window", {"action": "minimize", "title_query": "DoesNotExist123"}, bypass_authorization=True)
            self.assertFalse(res_missing["success"])
            self.assertTrue(res_missing["aborted"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
