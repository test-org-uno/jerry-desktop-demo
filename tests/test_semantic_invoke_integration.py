import sys
import unittest
from unittest.mock import MagicMock, patch

# Mock win32 dependencies
sys.modules['win32gui'] = MagicMock()
sys.modules['win32clipboard'] = MagicMock()
sys.modules['win32process'] = MagicMock()

from core.actions import actions, WindowsActions


class TestSemanticInvokeIntegration(unittest.TestCase):
    """
    Integration test for the full path: find_element -> invoke_element_by_name -> _invoke_uia_control
    Verifies that semantic selection correctly passes the selected element into the guarded invocation path.
    """

    def setUp(self):
        self.cap_patcher = patch.object(WindowsActions, "_require_action_capability", return_value=None)
        self.cap_patcher.start()
        # Set current thread name to _InteractiveDesktopWorker so find_element runs directly without re-dispatching
        import threading
        self.orig_thread_name = threading.current_thread().name
        threading.current_thread().name = "_InteractiveDesktopWorker"

    def tearDown(self):
        import threading
        threading.current_thread().name = self.orig_thread_name
        self.cap_patcher.stop()

    def _create_mock_ctrl(self, name, ctype="ButtonControl", auto_id="", enabled=True, has_invoke=True):
        m = MagicMock()
        m.Name = name
        m.ControlTypeName = ctype
        m.AutomationId = auto_id
        m.IsEnabled = enabled
        m.NativeWindowHandle = 123
        m.ProcessId = 4001
        # Crucial: Prevent infinite recursion in search_recursive
        m.GetChildren.return_value = []

        if has_invoke:
            mock_inv = MagicMock()
            m.GetInvokePattern.return_value = mock_inv
        else:
            m.GetInvokePattern.return_value = None
        m.GetTogglePattern.return_value = None
        return m

    def test_find_element_then_invoke_via_invoke_element_by_name(self):
        """
        Full integration: find_element discovers a unique semantic match,
        invoke_element_by_name uses it, and _invoke_uia_control executes InvokePattern.
        """
        mock_root = MagicMock()
        mock_root.Exists.return_value = True
        mock_child = self._create_mock_ctrl("Submit", auto_id="submitBtn", has_invoke=True)
        mock_root.GetChildren.return_value = [mock_child]

        with patch("core.actions.auto.ControlFromHandle", return_value=mock_root), \
             patch.object(WindowsActions, "verify_uia_element_ownership", return_value={"valid": True, "hwnd": 123}), \
             patch.object(WindowsActions, "_validate_foreground_ownership", return_value={"valid": True}):

            # This exercises: find_element -> _invoke_uia_control
            res = actions.invoke_element_by_name(window_hwnd=123, name="Submit")

            self.assertTrue(res.get("success"), f"Expected success, got: {res}")
            self.assertEqual(res.get("method"), "uia_invoke")
            mock_child.GetInvokePattern.assert_called_once()
            mock_child.GetInvokePattern.return_value.Invoke.assert_called_once()

    def test_find_element_then_invoke_toggle_pattern(self):
        """
        Full integration: find_element discovers a toggle control,
        and _invoke_uia_control executes TogglePattern.
        """
        mock_root = MagicMock()
        mock_root.Exists.return_value = True
        mock_child = self._create_mock_ctrl("DarkMode", auto_id="darkToggle", has_invoke=False)
        # Add toggle pattern
        mock_tog = MagicMock()
        mock_child.GetTogglePattern.return_value = mock_tog
        mock_child.GetInvokePattern.return_value = None
        mock_root.GetChildren.return_value = [mock_child]

        with patch("core.actions.auto.ControlFromHandle", return_value=mock_root), \
             patch.object(WindowsActions, "verify_uia_element_ownership", return_value={"valid": True, "hwnd": 123}), \
             patch.object(WindowsActions, "_validate_foreground_ownership", return_value={"valid": True}):

            res = actions.invoke_element_by_name(window_hwnd=123, name="DarkMode")

            self.assertTrue(res.get("success"), f"Expected success, got: {res}")
            self.assertEqual(res.get("method"), "uia_toggle")
            mock_tog.Toggle.assert_called_once()

    def test_find_element_rejects_disabled_before_invocation(self):
        """
        Semantic selection rejects disabled elements during selection (is_enabled=True passed).
        """
        mock_root = MagicMock()
        mock_root.Exists.return_value = True
        mock_child = self._create_mock_ctrl("Submit", enabled=False)
        mock_root.GetChildren.return_value = [mock_child]

        with patch("core.actions.auto.ControlFromHandle", return_value=mock_root), \
             patch.object(WindowsActions, "verify_uia_element_ownership", return_value={"valid": True, "hwnd": 123}), \
             patch.object(WindowsActions, "_validate_foreground_ownership", return_value={"valid": True}):
            res = actions.invoke_element_by_name(window_hwnd=123, name="Submit")

            # find_element with is_enabled=True rejects disabled elements at selection time
            self.assertFalse(res.get("success"))
            self.assertTrue(res.get("aborted"))
            self.assertIn("not found", res.get("error", "").lower())

    def test_find_element_rejects_wrong_window(self):
        """
        Semantic selection rejects elements outside the verified window tree.
        """
        with patch("core.actions.win32gui.IsWindow", return_value=True), \
             patch("core.actions.is_forbidden_input_target", return_value=True):
            res = actions.invoke_element_by_name(window_hwnd=123, name="Submit")

            self.assertFalse(res.get("success"))
            self.assertTrue(res.get("aborted"))
            self.assertIn("protected application", res.get("error", "").lower())

    def test_find_element_stale_element_rejected_before_invocation(self):
        """
        Stale elements failing ownership verification are rejected before invocation.
        """
        mock_root = MagicMock()
        mock_root.Exists.return_value = True
        mock_child = self._create_mock_ctrl("Submit")
        mock_root.GetChildren.return_value = [mock_child]

        with patch("core.actions.auto.ControlFromHandle", return_value=mock_root), \
             patch.object(WindowsActions, "verify_uia_element_ownership", return_value={"valid": False, "error": "Stale"}):

            res = actions.invoke_element_by_name(window_hwnd=123, name="Submit")

            self.assertFalse(res.get("success"))
            self.assertTrue(res.get("aborted"))
            self.assertIn("not found", res.get("error", "").lower())

    def test_ambiguous_semantic_match_rejected(self):
        """
        Multiple semantic matches are rejected rather than guessing.
        """
        mock_root = MagicMock()
        mock_root.Exists.return_value = True
        mock_child1 = self._create_mock_ctrl("Submit", auto_id="btn1")
        mock_child2 = self._create_mock_ctrl("Submit", auto_id="btn2")
        mock_root.GetChildren.return_value = [mock_child1, mock_child2]

        with patch("core.actions.auto.ControlFromHandle", return_value=mock_root), \
             patch.object(WindowsActions, "verify_uia_element_ownership", return_value={"valid": True, "hwnd": 123}), \
             patch.object(WindowsActions, "_validate_foreground_ownership", return_value={"valid": True}):

            # No automation_id provided -> ambiguous
            res = actions.invoke_element_by_name(window_hwnd=123, name="Submit")

            self.assertFalse(res.get("success"))
            self.assertTrue(res.get("aborted"))
            self.assertIn("not found", res.get("error", "").lower())

    def test_disambiguation_by_automation_id_then_invoke(self):
        """
        Duplicate names disambiguated by automation_id, then successfully invoked.
        """
        mock_root = MagicMock()
        mock_root.Exists.return_value = True
        mock_child1 = self._create_mock_ctrl("Submit", auto_id="btn1")
        mock_child2 = self._create_mock_ctrl("Submit", auto_id="btn2", has_invoke=True)
        mock_root.GetChildren.return_value = [mock_child1, mock_child2]

        with patch("core.actions.auto.ControlFromHandle", return_value=mock_root), \
             patch.object(WindowsActions, "verify_uia_element_ownership", return_value={"valid": True, "hwnd": 123}), \
             patch.object(WindowsActions, "_validate_foreground_ownership", return_value={"valid": True}):

            # Provide automation_id to disambiguate
            res = actions.invoke_element_by_name(window_hwnd=123, name="Submit", automation_id="btn2")

            self.assertTrue(res.get("success"), f"Expected success, got: {res}")
            self.assertEqual(res.get("method"), "uia_invoke")
            mock_child2.GetInvokePattern.assert_called_once()
            mock_child2.GetInvokePattern.return_value.Invoke.assert_called_once()

    def test_ambiguous_match_without_automation_id_rejected(self):
        """
        Duplicate names without automation_id are rejected (ambiguous).
        """
        mock_root = MagicMock()
        mock_root.Exists.return_value = True
        mock_child1 = self._create_mock_ctrl("Submit", auto_id="btn1")
        mock_child2 = self._create_mock_ctrl("Submit", auto_id="btn2")
        mock_root.GetChildren.return_value = [mock_child1, mock_child2]

        with patch("core.actions.auto.ControlFromHandle", return_value=mock_root), \
             patch.object(WindowsActions, "verify_uia_element_ownership", return_value={"valid": True, "hwnd": 123}), \
             patch.object(WindowsActions, "_validate_foreground_ownership", return_value={"valid": True}):

            # No automation_id provided -> ambiguous
            res = actions.invoke_element_by_name(window_hwnd=123, name="Submit")

            self.assertFalse(res.get("success"))
            self.assertTrue(res.get("aborted"))
            self.assertIn("not found", res.get("error", "").lower())

    def test_is_enabled_false_rejected_at_selection(self):
        """
        Explicit is_enabled=True in invoke_element_by_name rejects disabled elements at selection.
        """
        mock_root = MagicMock()
        mock_root.Exists.return_value = True
        mock_child = self._create_mock_ctrl("Submit", enabled=False)
        mock_root.GetChildren.return_value = [mock_child]

        with patch("core.actions.auto.ControlFromHandle", return_value=mock_root), \
             patch.object(WindowsActions, "verify_uia_element_ownership", return_value={"valid": True, "hwnd": 123}), \
             patch.object(WindowsActions, "_validate_foreground_ownership", return_value={"valid": True}):

            res = actions.invoke_element_by_name(window_hwnd=123, name="Submit")

            self.assertFalse(res.get("success"))
            self.assertTrue(res.get("aborted"))
            self.assertIn("not found", res.get("error", "").lower())

    def test_backward_compatibility_no_automation_id(self):
        """
        Existing callers without automation_id continue to work for unique elements.
        """
        mock_root = MagicMock()
        mock_root.Exists.return_value = True
        mock_child = self._create_mock_ctrl("Submit", auto_id="submitBtn", has_invoke=True)
        mock_root.GetChildren.return_value = [mock_child]

        with patch("core.actions.auto.ControlFromHandle", return_value=mock_root), \
             patch.object(WindowsActions, "verify_uia_element_ownership", return_value={"valid": True, "hwnd": 123}), \
             patch.object(WindowsActions, "_validate_foreground_ownership", return_value={"valid": True}):

            # Old signature without automation_id
            res = actions.invoke_element_by_name(window_hwnd=123, name="Submit", control_type=None)

            self.assertTrue(res.get("success"), f"Expected success, got: {res}")
            self.assertEqual(res.get("method"), "uia_invoke")

    def test_invocation_exception_handled_safely(self):
        """
        UIA invocation exceptions are caught and reported safely through the full path.
        """
        mock_root = MagicMock()
        mock_root.Exists.return_value = True
        mock_child = self._create_mock_ctrl("Submit", has_invoke=True)
        mock_child.GetInvokePattern.return_value.Invoke.side_effect = Exception("UIA COM Error")
        mock_root.GetChildren.return_value = [mock_child]

        with patch("core.actions.auto.ControlFromHandle", return_value=mock_root), \
             patch.object(WindowsActions, "verify_uia_element_ownership", return_value={"valid": True, "hwnd": 123}), \
             patch.object(WindowsActions, "_validate_foreground_ownership", return_value={"valid": True}):

            res = actions.invoke_element_by_name(window_hwnd=123, name="Submit")

            self.assertFalse(res.get("success"))
            self.assertTrue(res.get("aborted"))
            self.assertIn("Invoke() failed", res.get("error", ""))


if __name__ == "__main__":
    unittest.main()