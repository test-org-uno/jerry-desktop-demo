import os
import sys
import time
import subprocess
import unittest
import win32gui
import win32con
import ctypes
from ctypes import wintypes

# Ensure root directory is in sys.path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from core.verifier import verifier
from core.tools import tool_dispatcher
from core.actions import actions

user32 = ctypes.windll.user32

class TestDeterministicVerifier(unittest.TestCase):
    """
    Unit and integration tests for deterministic window verification:
    - Minimize verification via Win32 IsIconic(hwnd)
    - Maximize verification via Win32 IsZoomed(hwnd)
    - Close verification via Win32 not IsWindow(hwnd)
    - Handling invalid HWNDs (0, negative, nonexistent, non-int)
    - Verification timeouts
    - Preservation of original HWND in manage_window tool
    """

    @classmethod
    def setUpClass(cls):
        from core.shell import shell
        from core.perception import perception
        from core.actions import actions
        # Spawn a live Notepad window on interactive desktop
        res = shell.launch_app("notepad.exe")
        cls.process_pid = res.get("pid")
        cls.hwnd = None
        start = time.time()
        while time.time() - start < 5.0:
            wins = perception.list_visible_windows(exclude_empty_titles=True)
            for w in wins:
                t = (w.get("title") or "").lower()
                c = (w.get("class_name") or "").lower()
                if "notepad" in t or "untitled" in t or "notepad" in c:
                    cls.hwnd = w.get("hwnd")
                    break
            if cls.hwnd:
                break
            time.sleep(0.2)

        if not cls.hwnd:
            raise RuntimeError("Failed to spawn Notepad window for testing")

        actions.restore_window(cls.hwnd)
        time.sleep(0.3)

    @classmethod
    def tearDownClass(cls):
        from core.actions import actions
        if cls.hwnd and win32gui.IsWindow(cls.hwnd):
            actions.close_window(cls.hwnd)
        if hasattr(cls, "process_pid") and cls.process_pid:
            try:
                import psutil
                p = psutil.Process(cls.process_pid)
                p.terminate()
            except Exception:
                pass

    def test_01_minimize_verification(self):
        """Verify that minimize directly calls Win32 IsIconic(hwnd) and returns True."""
        self.assertTrue(win32gui.IsWindow(self.hwnd), "Test window must exist")
        # Ensure it is restored first
        win32gui.ShowWindow(self.hwnd, win32con.SW_RESTORE)
        time.sleep(0.3)

        # Minimize the window
        actions.minimize_window(self.hwnd)

        # Verify via verifier
        result = verifier.verify_window_state(self.hwnd, "minimize", timeout=2.0)

        self.assertTrue(result["verified"], f"Minimize verification failed: {result}")
        self.assertEqual(result["action"], "minimize")
        self.assertEqual(result["hwnd"], self.hwnd)
        self.assertIn("IsIconic", result["evidence"])
        self.assertTrue(result["details"]["is_iconic"])
        self.assertIsNone(result["error"])

        # Direct Win32 double-check
        self.assertTrue(bool(user32.IsIconic(self.hwnd)))

    def test_02_maximize_verification(self):
        """Verify that maximize directly calls Win32 IsZoomed(hwnd) and returns True."""
        self.assertTrue(win32gui.IsWindow(self.hwnd), "Test window must exist")

        # Maximize the window
        actions.maximize_window(self.hwnd)

        # Verify via verifier
        result = verifier.verify_window_state(self.hwnd, "maximize", timeout=2.0)

        self.assertTrue(result["verified"], f"Maximize verification failed: {result}")
        self.assertEqual(result["action"], "maximize")
        self.assertEqual(result["hwnd"], self.hwnd)
        self.assertIn("IsZoomed", result["evidence"])
        self.assertTrue(result["details"]["is_zoomed"])
        self.assertIsNone(result["error"])

        # Direct Win32 double-check
        self.assertTrue(bool(user32.IsZoomed(self.hwnd)))

    def test_03_manage_window_preserves_hwnd(self):
        """Verify that manage_window tool preserves original HWND and returns structured verification."""
        self.assertTrue(win32gui.IsWindow(self.hwnd), "Test window must exist")

        tool_result = tool_dispatcher.execute("manage_window", {
            "action": "minimize",
            "hwnd": self.hwnd
        })

        self.assertTrue(tool_result["success"])
        self.assertTrue(tool_result["verified"])
        self.assertEqual(tool_result["hwnd"], self.hwnd, "Original HWND must be preserved")
        self.assertEqual(tool_result["action"], "minimize")
        self.assertIn("verification", tool_result)
        self.assertTrue(tool_result["verification"]["verified"])
        self.assertEqual(tool_result["verification"]["hwnd"], self.hwnd)

    def test_04_invalid_hwnds(self):
        """Verify structured failure handling for invalid, 0, negative, and nonexistent HWNDs."""
        # Case A: hwnd = 0
        r_zero = verifier.verify_window_state(0, "minimize")
        self.assertFalse(r_zero["verified"])
        self.assertEqual(r_zero["error"], "Invalid HWND")

        # Case B: hwnd = -1
        r_neg = verifier.verify_window_state(-1, "minimize")
        self.assertFalse(r_neg["verified"])
        self.assertEqual(r_neg["error"], "Invalid HWND")

        # Case C: non-int hwnd
        r_none = verifier.verify_window_state(None, "minimize")
        self.assertFalse(r_none["verified"])
        self.assertEqual(r_none["error"], "Invalid HWND")

        # Case D: nonexistent HWND (99999999)
        r_nonexist = verifier.verify_window_state(99999999, "minimize")
        self.assertFalse(r_nonexist["verified"])
        self.assertEqual(r_nonexist["error"], "Window not found")
        self.assertIn("does not reference an active window", r_nonexist["evidence"])

    def test_05_verification_timeout(self):
        """Verify that verifier returns timeout error when expected state is not reached."""
        self.assertTrue(win32gui.IsWindow(self.hwnd), "Test window must exist")
        # Restore window so it is definitely NOT minimized
        win32gui.ShowWindow(self.hwnd, win32con.SW_RESTORE)
        time.sleep(0.3)
        self.assertFalse(bool(user32.IsIconic(self.hwnd)))

        # Expect minimize with short timeout (0.2s) without minimizing
        start = time.time()
        result = verifier.verify_window_state(self.hwnd, "minimize", timeout=0.2)
        elapsed = time.time() - start

        self.assertFalse(result["verified"])
        self.assertEqual(result["error"], "Verification timed out")
        self.assertFalse(result["details"]["is_iconic"])
        self.assertGreaterEqual(elapsed, 0.18)

    def test_06_close_verification(self):
        """Verify that close verifies not IsWindow(hwnd) returning False."""
        self.assertTrue(bool(user32.IsWindow(self.hwnd)), "Self hwnd must be valid")

        # Close via tool
        tool_res = tool_dispatcher.execute("manage_window", {
            "action": "close",
            "hwnd": self.hwnd
        })

        self.assertTrue(tool_res["success"])
        self.assertTrue(tool_res["verified"])
        self.assertEqual(tool_res["hwnd"], self.hwnd)
        self.assertFalse(tool_res["verification"]["details"]["is_window"])
        self.assertFalse(bool(user32.IsWindow(self.hwnd)))

if __name__ == "__main__":
    unittest.main(verbosity=2)
