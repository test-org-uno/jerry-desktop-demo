import sys
import unittest
from unittest.mock import MagicMock, patch

# Mock win32 dependencies since they might not be present in headless unit test runners
sys.modules['win32gui'] = MagicMock()
sys.modules['win32clipboard'] = MagicMock()
sys.modules['win32process'] = MagicMock()

from core.actions import actions, WindowsActions
from core.tools import tool_dispatcher

class TestUIAInvokePatternComprehensive(unittest.TestCase):
    """
    Comprehensive mocked test suite for UIA InvokePattern and TogglePattern execution,
    ownership validation, authorization checks, and coordinate fallbacks.
    """

    def setUp(self):
        self.cap_patcher = patch.object(WindowsActions, "_require_action_capability", return_value=None)
        self.cap_patcher.start()

    def tearDown(self):
        self.cap_patcher.stop()

    def test_supported_invoke_pattern_success(self):
        """1. Supported InvokePattern successfully invokes an eligible control."""
        mock_ctrl = MagicMock()
        mock_inv = MagicMock()
        mock_ctrl.GetInvokePattern.return_value = mock_inv
        mock_ctrl.GetTogglePattern.return_value = None
        mock_ctrl.IsEnabled = True

        with patch.object(WindowsActions, "verify_uia_element_ownership", return_value={"valid": True, "hwnd": 123}), \
             patch.object(WindowsActions, "_validate_foreground_ownership", return_value={"valid": True}):

            res = actions._invoke_uia_control(mock_ctrl, 123, action_desc="Test Invoke")
            self.assertTrue(res.get("success"))
            self.assertEqual(res.get("method"), "uia_invoke")
            mock_inv.Invoke.assert_called_once()

    def test_unsupported_invoke_pattern_fallback(self):
        """2. Unsupported InvokePattern falls back safely to guarded coordinate click."""
        mock_ctrl = MagicMock()
        mock_ctrl.GetInvokePattern.return_value = None
        mock_ctrl.GetTogglePattern.return_value = None
        mock_ctrl.IsEnabled = True

        mock_rect = MagicMock()
        mock_rect.left = 10
        mock_rect.top = 20
        mock_rect.width.return_value = 100
        mock_rect.height.return_value = 50
        type(mock_ctrl).BoundingRectangle = property(lambda self: mock_rect)

        with patch.object(WindowsActions, "verify_uia_element_ownership", return_value={"valid": True, "hwnd": 123}), \
             patch.object(WindowsActions, "_validate_foreground_ownership", return_value={"valid": True}), \
             patch.object(WindowsActions, "click_at", return_value={"success": True, "x": 60, "y": 45, "method": "verified_mouse_click"}) as mock_click:

            res = actions._invoke_uia_control(mock_ctrl, 123, action_desc="Test Fallback")
            self.assertTrue(res.get("success"), f"Fallback failed: {res.get('error')}")
            self.assertEqual(res.get("method"), "verified_mouse_click")
            mock_click.assert_called_once_with(60, 45, target_hwnd=123)

    def test_disabled_controls_rejected(self):
        """3. Disabled controls are rejected and aborted."""
        mock_ctrl = MagicMock()
        mock_ctrl.IsEnabled = False

        with patch.object(WindowsActions, "verify_uia_element_ownership", return_value={"valid": True, "hwnd": 123}), \
             patch.object(WindowsActions, "_validate_foreground_ownership", return_value={"valid": True}):

            res = actions._invoke_uia_control(mock_ctrl, 123, action_desc="Test Disabled")
            self.assertFalse(res.get("success"))
            self.assertTrue(res.get("aborted"))
            self.assertIn("disabled", res.get("error", "").lower())

    def test_stale_or_invalid_ownership_rejected(self):
        """4. Stale or invalid HWND/PID ownership is rejected."""
        mock_ctrl = MagicMock()
        with patch.object(WindowsActions, "verify_uia_element_ownership", return_value={"valid": False, "error": "Stale HWND"}):
            res = actions._invoke_uia_control(mock_ctrl, 999, action_desc="Test Ownership")
            self.assertFalse(res.get("success"))
            self.assertTrue(res.get("aborted"))
            self.assertIn("Stale HWND", res.get("error"))

    def test_uia_invocation_exception_handled(self):
        """5. UIA invocation exceptions are caught and reported safely."""
        mock_ctrl = MagicMock()
        mock_inv = MagicMock()
        mock_inv.Invoke.side_effect = Exception("UIA COM Error")
        mock_ctrl.GetInvokePattern.return_value = mock_inv
        mock_ctrl.GetTogglePattern.return_value = None
        mock_ctrl.IsEnabled = True

        with patch.object(WindowsActions, "verify_uia_element_ownership", return_value={"valid": True, "hwnd": 123}), \
             patch.object(WindowsActions, "_validate_foreground_ownership", return_value={"valid": True}):

            res = actions._invoke_uia_control(mock_ctrl, 123, action_desc="Test Exception")
            self.assertFalse(res.get("success"))
            self.assertTrue(res.get("aborted"))
            self.assertIn("Invoke() failed", res.get("error"))

    def test_authorization_rejection_prevents_invocation(self):
        """6. Authorization rejection prevents invocation at the ToolDispatcher level."""
        from core.plan_scope_authorizer import plan_scope_authorizer
        with patch.object(plan_scope_authorizer, "authorize_tool_call") as mock_auth:
            mock_auth.return_value = MagicMock(authorized=False, reason="Out of scope")

            res = tool_dispatcher.execute("click_element_or_coords", {"element_name": "Submit", "hwnd": 123}, user_prompt="Open notepad")
            self.assertFalse(res.get("success", True))
            self.assertTrue(res.get("rejected_by_intent_guard"))

    def test_coordinate_fallback_guards_ownership(self):
        """7. Coordinate fallback cannot bypass ownership or authorization checks."""
        mock_ctrl = MagicMock()
        mock_ctrl.GetInvokePattern.return_value = None
        mock_ctrl.GetTogglePattern.return_value = None
        mock_ctrl.IsEnabled = True

        mock_rect = MagicMock()
        mock_rect.left = 0
        mock_rect.top = 0
        mock_rect.width.return_value = 10
        mock_rect.height.return_value = 10
        type(mock_ctrl).BoundingRectangle = property(lambda self: mock_rect)

        with patch.object(WindowsActions, "verify_uia_element_ownership", side_effect=[{"valid": True, "hwnd": 123}, {"valid": False, "error": "Stale during fallback"}]), \
             patch.object(WindowsActions, "_validate_foreground_ownership", return_value={"valid": True}):

            res = actions._invoke_uia_control(mock_ctrl, 123, action_desc="Test Fallback Guard")
            self.assertFalse(res.get("success"))
            self.assertTrue(res.get("aborted"))
            self.assertIn("Stale during fallback", res.get("error"))

    def test_dispatch_success_not_blindly_verified(self):
        """8. Invocation dispatch success is separated from outcome verification."""
        mock_ctrl = MagicMock()
        # Mocking the toggle attempt and the inspection state separately
        with patch.object(WindowsActions, "verify_uia_element_ownership", return_value={"valid": True, "hwnd": 123}), \
             patch.object(WindowsActions, "inspect_control_state", side_effect=["off", "off"]), \
             patch.object(WindowsActions, "_invoke_uia_control", return_value={"success": True, "hwnd": 123, "method": "uia_toggle"}):

            res = actions.toggle_and_verify_control(mock_ctrl, desired_state="on", target_hwnd=123)
            # Since state didn't change to 'on', verification must fail despite invocation success
            self.assertFalse(res.get("verified"), "Should not be verified if state didn't change")

if __name__ == "__main__":
    unittest.main()
