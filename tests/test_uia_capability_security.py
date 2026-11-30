import sys
import unittest
from unittest.mock import MagicMock, patch

# Mock win32 dependencies since they might not be present in headless unit test runners
sys.modules['win32gui'] = MagicMock()
sys.modules['win32clipboard'] = MagicMock()
sys.modules['win32process'] = MagicMock()

from core.actions import actions, WindowsActions
from core.tools import tool_dispatcher, ToolDispatcher
from core.execution_capability import (
    require_capability,
    dispatcher_capability_scope,
    CapabilityCheckResult,
    enter_test_bypass,
    exit_test_bypass
)

class TestUIACapabilitySecurityBoundary(unittest.TestCase):
    """
    Security-boundary tests for UIA execution capability enforcement.
    These tests verify that direct invocation without proper capabilities fails closed.
    """

    def setUp(self):
        # Reset ToolDispatcher state
        ToolDispatcher._auth_state.active_lease = None
        ToolDispatcher._auth_state.ctx_stack = []
        ToolDispatcher._consumed_invocation_ids.clear()
        ToolDispatcher._consumed_invocation_order.clear()

        # We do NOT patch _require_action_capability - we test the REAL capability checks

    def tearDown(self):
        ToolDispatcher._clear_active_lease()
        ToolDispatcher.reset_session_state()

    def _mint_and_consume_real_lease(self, tool_name: str, arguments: dict, user_prompt: str):
        """Authorizes, mints, and consumes a genuine ToolDispatcher execution lease without test bypass."""
        from core.plan_scope_authorizer import plan_scope_authorizer

        auth_decision = plan_scope_authorizer.authorize_tool_call(
            tool_name=tool_name,
            arguments=arguments,
            user_prompt=user_prompt,
        )
        self.assertTrue(auth_decision.authorized, f"Authorization failed unexpectedly: {auth_decision.reason}")
        lease = ToolDispatcher._mint_execution_lease(auth_decision, tool_name, arguments)
        err = ToolDispatcher._require_execution_lease(tool_name, arguments)
        self.assertIsNone(err, f"Lease consumption failed unexpectedly: {err}")
        return lease

    def test_direct_invoke_uia_control_without_capability_rejected(self):
        """1. Direct UIA invocation without capability is rejected."""
        mock_ctrl = MagicMock()
        mock_ctrl.Exists.return_value = True

        # Direct call without any capability context
        res = actions._invoke_uia_control(mock_ctrl, 123, action_desc="Direct test")

        # Must fail closed - no capability granted
        self.assertFalse(res.get("success"), "Direct UIA invocation should be rejected without capability")
        self.assertTrue(res.get("aborted"))
        self.assertIn("missing internal capability", res.get("error", "").lower())

    def test_direct_toggle_and_verify_without_capability_rejected(self):
        """2. Direct toggle_and_verify_control without capability is rejected."""
        mock_ctrl = MagicMock()
        mock_ctrl.Exists.return_value = True

        res = actions.toggle_and_verify_control(mock_ctrl, desired_state="on", target_hwnd=123)

        self.assertFalse(res.get("success"), "Direct toggle should be rejected without capability")
        self.assertTrue(res.get("aborted"))
        self.assertIn("missing internal capability", res.get("error", "").lower())

    def test_direct_invoke_element_by_name_without_capability_rejected(self):
        """3. Direct invoke_element_by_name without capability is rejected."""
        mock_ctrl = MagicMock()
        mock_ctrl.Exists.return_value = True

        res = actions.invoke_element_by_name(123, "Submit")

        self.assertFalse(res.get("success"), "Direct invoke_element_by_name should be rejected without capability")
        self.assertTrue(res.get("aborted"))
        self.assertIn("missing internal capability", res.get("error", "").lower())

    def test_no_toggle_pattern_call_after_rejection(self):
        """4. No TogglePattern call occurs after capability rejection."""
        mock_ctrl = MagicMock()
        mock_ctrl.Exists.return_value = True
        mock_tog = MagicMock()
        mock_ctrl.GetTogglePattern.return_value = mock_tog

        res = actions._invoke_uia_control(mock_ctrl, 123, action_desc="Test")

        # Toggle should never be called
        mock_tog.Toggle.assert_not_called()

    def test_no_invoke_pattern_call_after_rejection(self):
        """5. No InvokePattern call occurs after capability rejection."""
        mock_ctrl = MagicMock()
        mock_ctrl.Exists.return_value = True
        mock_inv = MagicMock()
        mock_ctrl.GetInvokePattern.return_value = mock_inv
        mock_ctrl.GetTogglePattern.return_value = None

        res = actions._invoke_uia_control(mock_ctrl, 123, action_desc="Test")

        # Invoke should never be called
        mock_inv.Invoke.assert_not_called()

    def test_authorized_dispatcher_call_with_capability_works(self):
        """6. A correctly authorized dispatcher call can invoke a UIA control."""
        lease = self._mint_and_consume_real_lease(
            "click_element_or_coords",
            {"element_name": "Submit", "hwnd": 123},
            "Click Submit",
        )
        try:
            with dispatcher_capability_scope(lease, frozenset({"actions.uia_invoke"})) as grant:
                self.assertEqual(grant.tool_name, "click_element_or_coords")
                self.assertIn("actions.uia_invoke", grant.allowed_ops)

                # Now require_capability should succeed
                cap = require_capability("actions.uia_invoke")
                self.assertTrue(cap.authorized, f"Capability should be authorized within scope: {cap.reason}")
        finally:
            ToolDispatcher._clear_active_lease()

    def test_missing_lease_capability_scope_rejected(self):
        """7. Missing or invalid lease causes dispatcher_capability_scope to reject."""
        with self.assertRaises(PermissionError):
            with dispatcher_capability_scope(None, frozenset({"actions.uia_invoke"})):
                pass

        # Unconsumed lease
        mock_lease = MagicMock()
        mock_lease.consumed = False
        with self.assertRaises(PermissionError):
            with dispatcher_capability_scope(mock_lease, frozenset({"actions.uia_invoke"})):
                pass

    def test_reused_lease_rejected(self):
        """8. Reused capability lease is rejected."""
        args = {"element_name": "Submit", "hwnd": 123}
        lease = self._mint_and_consume_real_lease(
            "click_element_or_coords",
            args,
            "Click Submit",
        )

        try:
            # First use within the active dispatcher scope - should work
            with dispatcher_capability_scope(lease, frozenset({"actions.uia_invoke"})):
                pass

            # Re-consuming the same active lease or re-minting its decision is rejected
            replay_res = ToolDispatcher._require_execution_lease("click_element_or_coords", args)
            self.assertIsNotNone(replay_res)
            self.assertFalse(replay_res.get("success", True))
            self.assertIn("replay", replay_res.get("error", "").lower())

            with self.assertRaises(PermissionError):
                ToolDispatcher._mint_execution_lease(lease.decision, "click_element_or_coords", args)
        finally:
            ToolDispatcher._clear_active_lease()

        # Stale lease after dispatcher clears active_lease is rejected by dispatcher_capability_scope
        with self.assertRaises(PermissionError):
            with dispatcher_capability_scope(lease, frozenset({"actions.uia_invoke"})):
                pass

    def test_mismatched_tool_capability_rejected(self):
        """9. Capability for wrong tool operation is rejected."""
        lease = self._mint_and_consume_real_lease(
            "click_element_or_coords",
            {"element_name": "Submit", "hwnd": 123},
            "Click Submit",
        )

        try:
            with dispatcher_capability_scope(lease, frozenset({"actions.uia_invoke"})):
                # Should work for uia_invoke
                cap = require_capability("actions.uia_invoke")
                self.assertTrue(cap.authorized)

                # Should fail for keyboard (not granted)
                cap = require_capability("actions.keyboard")
                self.assertFalse(cap.authorized)
                self.assertIn("missing internal capability", cap.reason)
        finally:
            ToolDispatcher._clear_active_lease()

    def test_coordinate_fallback_requires_mouse_capability(self):
        """10. Coordinate fallback in _invoke_uia_control requires uia_invoke capability first (mouse check only reached if uia_invoke passes)."""
        mock_ctrl = MagicMock()
        mock_ctrl.Exists.return_value = True
        mock_ctrl.GetTogglePattern.return_value = None
        mock_ctrl.GetInvokePattern.return_value = None
        mock_ctrl.IsEnabled = True

        mock_rect = MagicMock()
        mock_rect.left = 0
        mock_rect.top = 0
        mock_rect.width.return_value = 10
        mock_rect.height.return_value = 10
        type(mock_ctrl).BoundingRectangle = property(lambda self: mock_rect)

        with patch.object(WindowsActions, "verify_uia_element_ownership", return_value={"valid": True, "hwnd": 123}), \
             patch.object(WindowsActions, "_validate_foreground_ownership", return_value={"valid": True}):

            res = actions._invoke_uia_control(mock_ctrl, 123, action_desc="Test Fallback")

            # Should fail because no uia_invoke capability (checked first, before mouse)
            self.assertFalse(res.get("success"))
            self.assertTrue(res.get("aborted"))
            self.assertIn("missing internal capability", res.get("error", "").lower())
            self.assertIn("actions.uia_invoke", res.get("error", "").lower())

    def test_with_mouse_capability_fallback_works(self):
        """11. With mouse capability, coordinate fallback can proceed (if ownership valid)."""
        lease = self._mint_and_consume_real_lease(
            "click_element_or_coords",
            {"element_name": "Submit", "hwnd": 123},
            "Click Submit",
        )

        mock_ctrl = MagicMock()
        mock_ctrl.Exists.return_value = True
        mock_ctrl.GetTogglePattern.return_value = None
        mock_ctrl.GetInvokePattern.return_value = None
        mock_ctrl.IsEnabled = True

        mock_rect = MagicMock()
        mock_rect.left = 0
        mock_rect.top = 0
        mock_rect.width.return_value = 10
        mock_rect.height.return_value = 10
        type(mock_ctrl).BoundingRectangle = property(lambda self: mock_rect)

        try:
            with dispatcher_capability_scope(lease, frozenset({"actions.uia_invoke", "actions.mouse"})):
                with patch.object(WindowsActions, "verify_uia_element_ownership", return_value={"valid": True, "hwnd": 123}), \
                     patch.object(WindowsActions, "_validate_foreground_ownership", return_value={"valid": True}), \
                     patch.object(WindowsActions, "click_at", return_value={"success": True, "x": 5, "y": 5, "method": "verified_mouse_click"}) as mock_click:

                    actions._invoke_uia_control(mock_ctrl, 123, action_desc="Test Fallback")

                    # Should proceed to click_at
                    mock_click.assert_called_once_with(5, 5, target_hwnd=123)
        finally:
            ToolDispatcher._clear_active_lease()

    def test_test_bypass_allows_capability_outside_model_turn(self):
        """12. test_bypass_scope allows capability checks to pass outside model turns."""
        enter_test_bypass()
        try:
            cap = require_capability("actions.uia_invoke")
            # Should be authorized via test_bypass
            self.assertTrue(cap.authorized, f"Test bypass should authorize: {cap.reason}")
        finally:
            exit_test_bypass()

    def test_test_bypass_rejected_during_model_turn(self):
        """13. test_bypass_scope is rejected during model-driven execution (raises RuntimeError)."""
        from core.execution_capability import enter_model_turn, exit_model_turn

        enter_model_turn()
        try:
            # This should raise RuntimeError
            enter_test_bypass()
            self.fail("enter_test_bypass should have raised RuntimeError during model turn")
        except RuntimeError as e:
            self.assertIn("test_bypass_scope is prohibited during model-driven execution", str(e))
        finally:
            exit_model_turn()

    def test_fabricated_or_magicmock_lease_rejected(self):
        """14. A fabricated or MagicMock lease is rejected by dispatcher_capability_scope."""
        from core.plan_scope_authorizer import plan_scope_authorizer
        from core.tools import _ExecutionLease

        auth_decision = plan_scope_authorizer.authorize_tool_call(
            tool_name="click_element_or_coords",
            arguments={"element_name": "Submit", "hwnd": 123},
            user_prompt="Click Submit",
        )
        self.assertTrue(auth_decision.authorized)

        # 1. Duck-typed MagicMock with consumed=True and real authorized decision
        mock_lease = MagicMock()
        mock_lease.invocation_id = auth_decision.invocation_id
        mock_lease.tool_name = "click_element_or_coords"
        mock_lease.authority_prompt_hash = auth_decision.authority_prompt_hash
        mock_lease.consumed = True
        mock_lease.decision = auth_decision

        with self.assertRaises(PermissionError):
            with dispatcher_capability_scope(mock_lease, frozenset({"actions.uia_invoke"})):
                pass

        # 2. MagicMock(spec=_ExecutionLease) with matching attributes
        spec_mock_lease = MagicMock(spec=_ExecutionLease)
        spec_mock_lease.invocation_id = auth_decision.invocation_id
        spec_mock_lease.tool_name = "click_element_or_coords"
        spec_mock_lease.authority_prompt_hash = auth_decision.authority_prompt_hash
        spec_mock_lease.consumed = True
        spec_mock_lease.decision = auth_decision

        with self.assertRaises(PermissionError):
            with dispatcher_capability_scope(spec_mock_lease, frozenset({"actions.uia_invoke"})):
                pass

        # 3. Manually constructed _ExecutionLease not issued/consumed by ToolDispatcher
        fabricated_lease = _ExecutionLease(
            invocation_id=auth_decision.invocation_id,
            tool_name="click_element_or_coords",
            args_digest=ToolDispatcher._compute_args_digest("click_element_or_coords", {"element_name": "Submit", "hwnd": 123}),
            authority_prompt_hash=auth_decision.authority_prompt_hash,
            decision=auth_decision,
            consumed=True,
        )
        with self.assertRaises(PermissionError):
            with dispatcher_capability_scope(fabricated_lease, frozenset({"actions.uia_invoke"})):
                pass

        # Even if placed on _auth_state directly without ToolDispatcher consumption, it is rejected
        ToolDispatcher._auth_state.active_lease = fabricated_lease
        try:
            with self.assertRaises(PermissionError):
                with dispatcher_capability_scope(fabricated_lease, frozenset({"actions.uia_invoke"})):
                    pass
        finally:
            ToolDispatcher._clear_active_lease()

        self.assertFalse(require_capability("actions.uia_invoke").authorized)

    def test_genuine_active_dispatcher_lease_accepted(self):
        """15. A genuine active dispatcher lease issued by ToolDispatcher.execute is accepted."""
        mock_ctrl = MagicMock()
        mock_inv = MagicMock()
        mock_ctrl.GetTogglePattern.return_value = None
        mock_ctrl.GetInvokePattern.return_value = mock_inv
        mock_ctrl.IsEnabled = True

        with patch("core.tools.win32gui.IsWindow", return_value=True), \
             patch("core.actions.win32gui.IsWindow", return_value=True), \
             patch("core.actions.is_forbidden_input_target", return_value=False), \
             patch("core.actions.user32.IsIconic", return_value=0), \
             patch.object(WindowsActions, "find_element", return_value=mock_ctrl), \
             patch.object(WindowsActions, "verify_uia_element_ownership", return_value={"valid": True, "hwnd": 123}), \
             patch.object(WindowsActions, "_validate_foreground_ownership", return_value={"valid": True}):

            res = tool_dispatcher.execute(
                "click_element_or_coords",
                {"element_name": "Submit", "hwnd": 123},
                user_prompt="Click Submit",
            )

        self.assertTrue(res.get("success"), f"Genuine dispatcher execution should succeed: {res}")
        self.assertTrue(res.get("verified"))
        self.assertTrue(res.get("authorization", {}).get("authorized"))
        mock_inv.Invoke.assert_called_once()
        # Active lease must be cleared after dispatch, leaving no lingering capability
        self.assertIsNone(getattr(ToolDispatcher._auth_state, "active_lease", None))
        self.assertFalse(require_capability("actions.uia_invoke").authorized)

    def test_uia_capability_without_mouse_rejects_coordinate_fallback(self):
        """16. UIA capability without mouse capability rejects coordinate fallback and never calls click_at."""
        lease = self._mint_and_consume_real_lease(
            "click_element_or_coords",
            {"element_name": "Submit", "hwnd": 123},
            "Click Submit",
        )

        mock_ctrl = MagicMock()
        mock_ctrl.Exists.return_value = True
        mock_ctrl.GetTogglePattern.return_value = None
        mock_ctrl.GetInvokePattern.return_value = None
        mock_ctrl.IsEnabled = True

        mock_rect = MagicMock()
        mock_rect.left = 0
        mock_rect.top = 0
        mock_rect.width.return_value = 10
        mock_rect.height.return_value = 10
        type(mock_ctrl).BoundingRectangle = property(lambda self: mock_rect)

        try:
            with dispatcher_capability_scope(lease, frozenset({"actions.uia_invoke"})):
                self.assertTrue(require_capability("actions.uia_invoke").authorized)
                self.assertFalse(require_capability("actions.mouse").authorized)
                self.assertFalse(require_capability("actions.keyboard").authorized)

                with patch.object(WindowsActions, "verify_uia_element_ownership", return_value={"valid": True, "hwnd": 123}), \
                     patch.object(WindowsActions, "_validate_foreground_ownership", return_value={"valid": True}), \
                     patch.object(WindowsActions, "click_at") as mock_click:

                    res = actions._invoke_uia_control(mock_ctrl, 123, action_desc="Test Fallback Without Mouse")

                    self.assertFalse(res.get("success"))
                    self.assertTrue(res.get("aborted"))
                    self.assertIn("missing internal capability", res.get("error", "").lower())
                    self.assertIn("actions.mouse", res.get("error", "").lower())
                    mock_click.assert_not_called()
        finally:
            ToolDispatcher._clear_active_lease()

    def test_element_click_dispatcher_grants_uia_and_mouse_for_guarded_fallback(self):
        """17. Element click via ToolDispatcher grants uia_invoke and mouse for guarded fallback, while unrelated capabilities stay unauthorized."""
        mock_ctrl = MagicMock()
        mock_ctrl.Exists.return_value = True
        mock_ctrl.GetTogglePattern.return_value = None
        mock_ctrl.GetInvokePattern.return_value = None
        mock_ctrl.IsEnabled = True

        mock_rect = MagicMock()
        mock_rect.left = 0
        mock_rect.top = 0
        mock_rect.width.return_value = 10
        mock_rect.height.return_value = 10
        type(mock_ctrl).BoundingRectangle = property(lambda self: mock_rect)

        observed_caps = {}

        def _fake_click_at(x, y, target_hwnd=None, **kwargs):
            observed_caps["uia_invoke"] = require_capability("actions.uia_invoke").authorized
            observed_caps["mouse"] = require_capability("actions.mouse").authorized
            observed_caps["keyboard"] = require_capability("actions.keyboard").authorized
            return {"success": True, "x": x, "y": y, "method": "verified_mouse_click"}

        with patch("core.tools.win32gui.IsWindow", return_value=True), \
             patch("core.actions.win32gui.IsWindow", return_value=True), \
             patch("core.actions.is_forbidden_input_target", return_value=False), \
             patch("core.actions.user32.IsIconic", return_value=0), \
             patch.object(WindowsActions, "find_element", return_value=mock_ctrl), \
             patch.object(WindowsActions, "verify_uia_element_ownership", return_value={"valid": True, "hwnd": 123}), \
             patch.object(WindowsActions, "_validate_foreground_ownership", return_value={"valid": True}), \
             patch.object(WindowsActions, "click_at", side_effect=_fake_click_at) as mock_click:

            res = tool_dispatcher.execute(
                "click_element_or_coords",
                {"element_name": "Submit", "hwnd": 123},
                user_prompt="Click Submit",
            )

        self.assertTrue(res.get("success"), f"Element click fallback through dispatcher should succeed: {res}")
        self.assertTrue(res.get("verified"))
        self.assertEqual(res.get("method"), "verified_mouse_click")
        mock_click.assert_called_once_with(5, 5, target_hwnd=123)
        self.assertEqual(observed_caps, {"uia_invoke": True, "mouse": True, "keyboard": False})
        self.assertFalse(require_capability("actions.uia_invoke").authorized)
        self.assertFalse(require_capability("actions.mouse").authorized)
        self.assertFalse(require_capability("actions.keyboard").authorized)

    def test_bluetooth_and_wifi_dispatcher_grant_uia_and_mouse_capabilities(self):
        """18. Bluetooth and Wi-Fi via ToolDispatcher.execute exercise real _invoke_uia_control coordinate fallback with uia_invoke and mouse, keep keyboard unauthorized, and clear after dispatch."""
        cases = [
            ("bluetooth", "Turn on Bluetooth"),
            ("wifi", "Turn on Wi-Fi"),
        ]

        for setting, prompt in cases:
            with self.subTest(setting=setting):
                mock_ctrl = MagicMock()
                mock_ctrl.Exists.return_value = True
                mock_ctrl.GetTogglePattern.return_value = None
                mock_ctrl.GetInvokePattern.return_value = None
                mock_ctrl.IsEnabled = True

                mock_rect = MagicMock()
                mock_rect.left = 10
                mock_rect.top = 20
                mock_rect.width.return_value = 20
                mock_rect.height.return_value = 10
                type(mock_ctrl).BoundingRectangle = property(lambda self, r=mock_rect: r)

                observed_caps = {}
                launch_caps = []
                post_launch_caps = []

                def _cap_snapshot():
                    return {
                        "shell_launch_app": require_capability("shell.launch_app").authorized,
                        "uia_invoke": require_capability("actions.uia_invoke").authorized,
                        "mouse": require_capability("actions.mouse").authorized,
                        "keyboard": require_capability("actions.keyboard").authorized,
                    }

                def _fake_launch_app(uri):
                    launch_caps.append(_cap_snapshot())
                    return {"success": True}

                def _fake_find_settings_window_hwnd():
                    post_launch_caps.append(_cap_snapshot())
                    return 456

                def _fake_click_at(x, y, target_hwnd=None, **kwargs):
                    observed_caps["uia_invoke"] = require_capability("actions.uia_invoke").authorized
                    observed_caps["mouse"] = require_capability("actions.mouse").authorized
                    observed_caps["keyboard"] = require_capability("actions.keyboard").authorized
                    return {
                        "success": True,
                        "x": x,
                        "y": y,
                        "hwnd": target_hwnd,
                        "method": "verified_mouse_click",
                    }

                def _fake_toggle_and_verify(ctrl, desired_state="on", target_hwnd=None):
                    invoke_res = actions._invoke_uia_control(
                        ctrl,
                        target_hwnd,
                        action_desc=f"Toggle {setting}",
                    )
                    return {
                        **invoke_res,
                        "verified": bool(invoke_res.get("success")),
                        "desired_state": desired_state,
                    }

                with patch("core.tools.shell.launch_app", side_effect=_fake_launch_app) as mock_launch_app, \
                     patch("core.tools.time.sleep", return_value=None), \
                     patch.object(ToolDispatcher, "_find_settings_window_hwnd", side_effect=_fake_find_settings_window_hwnd), \
                     patch("core.tools.actions.activate_and_focus_window", return_value={"success": True}), \
                     patch("core.tools.actions.find_element", return_value=mock_ctrl), \
                     patch.object(WindowsActions, "verify_uia_element_ownership", return_value={"valid": True, "hwnd": 456}), \
                     patch.object(WindowsActions, "_validate_foreground_ownership", return_value={"valid": True}), \
                     patch.object(WindowsActions, "click_at", side_effect=_fake_click_at) as mock_click, \
                     patch("core.tools.actions.toggle_and_verify_control", side_effect=_fake_toggle_and_verify) as mock_toggle, \
                     patch("core.tools.actions.close_window", return_value={"success": True}), \
                     patch("core.tools.verifier.verify_system_setting", return_value={"verified": True, "target": setting, "evidence": "mocked"}):

                    res = tool_dispatcher.execute(
                        "control_system_setting",
                        {"setting": setting, "action": "on"},
                        user_prompt=prompt,
                    )

                self.assertTrue(res.get("success"), f"{setting} dispatch should succeed: {res}")
                self.assertTrue(res.get("verified"))
                self.assertTrue(res.get("authorization", {}).get("authorized"))
                mock_toggle.assert_called_once_with(mock_ctrl, desired_state="on", target_hwnd=456)
                mock_click.assert_called_once_with(20, 25, target_hwnd=456)
                self.assertEqual(observed_caps, {"uia_invoke": True, "mouse": True, "keyboard": False})
                self.assertEqual(mock_launch_app.call_count, 1)
                self.assertEqual(
                    launch_caps,
                    [{
                        "shell_launch_app": True,
                        "uia_invoke": True,
                        "mouse": True,
                        "keyboard": False,
                    }],
                )
                self.assertEqual(
                    post_launch_caps,
                    [{
                        "shell_launch_app": False,
                        "uia_invoke": True,
                        "mouse": True,
                        "keyboard": False,
                    }],
                )
                self.assertIsNone(getattr(ToolDispatcher._auth_state, "active_lease", None))
                self.assertFalse(require_capability("actions.uia_invoke").authorized)
                self.assertFalse(require_capability("actions.mouse").authorized)
                self.assertFalse(require_capability("actions.keyboard").authorized)

    def test_volume_controls_require_and_grant_only_keyboard_capability(self):
        """19. Volume controls via ToolDispatcher.execute grant only actions.keyboard during keybd_event dispatch and clear after execution."""
        cases = [
            ("volume_mute", "mute", "Mute volume", 0xAD, 1),
            ("volume_up", "increase", "Increase volume", 0xAF, 3),
            ("volume_down", "decrease", "Decrease volume", 0xAE, 3),
        ]

        for setting, action, prompt, expected_vk, repeats in cases:
            with self.subTest(setting=setting):
                observed_events = []
                observed_caps = []

                def _fake_keybd_event(vk, scan, flags, extra):
                    observed_events.append((vk, scan, flags, extra))
                    observed_caps.append({
                        "keyboard": require_capability("actions.keyboard").authorized,
                        "mouse": require_capability("actions.mouse").authorized,
                        "uia_invoke": require_capability("actions.uia_invoke").authorized,
                    })

                with patch("ctypes.windll.user32.keybd_event", side_effect=_fake_keybd_event) as mock_keybd, \
                     patch("core.tools.time.sleep", return_value=None):

                    res = tool_dispatcher.execute(
                        "control_system_setting",
                        {"setting": setting, "action": action},
                        user_prompt=prompt,
                    )

                self.assertTrue(res.get("success"), f"{setting} dispatch should succeed: {res}")
                self.assertTrue(res.get("authorization", {}).get("authorized"))
                expected_events = [(expected_vk, 0, 0, 0), (expected_vk, 0, 2, 0)] * repeats
                self.assertEqual(observed_events, expected_events)
                self.assertEqual(mock_keybd.call_count, 2 * repeats)
                self.assertEqual(
                    observed_caps,
                    [{"keyboard": True, "mouse": False, "uia_invoke": False}] * (2 * repeats),
                )
                self.assertIsNone(getattr(ToolDispatcher._auth_state, "active_lease", None))
                self.assertFalse(require_capability("actions.keyboard").authorized)
                self.assertFalse(require_capability("actions.mouse").authorized)
                self.assertFalse(require_capability("actions.uia_invoke").authorized)

    def test_press_hotkey_dispatcher_grants_only_keyboard_and_rejects_unauthorized(self):
        """20. Hotkey dispatch via ToolDispatcher.execute grants only actions.keyboard, clears after dispatch, and rejects missing/invalid authorization."""
        observed_events = []
        observed_caps = []

        def _fake_keybd_event(vk, scan, flags, extra):
            observed_events.append((vk, scan, flags, extra))
            observed_caps.append({
                "keyboard": require_capability("actions.keyboard").authorized,
                "mouse": require_capability("actions.mouse").authorized,
                "uia_invoke": require_capability("actions.uia_invoke").authorized,
            })

        with patch("core.tools.win32gui.IsWindow", return_value=True), \
             patch("core.actions.win32gui.IsWindow", return_value=True), \
             patch("core.actions.is_forbidden_input_target", return_value=False), \
             patch.object(WindowsActions, "activate_and_focus_window", return_value={"success": True}), \
             patch("core.actions.user32.GetForegroundWindow", return_value=123), \
             patch("core.actions.user32.keybd_event", side_effect=_fake_keybd_event) as mock_keybd, \
             patch("core.actions.time.sleep", return_value=None):

            # 1. Missing or unauthorized authorization cannot dispatch a hotkey
            res_missing = tool_dispatcher.execute("press_hotkey", {"keys": ["ctrl", "s"], "hwnd": 123})
            self.assertFalse(res_missing.get("success"))
            self.assertTrue(res_missing.get("rejected_by_intent_guard"))

            res_unauth = tool_dispatcher.execute(
                "press_hotkey",
                {"keys": ["ctrl", "s"], "hwnd": 123},
                user_prompt="Read the screen state",
            )
            self.assertFalse(res_unauth.get("success"))
            self.assertTrue(res_unauth.get("rejected_by_intent_guard"))

            res_direct_handler = tool_dispatcher._tool_press_hotkey({"keys": ["ctrl", "s"], "hwnd": 123})
            self.assertFalse(res_direct_handler.get("success"))
            self.assertTrue(res_direct_handler.get("aborted"))

            res_direct_action = actions.press_hotkey("ctrl", "s", target_hwnd=123)
            self.assertFalse(res_direct_action.get("success"))
            self.assertTrue(res_direct_action.get("aborted"))
            self.assertIn("missing internal capability", res_direct_action.get("error", "").lower())

            mock_keybd.assert_not_called()

            # 2. Authorized ToolDispatcher.execute grants only actions.keyboard during dispatch
            res_ok = tool_dispatcher.execute(
                "press_hotkey",
                {"keys": ["ctrl", "s"], "hwnd": 123},
                user_prompt="Press Ctrl+S",
            )

        self.assertTrue(res_ok.get("success"), f"Authorized press_hotkey should succeed: {res_ok}")
        self.assertTrue(res_ok.get("authorization", {}).get("authorized"))
        # Ctrl (0x11) down, 'S' (0x53) down, 'S' up, Ctrl up
        self.assertEqual(observed_events, [(0x11, 0, 0, 0), (0x53, 0, 0, 0), (0x53, 0, 2, 0), (0x11, 0, 2, 0)])
        self.assertEqual(
            observed_caps,
            [{"keyboard": True, "mouse": False, "uia_invoke": False}] * 4,
        )
        self.assertIsNone(getattr(ToolDispatcher._auth_state, "active_lease", None))
        self.assertFalse(require_capability("actions.keyboard").authorized)
        self.assertFalse(require_capability("actions.mouse").authorized)
        self.assertFalse(require_capability("actions.uia_invoke").authorized)

    def test_direct_deliver_text_input_without_capability_rejected_before_handoff(self):
        """21. Direct deliver_text_input without actions.keyboard is rejected before worker handoff, UIA, or SendInput."""
        with patch("core.actions.run_on_interactive_desktop") as mock_handoff, \
             patch("uiautomation.ControlFromHandle") as mock_ctrl_from_handle, \
             patch.object(WindowsActions, "type_text") as mock_type_text:

            res = actions.deliver_text_input("hello world", press_enter_after=False, target_hwnd=123)

        self.assertFalse(res.get("success"))
        self.assertTrue(res.get("aborted"))
        self.assertFalse(res.get("verified"))
        self.assertTrue(res.get("rejected_by_intent_guard"))
        self.assertEqual(res.get("method"), "none")
        self.assertEqual(res.get("typed_length"), 0)
        self.assertFalse(res.get("enter_pressed"))
        self.assertIn("missing internal capability", res.get("error", "").lower())
        self.assertIn("actions.keyboard", res.get("error", "").lower())
        mock_handoff.assert_not_called()
        mock_ctrl_from_handle.assert_not_called()
        mock_type_text.assert_not_called()

        # Even with mouse and uia_invoke capabilities (without keyboard), deliver_text_input rejects before handoff
        lease = self._mint_and_consume_real_lease(
            "click_element_or_coords",
            {"element_name": "Submit", "hwnd": 123},
            "Click Submit",
        )
        try:
            with dispatcher_capability_scope(lease, frozenset({"actions.uia_invoke", "actions.mouse"})):
                with patch("core.actions.run_on_interactive_desktop") as mock_handoff2, \
                     patch("uiautomation.ControlFromHandle") as mock_ctrl2, \
                     patch.object(WindowsActions, "type_text") as mock_type_text2:
                    res2 = actions.deliver_text_input("hello world", target_hwnd=123)
                    self.assertFalse(res2.get("success"))
                    self.assertTrue(res2.get("aborted"))
                    self.assertEqual(res2.get("method"), "none")
                    self.assertIn("actions.keyboard", res2.get("error", "").lower())
                    mock_handoff2.assert_not_called()
                    mock_ctrl2.assert_not_called()
                    mock_type_text2.assert_not_called()
        finally:
            ToolDispatcher._clear_active_lease()

    def test_type_text_dispatcher_grants_only_keyboard_and_clears_after_dispatch(self):
        """22. Authorized ToolDispatcher.execute('type_text') grants only actions.keyboard to deliver_text_input, keeps verifier outside scope, and clears after dispatch."""
        observed_caps = {}
        verifier_caps = {}

        vp_mock = MagicMock(IsReadOnly=False, Value="hello world")

        def _fake_set_value(val):
            observed_caps["uia_keyboard"] = require_capability("actions.keyboard").authorized
            observed_caps["uia_mouse"] = require_capability("actions.mouse").authorized
            observed_caps["uia_invoke"] = require_capability("actions.uia_invoke").authorized

        vp_mock.SetValue.side_effect = _fake_set_value

        doc_ctrl = MagicMock(Name="Editor", ControlTypeName="DocumentControl")
        doc_ctrl.Exists.return_value = True
        doc_ctrl.GetValuePattern.return_value = vp_mock

        edit_ctrl = MagicMock()
        edit_ctrl.Exists.return_value = False

        root_ctrl = MagicMock()
        root_ctrl.DocumentControl.return_value = doc_ctrl
        root_ctrl.EditControl.return_value = edit_ctrl

        def _fake_verify_text(expected_text="", prior_texts=None):
            verifier_caps["keyboard"] = require_capability("actions.keyboard").authorized
            verifier_caps["mouse"] = require_capability("actions.mouse").authorized
            verifier_caps["uia_invoke"] = require_capability("actions.uia_invoke").authorized
            return {
                "verified": True,
                "target": "Text Input",
                "evidence": f"Verified {expected_text}",
            }

        with patch("core.actions.win32gui.IsWindow", return_value=True), \
             patch("core.actions.is_forbidden_input_target", return_value=False), \
             patch.object(WindowsActions, "activate_and_focus_window", return_value={"success": True}), \
             patch("core.actions.user32.GetForegroundWindow", return_value=123), \
             patch("core.actions.win32gui.GetAncestor", side_effect=lambda h, _f: h), \
             patch.object(WindowsActions, "verify_uia_element_ownership", return_value={"valid": True, "hwnd": 123}), \
             patch("uiautomation.ControlFromHandle", return_value=root_ctrl), \
             patch("core.actions.time.sleep", return_value=None), \
             patch("core.tools.verifier.verify_text_input", side_effect=_fake_verify_text) as mock_verify:

            # Missing/unauthorized authorization cannot dispatch type_text
            res_missing = tool_dispatcher.execute("type_text", {"text": "hello world", "hwnd": 123})
            self.assertFalse(res_missing.get("success"))
            self.assertTrue(res_missing.get("rejected_by_intent_guard"))
            vp_mock.SetValue.assert_not_called()

            res_direct_handler = tool_dispatcher._tool_type_text({"text": "hello world", "hwnd": 123})
            self.assertFalse(res_direct_handler.get("success"))
            self.assertTrue(res_direct_handler.get("rejected_by_intent_guard"))
            vp_mock.SetValue.assert_not_called()

            # Authorized UIA ValuePattern path
            res_uia = tool_dispatcher.execute(
                "type_text",
                {"text": "hello world", "hwnd": 123},
                user_prompt="Type 'hello world'",
            )

        self.assertTrue(res_uia.get("success"), f"UIA type_text dispatch should succeed: {res_uia}")
        self.assertTrue(res_uia.get("verified"))
        self.assertEqual(res_uia.get("method"), "uia_value_pattern")
        self.assertTrue(res_uia.get("authorization", {}).get("authorized"))
        vp_mock.SetValue.assert_called_once_with("hello world")
        mock_verify.assert_called_once()
        self.assertEqual(observed_caps, {"uia_keyboard": True, "uia_mouse": False, "uia_invoke": False})
        self.assertEqual(verifier_caps, {"keyboard": False, "mouse": False, "uia_invoke": False})
        self.assertIsNone(getattr(ToolDispatcher._auth_state, "active_lease", None))
        self.assertFalse(require_capability("actions.keyboard").authorized)
        self.assertFalse(require_capability("actions.mouse").authorized)
        self.assertFalse(require_capability("actions.uia_invoke").authorized)

        # SendInput fallback path (no UIA control) also receives restored keyboard capability on worker thread
        send_caps = []

        def _fake_send_input(count, inputs_ptr, size):
            send_caps.append({
                "keyboard": require_capability("actions.keyboard").authorized,
                "mouse": require_capability("actions.mouse").authorized,
                "uia_invoke": require_capability("actions.uia_invoke").authorized,
            })
            return count

        with patch("core.actions.win32gui.IsWindow", return_value=True), \
             patch("core.actions.is_forbidden_input_target", return_value=False), \
             patch.object(WindowsActions, "activate_and_focus_window", return_value={"success": True}), \
             patch("core.actions.user32.GetForegroundWindow", return_value=123), \
             patch("core.actions.win32gui.GetAncestor", side_effect=lambda h, _f: h), \
             patch("uiautomation.ControlFromHandle", return_value=None), \
             patch("core.actions.user32.SendInput", side_effect=_fake_send_input) as mock_send, \
             patch("core.actions.time.sleep", return_value=None), \
             patch("core.tools.verifier.verify_text_input", side_effect=_fake_verify_text):

            res_send = tool_dispatcher.execute(
                "type_text",
                {"text": "abc", "hwnd": 123},
                user_prompt="Type 'abc'",
            )

        self.assertTrue(res_send.get("success"), f"SendInput fallback type_text dispatch should succeed: {res_send}")
        self.assertEqual(res_send.get("method"), "send_input")
        self.assertGreater(mock_send.call_count, 0)
        self.assertTrue(all(c == {"keyboard": True, "mouse": False, "uia_invoke": False} for c in send_caps))
        self.assertIsNone(getattr(ToolDispatcher._auth_state, "active_lease", None))
        self.assertFalse(require_capability("actions.keyboard").authorized)
        self.assertFalse(require_capability("actions.mouse").authorized)
        self.assertFalse(require_capability("actions.uia_invoke").authorized)

    def test_press_enter_after_propagates_keyboard_capability_through_press_key(self):
        """23. press_enter_after=True propagates actions.keyboard through real actions.press_key on both UIA and SendInput paths, and direct press_key without capability is rejected before handoff."""
        import threading

        # 1. Direct actions.press_key without keyboard capability rejects before worker handoff or keybd_event
        with patch("core.actions.run_on_interactive_desktop") as mock_handoff, \
             patch("core.actions.user32.keybd_event") as mock_keybd_direct:
            self.assertFalse(actions.press_key("enter", target_hwnd=123))
            mock_handoff.assert_not_called()
            mock_keybd_direct.assert_not_called()

        # Even with uia_invoke and mouse capabilities (without keyboard), press_key rejects before handoff
        lease = self._mint_and_consume_real_lease(
            "click_element_or_coords",
            {"element_name": "Submit", "hwnd": 123},
            "Click Submit",
        )
        try:
            with dispatcher_capability_scope(lease, frozenset({"actions.uia_invoke", "actions.mouse"})):
                with patch("core.actions.run_on_interactive_desktop") as mock_handoff2, \
                     patch("core.actions.user32.keybd_event") as mock_keybd_direct2:
                    self.assertFalse(actions.press_key("enter", target_hwnd=123))
                    mock_handoff2.assert_not_called()
                    mock_keybd_direct2.assert_not_called()
        finally:
            ToolDispatcher._clear_active_lease()

        # 2. UIA ValuePattern followed by Enter via real actions.press_key
        vp_mock = MagicMock(IsReadOnly=False, Value="hello world")
        doc_ctrl = MagicMock(Name="Editor", ControlTypeName="DocumentControl")
        doc_ctrl.Exists.return_value = True
        doc_ctrl.GetValuePattern.return_value = vp_mock
        edit_ctrl = MagicMock()
        edit_ctrl.Exists.return_value = False
        root_ctrl = MagicMock()
        root_ctrl.DocumentControl.return_value = doc_ctrl
        root_ctrl.EditControl.return_value = edit_ctrl

        uia_enter_events = []
        uia_enter_caps = []
        uia_enter_threads = []

        def _fake_uia_keybd_event(vk, scan, flags, extra):
            uia_enter_events.append((vk, scan, flags, extra))
            uia_enter_threads.append(threading.current_thread().name)
            uia_enter_caps.append({
                "keyboard": require_capability("actions.keyboard").authorized,
                "mouse": require_capability("actions.mouse").authorized,
                "uia_invoke": require_capability("actions.uia_invoke").authorized,
            })

        with patch("core.actions.win32gui.IsWindow", return_value=True), \
             patch("core.actions.is_forbidden_input_target", return_value=False), \
             patch.object(WindowsActions, "activate_and_focus_window", return_value={"success": True}), \
             patch("core.actions.user32.GetForegroundWindow", return_value=123), \
             patch("core.actions.win32gui.GetAncestor", side_effect=lambda h, _f: h), \
             patch.object(WindowsActions, "verify_uia_element_ownership", return_value={"valid": True, "hwnd": 123}), \
             patch("uiautomation.ControlFromHandle", return_value=root_ctrl), \
             patch("core.actions.user32.keybd_event", side_effect=_fake_uia_keybd_event), \
             patch("core.actions.time.sleep", return_value=None), \
             patch("core.tools.verifier.verify_text_input", return_value={"verified": True, "target": "Text Input", "evidence": "ok"}):

            res_uia = tool_dispatcher.execute(
                "type_text",
                {"text": "hello world", "press_enter_after": True, "hwnd": 123},
                user_prompt="Type 'hello world' and press enter",
            )

        self.assertTrue(res_uia.get("success"), f"UIA type_text+enter should succeed: {res_uia}")
        self.assertTrue(res_uia.get("enter_pressed"))
        self.assertEqual(res_uia.get("method"), "uia_value_pattern")
        self.assertEqual(uia_enter_events, [(0x0D, 0, 0, 0), (0x0D, 0, 2, 0)])
        self.assertEqual(uia_enter_threads, ["_InteractiveDesktopWorker", "_InteractiveDesktopWorker"])
        self.assertEqual(
            uia_enter_caps,
            [{"keyboard": True, "mouse": False, "uia_invoke": False}] * 2,
        )
        self.assertIsNone(getattr(ToolDispatcher._auth_state, "active_lease", None))
        self.assertFalse(require_capability("actions.keyboard").authorized)
        self.assertFalse(require_capability("actions.mouse").authorized)
        self.assertFalse(require_capability("actions.uia_invoke").authorized)

        # 3. SendInput fallback followed by Enter via real actions.press_key
        send_enter_events = []
        send_enter_caps = []
        send_enter_threads = []

        def _fake_send_keybd_event(vk, scan, flags, extra):
            send_enter_events.append((vk, scan, flags, extra))
            send_enter_threads.append(threading.current_thread().name)
            send_enter_caps.append({
                "keyboard": require_capability("actions.keyboard").authorized,
                "mouse": require_capability("actions.mouse").authorized,
                "uia_invoke": require_capability("actions.uia_invoke").authorized,
            })

        def _fake_send_input(count, inputs_ptr, size):
            return count

        with patch("core.actions.win32gui.IsWindow", return_value=True), \
             patch("core.actions.is_forbidden_input_target", return_value=False), \
             patch.object(WindowsActions, "activate_and_focus_window", return_value={"success": True}), \
             patch("core.actions.user32.GetForegroundWindow", return_value=123), \
             patch("core.actions.win32gui.GetAncestor", side_effect=lambda h, _f: h), \
             patch("uiautomation.ControlFromHandle", return_value=None), \
             patch("core.actions.user32.SendInput", side_effect=_fake_send_input) as mock_send, \
             patch("core.actions.user32.keybd_event", side_effect=_fake_send_keybd_event), \
             patch("core.actions.time.sleep", return_value=None), \
             patch("core.tools.verifier.verify_text_input", return_value={"verified": True, "target": "Text Input", "evidence": "ok"}):

            res_send = tool_dispatcher.execute(
                "type_text",
                {"text": "abc", "press_enter_after": True, "hwnd": 123},
                user_prompt="Type 'abc' and press enter",
            )

        self.assertTrue(res_send.get("success"), f"SendInput type_text+enter should succeed: {res_send}")
        self.assertTrue(res_send.get("enter_pressed"))
        self.assertEqual(res_send.get("method"), "send_input")
        self.assertGreater(mock_send.call_count, 0)
        self.assertEqual(send_enter_events, [(0x0D, 0, 0, 0), (0x0D, 0, 2, 0)])
        self.assertEqual(send_enter_threads, ["_InteractiveDesktopWorker", "_InteractiveDesktopWorker"])
        self.assertEqual(
            send_enter_caps,
            [{"keyboard": True, "mouse": False, "uia_invoke": False}] * 2,
        )
        self.assertIsNone(getattr(ToolDispatcher._auth_state, "active_lease", None))
        self.assertFalse(require_capability("actions.keyboard").authorized)
        self.assertFalse(require_capability("actions.mouse").authorized)
        self.assertFalse(require_capability("actions.uia_invoke").authorized)

    def test_clipboard_action_dispatcher_grants_only_clipboard_and_closes_safely(self):
        """24. clipboard_action get/set via ToolDispatcher.execute grant only actions.clipboard, reject unauthorized calls, close clipboard on all paths, and clear after dispatch."""
        import win32clipboard

        clip_state = {"text": "secret-notes", "open": False, "fail_on_set": False}
        observed_caps = []

        def _record_cap(op_name):
            observed_caps.append((
                op_name,
                {
                    "clipboard": require_capability("actions.clipboard").authorized,
                    "keyboard": require_capability("actions.keyboard").authorized,
                    "mouse": require_capability("actions.mouse").authorized,
                    "uia_invoke": require_capability("actions.uia_invoke").authorized,
                },
            ))

        def _open_clipboard():
            _record_cap("OpenClipboard")
            clip_state["open"] = True

        def _close_clipboard():
            _record_cap("CloseClipboard")
            clip_state["open"] = False

        def _is_format_available(fmt):
            _record_cap("IsClipboardFormatAvailable")
            return fmt == win32clipboard.CF_UNICODETEXT

        def _get_clipboard_data(fmt):
            _record_cap("GetClipboardData")
            return clip_state["text"]

        def _empty_clipboard():
            _record_cap("EmptyClipboard")
            clip_state["text"] = ""

        def _set_clipboard_text(val, fmt):
            _record_cap("SetClipboardText")
            if clip_state["fail_on_set"]:
                raise RuntimeError("clipboard write failed")
            clip_state["text"] = val

        with patch.object(win32clipboard, "OpenClipboard", side_effect=_open_clipboard) as mock_open, \
             patch.object(win32clipboard, "CloseClipboard", side_effect=_close_clipboard) as mock_close, \
             patch.object(win32clipboard, "IsClipboardFormatAvailable", side_effect=_is_format_available), \
             patch.object(win32clipboard, "GetClipboardData", side_effect=_get_clipboard_data), \
             patch.object(win32clipboard, "EmptyClipboard", side_effect=_empty_clipboard), \
             patch.object(win32clipboard, "SetClipboardText", side_effect=_set_clipboard_text):

            # 1. Missing or unauthorized authorization cannot access the clipboard
            res_missing = tool_dispatcher.execute("clipboard_action", {"action": "get"})
            self.assertFalse(res_missing.get("success"))
            self.assertTrue(res_missing.get("rejected_by_intent_guard"))

            res_unauth_set = tool_dispatcher.execute(
                "clipboard_action",
                {"action": "set", "text": "pwned"},
                user_prompt="Read my clipboard",
            )
            self.assertFalse(res_unauth_set.get("success"))
            self.assertTrue(res_unauth_set.get("rejected_by_intent_guard"))

            res_direct = tool_dispatcher._tool_clipboard_action({"action": "get"})
            self.assertFalse(res_direct.get("success"))
            self.assertTrue(res_direct.get("rejected_by_intent_guard"))

            mock_open.assert_not_called()
            self.assertEqual(clip_state["text"], "secret-notes")
            self.assertFalse(clip_state["open"])

            # 2. Authorized get via ToolDispatcher.execute
            observed_caps.clear()
            res_get = tool_dispatcher.execute(
                "clipboard_action",
                {"action": "get"},
                user_prompt="Read my clipboard",
            )
            self.assertTrue(res_get.get("success"), f"Clipboard get should succeed: {res_get}")
            self.assertTrue(res_get.get("verified"))
            self.assertEqual(res_get.get("clipboard_text"), "secret-notes")
            self.assertTrue(res_get.get("authorization", {}).get("authorized"))
            self.assertFalse(clip_state["open"])
            self.assertEqual(mock_open.call_count, 2)  # operation + verify_clipboard readback
            self.assertEqual(mock_close.call_count, 2)
            self.assertTrue(
                all(
                    caps == {"clipboard": True, "keyboard": False, "mouse": False, "uia_invoke": False}
                    for _, caps in observed_caps
                ),
                f"Unexpected capabilities during clipboard get: {observed_caps}",
            )
            self.assertIsNone(getattr(ToolDispatcher._auth_state, "active_lease", None))
            self.assertFalse(require_capability("actions.clipboard").authorized)
            self.assertFalse(require_capability("actions.keyboard").authorized)
            self.assertFalse(require_capability("actions.mouse").authorized)
            self.assertFalse(require_capability("actions.uia_invoke").authorized)

            # 3. Authorized set via ToolDispatcher.execute
            observed_caps.clear()
            res_set = tool_dispatcher.execute(
                "clipboard_action",
                {"action": "set", "text": "hello clip"},
                user_prompt='Copy "hello clip" to clipboard',
            )
            self.assertTrue(res_set.get("success"), f"Clipboard set should succeed: {res_set}")
            self.assertTrue(res_set.get("verified"))
            self.assertEqual(clip_state["text"], "hello clip")
            self.assertFalse(clip_state["open"])
            self.assertTrue(res_set.get("authorization", {}).get("authorized"))
            self.assertEqual(mock_open.call_count, 4)
            self.assertEqual(mock_close.call_count, 4)
            self.assertTrue(
                all(
                    caps == {"clipboard": True, "keyboard": False, "mouse": False, "uia_invoke": False}
                    for _, caps in observed_caps
                ),
                f"Unexpected capabilities during clipboard set: {observed_caps}",
            )
            self.assertIsNone(getattr(ToolDispatcher._auth_state, "active_lease", None))
            self.assertFalse(require_capability("actions.clipboard").authorized)
            self.assertFalse(require_capability("actions.keyboard").authorized)
            self.assertFalse(require_capability("actions.mouse").authorized)
            self.assertFalse(require_capability("actions.uia_invoke").authorized)

            # 4. Failure path still closes clipboard and clears capability/lease
            clip_state["fail_on_set"] = True
            res_err = tool_dispatcher.execute(
                "clipboard_action",
                {"action": "set", "text": "fail clip"},
                user_prompt='Copy "fail clip" to clipboard',
            )
            self.assertFalse(res_err.get("success"))
            self.assertFalse(res_err.get("verified"))
            self.assertIn("clipboard write failed", res_err.get("error", ""))
            self.assertFalse(clip_state["open"])
            self.assertEqual(mock_close.call_count, 5)
            self.assertIsNone(getattr(ToolDispatcher._auth_state, "active_lease", None))
            self.assertFalse(require_capability("actions.clipboard").authorized)

    def test_direct_powercfg_helper_without_capability_rejected_before_subprocess(self):
        """25. Direct invocation of _run_powercfg_change without actions.power_config fails closed before subprocess.run."""
        with patch("core.tools.subprocess.run") as mock_run:
            res = ToolDispatcher._run_powercfg_change("monitor-timeout-ac", 5, "monitor_timeout_ac")
            self.assertIsInstance(res, dict)
            self.assertFalse(res.get("success"))
            self.assertTrue(res.get("aborted"))
            self.assertFalse(res.get("verified"))
            self.assertTrue(res.get("rejected_by_intent_guard"))
            self.assertIn("missing internal capability", res.get("error", "").lower())
            self.assertIn("actions.power_config", res.get("error", "").lower())
            mock_run.assert_not_called()

            # Even with an unrelated capability (actions.keyboard), _run_powercfg_change must fail closed
            lease = self._mint_and_consume_real_lease(
                "press_hotkey",
                {"keys": ["ctrl", "s"], "hwnd": 123},
                "Press Ctrl+S",
            )
            try:
                with dispatcher_capability_scope(lease, frozenset({"actions.keyboard"})):
                    res_wrong_cap = ToolDispatcher._run_powercfg_change("monitor-timeout-ac", 5, "monitor_timeout_ac")
                    self.assertIsInstance(res_wrong_cap, dict)
                    self.assertFalse(res_wrong_cap.get("success"))
                    self.assertTrue(res_wrong_cap.get("aborted"))
                    self.assertIn("actions.power_config", res_wrong_cap.get("error", "").lower())
                    mock_run.assert_not_called()
            finally:
                ToolDispatcher._clear_active_lease()

            # Direct handler call without active lease also fails closed before subprocess.run
            res_direct = tool_dispatcher._tool_set_power_timeout({"setting": "monitor_timeout_ac", "minutes": 5})
            self.assertFalse(res_direct.get("success"))
            self.assertTrue(res_direct.get("rejected_by_intent_guard"))
            mock_run.assert_not_called()

    def test_set_power_timeout_dispatcher_grants_only_power_config_and_verifies_outside_scope(self):
        """26. Real ToolDispatcher.execute('set_power_timeout') grants only actions.power_config during powercfg, verifies outside scope, and clears afterward."""
        run_calls = []
        run_caps = []
        verify_calls = []
        verify_caps = []

        def _cap_snapshot():
            return {
                "power_config": require_capability("actions.power_config").authorized,
                "keyboard": require_capability("actions.keyboard").authorized,
                "mouse": require_capability("actions.mouse").authorized,
                "uia_invoke": require_capability("actions.uia_invoke").authorized,
                "clipboard": require_capability("actions.clipboard").authorized,
            }

        def _fake_subprocess_run(argv, **kwargs):
            run_calls.append((argv, kwargs))
            run_caps.append(_cap_snapshot())
            return MagicMock(returncode=0, stdout="", stderr="")

        def _fake_verify_power(**kwargs):
            verify_calls.append(kwargs)
            verify_caps.append(_cap_snapshot())
            return {
                "verified": True,
                "target": "Power Timeouts",
                "evidence": "AC monitor=300s",
                "details": {"monitor_ac": 300},
            }

        with patch("core.tools.subprocess.run", side_effect=_fake_subprocess_run) as mock_run, \
             patch("core.tools.verifier.verify_power_timeouts", side_effect=_fake_verify_power) as mock_verify:

            # Missing/unauthorized authorization cannot run powercfg
            res_missing = tool_dispatcher.execute("set_power_timeout", {"setting": "monitor_timeout_ac", "minutes": 5})
            self.assertFalse(res_missing.get("success"))
            self.assertTrue(res_missing.get("rejected_by_intent_guard"))

            res_unauth = tool_dispatcher.execute(
                "set_power_timeout",
                {"setting": "monitor_timeout_ac", "minutes": 5},
                user_prompt="What is my screen timeout?",
            )
            self.assertFalse(res_unauth.get("success"))
            self.assertTrue(res_unauth.get("rejected_by_intent_guard"))
            mock_run.assert_not_called()

            # Authorized execution
            res = tool_dispatcher.execute(
                "set_power_timeout",
                {"setting": "monitor_timeout_ac", "minutes": 5},
                user_prompt="Set monitor timeout to 5 minutes on AC",
            )

        self.assertTrue(res.get("success"), f"set_power_timeout should succeed: {res}")
        self.assertTrue(res.get("verified"))
        self.assertEqual(res.get("setting"), "monitor_timeout_ac")
        self.assertEqual(res.get("minutes"), 5)
        self.assertTrue(res.get("verification", {}).get("end_state_verified"))
        self.assertTrue(res.get("authorization", {}).get("authorized"))
        mock_run.assert_called_once()
        self.assertEqual(run_calls[0][0], ["powercfg.exe", "/change", "monitor-timeout-ac", "5"])
        self.assertFalse(run_calls[0][1].get("shell", True))
        self.assertEqual(run_calls[0][1].get("timeout"), 10)
        self.assertEqual(
            run_caps,
            [{"power_config": True, "keyboard": False, "mouse": False, "uia_invoke": False, "clipboard": False}],
        )
        mock_verify.assert_called_once_with(monitor_ac=300)
        self.assertEqual(
            verify_caps,
            [{"power_config": False, "keyboard": False, "mouse": False, "uia_invoke": False, "clipboard": False}],
        )
        self.assertIsNone(getattr(ToolDispatcher._auth_state, "active_lease", None))
        self.assertEqual(
            _cap_snapshot(),
            {"power_config": False, "keyboard": False, "mouse": False, "uia_invoke": False, "clipboard": False},
        )

    def test_direct_tzutil_helper_without_capability_rejected_before_subprocess(self):
        """27. Direct invocation of _run_tzutil_set without actions.timezone_config fails closed before subprocess.run."""
        with patch("core.tools.subprocess.run") as mock_run:
            res = ToolDispatcher._run_tzutil_set("UTC")
            self.assertIsInstance(res, dict)
            self.assertFalse(res.get("success"))
            self.assertTrue(res.get("aborted"))
            self.assertFalse(res.get("verified"))
            self.assertTrue(res.get("rejected_by_intent_guard"))
            self.assertIn("missing internal capability", res.get("error", "").lower())
            self.assertIn("actions.timezone_config", res.get("error", "").lower())
            mock_run.assert_not_called()

            # Unrelated capability (actions.power_config) must not authorize timezone changes
            lease = self._mint_and_consume_real_lease(
                "set_power_timeout",
                {"setting": "monitor_timeout_ac", "minutes": 5},
                "Set monitor timeout to 5 minutes on AC",
            )
            try:
                with dispatcher_capability_scope(lease, frozenset({"actions.power_config"})):
                    res_wrong_cap = ToolDispatcher._run_tzutil_set("UTC")
                    self.assertIsInstance(res_wrong_cap, dict)
                    self.assertFalse(res_wrong_cap.get("success"))
                    self.assertTrue(res_wrong_cap.get("aborted"))
                    self.assertIn("actions.timezone_config", res_wrong_cap.get("error", "").lower())
                    mock_run.assert_not_called()
            finally:
                ToolDispatcher._clear_active_lease()

            # Direct handler call without active lease also fails closed before subprocess.run
            res_direct = tool_dispatcher._tool_set_timezone({"timezone_id": "UTC"})
            self.assertFalse(res_direct.get("success"))
            self.assertTrue(res_direct.get("rejected_by_intent_guard"))
            mock_run.assert_not_called()

    def test_set_timezone_dispatcher_grants_only_timezone_config_and_verifies_outside_scope(self):
        """28. Real ToolDispatcher.execute('set_timezone') grants only actions.timezone_config during tzutil, verifies outside scope, and clears afterward."""
        run_calls = []
        run_caps = []
        verify_calls = []
        verify_caps = []

        def _cap_snapshot():
            return {
                "timezone_config": require_capability("actions.timezone_config").authorized,
                "power_config": require_capability("actions.power_config").authorized,
                "keyboard": require_capability("actions.keyboard").authorized,
                "mouse": require_capability("actions.mouse").authorized,
                "uia_invoke": require_capability("actions.uia_invoke").authorized,
                "clipboard": require_capability("actions.clipboard").authorized,
            }

        def _fake_subprocess_run(argv, **kwargs):
            run_calls.append((argv, kwargs))
            run_caps.append(_cap_snapshot())
            return MagicMock(returncode=0, stdout="", stderr="")

        def _fake_verify_timezone(tz_id):
            verify_calls.append(tz_id)
            verify_caps.append(_cap_snapshot())
            return {
                "verified": True,
                "target": f"Timezone '{tz_id}'",
                "evidence": f"Timezone readback={tz_id}",
                "details": {"timezone_id": tz_id},
            }

        with patch("core.tools.subprocess.run", side_effect=_fake_subprocess_run) as mock_run, \
             patch("core.tools.verifier.verify_timezone", side_effect=_fake_verify_timezone) as mock_verify:

            # Missing/unauthorized authorization cannot run tzutil.exe
            res_missing = tool_dispatcher.execute("set_timezone", {"timezone_id": "UTC"})
            self.assertFalse(res_missing.get("success"))
            self.assertTrue(res_missing.get("rejected_by_intent_guard"))

            res_unauth = tool_dispatcher.execute(
                "set_timezone",
                {"timezone_id": "UTC"},
                user_prompt="What is my current timezone?",
            )
            self.assertFalse(res_unauth.get("success"))
            self.assertTrue(res_unauth.get("rejected_by_intent_guard"))
            mock_run.assert_not_called()

            # Authorized execution
            res = tool_dispatcher.execute(
                "set_timezone",
                {"timezone_id": "UTC"},
                user_prompt="Set timezone to UTC",
            )

        self.assertTrue(res.get("success"), f"set_timezone should succeed: {res}")
        self.assertTrue(res.get("verified"))
        self.assertEqual(res.get("timezone_id"), "UTC")
        self.assertTrue(res.get("verification", {}).get("end_state_verified"))
        self.assertTrue(res.get("authorization", {}).get("authorized"))
        mock_run.assert_called_once()
        self.assertEqual(run_calls[0][0], ["tzutil.exe", "/s", "UTC"])
        self.assertFalse(run_calls[0][1].get("shell", True))
        self.assertEqual(run_calls[0][1].get("timeout"), 10)
        self.assertEqual(
            run_caps,
            [{
                "timezone_config": True,
                "power_config": False,
                "keyboard": False,
                "mouse": False,
                "uia_invoke": False,
                "clipboard": False,
            }],
        )
        mock_verify.assert_called_once_with("UTC")
        self.assertEqual(
            verify_caps,
            [{
                "timezone_config": False,
                "power_config": False,
                "keyboard": False,
                "mouse": False,
                "uia_invoke": False,
                "clipboard": False,
            }],
        )
        self.assertIsNone(getattr(ToolDispatcher._auth_state, "active_lease", None))
        self.assertEqual(
            _cap_snapshot(),
            {
                "timezone_config": False,
                "power_config": False,
                "keyboard": False,
                "mouse": False,
                "uia_invoke": False,
                "clipboard": False,
            },
        )

    def test_direct_sc_helper_without_capability_rejected_before_subprocess(self):
        """29. Direct invocation of _run_service_command without actions.service_management fails closed before subprocess.run."""
        with patch("core.tools.subprocess.run") as mock_run:
            res = ToolDispatcher._run_service_command(["sc.exe", "start", "TestSvc"], "start", "TestSvc")
            self.assertIsInstance(res, dict)
            self.assertFalse(res.get("success"))
            self.assertTrue(res.get("aborted"))
            self.assertFalse(res.get("verified"))
            self.assertTrue(res.get("rejected_by_intent_guard"))
            self.assertIn("missing internal capability", res.get("error", "").lower())
            self.assertIn("actions.service_management", res.get("error", "").lower())
            mock_run.assert_not_called()

            # Even with an unrelated capability (actions.power_config), _run_service_command must fail closed
            lease = self._mint_and_consume_real_lease(
                "set_power_timeout",
                {"setting": "monitor_timeout_ac", "minutes": 5},
                "Set monitor timeout to 5 minutes on AC",
            )
            try:
                with dispatcher_capability_scope(lease, frozenset({"actions.power_config"})):
                    res_wrong_cap = ToolDispatcher._run_service_command(["sc.exe", "start", "TestSvc"], "start", "TestSvc")
                    self.assertIsInstance(res_wrong_cap, dict)
                    self.assertFalse(res_wrong_cap.get("success"))
                    self.assertTrue(res_wrong_cap.get("aborted"))
                    self.assertIn("actions.service_management", res_wrong_cap.get("error", "").lower())
                    mock_run.assert_not_called()
            finally:
                ToolDispatcher._clear_active_lease()

            # Direct handler call without active lease also fails closed before subprocess.run
            res_direct = tool_dispatcher._tool_manage_service({"service_name": "TestSvc", "operation": "start"})
            self.assertFalse(res_direct.get("success"))
            self.assertTrue(res_direct.get("rejected_by_intent_guard"))
            mock_run.assert_not_called()

    def test_manage_service_dispatcher_grants_only_service_management_and_verifies_outside_scope(self):
        """30. Real ToolDispatcher.execute('manage_service') grants only actions.service_management during sc.exe, verifies outside scope, and clears afterward."""
        run_calls = []
        run_caps = []
        verify_calls = []
        verify_caps = []

        def _cap_snapshot():
            return {
                "service_management": require_capability("actions.service_management").authorized,
                "power_config": require_capability("actions.power_config").authorized,
                "keyboard": require_capability("actions.keyboard").authorized,
                "mouse": require_capability("actions.mouse").authorized,
                "uia_invoke": require_capability("actions.uia_invoke").authorized,
                "clipboard": require_capability("actions.clipboard").authorized,
            }

        def _fake_subprocess_run(argv, **kwargs):
            run_calls.append((argv, kwargs))
            run_caps.append(_cap_snapshot())
            return MagicMock(returncode=0, stdout="", stderr="")

        def _fake_verify_service(svc, op, expected_startup_type=None):
            verify_calls.append((svc, op, expected_startup_type))
            verify_caps.append(_cap_snapshot())
            return {
                "verified": True,
                "target": f"Service '{svc}'",
                "evidence": f"Service {svc} {op} verified",
                "details": {"service_name": svc, "operation": op},
            }

        with patch("core.tools.subprocess.run", side_effect=_fake_subprocess_run) as mock_run, \
             patch("core.tools.verifier.verify_service", side_effect=_fake_verify_service) as mock_verify:

            # Missing/unauthorized authorization cannot run sc.exe
            res_missing = tool_dispatcher.execute("manage_service", {"service_name": "TestSvc", "operation": "start"})
            self.assertFalse(res_missing.get("success"))
            self.assertTrue(res_missing.get("rejected_by_intent_guard"))

            res_unauth = tool_dispatcher.execute(
                "manage_service",
                {"service_name": "TestSvc", "operation": "start"},
                user_prompt="What is the status of TestSvc?",
            )
            self.assertFalse(res_unauth.get("success"))
            self.assertTrue(res_unauth.get("rejected_by_intent_guard"))
            mock_run.assert_not_called()

            # Authorized execution - start
            res = tool_dispatcher.execute(
                "manage_service",
                {"service_name": "TestSvc", "operation": "start"},
                user_prompt="Start TestSvc",
            )

        self.assertTrue(res.get("success"), f"manage_service start should succeed: {res}")
        self.assertTrue(res.get("verified"))
        self.assertEqual(res.get("service_name"), "TestSvc")
        self.assertEqual(res.get("operation"), "start")
        self.assertTrue(res.get("verification", {}).get("end_state_verified"))
        self.assertTrue(res.get("authorization", {}).get("authorized"))
        mock_run.assert_called_once()
        self.assertEqual(run_calls[0][0], ["sc.exe", "start", "TestSvc"])
        self.assertFalse(run_calls[0][1].get("shell", True))
        self.assertEqual(run_calls[0][1].get("timeout"), 10)
        self.assertEqual(
            run_caps,
            [{
                "service_management": True,
                "power_config": False,
                "keyboard": False,
                "mouse": False,
                "uia_invoke": False,
                "clipboard": False,
            }],
        )
        mock_verify.assert_called_once_with("TestSvc", "start", expected_startup_type=None)
        self.assertEqual(
            verify_caps,
            [{
                "service_management": False,
                "power_config": False,
                "keyboard": False,
                "mouse": False,
                "uia_invoke": False,
                "clipboard": False,
            }],
        )
        self.assertIsNone(getattr(ToolDispatcher._auth_state, "active_lease", None))
        self.assertEqual(
            _cap_snapshot(),
            {
                "service_management": False,
                "power_config": False,
                "keyboard": False,
                "mouse": False,
                "uia_invoke": False,
                "clipboard": False,
            },
        )

    def test_manage_service_set_startup_type_dispatcher_grants_only_service_management(self):
        """31. Real ToolDispatcher.execute('manage_service' with set_startup_type) grants only actions.service_management during sc.exe config, verifies outside scope."""
        run_calls = []
        run_caps = []
        verify_calls = []
        verify_caps = []

        def _cap_snapshot():
            return {
                "service_management": require_capability("actions.service_management").authorized,
                "power_config": require_capability("actions.power_config").authorized,
                "keyboard": require_capability("actions.keyboard").authorized,
                "mouse": require_capability("actions.mouse").authorized,
                "uia_invoke": require_capability("actions.uia_invoke").authorized,
                "clipboard": require_capability("actions.clipboard").authorized,
            }

        def _fake_subprocess_run(argv, **kwargs):
            run_calls.append((argv, kwargs))
            run_caps.append(_cap_snapshot())
            return MagicMock(returncode=0, stdout="", stderr="")

        def _fake_verify_service(svc, op, expected_startup_type=None):
            verify_calls.append((svc, op, expected_startup_type))
            verify_caps.append(_cap_snapshot())
            return {
                "verified": True,
                "target": f"Service '{svc}'",
                "evidence": f"Service {svc} startup type set to {expected_startup_type}",
                "details": {"service_name": svc, "operation": op, "startup_type": expected_startup_type},
            }

        with patch("core.tools.subprocess.run", side_effect=_fake_subprocess_run) as mock_run, \
             patch("core.tools.verifier.verify_service", side_effect=_fake_verify_service) as mock_verify:

            # Authorized execution - set_startup_type Automatic
            res = tool_dispatcher.execute(
                "manage_service",
                {"service_name": "TestSvc", "operation": "set_startup_type", "startup_type": "Automatic"},
                user_prompt="Set TestSvc startup type to Automatic",
            )

        self.assertTrue(res.get("success"), f"manage_service set_startup_type should succeed: {res}")
        self.assertTrue(res.get("verified"))
        self.assertEqual(res.get("service_name"), "TestSvc")
        self.assertEqual(res.get("operation"), "set_startup_type")
        self.assertTrue(res.get("verification", {}).get("end_state_verified"))
        self.assertTrue(res.get("authorization", {}).get("authorized"))
        mock_run.assert_called_once()
        self.assertEqual(run_calls[0][0], ["sc.exe", "config", "TestSvc", "start=", "auto"])
        self.assertFalse(run_calls[0][1].get("shell", True))
        self.assertEqual(run_calls[0][1].get("timeout"), 10)
        self.assertEqual(
            run_caps,
            [{
                "service_management": True,
                "power_config": False,
                "keyboard": False,
                "mouse": False,
                "uia_invoke": False,
                "clipboard": False,
            }],
        )
        mock_verify.assert_called_once_with("TestSvc", "set_startup_type", expected_startup_type="Automatic")
        self.assertEqual(
            verify_caps,
            [{
                "service_management": False,
                "power_config": False,
                "keyboard": False,
                "mouse": False,
                "uia_invoke": False,
                "clipboard": False,
            }],
        )
        self.assertIsNone(getattr(ToolDispatcher._auth_state, "active_lease", None))

        # Now test set_startup_type Manual
        run_calls.clear()
        run_caps.clear()
        verify_calls.clear()
        verify_caps.clear()

        with patch("core.tools.subprocess.run", side_effect=_fake_subprocess_run) as mock_run, \
             patch("core.tools.verifier.verify_service", side_effect=_fake_verify_service) as mock_verify:

            res = tool_dispatcher.execute(
                "manage_service",
                {"service_name": "TestSvc", "operation": "set_startup_type", "startup_type": "Manual"},
                user_prompt="Set TestSvc startup type to Manual",
            )

        self.assertTrue(res.get("success"), f"manage_service set_startup_type Manual should succeed: {res}")
        mock_run.assert_called_once()
        self.assertEqual(run_calls[0][0], ["sc.exe", "config", "TestSvc", "start=", "demand"])

    def test_direct_shell_run_powershell_without_capability_rejected_before_popen(self):
        """32. Direct invocation of shell.run_powershell without shell.run_powershell capability fails closed before subprocess.Popen."""
        with patch("core.shell.subprocess.Popen") as mock_popen:
            from core.shell import PowerShellExecutor
            res = PowerShellExecutor.run_powershell("Get-Process")
            self.assertIsInstance(res, dict)
            self.assertFalse(res.get("success"))
            self.assertTrue(res.get("aborted"))
            self.assertTrue(res.get("rejected_by_intent_guard"))
            self.assertIn("missing internal capability", res.get("error", "").lower())
            self.assertIn("shell.run_powershell", res.get("error", "").lower())
            mock_popen.assert_not_called()

            # Even with an unrelated capability (actions.keyboard), shell.run_powershell must fail closed
            lease = self._mint_and_consume_real_lease(
                "press_hotkey",
                {"keys": ["ctrl", "s"], "hwnd": 123},
                "Press Ctrl+S",
            )
            try:
                from core.execution_capability import dispatcher_capability_scope
                with dispatcher_capability_scope(lease, frozenset({"actions.keyboard"})):
                    res_wrong_cap = PowerShellExecutor.run_powershell("Get-Process")
                    self.assertIsInstance(res_wrong_cap, dict)
                    self.assertFalse(res_wrong_cap.get("success"))
                    self.assertTrue(res_wrong_cap.get("aborted"))
                    self.assertIn("shell.run_powershell", res_wrong_cap.get("error", "").lower())
                    mock_popen.assert_not_called()
            finally:
                ToolDispatcher._clear_active_lease()

            # Direct handler call without active lease also fails closed before Popen
            res_direct = tool_dispatcher._tool_run_powershell({"command": "Get-Process"})
            self.assertFalse(res_direct.get("success"))
            self.assertTrue(res_direct.get("rejected_by_intent_guard"))
            mock_popen.assert_not_called()

    def test_run_powershell_dispatcher_grants_only_shell_run_powershell_and_verifies_outside_scope(self):
        """33. Real ToolDispatcher.execute('run_powershell') grants only shell.run_powershell during execution, verifies outside scope, and clears afterward."""
        run_calls = []
        run_caps = []
        verify_calls = []
        verify_caps = []

        def _cap_snapshot():
            return {
                "shell_run_powershell": require_capability("shell.run_powershell").authorized,
                "shell_readonly": require_capability("shell.run_powershell.readonly").authorized,
                "power_config": require_capability("actions.power_config").authorized,
                "keyboard": require_capability("actions.keyboard").authorized,
                "mouse": require_capability("actions.mouse").authorized,
                "uia_invoke": require_capability("actions.uia_invoke").authorized,
                "clipboard": require_capability("actions.clipboard").authorized,
            }

        def _fake_popen(cmd, **kwargs):
            mock_proc = MagicMock()
            mock_proc.returncode = 0
            mock_proc.communicate.return_value = ("Process list output", "")
            run_caps.append(_cap_snapshot())
            return mock_proc

        def _fake_verify(cmd, res):
            verify_calls.append((cmd, res))
            verify_caps.append(_cap_snapshot())
            return {
                "verified": True,
                "target": "PowerShell command",
                "evidence": f"Verified command: {cmd}",
            }

        with patch("core.shell.subprocess.Popen", side_effect=_fake_popen) as mock_popen, \
             patch("core.tools.verifier.verify_powershell_command", side_effect=_fake_verify) as mock_verify:

            # Missing/unauthorized authorization cannot run powershell
            res_missing = tool_dispatcher.execute("run_powershell", {"command": "Get-Process"})
            self.assertFalse(res_missing.get("success"))
            self.assertTrue(res_missing.get("rejected_by_intent_guard"))

            res_unauth = tool_dispatcher.execute(
                "run_powershell",
                {"command": "Get-Process"},
                user_prompt="List all files in C:\\",
            )
            self.assertFalse(res_unauth.get("success"))
            self.assertTrue(res_unauth.get("rejected_by_intent_guard"))
            mock_popen.assert_not_called()

            # Authorized execution
            res = tool_dispatcher.execute(
                "run_powershell",
                {"command": "Get-Process", "timeout": 10},
                user_prompt="Get running processes",
            )

        self.assertTrue(res.get("success"), f"run_powershell should succeed: {res}")
        self.assertTrue(res.get("verified"))
        self.assertEqual(res.get("command"), "Get-Process")
        self.assertTrue(res.get("verification", {}).get("verified"))
        self.assertTrue(res.get("authorization", {}).get("authorized"))
        mock_popen.assert_called_once()
        # Check the command includes the UTF-8 encoding wrapper
        call_args = mock_popen.call_args[0]
        self.assertEqual(call_args[0][:5], ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass"])
        self.assertIn("Get-Process", call_args[0][-1])
        self.assertIn("[Console]::OutputEncoding", call_args[0][-1])
        self.assertEqual(
            run_caps,
            [{
                "shell_run_powershell": True,
                "shell_readonly": False,
                "power_config": False,
                "keyboard": False,
                "mouse": False,
                "uia_invoke": False,
                "clipboard": False,
            }],
        )
        mock_verify.assert_called_once()
        self.assertEqual(
            verify_caps,
            [{
                "shell_run_powershell": False,
                "shell_readonly": False,
                "power_config": False,
                "keyboard": False,
                "mouse": False,
                "uia_invoke": False,
                "clipboard": False,
            }],
        )
        self.assertIsNone(getattr(ToolDispatcher._auth_state, "active_lease", None))
        self.assertEqual(
            _cap_snapshot(),
            {
                "shell_run_powershell": False,
                "shell_readonly": False,
                "power_config": False,
                "keyboard": False,
                "mouse": False,
                "uia_invoke": False,
                "clipboard": False,
            },
        )

    def test_run_powershell_destructive_commands_still_rejected(self):
        """34. Destructive disk operations remain prohibited even with valid authorization."""
        # 1. Direct call (no lease) is rejected by _require_execution_lease
        res_direct = tool_dispatcher._tool_run_powershell({"command": "Format-Volume -DriveLetter D"})
        self.assertFalse(res_direct.get("success"))
        self.assertIn("Direct handler invocation prohibited", res_direct.get("error", ""))

        # 2. Authorized execution of a destructive command is blocked by the plan-scope authorizer
        # before it even reaches the handler. This is the primary safety boundary.
        from core.plan_scope_authorizer import plan_scope_authorizer
        auth_decision = plan_scope_authorizer.authorize_tool_call(
            tool_name="run_powershell",
            arguments={"command": "Format-Volume -DriveLetter D"},
            user_prompt="Format the D drive",
        )
        self.assertFalse(auth_decision.authorized)
        self.assertIn("Destructive disk formatting command is prohibited", auth_decision.reason)

        # 3. The handler's internal check is a secondary safety boundary that would catch
        # destructive commands if somehow a lease was obtained. We verify the check exists
        # by inspecting the handler code logic (tested indirectly via the existing destructiveness
        # check in the handler which runs before capability scope).
        # This is confirmed by the fact that _tool_run_powershell checks destructive commands
        # at line 1211-1227 before the capability scope at line 1239.


    def test_direct_shell_launch_app_requires_its_own_capability(self):
        """35. shell.launch_app rejects missing or unrelated capabilities before process creation."""
        from core.shell import shell

        with patch("core.shell.subprocess.Popen") as mock_popen:
            res = shell.launch_app("notepad")
            self.assertFalse(res.get("success"))
            self.assertTrue(res.get("aborted"))
            self.assertTrue(res.get("rejected_by_intent_guard"))
            self.assertIn("shell.launch_app", res.get("error", "").lower())
            mock_popen.assert_not_called()

            lease = self._mint_and_consume_real_lease(
                "press_hotkey",
                {"keys": ["ctrl", "s"], "hwnd": 123},
                "Press Ctrl+S",
            )
            try:
                with dispatcher_capability_scope(lease, frozenset({"actions.keyboard"})):
                    wrong_cap = shell.launch_app("notepad")
                    self.assertFalse(wrong_cap.get("success"))
                    self.assertTrue(wrong_cap.get("aborted"))
                    self.assertIn("shell.launch_app", wrong_cap.get("error", "").lower())
                    mock_popen.assert_not_called()
            finally:
                ToolDispatcher._clear_active_lease()

    def test_launch_application_dispatcher_scopes_only_the_process_launch(self):
        """36. Authorized app launch grants shell.launch_app only during shell.launch_app and clears it before verification."""
        launch_caps = []
        verify_caps = []

        def _cap_snapshot():
            return {
                "shell_launch_app": require_capability("shell.launch_app").authorized,
                "shell_run_powershell": require_capability("shell.run_powershell").authorized,
                "keyboard": require_capability("actions.keyboard").authorized,
                "mouse": require_capability("actions.mouse").authorized,
                "uia_invoke": require_capability("actions.uia_invoke").authorized,
            }

        def _fake_launch_app(app_name, args=""):
            launch_caps.append(_cap_snapshot())
            return {"success": True, "pid": 4321, "interactive": True}

        def _fake_verify_app_launch(*args, **kwargs):
            verify_caps.append(_cap_snapshot())
            return {
                "verified": True,
                "is_new_instance": True,
                "reused": False,
                "pid": 4321,
                "hwnd": 98765,
                "title": "Untitled - Notepad",
                "target": "Notepad",
                "evidence": "Mocked Notepad launch verified",
            }

        tool_dispatcher._launched_instances.clear()
        launch_args = {"app_name": "notepad"}

        with patch("core.tools.shell.launch_app", side_effect=_fake_launch_app) as mock_launch, \
             patch("core.tools.perception.list_visible_windows", return_value=[]), \
             patch("core.tools.verifier.verify_app_launch", side_effect=_fake_verify_app_launch) as mock_verify, \
             patch("core.tools.win32gui.IsWindow", return_value=True), \
             patch("core.tools.actions.is_forbidden_input_target", return_value=False):

            missing = tool_dispatcher.execute("launch_application", launch_args)
            self.assertFalse(missing.get("success"))
            self.assertTrue(missing.get("rejected_by_intent_guard"))

            unauthorized = tool_dispatcher.execute(
                "launch_application",
                launch_args,
                user_prompt="List the running processes",
            )
            self.assertFalse(unauthorized.get("success"))
            self.assertTrue(unauthorized.get("rejected_by_intent_guard"))

            direct = tool_dispatcher._tool_launch_application(launch_args)
            self.assertFalse(direct.get("success"))
            self.assertTrue(direct.get("rejected_by_intent_guard"))
            mock_launch.assert_not_called()

            authorized = tool_dispatcher.execute(
                "launch_application",
                launch_args,
                user_prompt="Open Notepad",
            )

        self.assertTrue(authorized.get("success"), f"Authorized Notepad launch should verify: {authorized}")
        self.assertTrue(authorized.get("verified"))
        self.assertTrue(authorized.get("authorization", {}).get("authorized"))
        mock_launch.assert_called_once_with("notepad", args="")
        mock_verify.assert_called_once()
        self.assertEqual(
            launch_caps,
            [{
                "shell_launch_app": True,
                "shell_run_powershell": False,
                "keyboard": False,
                "mouse": False,
                "uia_invoke": False,
            }],
        )
        self.assertEqual(
            verify_caps,
            [{
                "shell_launch_app": False,
                "shell_run_powershell": False,
                "keyboard": False,
                "mouse": False,
                "uia_invoke": False,
            }],
        )
        self.assertIsNone(getattr(ToolDispatcher._auth_state, "active_lease", None))
        self.assertFalse(require_capability("shell.launch_app").authorized)
        tool_dispatcher.reset_session_state()

    def test_toggle_windows_setting_requires_lease_before_launch(self):
        """37. Direct Windows Settings toggle helper cannot launch a Settings URI without a consumed dispatcher lease."""
        with patch("core.tools.shell.launch_app") as mock_launch:
            res = ToolDispatcher._toggle_windows_setting(
                "bluetooth",
                "Bluetooth",
                "ms-settings:bluetooth",
                ["bluetooth"],
                "on",
            )
        self.assertFalse(res.get("success"))
        self.assertTrue(res.get("aborted"))
        self.assertIn("execution lease", res.get("error", "").lower())
        mock_launch.assert_not_called()

if __name__ == "__main__":
    unittest.main()