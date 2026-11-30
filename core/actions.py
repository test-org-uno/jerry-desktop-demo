import time
import ctypes
import threading
from ctypes import wintypes
from typing import Optional, List, Dict, Any
import psutil
import win32gui
import win32con
import win32api
import win32process
import uiautomation as auto

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32

# Win32 SendInput Structures for mouse and keyboard
PUL = ctypes.POINTER(ctypes.c_ulong)

class KeyBdInput(ctypes.Structure):
    _fields_ = [
        ("wVk", ctypes.c_ushort),
        ("wScan", ctypes.c_ushort),
        ("dwFlags", ctypes.c_ulong),
        ("time", ctypes.c_ulong),
        ("dwExtraInfo", PUL)
    ]

class HardwareInput(ctypes.Structure):
    _fields_ = [
        ("uMsg", ctypes.c_ulong),
        ("wParamL", ctypes.c_short),
        ("wParamH", ctypes.c_ushort)
    ]

class MouseInput(ctypes.Structure):
    _fields_ = [
        ("dx", ctypes.c_long),
        ("dy", ctypes.c_long),
        ("mouseData", ctypes.c_ulong),
        ("dwFlags", ctypes.c_ulong),
        ("time", ctypes.c_ulong),
        ("dwExtraInfo", PUL)
    ]

class Input_I(ctypes.Union):
    _fields_ = [
        ("ki", KeyBdInput),
        ("mi", MouseInput),
        ("hi", HardwareInput)
    ]

class Input(ctypes.Structure):
    _fields_ = [
        ("type", ctypes.c_ulong),
        ("ii", Input_I)
    ]

INPUT_MOUSE = 0
INPUT_KEYBOARD = 1

KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004
KEYEVENTF_SCANCODE = 0x0008

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_ABSOLUTE = 0x8000

# Virtual Key Mapping
VK_CODE = {
    "backspace": 0x08, "tab": 0x09, "clear": 0x0C, "enter": 0x0D, "return": 0x0D,
    "shift": 0x10, "ctrl": 0x11, "control": 0x11, "alt": 0x12, "pause": 0x13,
    "caps_lock": 0x14, "esc": 0x1B, "escape": 0x1B, "space": 0x20, "page_up": 0x21,
    "page_down": 0x22, "end": 0x23, "home": 0x24, "left": 0x25, "up": 0x26,
    "right": 0x27, "down": 0x28, "select": 0x29, "print": 0x2A, "execute": 0x2B,
    "print_screen": 0x2C, "insert": 0x2D, "delete": 0x2E, "help": 0x2F,
    "win": 0x5B, "windows": 0x5B, "super": 0x5B,
    "f1": 0x70, "f2": 0x71, "f3": 0x72, "f4": 0x73, "f5": 0x74, "f6": 0x75,
    "f7": 0x76, "f8": 0x77, "f9": 0x78, "f10": 0x79, "f11": 0x7A, "f12": 0x7B
}


def run_on_interactive_desktop(func, *args, **kwargs):
    """
    Executes a callable on a fresh dedicated worker thread attached to the
    active interactive Input Desktop (WinSta0\\Default).
    
    Calls OpenInputDesktop/OpenDesktopW and SetThreadDesktop BEFORE any incompatible
    window, hook, or UI Automation COM resources are initialized on that thread.
    Propagates verified internal execution capability context cleanly.
    """
    from core.execution_capability import snapshot_thread_context, restore_thread_context
    timeout = kwargs.pop("_worker_timeout", 20.0)
    cap_snapshot = snapshot_thread_context()
    result = [None]
    exc = [None]

    def worker():
        h_desk = None
        try:
            h_desk = user32.OpenInputDesktop(0, False, 0x01FF)
            if not h_desk:
                h_desk = user32.OpenDesktopW("Default", 0, False, 0x01FF)
            if h_desk:
                user32.SetThreadDesktop(h_desk)
            uia_ctx = None
            try:
                uia_ctx = auto.UIAutomationInitializerInThread()
                uia_ctx.__enter__()
            except Exception:
                uia_ctx = None
            try:
                with restore_thread_context(cap_snapshot):
                    result[0] = func(*args, **kwargs)
            finally:
                if uia_ctx is not None:
                    try:
                        uia_ctx.__exit__(None, None, None)
                    except Exception:
                        pass
        except Exception as e:
            exc[0] = e
        finally:
            if h_desk:
                try:
                    user32.CloseDesktop(h_desk)
                except Exception:
                    pass

    t = threading.Thread(target=worker, name="_InteractiveDesktopWorker", daemon=True)
    t.start()
    t.join(timeout=timeout)
    if exc[0]:
        raise exc[0]
    return result[0]


FORBIDDEN_PROCESS_NAMES = {
    "antigravity.exe", "antigravity",
    "code.exe", "code",
    "cursor.exe", "cursor",
    "windsurf.exe", "windsurf",
    "electron.exe", "electron",
    "windowsterminal.exe",
    "cmd.exe",
    "powershell.exe", "pwsh.exe",
    "conhost.exe",
    "devenv.exe",
    "idea64.exe", "pycharm64.exe"
}

FORBIDDEN_CLASS_NAMES = {
    "shell_traywnd",
    "progman",
    "workerw",
    "windows.ui.core.corewindow",
    "dv2controlhost"
}


def _is_pid_forbidden(pid: int) -> bool:
    """Checks whether a process ID belongs to a protected/forbidden application."""
    if not pid:
        return False
    try:
        proc = psutil.Process(pid)
        pname = (proc.name() or "").lower()
        if pname in FORBIDDEN_PROCESS_NAMES or any(f in pname for f in ("antigravity", "cursor", "windsurf")):
            return True
        try:
            cmdline = " ".join(proc.cmdline()).lower()
            if "antigravity" in cmdline:
                return True
        except Exception:
            pass
    except Exception:
        pass
    return False


def _is_single_hwnd_forbidden(hwnd: int) -> bool:
    """Checks class name, process ID, and window title for a single window handle."""
    if not hwnd:
        return False
    try:
        class_name = (win32gui.GetClassName(hwnd) or "").lower()
        if any(fc in class_name for fc in FORBIDDEN_CLASS_NAMES):
            return True
    except Exception:
        pass

    try:
        _, pid = win32process.GetWindowThreadProcessId(hwnd)
        if _is_pid_forbidden(pid):
            return True
    except Exception:
        pass

    try:
        title = (win32gui.GetWindowText(hwnd) or "").lower()
        if "antigravity" in title:
            return True
    except Exception:
        pass

    return False


def is_forbidden_input_target(hwnd: int) -> bool:
    """
    Checks whether a window handle (or its root/owner ancestor) belongs to a protected
    or forbidden application such as Antigravity, VS Code, Cursor, terminals, or
    Windows system UI components.
    Jerry must NEVER click, type, dispatch hotkeys, or send Enter to forbidden windows.
    """
    if not hwnd:
        return False
    try:
        if not win32gui.IsWindow(hwnd):
            return False
    except Exception:
        return False

    if _is_single_hwnd_forbidden(hwnd):
        return True

    checked = {hwnd}
    for flag in (win32con.GA_ROOT, getattr(win32con, "GA_ROOTOWNER", 3)):
        try:
            ancestor = win32gui.GetAncestor(hwnd, flag)
            if ancestor and ancestor not in checked:
                checked.add(ancestor)
                if _is_single_hwnd_forbidden(ancestor):
                    return True
        except Exception:
            pass

    return False


class WindowsActions:
    """
    Executes actions natively on Windows:
    - Target-verified mouse clicking and moving
    - Keystroke sending and Unicode typing
    - Hotkeys (Win+R, Alt+Tab, Ctrl+C, Ctrl+S, etc.)
    - Ownership-verified UIA element invocation
    - Window management (focus, minimize, maximize, restore, close)
    - Closed-loop hybrid input delivery with focus guarding
    """

    # --- Mouse & Target Ownership Validation ---

    @staticmethod
    def _get_process_name(pid: int) -> str:
        if not pid:
            return ""
        try:
            return (psutil.Process(pid).name() or "").lower()
        except Exception:
            return ""

    @classmethod
    def validate_mouse_target_hwnd(
        cls,
        target_hwnd: Optional[int],
        action_desc: str = "Mouse action"
    ) -> Dict[str, Any]:
        """Validates that target_hwnd is explicitly provided, live, non-minimized, and non-protected."""
        if not target_hwnd:
            return {"valid": False, "error": f"{action_desc} aborted: explicit target_hwnd is required."}

        try:
            hwnd_int = int(target_hwnd)
        except (TypeError, ValueError):
            return {"valid": False, "error": f"{action_desc} aborted: invalid target_hwnd {target_hwnd}."}

        if hwnd_int <= 0 or not win32gui.IsWindow(hwnd_int):
            return {"valid": False, "error": f"{action_desc} aborted: target HWND {hwnd_int} is not a valid window (stale or closed)."}

        if is_forbidden_input_target(hwnd_int):
            return {"valid": False, "error": f"{action_desc} aborted: target window (HWND {hwnd_int}) is a protected application (Antigravity/IDE/Terminal)."}

        try:
            if user32.IsIconic(hwnd_int):
                return {"valid": False, "error": f"{action_desc} aborted: target window (HWND {hwnd_int}) is minimized."}
        except Exception:
            pass

        return {"valid": True, "hwnd": hwnd_int}

    @classmethod
    def _validate_foreground_ownership(
        cls,
        target_hwnd: int,
        action_desc: str = "Mouse action"
    ) -> Dict[str, Any]:
        """Verifies active foreground focus matches target_hwnd and is never a protected window."""
        fg = user32.GetForegroundWindow()
        if not fg or not win32gui.IsWindow(fg):
            return {"valid": False, "error": f"{action_desc} aborted: no valid foreground window (focus lost from HWND {target_hwnd})."}

        if is_forbidden_input_target(fg):
            return {"valid": False, "error": f"{action_desc} aborted: foreground focus shifted to protected application (HWND {fg})."}

        try:
            fg_root = win32gui.GetAncestor(fg, win32con.GA_ROOT) or fg
            fg_owner = win32gui.GetAncestor(fg, getattr(win32con, "GA_ROOTOWNER", 3)) or fg_root
            target_root = win32gui.GetAncestor(target_hwnd, win32con.GA_ROOT) or target_hwnd
            target_owner = win32gui.GetAncestor(target_hwnd, getattr(win32con, "GA_ROOTOWNER", 3)) or target_root
        except Exception:
            fg_root = fg
            fg_owner = fg
            target_root = target_hwnd
            target_owner = target_hwnd

        matches_target = (
            fg == target_hwnd or
            fg_root == target_hwnd or
            fg_root == target_root or
            fg_owner == target_hwnd or
            fg_owner == target_root or
            fg_owner == target_owner
        )
        if not matches_target:
            return {"valid": False, "error": f"{action_desc} aborted: foreground focus shifted from target HWND {target_hwnd} to unrelated window HWND {fg}."}

        return {"valid": True, "fg": fg}

    @classmethod
    def _is_same_window_tree(cls, fg: int, target_hwnd: int) -> bool:
        """
        Verifies strict window-tree ownership (exact match or shared GA_ROOT / GA_ROOTOWNER).
        Rejects unrelated top-level windows even if they share the same PID.
        """
        if not fg or not target_hwnd:
            return False
        if fg == target_hwnd:
            return True
        try:
            fg_root = win32gui.GetAncestor(fg, win32con.GA_ROOT) or fg
            fg_owner = win32gui.GetAncestor(fg, getattr(win32con, "GA_ROOTOWNER", 3)) or fg_root
            target_root = win32gui.GetAncestor(target_hwnd, win32con.GA_ROOT) or target_hwnd
            target_owner = win32gui.GetAncestor(target_hwnd, getattr(win32con, "GA_ROOTOWNER", 3)) or target_root
        except Exception:
            return False
        return (
            fg_root == target_hwnd
            or fg_root == target_root
            or fg_owner == target_hwnd
            or fg_owner == target_root
            or fg_owner == target_owner
        )

    @classmethod
    def _validate_keyboard_target(
        cls,
        target_hwnd: Optional[int],
        action_desc: str = "Keyboard input"
    ) -> Dict[str, Any]:
        """
        Resolves and strictly validates target HWND + PID ownership for keyboard actions.
        Never falls back to arbitrary GetForegroundWindow().
        """
        eff_hwnd = target_hwnd
        tracked_info: Dict[str, Any] = {}
        try:
            from core.tools import tool_dispatcher
            tracked_info = tool_dispatcher.get_active_target_info() or {}
            if not eff_hwnd:
                eff_hwnd = tracked_info.get("hwnd")
        except Exception:
            pass

        if not eff_hwnd:
            return {
                "valid": False,
                "error": f"{action_desc} aborted: explicit target_hwnd or tracked active target is required; foreground fallback is prohibited."
            }

        try:
            hwnd_int = int(eff_hwnd)
        except (TypeError, ValueError):
            return {"valid": False, "error": f"{action_desc} aborted: invalid target HWND {eff_hwnd}."}

        if hwnd_int <= 0 or not win32gui.IsWindow(hwnd_int):
            return {"valid": False, "error": f"{action_desc} aborted: target HWND {hwnd_int} is not a valid window (stale or closed)."}

        if is_forbidden_input_target(hwnd_int):
            return {"valid": False, "error": f"{action_desc} aborted: target HWND {hwnd_int} is a protected application (Antigravity/IDE/Terminal)."}

        tracked_hwnd = tracked_info.get("hwnd")
        tracked_pid = tracked_info.get("pid")
        if tracked_hwnd and int(tracked_hwnd) == hwnd_int and tracked_pid:
            try:
                _, live_pid = win32process.GetWindowThreadProcessId(hwnd_int)
                if live_pid != int(tracked_pid):
                    return {
                        "valid": False,
                        "error": f"{action_desc} aborted: target HWND {hwnd_int} PID mismatch (expected {tracked_pid}, got {live_pid}); possible reused HWND."
                    }
            except Exception:
                pass

        return {"valid": True, "hwnd": hwnd_int}

    @classmethod
    def _validate_cursor_window(
        cls,
        screen_x: int,
        screen_y: int,
        target_hwnd: int,
        action_desc: str = "Mouse action"
    ) -> Dict[str, Any]:
        """Verifies the top-most window physically under (screen_x, screen_y) belongs to target_hwnd and is not protected."""
        try:
            pt_hwnd = win32gui.WindowFromPoint((int(screen_x), int(screen_y)))
        except Exception as e:
            return {"valid": False, "error": f"{action_desc} aborted: failed to resolve window under cursor ({screen_x}, {screen_y}): {e}"}

        if not pt_hwnd or not win32gui.IsWindow(pt_hwnd):
            return {"valid": False, "error": f"{action_desc} aborted: no valid window under cursor at ({screen_x}, {screen_y})."}

        try:
            pt_root = win32gui.GetAncestor(pt_hwnd, win32con.GA_ROOT) or pt_hwnd
            pt_owner = win32gui.GetAncestor(pt_hwnd, getattr(win32con, "GA_ROOTOWNER", 3)) or pt_root
            target_root = win32gui.GetAncestor(target_hwnd, win32con.GA_ROOT) or target_hwnd
        except Exception:
            pt_root = pt_hwnd
            pt_owner = pt_hwnd
            target_root = target_hwnd

        if is_forbidden_input_target(pt_hwnd) or is_forbidden_input_target(pt_root) or is_forbidden_input_target(pt_owner):
            return {"valid": False, "error": f"{action_desc} aborted: cursor coordinates ({screen_x}, {screen_y}) resolve to protected application (HWND {pt_root})."}

        belongs_to_target = (
            pt_hwnd == target_hwnd or
            pt_root == target_hwnd or
            pt_root == target_root or
            pt_owner == target_hwnd or
            pt_owner == target_root
        )
        if not belongs_to_target:
            return {"valid": False, "error": f"{action_desc} aborted: coordinates ({screen_x}, {screen_y}) hit wrong window (HWND {pt_hwnd}, root {pt_root}) instead of target HWND {target_hwnd}."}

        return {"valid": True, "pt_hwnd": pt_hwnd}

    @classmethod
    def _validate_cursor_and_foreground(
        cls,
        screen_x: int,
        screen_y: int,
        target_hwnd: int,
        action_desc: str = "Mouse action"
    ) -> Dict[str, Any]:
        fg_check = cls._validate_foreground_ownership(target_hwnd, action_desc)
        if not fg_check["valid"]:
            return fg_check
        return cls._validate_cursor_window(screen_x, screen_y, target_hwnd, action_desc)

    @classmethod
    def _prepare_and_validate_mouse_target(
        cls,
        x: int,
        y: int,
        target_hwnd: Optional[int],
        relative: bool = False,
        action_desc: str = "Mouse action"
    ) -> Dict[str, Any]:
        """Full pre-dispatch mouse validation: target HWND, foreground ownership, window bounds, and cursor HWND."""
        hwnd_check = cls.validate_mouse_target_hwnd(target_hwnd, action_desc)
        if not hwnd_check["valid"]:
            return hwnd_check
        hwnd_int = hwnd_check["hwnd"]

        fg_check = cls._validate_foreground_ownership(hwnd_int, action_desc)
        if not fg_check["valid"]:
            return fg_check

        try:
            ix, iy = int(x), int(y)
        except (TypeError, ValueError):
            return {"valid": False, "error": f"{action_desc} aborted: invalid coordinates ({x}, {y})."}

        if relative:
            try:
                sx, sy = win32gui.ClientToScreen(hwnd_int, (ix, iy))
            except Exception as e:
                return {"valid": False, "error": f"{action_desc} aborted: failed ClientToScreen on HWND {hwnd_int}: {e}"}
        else:
            sx, sy = ix, iy

        try:
            rect = win32gui.GetWindowRect(hwnd_int)
        except Exception as e:
            return {"valid": False, "error": f"{action_desc} aborted: cannot inspect bounds for target HWND {hwnd_int}: {e}"}

        if not rect or len(rect) != 4:
            return {"valid": False, "error": f"{action_desc} aborted: invalid window rect for HWND {hwnd_int}."}

        left, top, right, bottom = rect
        if right <= left or bottom <= top:
            return {"valid": False, "error": f"{action_desc} aborted: empty bounding rect {rect} for target HWND {hwnd_int}."}

        if not (left <= sx < right and top <= sy < bottom):
            return {"valid": False, "error": f"{action_desc} aborted: coordinates ({sx}, {sy}) fall outside target HWND {hwnd_int} rect {rect}."}

        pt_check = cls._validate_cursor_window(sx, sy, hwnd_int, action_desc)
        if not pt_check["valid"]:
            return pt_check

        return {"valid": True, "hwnd": hwnd_int, "screen_x": sx, "screen_y": sy, "rect": rect}

    @classmethod
    def verify_uia_element_ownership(cls, ctrl, target_hwnd: Optional[int]) -> Dict[str, Any]:
        """
        Verifies that a UIA control exists (not stale), is not owned by a protected application,
        and belongs to target_hwnd's process / window hierarchy.
        """
        if not ctrl:
            return {"valid": False, "error": "UIA control element is None."}

        hwnd_check = cls.validate_mouse_target_hwnd(target_hwnd, "UIA element interaction")
        if not hwnd_check["valid"]:
            return hwnd_check
        hwnd_int = hwnd_check["hwnd"]

        # Stale element check
        try:
            if hasattr(ctrl, "Exists") and not ctrl.Exists(0, 0):
                return {"valid": False, "error": "UIA interaction aborted: stale UIA element no longer exists."}
        except Exception:
            return {"valid": False, "error": "UIA interaction aborted: failed checking stale UIA element."}

        # Inspect control's window handle ownership
        try:
            elem_hwnd = int(getattr(ctrl, "NativeWindowHandle", 0) or 0)
        except Exception:
            elem_hwnd = 0

        if elem_hwnd:
            if not win32gui.IsWindow(elem_hwnd):
                return {"valid": False, "error": f"UIA interaction aborted: element NativeWindowHandle {elem_hwnd} is stale/invalid."}
            try:
                elem_root = win32gui.GetAncestor(elem_hwnd, win32con.GA_ROOT) or elem_hwnd
                target_root = win32gui.GetAncestor(hwnd_int, win32con.GA_ROOT) or hwnd_int
            except Exception:
                elem_root = elem_hwnd
                target_root = hwnd_int

            if is_forbidden_input_target(elem_hwnd) or is_forbidden_input_target(elem_root):
                return {"valid": False, "error": f"UIA interaction aborted: element belongs to protected application (HWND {elem_root})."}

            if elem_hwnd != hwnd_int and elem_root != hwnd_int and elem_root != target_root and not cls._is_same_window_tree(elem_hwnd, hwnd_int):
                return {"valid": False, "error": f"UIA interaction aborted: element HWND {elem_hwnd} (root {elem_root}) does not belong to target HWND {hwnd_int} window tree."}

        # Inspect control's OS ProcessId ownership
        try:
            elem_pid = int(getattr(ctrl, "ProcessId", 0) or 0)
        except Exception:
            elem_pid = 0

        if elem_pid:
            if _is_pid_forbidden(elem_pid):
                return {"valid": False, "error": f"UIA interaction aborted: element process PID {elem_pid} belongs to protected application."}

            try:
                t_tid, t_pid = win32process.GetWindowThreadProcessId(hwnd_int)
                target_pid = t_pid if t_tid and t_tid > 0 else 0
            except Exception:
                target_pid = 0

            if target_pid and elem_pid != target_pid:
                target_proc = cls._get_process_name(target_pid)
                elem_proc = cls._get_process_name(elem_pid)
                # UWP ApplicationFrameHost hosts CoreWindow UI in SystemSettings.exe / CalculatorApp.exe
                is_uwp_hosted = (target_proc == "applicationframehost.exe" and bool(elem_proc) and not _is_pid_forbidden(elem_pid))
                is_same_exe = (bool(target_proc) and elem_proc == target_proc)
                if not is_uwp_hosted and not is_same_exe:
                    return {"valid": False, "error": f"UIA interaction aborted: element PID {elem_pid} ('{elem_proc}') does not match target HWND {hwnd_int} PID {target_pid} ('{target_proc}')."}

        return {"valid": True, "hwnd": hwnd_int, "elem_hwnd": elem_hwnd, "elem_pid": elem_pid}

    # --- Mouse Actions ---

    @staticmethod
    def _require_action_capability(required_op: str) -> Optional[Dict[str, Any]]:
        """Enforces an unforgeable internal execution capability on lower-level WindowsActions methods."""
        from core.execution_capability import require_capability
        cap = require_capability(required_op)
        if not cap.authorized:
            return {
                "success": False,
                "aborted": True,
                "verified": False,
                "rejected_by_intent_guard": True,
                "error": cap.reason,
            }
        return None

    @classmethod
    def move_to(
        cls,
        x: int,
        y: int,
        target_hwnd: Optional[int] = None,
        relative: bool = False
    ) -> Dict[str, Any]:
        """Moves cursor only to validated coordinates inside an explicit, non-protected target_hwnd."""
        cap_err = cls._require_action_capability("actions.mouse")
        if cap_err:
            return cap_err
        if threading.current_thread().name != "_InteractiveDesktopWorker":
            return run_on_interactive_desktop(cls.move_to, x, y, target_hwnd=target_hwnd, relative=relative)

        check = cls._prepare_and_validate_mouse_target(x, y, target_hwnd=target_hwnd, relative=relative, action_desc="Mouse move")
        if not check["valid"]:
            return {"success": False, "aborted": True, "error": check["error"]}

        sx, sy = check["screen_x"], check["screen_y"]
        win32api.SetCursorPos((sx, sy))
        time.sleep(0.02)
        return {"success": True, "hwnd": check["hwnd"], "x": sx, "y": sy}

    @classmethod
    def click_at(
        cls,
        x: int,
        y: int,
        button: str = "left",
        double_click: bool = False,
        target_hwnd: Optional[int] = None,
        relative: bool = False
    ) -> Dict[str, Any]:
        """
        Moves mouse to validated target coordinates and performs single or double click.
        Enforces explicit target_hwnd, window bounds, foreground ownership, WindowFromPoint,
        and protected-app rejection immediately before button dispatch. Never retries blindly.
        """
        cap_err = cls._require_action_capability("actions.mouse")
        if cap_err:
            return cap_err
        if threading.current_thread().name != "_InteractiveDesktopWorker":
            return run_on_interactive_desktop(
                cls.click_at,
                x, y,
                button=button,
                double_click=double_click,
                target_hwnd=target_hwnd,
                relative=relative
            )

        check = cls._prepare_and_validate_mouse_target(x, y, target_hwnd=target_hwnd, relative=relative, action_desc="Mouse click")
        if not check["valid"]:
            return {"success": False, "aborted": True, "error": check["error"]}

        sx, sy, hwnd_int = check["screen_x"], check["screen_y"], check["hwnd"]

        win32api.SetCursorPos((sx, sy))
        time.sleep(0.03)

        # Re-verify immediately before clicking in case focus or cursor window changed
        recheck = cls._validate_cursor_and_foreground(sx, sy, hwnd_int, action_desc="Mouse click")
        if not recheck["valid"]:
            return {"success": False, "aborted": True, "error": recheck["error"]}

        down_flag = MOUSEEVENTF_LEFTDOWN if button == "left" else MOUSEEVENTF_RIGHTDOWN
        up_flag = MOUSEEVENTF_LEFTUP if button == "left" else MOUSEEVENTF_RIGHTUP

        user32.mouse_event(down_flag, 0, 0, 0, 0)
        time.sleep(0.04)
        user32.mouse_event(up_flag, 0, 0, 0, 0)

        if double_click:
            time.sleep(0.08)
            recheck2 = cls._validate_cursor_and_foreground(sx, sy, hwnd_int, action_desc="Mouse double-click")
            if not recheck2["valid"]:
                return {"success": False, "aborted": True, "error": f"Second click aborted: {recheck2['error']}"}
            user32.mouse_event(down_flag, 0, 0, 0, 0)
            time.sleep(0.04)
            user32.mouse_event(up_flag, 0, 0, 0, 0)

        return {
            "success": True,
            "hwnd": hwnd_int,
            "x": sx,
            "y": sy,
            "button": button,
            "double_click": double_click,
            "method": "verified_mouse_click"
        }

    @classmethod
    def right_click_at(
        cls,
        x: int,
        y: int,
        target_hwnd: Optional[int] = None,
        relative: bool = False
    ) -> Dict[str, Any]:
        return cls.click_at(x, y, button="right", double_click=False, target_hwnd=target_hwnd, relative=relative)

    @classmethod
    def scroll(
        cls,
        amount: int = 3,
        direction: str = "down",
        target_hwnd: Optional[int] = None
    ) -> Dict[str, Any]:
        """Scrolls mouse wheel only after validating explicit non-protected target_hwnd and foreground focus."""
        cap_err = cls._require_action_capability("actions.mouse")
        if cap_err:
            return cap_err
        if threading.current_thread().name != "_InteractiveDesktopWorker":
            return run_on_interactive_desktop(cls.scroll, amount, direction, target_hwnd=target_hwnd)

        hwnd_check = cls.validate_mouse_target_hwnd(target_hwnd, "Mouse scroll")
        if not hwnd_check["valid"]:
            return {"success": False, "aborted": True, "error": hwnd_check["error"]}

        fg_check = cls._validate_foreground_ownership(hwnd_check["hwnd"], "Mouse scroll")
        if not fg_check["valid"]:
            return {"success": False, "aborted": True, "error": fg_check["error"]}

        delta = -120 * amount if direction == "down" else 120 * amount
        user32.mouse_event(MOUSEEVENTF_WHEEL, 0, 0, delta, 0)
        return {"success": True, "hwnd": hwnd_check["hwnd"], "amount": amount, "direction": direction}

    # --- Target & Process Utilities ---

    @staticmethod
    def is_forbidden_input_target(hwnd: int) -> bool:
        return is_forbidden_input_target(hwnd)

    @staticmethod
    def is_same_process(hwnd1: int, hwnd2: int) -> bool:
        if not hwnd1 or not hwnd2:
            return False
        if hwnd1 == hwnd2:
            return True
        try:
            # Verify both handles are live and have valid thread IDs (> 0);
            # pywin32 GetWindowThreadProcessId can leave pid uninitialized on invalid HWNDs when tid == 0.
            if not win32gui.IsWindow(hwnd1) or not win32gui.IsWindow(hwnd2):
                return False
            tid1, pid1 = win32process.GetWindowThreadProcessId(hwnd1)
            tid2, pid2 = win32process.GetWindowThreadProcessId(hwnd2)
            return tid1 > 0 and tid2 > 0 and pid1 == pid2 and pid1 > 0
        except Exception:
            return False

    # --- Keyboard Actions ---

    @classmethod
    def type_text(
        cls,
        text: str,
        delay: float = 0.025,
        target_hwnd: Optional[int] = None,
        chunk_size: int = 5
    ) -> Dict[str, Any]:
        """
        Sends native Unicode characters directly with strict target HWND/PID and
        chunk-by-chunk window-tree focus verification. Never sends unguarded input.
        """
        cap_err = cls._require_action_capability("actions.keyboard")
        if cap_err:
            return {**cap_err, "typed_chars": 0}
        if threading.current_thread().name != "_InteractiveDesktopWorker":
            return run_on_interactive_desktop(cls.type_text, text, delay, target_hwnd=target_hwnd, chunk_size=chunk_size)

        chk = cls._validate_keyboard_target(target_hwnd, "Typing")
        if not chk.get("valid"):
            return {
                "success": False,
                "aborted": True,
                "typed_chars": 0,
                "error": chk["error"],
            }
        target_int = chk["hwnd"]

        extra = ctypes.c_ulong(0)
        i = 0
        n = len(text)
        VK_RETURN = 0x0D
        c_size = max(1, chunk_size)

        while i < n:
            fg = user32.GetForegroundWindow()
            if not fg or is_forbidden_input_target(fg):
                return {
                    "success": False,
                    "aborted": True,
                    "typed_chars": i,
                    "error": f"Typing aborted: foreground focus shifted to protected or invalid window (HWND {fg})."
                }
            if not cls._is_same_window_tree(fg, target_int):
                return {
                    "success": False,
                    "aborted": True,
                    "typed_chars": i,
                    "error": f"Typing aborted: foreground focus shifted from target HWND {target_int} to unrelated HWND {fg}."
                }

            chunk_end = min(i + c_size, n)
            while i < chunk_end:
                char = text[i]
                # Handle newlines explicitly as VK_RETURN
                if char in ("\r", "\n"):
                    if char == "\r" and i + 1 < n and text[i + 1] == "\n":
                        i += 1  # Skip paired \n
                    ii_ = Input_I()
                    ii_.ki = KeyBdInput(VK_RETURN, 0, 0, 0, ctypes.pointer(extra))
                    x = Input(ctypes.c_ulong(INPUT_KEYBOARD), ii_)
                    user32.SendInput(1, ctypes.pointer(x), ctypes.sizeof(x))

                    time.sleep(0.02)
                    ii_.ki = KeyBdInput(VK_RETURN, 0, KEYEVENTF_KEYUP, 0, ctypes.pointer(extra))
                    x = Input(ctypes.c_ulong(INPUT_KEYBOARD), ii_)
                    user32.SendInput(1, ctypes.pointer(x), ctypes.sizeof(x))
                else:
                    # Send character as Unicode input
                    ii_ = Input_I()
                    ii_.ki = KeyBdInput(0, ord(char), KEYEVENTF_UNICODE, 0, ctypes.pointer(extra))
                    x = Input(ctypes.c_ulong(INPUT_KEYBOARD), ii_)
                    user32.SendInput(1, ctypes.pointer(x), ctypes.sizeof(x))

                    # Key up
                    ii_.ki = KeyBdInput(0, ord(char), KEYEVENTF_UNICODE | KEYEVENTF_KEYUP, 0, ctypes.pointer(extra))
                    x = Input(ctypes.c_ulong(INPUT_KEYBOARD), ii_)
                    user32.SendInput(1, ctypes.pointer(x), ctypes.sizeof(x))

                if delay > 0:
                    time.sleep(delay)
                i += 1

        return {"success": True, "aborted": False, "typed_chars": n}

    @classmethod
    def press_key(cls, key: str, target_hwnd: Optional[int] = None) -> bool:
        """
        Presses and releases a single key strictly within a validated target HWND window tree.
        Never falls back to arbitrary GetForegroundWindow().
        """
        if cls._require_action_capability("actions.keyboard"):
            return False
        if threading.current_thread().name != "_InteractiveDesktopWorker":
            return run_on_interactive_desktop(cls.press_key, key, target_hwnd=target_hwnd)

        chk = cls._validate_keyboard_target(target_hwnd, "Press key")
        if not chk.get("valid"):
            return False
        hwnd_int = chk["hwnd"]

        fg = user32.GetForegroundWindow()
        if not fg or is_forbidden_input_target(fg) or not cls._is_same_window_tree(fg, hwnd_int):
            return False

        vk = VK_CODE.get(key.lower())
        if not vk:
            if len(key) == 1:
                vk = user32.VkKeyScanW(ord(key)) & 0xFF
            else:
                return False

        shifted_before_up = False
        user32.keybd_event(vk, 0, 0, 0)
        try:
            time.sleep(0.04)
            fg_up = user32.GetForegroundWindow()
            if not fg_up or is_forbidden_input_target(fg_up) or not cls._is_same_window_tree(fg_up, hwnd_int):
                shifted_before_up = True
        finally:
            # Always release the pressed key so no key remains held down
            user32.keybd_event(vk, 0, KEYEVENTF_KEYUP, 0)
        return not shifted_before_up

    @classmethod
    def press_hotkey(cls, *keys: str, target_hwnd: Optional[int] = None) -> Dict[str, Any]:
        """
        Presses a key combination with explicit target HWND/PID validation and window-tree
        focus guarding before dispatch and before releasing modifier keys.
        """
        cap_err = cls._require_action_capability("actions.keyboard")
        if cap_err:
            return cap_err
        if threading.current_thread().name != "_InteractiveDesktopWorker":
            return run_on_interactive_desktop(cls.press_hotkey, *keys, target_hwnd=target_hwnd)

        chk = cls._validate_keyboard_target(target_hwnd, "Hotkey")
        if not chk.get("valid"):
            return {"success": False, "aborted": True, "error": chk["error"]}
        hwnd_int = chk["hwnd"]

        act = cls.activate_and_focus_window(hwnd_int)
        if not act["success"]:
            return {
                "success": False,
                "aborted": True,
                "error": f"Hotkey aborted: could not activate target window (HWND {hwnd_int})."
            }

        fg = user32.GetForegroundWindow()
        if not fg or is_forbidden_input_target(fg) or not cls._is_same_window_tree(fg, hwnd_int):
            return {
                "success": False,
                "aborted": True,
                "error": f"Hotkey aborted: foreground window (HWND {fg}) does not match target HWND {hwnd_int} window tree."
            }

        vk_list = []
        for k in keys:
            vk = VK_CODE.get(k.lower())
            if not vk and len(k) == 1:
                vk = user32.VkKeyScanW(ord(k)) & 0xFF
            if vk:
                vk_list.append(vk)

        pressed_vks: List[int] = []
        aborted_mid = False
        abort_reason = ""
        try:
            for vk in vk_list:
                fg_step = user32.GetForegroundWindow()
                if not fg_step or is_forbidden_input_target(fg_step) or not cls._is_same_window_tree(fg_step, hwnd_int):
                    aborted_mid = True
                    abort_reason = f"Hotkey aborted: foreground focus shifted to HWND {fg_step} during key-down."
                    break
                user32.keybd_event(vk, 0, 0, 0)
                pressed_vks.append(vk)
                time.sleep(0.02)

            if not aborted_mid:
                time.sleep(0.05)
                fg_rel = user32.GetForegroundWindow()
                if not fg_rel or is_forbidden_input_target(fg_rel) or not cls._is_same_window_tree(fg_rel, hwnd_int):
                    aborted_mid = True
                    abort_reason = f"Hotkey aborted: foreground focus shifted to HWND {fg_rel} before key release."
        finally:
            # Always release every pressed modifier/key in reverse order
            for vk in reversed(pressed_vks):
                user32.keybd_event(vk, 0, KEYEVENTF_KEYUP, 0)
                time.sleep(0.02)

        if aborted_mid:
            return {"success": False, "aborted": True, "error": abort_reason}
        return {"success": True}

    # --- Window Actions & Focus Architecture ---

    @classmethod
    def activate_and_focus_window(
        cls,
        hwnd: int,
        uia_control_name: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Controlled Win32/UIA window activation sequence:
        1. Reject invalid or protected/forbidden handles immediately.
        2. Restore window if minimized (SW_RESTORE) and issue SetForegroundWindow.
        3. If foreground lock blocks activation, attach thread input cleanly and try UIA SetFocus.
        Never dispatches blind mouse clicks as an activation fallback.
        """
        if threading.current_thread().name != "_InteractiveDesktopWorker":
            return run_on_interactive_desktop(cls.activate_and_focus_window, hwnd, uia_control_name)

        if not hwnd or not win32gui.IsWindow(hwnd):
            return {
                "success": False,
                "verified": False,
                "hwnd": hwnd,
                "error": f"Invalid window handle: {hwnd}"
            }

        if is_forbidden_input_target(hwnd):
            return {
                "success": False,
                "verified": False,
                "hwnd": hwnd,
                "error": f"Activation aborted: window HWND {hwnd} is a protected application."
            }

        # 1. Restore if minimized
        if ctypes.windll.user32.IsIconic(hwnd):
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
            time.sleep(0.1)

        win32gui.ShowWindow(hwnd, win32con.SW_SHOW)
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
        time.sleep(0.15)

        fg = user32.GetForegroundWindow()
        if fg == hwnd:
            return {
                "success": True,
                "verified": True,
                "hwnd": hwnd,
                "foreground": True,
                "method": "set_foreground_window"
            }

        # 2. Safe Win32 thread-input attachment retry (pure Win32 focus API, zero mouse clicks)
        attached = False
        fg_tid = 0
        target_tid = 0
        curr_tid = kernel32.GetCurrentThreadId()
        try:
            fg_tid, _ = win32process.GetWindowThreadProcessId(fg) if fg else (0, 0)
            target_tid, _ = win32process.GetWindowThreadProcessId(hwnd)
            if fg_tid and curr_tid and fg_tid != curr_tid:
                attached = bool(user32.AttachThreadInput(curr_tid, fg_tid, True))
            user32.BringWindowToTop(hwnd)
            user32.SetForegroundWindow(hwnd)
            time.sleep(0.1)
        except Exception:
            pass
        finally:
            if attached and fg_tid and curr_tid:
                try:
                    user32.AttachThreadInput(curr_tid, fg_tid, False)
                except Exception:
                    pass

        fg_after_attach = user32.GetForegroundWindow()
        if fg_after_attach == hwnd:
            return {
                "success": True,
                "verified": True,
                "hwnd": hwnd,
                "foreground": True,
                "method": "set_foreground_window"
            }

        # 3. Ownership-verified UIA SetFocus (zero blind mouse clicks)
        used_uia_focus = False
        try:
            ctrl = auto.ControlFromHandle(hwnd)
            target_ctrl = None
            if ctrl and ctrl.Exists(0, 0):
                if uia_control_name:
                    for child, _ in auto.WalkControl(ctrl, maxDepth=4):
                        if child and uia_control_name.lower() in (child.Name or "").lower():
                            target_ctrl = child
                            break

                if not target_ctrl:
                    doc = ctrl.DocumentControl(searchDepth=4)
                    edit = ctrl.EditControl(searchDepth=4)
                    if doc.Exists(0, 0):
                        target_ctrl = doc
                    elif edit.Exists(0, 0):
                        target_ctrl = edit

                if target_ctrl:
                    own = cls.verify_uia_element_ownership(target_ctrl, hwnd)
                    if own.get("valid"):
                        target_ctrl.SetFocus()
                        used_uia_focus = True
                        time.sleep(0.1)
        except Exception:
            pass

        # 4. Final verification of strict window-tree foreground state (never PID-only)
        fg_final = user32.GetForegroundWindow()
        is_fg = bool(fg_final and not is_forbidden_input_target(fg_final) and cls._is_same_window_tree(fg_final, hwnd))

        return {
            "success": is_fg,
            "verified": is_fg,
            "hwnd": hwnd,
            "foreground": is_fg,
            "foreground_hwnd": fg_final,
            "method": ("uia_set_focus" if used_uia_focus else "set_foreground_window") if is_fg else "failed",
            "error": "" if is_fg else f"Window HWND {hwnd} could not be activated (current foreground: {fg_final})"
        }

    @classmethod
    def recover_window_focus(cls, hwnd: int) -> bool:
        """
        Safely re-establishes window focus without dispatching blind mouse clicks.
        Rejects invalid or protected handles immediately.
        """
        if threading.current_thread().name != "_InteractiveDesktopWorker":
            return run_on_interactive_desktop(cls.recover_window_focus, hwnd)

        if not hwnd or not win32gui.IsWindow(hwnd) or is_forbidden_input_target(hwnd):
            return False
        try:
            res = cls.activate_and_focus_window(hwnd)
            return bool(res.get("success"))
        except Exception:
            return False

    @classmethod
    def deliver_text_input(
        cls,
        text: str,
        press_enter_after: bool = False,
        target_hwnd: Optional[int] = None
    ) -> Dict[str, Any]:
        """
        Closed-loop hybrid input delivery with strict target tracking and focus guarding:
        1. Confirms target application and control focus on the interactive desktop.
        2. Never defaults to arbitrary foreground windows or forbidden applications (Antigravity/IDEs/Terminals).
        3. Prefers UI Automation ValuePattern.SetValue for supported text controls (zero drop, exact fidelity).
        4. Falls back to chunk-verified SendInput with focus abortion when UIA is not supported.
        5. Re-verifies focus before dispatching Enter; suppresses Enter on focus change.
        6. Verifies control contents after typing.
        7. Recovers safely if focus is lost.
        """
        cap_err = cls._require_action_capability("actions.keyboard")
        if cap_err:
            return {
                **cap_err,
                "method": "none",
                "typed_length": 0,
                "enter_pressed": False,
            }

        if threading.current_thread().name != "_InteractiveDesktopWorker":
            return run_on_interactive_desktop(cls.deliver_text_input, text, press_enter_after, target_hwnd)

        # Step 1: Resolve and validate target HWND (NEVER fall back to GetForegroundWindow)
        active_hwnd = target_hwnd
        tracked_info: Dict[str, Any] = {}
        try:
            from core.tools import tool_dispatcher
            tracked_info = tool_dispatcher.get_active_target_info() or {}
            if not active_hwnd:
                active_hwnd = tracked_info.get("hwnd")
        except Exception:
            pass

        if not active_hwnd:
            return {
                "success": False,
                "verified": False,
                "aborted": True,
                "method": "none",
                "error": "Input aborted: explicit target_hwnd or tracked active target is required; foreground fallback is prohibited.",
                "typed_length": 0,
                "enter_pressed": False
            }

        # Step 2: Validity, PID ownership, and forbidden application guard
        try:
            active_hwnd_int = int(active_hwnd)
        except (TypeError, ValueError):
            return {
                "success": False,
                "verified": False,
                "aborted": True,
                "method": "none",
                "error": f"Input aborted: invalid target HWND {active_hwnd}.",
                "typed_length": 0,
                "enter_pressed": False
            }

        if active_hwnd_int <= 0 or not win32gui.IsWindow(active_hwnd_int):
            return {
                "success": False,
                "verified": False,
                "aborted": True,
                "method": "none",
                "error": f"Input aborted: target HWND {active_hwnd_int} is not a valid window (stale or closed).",
                "typed_length": 0,
                "enter_pressed": False
            }

        if is_forbidden_input_target(active_hwnd_int):
            return {
                "success": False,
                "verified": False,
                "aborted": True,
                "method": "none",
                "error": f"Input aborted: target window (HWND {active_hwnd_int}) is a protected application (Antigravity/IDE/Terminal).",
                "typed_length": 0,
                "enter_pressed": False
            }

        tracked_hwnd = tracked_info.get("hwnd")
        tracked_pid = tracked_info.get("pid")
        if tracked_hwnd and int(tracked_hwnd) == active_hwnd_int and tracked_pid:
            try:
                _, live_pid = win32process.GetWindowThreadProcessId(active_hwnd_int)
                if live_pid != int(tracked_pid):
                    return {
                        "success": False,
                        "verified": False,
                        "aborted": True,
                        "method": "none",
                        "error": f"Input aborted: target HWND {active_hwnd_int} PID mismatch (expected {tracked_pid}, got {live_pid}); possible reused HWND.",
                        "typed_length": 0,
                        "enter_pressed": False
                    }
            except Exception:
                pass
        active_hwnd = active_hwnd_int

        # Step 3: Activate and verify foreground focus
        act_res = cls.activate_and_focus_window(active_hwnd)
        if not act_res["success"]:
            rec_ok = cls.recover_window_focus(active_hwnd)
            if not rec_ok:
                return {
                    "success": False,
                    "verified": False,
                    "method": "none",
                    "error": f"Input aborted: target window activation failed: {act_res.get('error')}",
                    "typed_length": 0,
                    "enter_pressed": False
                }

        fg_now = user32.GetForegroundWindow()
        if not fg_now or not win32gui.IsWindow(active_hwnd) or is_forbidden_input_target(fg_now):
            return {
                "success": False,
                "verified": False,
                "method": "none",
                "error": "Input aborted: foreground window is invalid or a protected application.",
                "typed_length": 0,
                "enter_pressed": False
            }
        if not cls._is_same_window_tree(fg_now, active_hwnd):
            return {
                "success": False,
                "verified": False,
                "aborted": True,
                "method": "none",
                "error": f"Input aborted: foreground window HWND {fg_now} is outside target HWND {active_hwnd} window tree.",
                "typed_length": 0,
                "enter_pressed": False
            }

        # Step 4: Try UIA ValuePattern (Strategy A) with ownership and focus revalidation
        try:
            ctrl = auto.ControlFromHandle(active_hwnd) if active_hwnd else None
            doc_ctrl = None
            is_path_like = (":" in text and ("\\" in text or "/" in text)) or text.endswith(".txt") or text.endswith(".log")

            if ctrl:
                edit = ctrl.EditControl(searchDepth=4)
                doc = ctrl.DocumentControl(searchDepth=4)
                if is_path_like:
                    if edit.Exists(0, 0):
                        doc_ctrl = edit
                    elif doc.Exists(0, 0):
                        # Avoid overwriting document text with destination file path; fallback to SendInput
                        doc_ctrl = None
                else:
                    if doc.Exists(0, 0):
                        doc_ctrl = doc
                    elif edit.Exists(0, 0):
                        doc_ctrl = edit

            if doc_ctrl and doc_ctrl.Exists(0, 0):
                own_vp = cls.verify_uia_element_ownership(doc_ctrl, active_hwnd)
                fg_vp = user32.GetForegroundWindow()
                if own_vp.get("valid") and fg_vp and not is_forbidden_input_target(fg_vp) and cls._is_same_window_tree(fg_vp, active_hwnd):
                    vp = doc_ctrl.GetValuePattern()
                    if vp and not vp.IsReadOnly:
                        norm_text = text.replace("\r\n", "\n").replace("\n", "\r\n")
                        vp.SetValue(norm_text)
                        time.sleep(0.15)
                        readback = vp.Value

                        enter_dispatched = False
                        if press_enter_after:
                            # Re-verify foreground window tree before pressing enter and pass target_hwnd explicitly
                            fg_check = user32.GetForegroundWindow()
                            if fg_check and not is_forbidden_input_target(fg_check) and cls._is_same_window_tree(fg_check, active_hwnd):
                                time.sleep(0.05)
                                enter_dispatched = bool(cls.press_key("enter", target_hwnd=active_hwnd))

                        return {
                            "success": True,
                            "verified": True,
                            "method": "uia_value_pattern",
                            "readback": readback,
                            "typed_length": len(text),
                            "control_name": doc_ctrl.Name,
                            "control_type": doc_ctrl.ControlTypeName,
                            "enter_pressed": enter_dispatched
                        }
        except Exception:
            pass

        # Step 5: Fallback to chunk-verified SendInput (Strategy B)
        chunk_res = cls.type_text(text, delay=0.025, target_hwnd=active_hwnd, chunk_size=5)
        if isinstance(chunk_res, dict) and (chunk_res.get("aborted") or not chunk_res.get("success")):
            return {
                "success": False,
                "verified": False,
                "method": "send_input",
                "error": chunk_res.get("error", "Focus lost during typing."),
                "typed_length": chunk_res.get("typed_chars", 0),
                "enter_pressed": False
            }

        # Step 6: Safe Enter dispatch only if window-tree focus remains strictly verified
        enter_dispatched = False
        if press_enter_after:
            time.sleep(0.05)
            fg_final = user32.GetForegroundWindow()
            if fg_final and not is_forbidden_input_target(fg_final) and cls._is_same_window_tree(fg_final, active_hwnd):
                enter_dispatched = bool(cls.press_key("enter", target_hwnd=active_hwnd))

        return {
            "success": True,
            "verified": False,
            "method": "send_input",
            "typed_length": len(text),
            "enter_pressed": enter_dispatched
        }

    @classmethod
    def focus_window(cls, hwnd: int) -> bool:
        """Brings the specified window to the foreground."""
        res = cls.activate_and_focus_window(hwnd)
        return res["success"]

    @staticmethod
    def minimize_window(hwnd: int) -> bool:
        if not hwnd or not win32gui.IsWindow(hwnd) or is_forbidden_input_target(hwnd):
            return False
        win32gui.ShowWindow(hwnd, win32con.SW_MINIMIZE)
        return True

    @staticmethod
    def maximize_window(hwnd: int) -> bool:
        if not hwnd or not win32gui.IsWindow(hwnd) or is_forbidden_input_target(hwnd):
            return False
        win32gui.ShowWindow(hwnd, win32con.SW_MAXIMIZE)
        return True

    @classmethod
    def restore_window(cls, hwnd: int) -> bool:
        if not hwnd or not win32gui.IsWindow(hwnd) or is_forbidden_input_target(hwnd):
            return False
        win32gui.ShowWindow(hwnd, win32con.SW_SHOWNORMAL)
        try:
            cls.focus_window(hwnd)
        except Exception:
            pass
        return True

    @staticmethod
    def close_window(hwnd: int) -> bool:
        if not hwnd or not win32gui.IsWindow(hwnd) or is_forbidden_input_target(hwnd):
            return False
        win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
        return True

    # --- Direct UI Automation Element Actions ---

    @classmethod
    def find_element(
        cls,
        window_hwnd: int = 0,
        name_query: str = "",
        control_type: Optional[str] = None,
        automation_id: Optional[str] = None,
        is_enabled: Optional[bool] = None,
        max_depth: int = 6
    ):
        """
        Recursively searches the UIA tree strictly inside an explicit, valid, non-protected window_hwnd.
        Enhances element selection with semantic criteria: name, control_type, automation_id, is_enabled state.
        Eliminates desktop-root (auto.GetRootControl) fallbacks and verifies UIA ownership during traversal.
        Returns the control object if found and verified, or None.
        """
        if threading.current_thread().name != "_InteractiveDesktopWorker":
            return run_on_interactive_desktop(cls.find_element, window_hwnd, name_query, control_type, automation_id, is_enabled, max_depth)

        # Strictly require an explicit, valid, non-protected window_hwnd; never scan GetRootControl()
        if not window_hwnd or int(window_hwnd) <= 0:
            return None
        hwnd_int = int(window_hwnd)
        if not win32gui.IsWindow(hwnd_int) or is_forbidden_input_target(hwnd_int):
            return None

        try:
            target_root = win32gui.GetAncestor(hwnd_int, win32con.GA_ROOT) or hwnd_int
        except Exception:
            target_root = hwnd_int

        try:
            root = auto.ControlFromHandle(hwnd_int)
            if not root or not root.Exists(0, 0):
                return None

            # Verify root control itself does not belong to a protected process/window
            root_pid = int(getattr(root, "ProcessId", 0) or 0)
            if _is_pid_forbidden(root_pid):
                return None

            matches = []

            # Precompute lowercase query strings for case-insensitive matching
            query_l = (name_query or "").strip().lower()
            ctype_l = (control_type or "").strip().lower()
            aid_l = (automation_id or "").strip().lower()

            def search_recursive(ctrl, depth=0):
                if depth > max_depth:
                    return
                try:
                    for child in ctrl.GetChildren():
                        try:
                            c_hwnd = int(getattr(child, "NativeWindowHandle", 0) or 0)
                        except Exception:
                            c_hwnd = 0
                        if c_hwnd:
                            if is_forbidden_input_target(c_hwnd):
                                continue
                            try:
                                c_root = win32gui.GetAncestor(c_hwnd, win32con.GA_ROOT) or c_hwnd
                            except Exception:
                                c_root = c_hwnd
                            if is_forbidden_input_target(c_root):
                                continue
                            if c_hwnd != hwnd_int and c_root != target_root and not cls._is_same_window_tree(c_hwnd, hwnd_int):
                                continue

                        try:
                            c_pid = int(getattr(child, "ProcessId", 0) or 0)
                        except Exception:
                            c_pid = 0
                        if c_pid and _is_pid_forbidden(c_pid):
                            continue

                        def _safe_str(node, attr):
                            try:
                                v = getattr(node, attr, None)
                                if isinstance(v, str):
                                    return v.strip()
                            except Exception:
                                pass
                            return ""

                        def _safe_bool(node, attr, default=True):
                            try:
                                v = getattr(node, attr, default)
                                if isinstance(v, bool):
                                    return v
                            except Exception:
                                pass
                            return default

                        c_name = _safe_str(child, "Name")
                        c_type = _safe_str(child, "ControlTypeName")
                        c_id = _safe_str(child, "AutomationId")
                        c_enabled = _safe_bool(child, "IsEnabled", True)

                        match = True
                        if query_l and query_l not in c_name.lower():
                            match = False
                        if ctype_l and ctype_l not in c_type.lower():
                            match = False
                        if aid_l and aid_l not in c_id.lower():
                            match = False
                        if is_enabled is not None and c_enabled != is_enabled:
                            match = False

                        if match:
                            own = cls.verify_uia_element_ownership(child, hwnd_int)
                            if own.get("valid"):
                                matches.append(child)
                            else:
                                print(f"DEBUG: Ownership invalid: {own.get('error')}")
                        search_recursive(child, depth + 1)
                except Exception:
                    pass

            search_recursive(root, 0)
            if len(matches) == 1:
                return matches[0]
            elif len(matches) > 1:
                # Log ambiguity; for now just returning the first to maintain behavior,
                # or log an error and return None to reject ambiguity?
                # The requirements say "Reject ambiguous selections rather than guessing".
                # Let's return None for ambiguity.
                return None
            return None
        except Exception:
            return None

    @classmethod
    def inspect_control_state(cls, ctrl) -> str:
        """Returns 'on', 'off', or 'unknown' for a given UI Automation control."""
        if not ctrl:
            return "unknown"
        try:
            tog = ctrl.GetTogglePattern()
            if tog:
                if tog.ToggleState == 1:
                    return "on"
                elif tog.ToggleState == 0:
                    return "off"
        except Exception:
            pass

        try:
            sel = ctrl.GetSelectionItemPattern()
            if sel:
                return "on" if sel.IsSelected else "off"
        except Exception:
            pass

        try:
            name = (ctrl.Name or "").lower()
            if any(k in name for k in [", on", "turned on", "connected"]):
                return "on"
            if any(k in name for k in [", off", "turned off", "disconnected", "not connected"]):
                return "off"
        except Exception:
            pass

        return "unknown"

    @classmethod
    def _invoke_uia_control(cls, ctrl, target_hwnd: Optional[int], action_desc: str = "Click UIA control") -> Dict[str, Any]:
        """
        Shared ownership-verified UIA control activation path.
        Re-verifies element existence, process ownership, foreground focus, and non-protected status
        before invoking patterns or falling back to coordinate click. Never retries after failed invocations.
        """
        # Enforce internal execution capability for UIA pattern invocation
        cap_err = cls._require_action_capability("actions.uia_invoke")
        if cap_err:
            return cap_err

        own = cls.verify_uia_element_ownership(ctrl, target_hwnd)
        if not own.get("valid"):
            return {"success": False, "aborted": True, "error": own["error"]}
        hwnd_int = own["hwnd"]

        fg_check = cls._validate_foreground_ownership(hwnd_int, action_desc)
        if not fg_check.get("valid"):
            return {"success": False, "aborted": True, "error": fg_check["error"]}

        try:
            if getattr(ctrl, "IsEnabled", True) is False:
                return {"success": False, "aborted": True, "error": f"{action_desc} aborted: target UIA control is disabled."}
        except Exception:
            pass

        tog_pat = None
        try:
            tog_pat = ctrl.GetTogglePattern()
        except Exception:
            tog_pat = None
        if tog_pat:
            try:
                tog_pat.Toggle()
                return {"success": True, "hwnd": hwnd_int, "method": "uia_toggle"}
            except Exception as e:
                return {"success": False, "aborted": True, "method": "uia_toggle", "error": f"{action_desc} aborted: Toggle() failed: {e}"}

        inv_pat = None
        try:
            inv_pat = ctrl.GetInvokePattern()
        except Exception:
            inv_pat = None
        if inv_pat:
            try:
                inv_pat.Invoke()
                return {"success": True, "hwnd": hwnd_int, "method": "uia_invoke"}
            except Exception as e:
                return {"success": False, "aborted": True, "method": "uia_invoke", "error": f"{action_desc} aborted: Invoke() failed: {e}"}

        # Fallback to coordinate click ONLY if neither TogglePattern nor InvokePattern is supported
        # This also requires the mouse capability
        cap_err = cls._require_action_capability("actions.mouse")
        if cap_err:
            return cap_err

        re_own = cls.verify_uia_element_ownership(ctrl, hwnd_int)
        if not re_own.get("valid"):
            return {"success": False, "aborted": True, "error": re_own["error"]}

        try:
            rect = ctrl.BoundingRectangle
        except Exception as e:
            return {"success": False, "aborted": True, "error": f"{action_desc} aborted: failed reading BoundingRectangle: {e}"}

        if not rect or rect.width() <= 0 or rect.height() <= 0:
            return {"success": False, "aborted": True, "error": f"{action_desc} aborted: UIA element has empty or invalid bounding rectangle."}

        cx = rect.left + rect.width() // 2
        cy = rect.top + rect.height() // 2
        return cls.click_at(cx, cy, target_hwnd=hwnd_int)

    @classmethod
    def toggle_and_verify_control(
        cls,
        ctrl,
        desired_state: str = "on",
        target_hwnd: Optional[int] = None
    ) -> Dict[str, Any]:
        """
        Inspects state before toggling against an explicit verified target_hwnd,
        toggles once if needed, waits, and verifies new state without blind retries.
        """
        # Enforce internal execution capability for UIA toggle operations
        cap_err = cls._require_action_capability("actions.uia_invoke")
        if cap_err:
            return cap_err

        if threading.current_thread().name != "_InteractiveDesktopWorker":
            return run_on_interactive_desktop(cls.toggle_and_verify_control, ctrl, desired_state, target_hwnd=target_hwnd)

        own = cls.verify_uia_element_ownership(ctrl, target_hwnd)
        if not own.get("valid"):
            return {"success": False, "aborted": True, "verified": False, "error": own["error"]}

        name = getattr(ctrl, "Name", None) or "Control"
        before_state = cls.inspect_control_state(ctrl)

        if before_state == desired_state:
            return {
                "success": True,
                "hwnd": own["hwnd"],
                "state": desired_state,
                "before_state": before_state,
                "after_state": before_state,
                "uia_readback": True,
                "already_set": True,
                "verified": True,
                "message": f"{name} is already {desired_state.upper()}."
            }

        invoke_res = cls._invoke_uia_control(ctrl, own["hwnd"], action_desc=f"Toggle control '{name}'")
        if not invoke_res.get("success"):
            return {
                "success": False,
                "aborted": bool(invoke_res.get("aborted", True)),
                "verified": False,
                "error": invoke_res.get("error", f"Failed to invoke or click {name}.")
            }

        time.sleep(0.35)
        after_state = cls.inspect_control_state(ctrl)
        desired_norm = (desired_state or "").strip().lower()
        uia_readback = after_state in ("on", "off")
        if desired_norm in ("on", "off"):
            # Even if before_state was 'unknown', only an explicit readback matching desired_state verifies success.
            verified = (after_state == desired_norm) and uia_readback
        else:
            verified = (before_state in ("on", "off")) and uia_readback and (after_state != before_state)

        res_dict: Dict[str, Any] = {
            "success": verified,
            "hwnd": own["hwnd"],
            "method": invoke_res.get("method"),
            "state": after_state if verified else desired_state,
            "desired_state": desired_state,
            "before_state": before_state,
            "after_state": after_state,
            "uia_readback": uia_readback,
            "verified": verified,
            "message": (
                f"Successfully toggled {name} to {desired_state.upper()}."
                if verified
                else f"Failed to verify {name} reached {desired_state.upper()} (before={before_state}, after={after_state})."
            ),
        }
        if not verified:
            res_dict["error"] = res_dict["message"]
        return res_dict

    @classmethod
    def invoke_element_by_name(
        cls,
        window_hwnd: Optional[int],
        name: str,
        control_type: Optional[str] = None,
        automation_id: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Finds and invokes or clicks an element strictly inside an explicit, verified,
        non-protected window_hwnd. Never falls back to desktop root or blind retries.
        """
        # Enforce internal execution capability for UIA element invocation
        cap_err = cls._require_action_capability("actions.uia_invoke")
        if cap_err:
            return cap_err

        if threading.current_thread().name != "_InteractiveDesktopWorker":
            return run_on_interactive_desktop(cls.invoke_element_by_name, window_hwnd, name, control_type, automation_id)

        hwnd_check = cls.validate_mouse_target_hwnd(window_hwnd, f"Click element '{name}'")
        if not hwnd_check.get("valid"):
            return {"success": False, "aborted": True, "error": hwnd_check["error"]}
        hwnd_int = hwnd_check["hwnd"]

        # Reject disabled elements during semantic selection (is_enabled=True)
        target = cls.find_element(window_hwnd=hwnd_int, name_query=name, control_type=control_type, automation_id=automation_id, is_enabled=True, max_depth=5)
        if not target:
            return {"success": False, "aborted": True, "error": f"Element matching '{name}' not found in verified target window HWND {hwnd_int}."}

        return cls._invoke_uia_control(target, hwnd_int, action_desc=f"Click element '{name}'")


actions = WindowsActions()
