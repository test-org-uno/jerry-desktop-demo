import sys
import unittest
from unittest.mock import MagicMock, patch

# Mock win32 dependencies
sys.modules['win32gui'] = MagicMock()
sys.modules['win32clipboard'] = MagicMock()
sys.modules['win32process'] = MagicMock()

from core.actions import actions, WindowsActions

class TestSemanticElementSelection(unittest.TestCase):
    """
    Unit test suite for semantic element selection criteria:
    - Unique match
    - Duplicate names with distinct automation IDs or properties
    - Ambiguous selection rejection
    - Disabled elements rejection
    - Wrong-window element rejection
    - Stale element rejection
    - Successful selection followed by guarded invocation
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

    def _create_mock_ctrl(self, name, ctype="ButtonControl", auto_id="", enabled=True):
        m = MagicMock()
        m.Name = name
        m.ControlTypeName = ctype
        m.AutomationId = auto_id
        m.IsEnabled = enabled
        m.NativeWindowHandle = 123  # Ensure ownership verification passes
        # Crucial: Prevent infinite recursion in search_recursive
        m.GetChildren.return_value = []
        return m

    def test_unique_semantic_match(self):
        """1. Unique semantic match succeeds when criteria match exactly."""
        mock_root = MagicMock()
        mock_root.Exists.return_value = True
        mock_child = self._create_mock_ctrl("Submit", auto_id="submitBtn")
        mock_root.GetChildren.return_value = [mock_child]

        with patch("core.actions.auto.ControlFromHandle", return_value=mock_root), \
             patch.object(WindowsActions, "verify_uia_element_ownership", return_value={"valid": True, "hwnd": 123}):

            res = actions.find_element(window_hwnd=123, name_query="Submit", automation_id="submitBtn")
            self.assertEqual(res, mock_child)

    def test_ambiguous_selection_rejected(self):
        """2. Ambiguous selection (multiple matches) is rejected with None."""
        mock_root = MagicMock()
        mock_root.Exists.return_value = True
        mock_child1 = self._create_mock_ctrl("Submit")
        mock_child2 = self._create_mock_ctrl("Submit")
        mock_root.GetChildren.return_value = [mock_child1, mock_child2]

        with patch("core.actions.auto.ControlFromHandle", return_value=mock_root), \
             patch.object(WindowsActions, "verify_uia_element_ownership", return_value={"valid": True, "hwnd": 123}):

            res = actions.find_element(window_hwnd=123, name_query="Submit")
            self.assertIsNone(res)

    def test_duplicate_names_disambiguated_by_auto_id(self):
        """3. Duplicate names are disambiguated by AutomationId."""
        mock_root = MagicMock()
        mock_root.Exists.return_value = True
        mock_child1 = self._create_mock_ctrl("Submit", auto_id="btn1")
        mock_child2 = self._create_mock_ctrl("Submit", auto_id="btn2")
        mock_root.GetChildren.return_value = [mock_child1, mock_child2]

        with patch("core.actions.auto.ControlFromHandle", return_value=mock_root), \
             patch.object(WindowsActions, "verify_uia_element_ownership", return_value={"valid": True, "hwnd": 123}):

            res = actions.find_element(window_hwnd=123, name_query="Submit", automation_id="btn2")
            self.assertEqual(res, mock_child2)

    def test_disabled_element_rejected(self):
        """4. Disabled elements are rejected by semantic selection."""
        mock_root = MagicMock()
        mock_root.Exists.return_value = True
        mock_child = self._create_mock_ctrl("Submit", enabled=False)
        mock_root.GetChildren.return_value = [mock_child]

        with patch("core.actions.auto.ControlFromHandle", return_value=mock_root):
            res = actions.find_element(window_hwnd=123, name_query="Submit", is_enabled=True)
            self.assertIsNone(res)

    def test_wrong_window_element_rejected(self):
        """5. Elements outside the verified window tree or forbidden are rejected."""
        with patch("core.actions.win32gui.IsWindow", return_value=True), \
             patch("core.actions.is_forbidden_input_target", return_value=True):
            res = actions.find_element(window_hwnd=123, name_query="Submit")
            self.assertIsNone(res)

    def test_stale_element_rejected(self):
        """6. Stale elements failing ownership verification are rejected."""
        mock_root = MagicMock()
        mock_child = self._create_mock_ctrl("Submit")
        mock_root.GetChildren.return_value = [mock_child]

        with patch("core.actions.auto.ControlFromHandle", return_value=mock_root), \
             patch.object(WindowsActions, "verify_uia_element_ownership", return_value={"valid": False, "error": "Stale"}):

            res = actions.find_element(window_hwnd=123, name_query="Submit")
            self.assertIsNone(res)

    def test_successful_selection_and_guarded_invocation(self):
        """7. Successful semantic selection followed by guarded invocation."""
        mock_ctrl = self._create_mock_ctrl("Submit")
        mock_inv = MagicMock()
        mock_ctrl.GetInvokePattern.return_value = mock_inv
        mock_ctrl.GetTogglePattern.return_value = None

        with patch.object(WindowsActions, "verify_uia_element_ownership", return_value={"valid": True, "hwnd": 123}), \
             patch.object(WindowsActions, "_validate_foreground_ownership", return_value={"valid": True}):

            res = actions._invoke_uia_control(mock_ctrl, 123, action_desc="Submit Action")
            self.assertTrue(res.get("success"))
            self.assertEqual(res.get("method"), "uia_invoke")
            mock_inv.Invoke.assert_called_once()

if __name__ == "__main__":
    unittest.main()
