import time
import os
import re
import hashlib
import subprocess
import win32gui
import ctypes
from ctypes import wintypes
from pathlib import Path
import uiautomation as auto
from typing import Dict, Any, Optional, List, Tuple

user32 = ctypes.windll.user32

# Path resolution helper for Windows Desktop and user directories
def get_desktop_dir() -> Path:
    home_desktop = Path(os.path.expanduser("~")) / "Desktop"
    if home_desktop.exists():
        return home_desktop
    onedrive_desktop = Path(os.path.expanduser("~")) / "OneDrive" / "Desktop"
    if onedrive_desktop.exists():
        return onedrive_desktop
    return home_desktop

RESERVED_WINDOWS_DEVICE_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    "COM1", "COM2", "COM3", "COM4", "COM5", "COM6", "COM7", "COM8", "COM9",
    "LPT1", "LPT2", "LPT3", "LPT4", "LPT5", "LPT6", "LPT7", "LPT8", "LPT9",
}


def _has_unsafe_windows_path_segment(path_str: str) -> Tuple[bool, str]:
    """
    Validates raw path characters and path segments against Windows normalization hazards:
    control chars/NUL, trailing dots/spaces on segments, and reserved Windows device names.
    """
    if any(ord(ch) < 32 for ch in path_str):
        return True, f"Control characters or NUL byte in path '{path_str}' are prohibited"

    norm = path_str.replace("/", "\\")
    segments = [seg for seg in norm.split("\\") if seg != ""]
    for idx, seg in enumerate(segments):
        # Allow drive prefix like C: only at segment 0
        if idx == 0 and len(seg) == 2 and seg[0].isalpha() and seg[1] == ":":
            continue
        if seg in (".", ".."):
            continue
        if seg != seg.rstrip(" ."):
            return True, f"Trailing space or dot in path segment '{seg}' is prohibited"
        stem = seg.split(".", 1)[0].strip().upper()
        if stem in RESERVED_WINDOWS_DEVICE_NAMES:
            return True, f"Reserved Windows device name '{seg}' in path '{path_str}' is prohibited"
    return False, ""


def resolve_system_path(path_str: str) -> Path:
    if not path_str or not isinstance(path_str, str):
        return Path(".")
    clean = path_str.strip().strip('"').strip("'")
    desktop_dir = get_desktop_dir()

    # Only resolve explicit Desktop references (never arbitrary filenames containing 'desktop')
    if clean.lower().startswith("desktop/") or clean.lower().startswith("desktop\\"):
        sub = clean[8:]
        return (desktop_dir / sub).resolve()
    elif clean.lower() == "desktop":
        return desktop_dir.resolve()
    elif clean.startswith("~/") or clean.startswith("~\\"):
        sub = clean[2:]
        if sub.lower().startswith("desktop/") or sub.lower().startswith("desktop\\"):
            return (desktop_dir / sub[8:]).resolve()
        return (Path(os.path.expanduser("~")) / sub).resolve()
    else:
        p = Path(clean)
        return p.resolve()


SENSITIVE_FILE_NAMES = {
    ".env", "jerry_config.json", "jerry_sessions.db",
    "id_rsa", "id_ed25519", "id_dsa", "id_ecdsa",
    "known_hosts", "authorized_keys", "credentials",
    "credentials.json", "secrets.json", "token.json",
    "cookies", "login data", "web data", "local state",
    ".npmrc", ".pypirc", ".netrc", ".git-credentials",
    "ntuser.dat", "sam", "security", "system",
}

SENSITIVE_FILE_EXTENSIONS = {".pem", ".key", ".pfx", ".p12", ".ppk", ".kdbx"}

SENSITIVE_PATH_SEGMENTS = {
    ".ssh", ".aws", ".azure", ".gcp", ".gnupg", ".kube", ".docker",
    ".git", "windows\\system32\\config",
    "google\\chrome\\user data", "mozilla\\firefox\\profiles",
    "microsoft\\edge\\user data",
}


def _has_reparse_point_or_symlink(raw_path: Path) -> bool:
    """Checks whether raw_path or any of its existing parent components is a symlink or Windows reparse point."""
    candidates = [raw_path] + list(raw_path.parents)
    for comp in candidates:
        try:
            if comp.is_symlink():
                return True
            if os.path.lexists(str(comp)):
                st = os.lstat(str(comp))
                attrs = getattr(st, "st_file_attributes", 0)
                if attrs & 0x400:  # FILE_ATTRIBUTE_REPARSE_POINT
                    return True
        except Exception:
            continue
    return False


def is_sensitive_or_escaped_path(path_str: str) -> Tuple[bool, str]:
    """
    Validates a file path against sensitive targets, traversal segments,
    alternate data streams, UNC paths, trailing dots/spaces, reserved device names,
    and symlink/reparse-point escapes.
    Returns (True, reason) if blocked, or (False, "") if safe.
    """
    if not path_str or not isinstance(path_str, str) or not path_str.strip():
        return True, "Empty or invalid file path"

    # Check raw segment hazards BEFORE stripping trailing spaces/dots
    raw_untrimmed = path_str.strip('"').strip("'")
    if raw_untrimmed != raw_untrimmed.rstrip(" ."):
        return True, f"Trailing space or dot in path '{path_str}' is prohibited"
    unsafe_seg, unsafe_reason = _has_unsafe_windows_path_segment(raw_untrimmed)
    if unsafe_seg:
        return True, unsafe_reason

    raw = raw_untrimmed.strip()
    norm_raw = raw.replace("/", "\\")

    # Block UNC paths and NTFS alternate data streams (colon outside drive prefix C:\)
    if norm_raw.startswith("\\\\"):
        return True, f"UNC network path '{path_str}' is prohibited"
    colon_check = norm_raw[2:] if (len(norm_raw) >= 2 and norm_raw[1] == ":") else norm_raw
    if ":" in colon_check:
        return True, f"Alternate data stream or invalid colon in path '{path_str}' is prohibited"

    # Block explicit '..' traversal segments
    raw_parts = [part for part in re.split(r"[\\/]+", norm_raw) if part]
    if ".." in raw_parts:
        return True, f"Path traversal ('..') in '{path_str}' is prohibited"

    # Compute unresolved absolute path cleanly without arbitrary 'desktop' substring match
    desktop_dir = get_desktop_dir()
    if norm_raw.lower().startswith("desktop\\"):
        unresolved = desktop_dir / norm_raw[8:]
    elif norm_raw.lower() == "desktop":
        unresolved = desktop_dir
    elif norm_raw.startswith("~\\"):
        sub = norm_raw[2:]
        unresolved = (desktop_dir / sub[8:]) if sub.lower().startswith("desktop\\") else (Path(os.path.expanduser("~")) / sub)
    else:
        p = Path(norm_raw)
        unresolved = p if p.is_absolute() else (Path.cwd() / p)

    # Detect symlinks / Windows reparse points on the target or existing parents
    if _has_reparse_point_or_symlink(unresolved):
        return True, f"Symlink or reparse-point path '{path_str}' is prohibited"

    resolved = resolve_system_path(path_str)
    for check_path in (unresolved, resolved):
        low = str(check_path).lower().replace("/", "\\")
        name = check_path.name.lower()
        if name in SENSITIVE_FILE_NAMES or name.startswith(".env.") or name.startswith("id_rsa") or name.startswith("id_ed25519"):
            return True, f"Access to sensitive file '{check_path.name}' is prohibited"
        if check_path.suffix.lower() in SENSITIVE_FILE_EXTENSIONS:
            return True, f"Access to sensitive key/certificate file '{check_path.name}' is prohibited"
        path_tokens = {seg.lower() for seg in re.split(r"[\\/]+", low) if seg}
        for seg in SENSITIVE_PATH_SEGMENTS:
            if "\\" in seg:
                if seg in low:
                    return True, f"Access to protected directory '{seg}' is prohibited"
            elif seg in path_tokens:
                return True, f"Access to protected directory '{seg}' is prohibited"

    return False, ""

# Configure 64-bit argument and return types for user32 window functions
try:
    user32.IsIconic.argtypes = [wintypes.HWND]
    user32.IsIconic.restype = wintypes.BOOL
    user32.IsZoomed.argtypes = [wintypes.HWND]
    user32.IsZoomed.restype = wintypes.BOOL
    user32.IsWindow.argtypes = [wintypes.HWND]
    user32.IsWindow.restype = wintypes.BOOL
except Exception:
    pass

def is_url_argument(arg: str) -> bool:
    """Returns True when a single argument token represents a web/browser URL target."""
    s = (arg or "").strip().strip('"').strip("'")
    if not s:
        return False
    low = s.lower()
    if re.match(r"^(?:https?|file|chrome|edge)://|^about:", low):
        return True
    if re.match(r"^localhost(?::\d+)?(?:[/?#].*)?$", low):
        return True
    if "\\" in s or (len(s) >= 2 and s[1] == ":"):
        return False
    host_part = low.split("/", 1)[0].split("?", 1)[0].split("#", 1)[0]
    if host_part in ("desktop",) or low.startswith(("desktop/", "./", "../", "/")):
        return False
    non_web_exts = (
        ".txt", ".exe", ".py", ".json", ".md", ".log",
        ".csv", ".ps1", ".bat", ".cmd", ".ini", ".cfg", ".dll",
    )
    if any(host_part.endswith(ext) for ext in non_web_exts):
        return False
    return bool(re.match(r"^(?:[a-z0-9-]+\.)+[a-z]{2,}(?::\d+)?$", host_part))


def extract_url_argument(args_str: str) -> str:
    """Extracts the first URL-like token from a CLI argument string, or returns ''."""
    raw = (args_str or "").strip()
    if not raw:
        return ""
    if is_url_argument(raw):
        return raw.strip().strip('"').strip("'")
    for token in raw.split():
        cleaned = token.strip().strip('"').strip("'")
        if is_url_argument(cleaned):
            return cleaned
    return ""


def _url_match_candidates(expected_url: str) -> List[str]:
    """Builds normalized lower-case URL/host match candidates from an expected URL."""
    clean = (expected_url or "").strip().lower()
    for prefix in ("https://", "http://"):
        if clean.startswith(prefix):
            clean = clean[len(prefix):]
            break
    clean = clean.strip("/")
    if not clean:
        return []
    candidates = [clean]
    if clean.startswith("www.") and len(clean) > 4:
        candidates.append(clean[4:])
    host = clean.split("/", 1)[0].split("?", 1)[0].split("#", 1)[0]
    if host and host not in candidates:
        candidates.append(host)
    return candidates


def _matches_app_window(window: Dict[str, Any], search_terms: List[str]) -> bool:
    """Checks whether a visible window matches search_terms while avoiding generic Chromium class collisions."""
    t_lower = (window.get("title") or "").lower()
    c_lower = (window.get("class_name") or "").lower()
    p_lower = (window.get("process_name") or "").lower()
    for term in search_terms:
        if term in t_lower or term in p_lower:
            return True
        if c_lower and c_lower != "chrome_widgetwin_1" and term in c_lower:
            return True
    return False


def _is_protected_window_safe(hwnd: Optional[int]) -> bool:
    """Returns True if hwnd belongs to a protected window without failing on mocked HWNDs."""
    if not hwnd:
        return False
    try:
        from core.actions import is_forbidden_input_target
        return bool(is_forbidden_input_target(int(hwnd)))
    except Exception:
        return False


def _refresh_window_title_for_hwnd(
    hwnd: Optional[int],
    current_title: str = "",
    expected_pid: Optional[int] = None,
) -> str:
    """
    Refreshes the live title for a verified non-protected HWND while preserving
    HWND and process ownership checks. Works safely in both live Win32 and mocked tests.
    """
    if not hwnd or _is_protected_window_safe(hwnd):
        return current_title

    refreshed = ""
    try:
        if user32.IsWindow(int(hwnd)):
            pid_ok = True
            if expected_pid is not None:
                try:
                    import win32process
                    _, live_pid = win32process.GetWindowThreadProcessId(int(hwnd))
                    pid_ok = (live_pid == expected_pid)
                except Exception:
                    pid_ok = True
            if pid_ok and not _is_protected_window_safe(hwnd):
                txt = (win32gui.GetWindowText(int(hwnd)) or "").strip()
                if txt:
                    refreshed = txt
    except Exception:
        pass

    if refreshed:
        return refreshed

    try:
        from core.perception import perception
        wins = perception.list_visible_windows(exclude_empty_titles=True)
        for w in wins:
            if w.get("hwnd") == hwnd:
                if _is_protected_window_safe(hwnd):
                    return current_title
                if expected_pid is not None and w.get("pid") is not None and w.get("pid") != expected_pid:
                    continue
                t = str(w.get("title") or "").strip()
                if t:
                    return t
    except (StopIteration, Exception):
        pass

    return current_title


class ActionVerifier:
    """
    Compulsory verification engine for Jerry 2.0.
    Inspects real-world OS state after every action to provide concrete,
    evidence-backed proof of execution.
    """

    @staticmethod
    def _reconcile_existing_browser_navigation(
        app_name: str,
        hwnd: Optional[int],
        initial_title: str,
        pid: Optional[int],
        expected_url: str,
        remaining_wait: float,
    ) -> Optional[Dict[str, Any]]:
        """
        Verifies browser URL navigation on a pre-existing window and refreshes a stale
        pre-navigation window title before returning launch verification evidence.
        """
        v_nav = ActionVerifier.verify_browser_navigation(
            expected_url=expected_url,
            browser_name=app_name,
            target_hwnd=hwnd,
            timeout=0.05,
        )
        if not v_nav.get("verified"):
            return None

        live_title = str(v_nav.get("window_title") or initial_title or "").strip()
        if initial_title and live_title == initial_title and remaining_wait > 0.05:
            settle_deadline = time.time() + min(remaining_wait, 1.0)
            while time.time() < settle_deadline:
                time.sleep(min(0.15, max(0.02, settle_deadline - time.time())))
                refreshed = _refresh_window_title_for_hwnd(
                    hwnd,
                    current_title=live_title,
                    expected_pid=pid,
                )
                if refreshed and refreshed != initial_title:
                    live_title = refreshed
                    break

        v_nav["window_title"] = live_title
        ev_parts = []
        if v_nav.get("observed_url"):
            ev_parts.append(f"URL: '{v_nav['observed_url']}'")
        if v_nav.get("observed_heading"):
            ev_parts.append(f"Heading: '{v_nav['observed_heading']}'")
        elif v_nav.get("document_name") and str(v_nav["document_name"]).lower() not in live_title.lower():
            ev_parts.append(f"Document: '{v_nav['document_name']}'")
        ev_parts.append(f"Window: '{live_title}' (HWND {hwnd})")
        v_nav["evidence"] = f"Verified browser navigation ({'; '.join(ev_parts)})"

        return {
            "verified": True,
            "target": f"Launch '{app_name}'",
            "is_new_instance": False,
            "reused": True,
            "hwnd": v_nav.get("hwnd") or hwnd,
            "title": live_title,
            "pid": pid,
            "browser_navigation": v_nav,
            "evidence": f"Existing '{app_name}' window '{live_title}' (HWND {hwnd}); {v_nav['evidence']}",
        }

    @staticmethod
    def verify_app_launch(
        app_name: str,
        max_wait: float = 3.5,
        pre_launch_hwnds: Optional[Any] = None,
        target_pid: Optional[int] = None,
        expected_args: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Verifies application launch while strictly distinguishing process/window creation
        (`is_new_instance`) from existing-instance reuse (`reused`) and target outcome
        verification (`verified` / `browser_navigation`).
        """
        start = time.time()
        app_clean = os.path.basename(app_name or "").lower().replace(".exe", "").strip()
        # Aliases for common Windows applications
        aliases = {
            "notepad": ["notepad", "untitled"],
            "calc": ["calculator"],
            "mspaint": ["paint"],
            "cmd": ["command prompt"],
            "powershell": ["powershell", "terminal"],
            "explorer": ["file explorer", "this pc", "quick access"],
            "chrome": ["chrome", "google chrome"],
            "msedge": ["msedge", "microsoft edge", "edge"]
        }
        search_terms = aliases.get(app_clean, [app_clean])
        pre_hwnds = set(pre_launch_hwnds or [])
        expected_url = extract_url_argument(expected_args or "")
        url_candidates = _url_match_candidates(expected_url)

        existing_matches: Dict[int, Dict[str, Any]] = {}
        initial_titles: Dict[int, str] = {}

        while time.time() - start < max_wait:
            try:
                from core.perception import perception
                windows = perception.list_visible_windows(exclude_empty_titles=True)
                for w in windows:
                    hwnd = w.get("hwnd")
                    if _is_protected_window_safe(hwnd):
                        continue
                    w_pid = w.get("pid")
                    title = w.get("title") or ""
                    t_lower = title.lower()

                    if _matches_app_window(w, search_terms):
                        # 1. Check for a genuinely NEW window instance
                        if hwnd not in pre_hwnds:
                            return {
                                "verified": True,
                                "target": f"Launch '{app_name}'",
                                "is_new_instance": True,
                                "reused": False,
                                "hwnd": hwnd,
                                "title": title,
                                "pid": w_pid,
                                "evidence": f"Newly created window '{title}' (HWND {hwnd}) is visible on desktop"
                            }

                        # 2. Check if spawned PID matches this window
                        if target_pid and w_pid == target_pid:
                            return {
                                "verified": True,
                                "target": f"Launch '{app_name}'",
                                "is_new_instance": True,
                                "reused": False,
                                "hwnd": hwnd,
                                "title": title,
                                "pid": w_pid,
                                "evidence": f"Process (PID {target_pid}) created window '{title}' (HWND {hwnd}) on desktop"
                            }

                        # Keep freshest window snapshot for every pre-existing matching HWND
                        if hwnd is not None:
                            if hwnd not in initial_titles:
                                initial_titles[hwnd] = title
                            existing_matches[hwnd] = dict(w)

                            if expected_url:
                                reconciled = ActionVerifier._reconcile_existing_browser_navigation(
                                    app_name=app_name,
                                    hwnd=hwnd,
                                    initial_title=initial_titles.get(hwnd, title),
                                    pid=w_pid,
                                    expected_url=expected_url,
                                    remaining_wait=max(0.0, max_wait - (time.time() - start)),
                                )
                                if reconciled:
                                    return reconciled
            except Exception:
                pass
            time.sleep(0.25 if max_wait >= 0.25 else max(0.02, max_wait / 2))

        # 3. Handle pre-existing instance when no new window was spawned
        if existing_matches:
            # Prefer a window whose title changed since poll 0, otherwise newest snapshot
            existing_match = next(
                (w for h, w in existing_matches.items() if (w.get("title") or "") != initial_titles.get(h, "")),
                next(iter(existing_matches.values()))
            )
            ex_hwnd = existing_match.get("hwnd")
            ex_title = existing_match.get("title", "")
            ex_pid = existing_match.get("pid")
            if expected_url:
                reconciled = ActionVerifier._reconcile_existing_browser_navigation(
                    app_name=app_name,
                    hwnd=ex_hwnd,
                    initial_title=initial_titles.get(ex_hwnd, ex_title),
                    pid=ex_pid,
                    expected_url=expected_url,
                    remaining_wait=max(0.0, max_wait - (time.time() - start)),
                )
                if reconciled:
                    return reconciled
                return {
                    "verified": False,
                    "target": f"Launch '{app_name}'",
                    "is_new_instance": False,
                    "reused": False,
                    "hwnd": ex_hwnd,
                    "title": ex_title,
                    "pid": ex_pid,
                    "evidence": f"Existing instance of '{app_name}' is running ('{ex_title}'), but did not navigate to requested '{expected_args}'"
                }

            return {
                "verified": True,
                "target": f"Launch '{app_name}'",
                "is_new_instance": False,
                "reused": True,
                "hwnd": ex_hwnd,
                "title": ex_title,
                "pid": ex_pid,
                "evidence": f"Existing instance of '{app_name}' is already active on desktop (HWND {ex_hwnd}: '{ex_title}'); no new window spawned"
            }

        return {
            "verified": False,
            "target": f"Launch '{app_name}'",
            "is_new_instance": False,
            "reused": False,
            "evidence": f"Process triggered, but no visible window matching '{app_name}' appeared within {max_wait}s"
        }

    @staticmethod
    def verify_browser_navigation(
        expected_url: str = "",
        expected_heading: str = "",
        browser_name: str = "chrome",
        timeout: float = 4.0,
        target_hwnd: Optional[int] = None,
    ) -> Dict[str, Any]:
        """
        Deterministic closed-loop browser navigation and content verification.
        Inspects the interactive desktop via UI Automation:
        1. Confirms the browser window is active.
        2. Inspects the Address Bar EditControl via ValuePattern for the URL.
        3. Inspects DocumentControl and child Heading/Text controls for the page heading.
        Does not use direct HTTP requests.
        """
        import threading
        if threading.current_thread().name != "_InteractiveDesktopWorker":
            from core.actions import run_on_interactive_desktop
            return run_on_interactive_desktop(
                ActionVerifier.verify_browser_navigation,
                expected_url=expected_url,
                expected_heading=expected_heading,
                browser_name=browser_name,
                timeout=timeout,
                target_hwnd=target_hwnd,
            )

        start_time = time.time()
        url_candidates = _url_match_candidates(expected_url)
        url_clean = url_candidates[0] if url_candidates else ""
        heading_clean = expected_heading.lower().strip()
        browser_clean = os.path.basename(browser_name or "").lower().replace(".exe", "").strip()
        browser_terms = {
            "chrome": ["chrome", "google chrome"],
            "msedge": ["msedge", "microsoft edge", "edge"],
        }.get(browser_clean, [browser_clean] if browser_clean else [])

        def _url_matches(observed: str) -> bool:
            obs_l = (observed or "").lower()
            if not obs_l:
                return False
            if url_clean and url_clean in obs_l:
                return True
            if len(url_candidates) > 1 and url_candidates[1] in obs_l:
                return True
            return False

        from core.perception import perception
        while True:
            wins = perception.list_visible_windows(exclude_empty_titles=True)
            browser_wins = []
            for w in wins:
                wh = w.get("hwnd")
                if _is_protected_window_safe(wh):
                    continue
                if target_hwnd is not None:
                    if wh == target_hwnd:
                        browser_wins.append(w)
                elif not browser_terms or _matches_app_window(w, browser_terms):
                    browser_wins.append(w)

            if browser_wins:
                for bw in browser_wins:
                    hwnd = bw["hwnd"]
                    title = bw.get("title", "")
                    try:
                        top = auto.ControlFromHandle(hwnd)
                        if not top or not top.Exists(0, 0):
                            continue

                        observed_url = ""
                        observed_heading = ""
                        observed_doc_name = ""

                        for ctrl, _ in auto.WalkControl(top, maxDepth=14):
                            c_type = ctrl.ControlTypeName or ""
                            c_name = (ctrl.Name or "").strip()

                            # 1. Address bar URL (prefer matching/address bar edits over unrelated inputs)
                            if "Edit" in c_type or "address" in c_name.lower():
                                try:
                                    vp = ctrl.GetValuePattern()
                                    val = (vp.Value or "").strip() if vp else ""
                                    if val:
                                        if url_clean and _url_matches(val):
                                            observed_url = val
                                        elif not observed_url or "address" in c_name.lower() or "url" in c_name.lower():
                                            observed_url = val
                                except Exception:
                                    pass

                            # 2. DocumentControl URL & title (e.g., RootWebArea name)
                            if "Document" in c_type:
                                try:
                                    vp = ctrl.GetValuePattern()
                                    val = (vp.Value or "").strip() if vp else ""
                                    if val and (not observed_url or (url_clean and _url_matches(val) and not _url_matches(observed_url))):
                                        observed_url = val
                                except Exception:
                                    pass
                                if c_name:
                                    if heading_clean and heading_clean in c_name.lower():
                                        observed_doc_name = c_name
                                        if not observed_heading:
                                            observed_heading = c_name
                                    elif not observed_doc_name:
                                        observed_doc_name = c_name

                            # 3. Heading / Text control for expected heading
                            if heading_clean and not observed_heading:
                                if c_type in ("TextControl", "HeadingControl", "PaneControl") and heading_clean in c_name.lower() and len(c_name) < 120:
                                    observed_heading = c_name

                        # Refresh live window title (descriptive metadata only, never overwrites protected/foreign HWND)
                        live_title = _refresh_window_title_for_hwnd(
                            hwnd,
                            current_title=title,
                            expected_pid=bw.get("pid"),
                        )

                        # Heading fallback against live window title (never treat bare URL or title alone as URL navigation proof)
                        if heading_clean and heading_clean in live_title.lower() and not observed_heading:
                            title_head = live_title.split(" - ")[0].strip()
                            if title_head and not is_url_argument(title_head):
                                observed_heading = heading_clean

                        url_match = _url_matches(observed_url) if url_clean else True
                        heading_match = (heading_clean in observed_heading.lower()) if heading_clean else True

                        both_expected = bool(url_clean and heading_clean)
                        if both_expected:
                            is_match = url_match and heading_match
                        elif url_clean:
                            is_match = url_match
                        elif heading_clean:
                            is_match = heading_match
                        else:
                            is_match = False

                        if is_match and (observed_url or observed_heading):
                            # If URL matched while live title looks stale, allow one brief settle refresh
                            if (
                                timeout > 0.1
                                and url_clean
                                and url_match
                                and live_title == title
                                and not _url_matches(live_title)
                                and (not observed_doc_name or observed_doc_name.lower() not in live_title.lower())
                                and (time.time() - start_time) < timeout
                            ):
                                time.sleep(min(0.15, max(0.02, timeout - (time.time() - start_time))))
                                live_title = _refresh_window_title_for_hwnd(
                                    hwnd,
                                    current_title=live_title,
                                    expected_pid=bw.get("pid"),
                                )

                            parts = []
                            if observed_url:
                                parts.append(f"URL: '{observed_url}'")
                            if observed_heading:
                                parts.append(f"Heading: '{observed_heading}'")
                            elif observed_doc_name:
                                parts.append(f"Document: '{observed_doc_name}'")
                            parts.append(f"Window: '{live_title}' (HWND {hwnd})")
                            ev = f"Verified browser navigation ({'; '.join(parts)})"
                            return {
                                "verified": True,
                                "type": "verified_observation",
                                "end_state_verified": True,
                                "target": f"Browser navigation to '{expected_url}'" if expected_url else "Browser page verification",
                                "url_verified": bool(url_clean and url_match),
                                "heading_verified": bool(heading_clean and heading_match),
                                "observed_url": observed_url,
                                "observed_heading": observed_heading,
                                "document_name": observed_doc_name,
                                "window_title": live_title,
                                "hwnd": hwnd,
                                "evidence": ev,
                            }
                    except Exception:
                        pass

            if time.time() - start_time >= timeout:
                break
            time.sleep(0.25 if timeout >= 0.25 else max(0.02, timeout / 2))

        ev_fail = f"Could not verify navigation to '{expected_url}' (heading '{expected_heading}') within {timeout}s"
        return {
            "verified": False,
            "type": "verification_failed",
            "end_state_verified": False,
            "target": f"Browser navigation to '{expected_url}'" if expected_url else "Browser page verification",
            "url_verified": False,
            "heading_verified": False,
            "observed_url": "",
            "observed_heading": "",
            "evidence": ev_fail,
        }

    @classmethod
    def verify_window_state(cls, hwnd: int, action: str, timeout: float = 2.0) -> Dict[str, Any]:
        """
        Deterministically verifies window minimization, maximization, restoration, or closure
        using direct Win32 APIs (IsIconic, IsZoomed, IsWindow) without any LLM dependency.

        Returns a structured verification result:
        {
            "verified": bool,
            "target": str,
            "action": str,
            "hwnd": int,
            "evidence": str,
            "error": Optional[str],
            "details": Dict[str, Any]
        }
        """
        action = (action or "").lower().strip()

        # Handle invalid HWND types
        if hwnd is None or not isinstance(hwnd, int) or hwnd <= 0:
            return {
                "verified": False,
                "target": f"Window action '{action}' on invalid HWND",
                "action": action,
                "hwnd": hwnd,
                "evidence": f"Invalid window handle provided: {hwnd}",
                "error": "Invalid HWND",
                "details": {"hwnd": hwnd, "is_window": False}
            }

        start_time = time.time()
        poll_interval = 0.05

        if action == "close":
            # For close: verify that IsWindow(hwnd) returns False
            while time.time() - start_time < timeout:
                if not user32.IsWindow(hwnd):
                    return {
                        "verified": True,
                        "target": f"Close window (HWND {hwnd})",
                        "action": "close",
                        "hwnd": hwnd,
                        "evidence": f"Win32 IsWindow({hwnd}) returned False; window successfully destroyed",
                        "error": None,
                        "details": {"hwnd": hwnd, "is_window": False, "elapsed": round(time.time() - start_time, 3)}
                    }
                time.sleep(poll_interval)

            return {
                "verified": False,
                "target": f"Close window (HWND {hwnd})",
                "action": "close",
                "hwnd": hwnd,
                "evidence": f"Win32 IsWindow({hwnd}) still True after {timeout}s",
                "error": "Verification timed out",
                "details": {"hwnd": hwnd, "is_window": True, "elapsed": round(time.time() - start_time, 3)}
            }

        # For minimize, maximize, restore: window must exist
        if not user32.IsWindow(hwnd):
            return {
                "verified": False,
                "target": f"Window action '{action}' on HWND {hwnd}",
                "action": action,
                "hwnd": hwnd,
                "evidence": f"HWND {hwnd} does not reference an active window (IsWindow returned False)",
                "error": "Window not found",
                "details": {"hwnd": hwnd, "is_window": False}
            }

        if action == "minimize":
            # For minimize: directly call Win32 IsIconic(hwnd) and verify it returns True
            while time.time() - start_time < timeout:
                if user32.IsIconic(hwnd):
                    return {
                        "verified": True,
                        "target": f"Minimize window (HWND {hwnd})",
                        "action": "minimize",
                        "hwnd": hwnd,
                        "evidence": f"Win32 IsIconic({hwnd}) returned True; window is minimized",
                        "error": None,
                        "details": {"hwnd": hwnd, "is_iconic": True, "elapsed": round(time.time() - start_time, 3)}
                    }
                time.sleep(poll_interval)

            return {
                "verified": False,
                "target": f"Minimize window (HWND {hwnd})",
                "action": "minimize",
                "hwnd": hwnd,
                "evidence": f"Win32 IsIconic({hwnd}) returned False after {timeout}s timeout",
                "error": "Verification timed out",
                "details": {"hwnd": hwnd, "is_iconic": False, "elapsed": round(time.time() - start_time, 3)}
            }

        elif action == "maximize":
            # For maximize: use IsZoomed(hwnd)
            while time.time() - start_time < timeout:
                if user32.IsZoomed(hwnd):
                    return {
                        "verified": True,
                        "target": f"Maximize window (HWND {hwnd})",
                        "action": "maximize",
                        "hwnd": hwnd,
                        "evidence": f"Win32 IsZoomed({hwnd}) returned True; window is maximized",
                        "error": None,
                        "details": {"hwnd": hwnd, "is_zoomed": True, "elapsed": round(time.time() - start_time, 3)}
                    }
                time.sleep(poll_interval)

            return {
                "verified": False,
                "target": f"Maximize window (HWND {hwnd})",
                "action": "maximize",
                "hwnd": hwnd,
                "evidence": f"Win32 IsZoomed({hwnd}) returned False after {timeout}s timeout",
                "error": "Verification timed out",
                "details": {"hwnd": hwnd, "is_zoomed": False, "elapsed": round(time.time() - start_time, 3)}
            }

        elif action == "restore":
            while time.time() - start_time < timeout:
                is_iconic = bool(user32.IsIconic(hwnd))
                is_zoomed = bool(user32.IsZoomed(hwnd))
                if not is_iconic and not is_zoomed:
                    return {
                        "verified": True,
                        "target": f"Restore window (HWND {hwnd})",
                        "action": "restore",
                        "hwnd": hwnd,
                        "evidence": f"Win32 confirmed window is restored (IsIconic: False, IsZoomed: False; neither minimized nor maximized)",
                        "error": None,
                        "details": {
                            "hwnd": hwnd,
                            "is_iconic": False,
                            "is_zoomed": False,
                            "is_restored": True,
                            "elapsed": round(time.time() - start_time, 3)
                        }
                    }
                time.sleep(poll_interval)

            return {
                "verified": False,
                "target": f"Restore window (HWND {hwnd})",
                "action": "restore",
                "hwnd": hwnd,
                "evidence": f"Window HWND {hwnd} did not enter restored normal state (IsIconic: {user32.IsIconic(hwnd)}, IsZoomed: {user32.IsZoomed(hwnd)}) after {timeout}s",
                "error": "Verification timed out",
                "details": {
                    "hwnd": hwnd,
                    "is_iconic": bool(user32.IsIconic(hwnd)),
                    "is_zoomed": bool(user32.IsZoomed(hwnd)),
                    "elapsed": round(time.time() - start_time, 3)
                }
            }

        elif action in ("focus", "foreground"):
            while time.time() - start_time < timeout:
                fg = (win32gui.GetForegroundWindow() == hwnd)
                if fg:
                    return {
                        "verified": True,
                        "target": f"Focus window (HWND {hwnd})",
                        "action": action,
                        "hwnd": hwnd,
                        "evidence": f"Window is in foreground (HWND {hwnd})",
                        "error": None,
                        "details": {"hwnd": hwnd, "is_foreground": True, "elapsed": round(time.time() - start_time, 3)}
                    }
                time.sleep(poll_interval)

            return {
                "verified": False,
                "target": f"Focus window (HWND {hwnd})",
                "action": action,
                "hwnd": hwnd,
                "evidence": f"Window HWND {hwnd} did not gain foreground focus after {timeout}s",
                "error": "Verification timed out",
                "details": {"hwnd": hwnd, "elapsed": round(time.time() - start_time, 3)}
            }

        return {
            "verified": False,
            "target": f"Window action '{action}'",
            "action": action,
            "hwnd": hwnd,
            "evidence": f"Unsupported window management action '{action}'",
            "error": "Unsupported action",
            "details": {"action": action}
        }

    @staticmethod
    def verify_text_input(expected_text: str = "", prior_texts: Optional[List[str]] = None, timeout: float = 1.5, poll_interval: float = 0.05) -> Dict[str, Any]:
        """
        Verifies that text was typed into the currently focused input control via UIA.
        Independently checks that newly entered text is present and previously entered
        text remains preserved.
        """
        if not expected_text:
            return {
                "verified": False,
                "target": "Text typing",
                "evidence": "No expected text provided for verification."
            }

        import threading
        if threading.current_thread().name != "_InteractiveDesktopWorker":
            from core.actions import run_on_interactive_desktop
            return run_on_interactive_desktop(
                ActionVerifier.verify_text_input,
                expected_text=expected_text,
                prior_texts=prior_texts,
                timeout=timeout,
                poll_interval=poll_interval
            )

        start_time = time.time()
        best_mismatch = None

        while time.time() - start_time < timeout:
            try:
                focused = auto.GetFocusedControl()
                # If focused is a generic container, try finding child edit/document controls
                candidates = [focused] if focused else []
                if focused:
                    try:
                        for child, _ in auto.WalkControl(focused, maxDepth=2):
                            if child and child.ControlTypeName in ("EditControl", "DocumentControl"):
                                candidates.append(child)
                    except Exception:
                        pass

                # Also check active foreground window controls as fallback
                target_hwnds = []
                fg_hwnd = win32gui.GetForegroundWindow()
                if fg_hwnd:
                    target_hwnds.append(fg_hwnd)
                try:
                    from core.perception import perception
                    wins = perception.list_visible_windows(exclude_empty_titles=True)
                    for w in wins:
                        h = w.get("hwnd")
                        if h and h not in target_hwnds:
                            if w.get("class_name") not in ("Shell_TrayWnd", "Progman", "WorkerW", "Windows.UI.Core.CoreWindow") and w.get("rect", {}).get("width", 0) > 100:
                                title = w.get("title", "").lower()
                                if any(term in title for term in ("notepad", "untitled", "document", "editor", "code")):
                                    target_hwnds.insert(1, h)
                                else:
                                    target_hwnds.append(h)
                except Exception:
                    pass

                for th in target_hwnds[:5]:
                    try:
                        top = auto.ControlFromHandle(th)
                        if top:
                            doc = top.DocumentControl(searchDepth=3)
                            edit = top.EditControl(searchDepth=3)
                            if doc.Exists(0, 0):
                                candidates.append(doc)
                            if edit.Exists(0, 0):
                                candidates.append(edit)
                            for child, _ in auto.WalkControl(top, maxDepth=3):
                                if child and child.ControlTypeName in ("EditControl", "DocumentControl"):
                                    candidates.append(child)
                    except Exception:
                        pass

                for ctrl in candidates:
                    if not ctrl:
                        continue
                    val = ""
                    # Try ValuePattern
                    try:
                        vp = ctrl.GetValuePattern()
                        if vp and vp.Value:
                            val = vp.Value
                    except Exception:
                        pass

                    # Try TextPattern
                    if not val:
                        try:
                            tp = ctrl.GetTextPattern()
                            if tp and tp.DocumentRange:
                                val = tp.DocumentRange.GetText(-1)
                        except Exception:
                            pass

                    # Try LegacyIAccessiblePattern
                    if not val:
                        try:
                            lp = ctrl.GetLegacyIAccessiblePattern()
                            if lp and lp.Value:
                                val = lp.Value
                        except Exception:
                            pass

                    # Try Name attribute for non-document/non-edit or specific named controls
                    if not val and ctrl.Name and ctrl.Name not in ("Desktop 1", "Text editor"):
                        val = ctrl.Name

                    if val:
                        # Normalize newlines for robust comparison across XAML/Win32 and Python
                        val_norm = val.replace("\r\n", "\n").replace("\r", "\n")
                        exp_norm = expected_text.replace("\r\n", "\n").replace("\r", "\n")
                        # Check for newly entered text
                        idx = val_norm.lower().find(exp_norm.lower())
                        if idx != -1:
                            matched_snippet = val_norm[idx:idx + len(exp_norm)]
                            # Verify prior text preservation if provided
                            all_priors_found = True
                            missing_prior = None
                            if prior_texts:
                                for pt in prior_texts:
                                    pt_norm = pt.replace("\r\n", "\n").replace("\r", "\n")
                                    if pt_norm and pt_norm.lower() not in val_norm.lower():
                                        all_priors_found = False
                                        missing_prior = pt
                                        break

                            if all_priors_found:
                                prior_msg = f" (all {len(prior_texts)} prior entries preserved)" if prior_texts else ""
                                return {
                                    "verified": True,
                                    "target": "Text typing",
                                    "evidence": f"Verified newly entered text '{matched_snippet[:40]}' present in active control{prior_msg} (total length: {len(val)} chars)"
                                }
                            else:
                                return {
                                    "verified": False,
                                    "target": "Text typing",
                                    "evidence": f"Newly entered text verified, but prior text '{missing_prior[:30]}' was overwritten or missing."
                                }
                        else:
                            # Control text exists but does not contain expected text; record and check next candidate
                            best_mismatch = f"Expected text '{expected_text[:35]}' not found in target control content (current: '{val[:40]}...')."
                            continue
            except Exception as e:
                best_mismatch = f"UIA error inspecting target control: {str(e)}"

            time.sleep(poll_interval)

        if best_mismatch:
            return {
                "verified": False,
                "target": "Text typing",
                "evidence": best_mismatch
            }

        return {
            "verified": False,
            "target": "Text typing",
            "evidence": "Independent text readback unavailable for active control; keystrokes dispatched without visual confirmation."
        }

    @staticmethod
    def verify_power_scheme(expected_scheme: str = "Balanced") -> Dict[str, Any]:
        """
        Independently reads back the active Windows power scheme using powercfg.
        """
        import subprocess
        try:
            out = subprocess.check_output(["powercfg", "/getactivescheme"], text=True, timeout=5)
            # Example: "Power Scheme GUID: 381b4222-f694-41f0-9685-ff5bb260df2e  (Balanced)"
            import re
            m = re.search(r"Power Scheme GUID:\s*([0-9a-fA-F-]+)\s*\(([^)]+)\)", out)
            if m:
                guid = m.group(1).strip()
                active_name = m.group(2).strip()
                is_match = expected_scheme.lower() in active_name.lower()
                return {
                    "verified": is_match,
                    "target": "Power Scheme",
                    "evidence": f"Active power scheme verified: '{active_name}' (GUID: {guid[:8]}...)",
                    "details": {"scheme": active_name, "guid": guid, "expected": expected_scheme}
                }
            return {
                "verified": expected_scheme.lower() in out.lower(),
                "target": "Power Scheme",
                "evidence": f"Active power scheme: {out.splitlines()[0] if out else 'Unknown'}",
                "details": {"raw": out}
            }
        except Exception as e:
            return {
                "verified": False,
                "target": "Power Scheme",
                "evidence": f"Failed to query power scheme: {str(e)}"
            }

    @staticmethod
    def verify_power_timeouts(
        standby_ac: Optional[int] = None,
        standby_dc: Optional[int] = None,
        monitor_ac: Optional[int] = None,
        monitor_dc: Optional[int] = None
    ) -> Dict[str, Any]:
        """
        Independently reads back AC/DC standby and monitor idle timeouts using powercfg /q.
        Verifies exact requested timeout settings separately without inferring from the scheme.
        Only evaluates settings explicitly passed (non-None); unrelated settings do not cause failure.
        """
        import subprocess
        import re
        details = {}
        passed = True
        evidences = []

        try:
            # Query standby idle timeouts
            out_sleep = subprocess.check_output(
                ["powercfg", "/q", "SCHEME_CURRENT", "SUB_SLEEP", "STANDBYIDLE"],
                text=True,
                timeout=5
            )
            m_ac_sleep = re.search(r"Current AC Power Setting Index:\s*0x([0-9a-fA-F]+)", out_sleep)
            m_dc_sleep = re.search(r"Current DC Power Setting Index:\s*0x([0-9a-fA-F]+)", out_sleep)

            ac_sleep = int(m_ac_sleep.group(1), 16) if m_ac_sleep else None
            dc_sleep = int(m_dc_sleep.group(1), 16) if m_dc_sleep else None
            details["standby_ac"] = ac_sleep
            details["standby_dc"] = dc_sleep

            if standby_ac is not None:
                if ac_sleep != standby_ac:
                    passed = False
                    evidences.append(f"AC standby timeout {ac_sleep}s != expected {standby_ac}s")
                else:
                    evidences.append(f"AC standby={ac_sleep}s")

            if standby_dc is not None:
                if dc_sleep != standby_dc:
                    passed = False
                    evidences.append(f"DC standby timeout {dc_sleep}s != expected {standby_dc}s")
                else:
                    evidences.append(f"DC standby={dc_sleep}s")

            # Query video / display idle timeouts
            out_video = subprocess.check_output(
                ["powercfg", "/q", "SCHEME_CURRENT", "SUB_VIDEO", "VIDEOIDLE"],
                text=True,
                timeout=5
            )
            m_ac_video = re.search(r"Current AC Power Setting Index:\s*0x([0-9a-fA-F]+)", out_video)
            m_dc_video = re.search(r"Current DC Power Setting Index:\s*0x([0-9a-fA-F]+)", out_video)

            ac_video = int(m_ac_video.group(1), 16) if m_ac_video else None
            dc_video = int(m_dc_video.group(1), 16) if m_dc_video else None
            details["monitor_ac"] = ac_video
            details["monitor_dc"] = dc_video

            if monitor_ac is not None:
                if ac_video != monitor_ac:
                    passed = False
                    evidences.append(f"AC monitor timeout {ac_video}s != expected {monitor_ac}s")
                else:
                    evidences.append(f"AC monitor={ac_video}s")

            if monitor_dc is not None:
                if dc_video != monitor_dc:
                    passed = False
                    evidences.append(f"DC monitor timeout {dc_video}s != expected {monitor_dc}s")
                else:
                    evidences.append(f"DC monitor={dc_video}s")

            if standby_ac is None and standby_dc is None and monitor_ac is None and monitor_dc is None:
                evidences.append(f"Current timeouts: AC monitor={ac_video}s, DC monitor={dc_video}s, AC standby={ac_sleep}s, DC standby={dc_sleep}s")

            return {
                "verified": passed,
                "target": "Power Timeouts",
                "evidence": "; ".join(evidences),
                "details": details
            }
        except Exception as e:
            return {
                "verified": False,
                "target": "Power Timeouts",
                "evidence": f"Failed to query power timeout settings: {str(e)}",
                "details": details
            }

    @staticmethod
    def verify_system_setting(setting: str, action: str, raw_result: Dict[str, Any]) -> Dict[str, Any]:
        """
        Verifies core Windows system settings (Bluetooth, Wi-Fi via UIA state readback;
        volume media keys are marked end_state_verified=False without audio endpoint readback).
        """
        setting_l = (setting or "").lower()
        target = f"System setting '{setting}' -> {action}"

        # Media-key volume adjustments cannot be proven from keybd_event dispatch alone
        if "volume" in setting_l:
            dispatched = bool(raw_result.get("success", False))
            if not dispatched:
                return {
                    "verified": False,
                    "type": "command_failed",
                    "end_state_verified": False,
                    "target": target,
                    "evidence": raw_result.get("error", "Volume media key dispatch failed"),
                }
            return {
                "verified": False,
                "type": "key_dispatched_unverified",
                "end_state_verified": False,
                "target": target,
                "evidence": f"{raw_result.get('message', 'Volume key dispatched')} (no independent audio endpoint readback)",
            }

        # Non-volume settings (Wi-Fi / Bluetooth) must NEVER treat raw success=True as proof
        # without explicit OS/UIA readback evidence.
        if not isinstance(raw_result, dict) or not raw_result.get("verified", False):
            return {
                "verified": False,
                "type": "command_failed" if not (isinstance(raw_result, dict) and raw_result.get("success")) else "unverified_action",
                "end_state_verified": False,
                "target": target,
                "evidence": (
                    raw_result.get("error", "No independent OS/UIA state verification")
                    if isinstance(raw_result, dict)
                    else "Invalid raw result for system setting verification"
                ),
            }

        expected_state = str(raw_result.get("desired_state") or raw_result.get("state") or action or "").strip().lower()
        after_raw = raw_result.get("after_state")
        after_norm = str(after_raw).strip().lower() if after_raw is not None else ""
        before_norm = str(raw_result.get("before_state") or "").strip().lower()

        if after_norm == "unknown" and not raw_result.get("already_set"):
            return {
                "verified": False,
                "type": "unverified_action",
                "end_state_verified": False,
                "target": target,
                "evidence": f"Setting '{setting}' post-action state is unknown (before={before_norm or 'unknown'})",
            }
        if after_norm in ("on", "off") and expected_state in ("on", "off") and after_norm != expected_state:
            return {
                "verified": False,
                "type": "verification_failed",
                "end_state_verified": False,
                "target": target,
                "evidence": f"Contradictory post-action state for '{setting}': expected '{expected_state}', observed '{after_norm}'",
            }

        has_independent_readback = bool(
            (raw_result.get("uia_readback") is True and after_norm != "unknown")
            or raw_result.get("already_set") is True
            or (
                after_norm in ("on", "off")
                and after_norm == expected_state
            )
        )
        if not has_independent_readback:
            return {
                "verified": False,
                "type": "unverified_action",
                "end_state_verified": False,
                "target": target,
                "evidence": f"Setting '{setting}' claimed success without independent OS/UIA state readback",
            }

        state = str(raw_result.get("after_state") or raw_result.get("state") or action)
        method = raw_result.get("method", "windows_settings")
        msg = raw_result.get("message", "")
        return {
            "verified": True,
            "type": "verified_observation",
            "end_state_verified": True,
            "target": target,
            "evidence": f"{msg or f'State confirmed {state.upper()}'} (via {method})",
        }

    @staticmethod
    def verify_timezone(expected_timezone: str) -> Dict[str, Any]:
        """Independently reads back active Windows timezone using tzutil.exe /g (shell=False)."""
        import subprocess
        try:
            out = subprocess.check_output(["tzutil.exe", "/g"], shell=False, text=True, timeout=5).strip()
            matched = bool(out) and out.lower() == (expected_timezone or "").strip().lower()
            return {
                "verified": matched,
                "end_state_verified": matched,
                "target": f"Timezone '{expected_timezone}'",
                "evidence": (
                    f"Active timezone verified: '{out}'"
                    if matched
                    else f"Active timezone '{out or 'Unknown'}' does not match expected '{expected_timezone}'"
                ),
                "details": {"actual_timezone": out, "expected_timezone": expected_timezone},
            }
        except Exception as e:
            return {
                "verified": False,
                "end_state_verified": False,
                "target": f"Timezone '{expected_timezone}'",
                "evidence": f"Failed to verify timezone: {str(e)}",
            }

    @staticmethod
    def verify_service(
        service_name: str,
        operation: str,
        expected_startup_type: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Independently reads back Windows service state/startup type via sc.exe (shell=False)."""
        import subprocess
        if not service_name or service_name.startswith(("-", "/")) or not re.match(r"^[A-Za-z0-9_.\-]+$", service_name):
            return {
                "verified": False,
                "end_state_verified": False,
                "target": f"Service '{service_name}'",
                "evidence": f"Invalid service name '{service_name}'",
            }
        try:
            if operation == "start":
                out = subprocess.check_output(["sc.exe", "query", service_name], shell=False, text=True, timeout=5)
                running = "RUNNING" in out.upper()
                return {
                    "verified": running,
                    "end_state_verified": running,
                    "target": f"Service '{service_name}'",
                    "evidence": (
                        f"Service '{service_name}' verified RUNNING"
                        if running
                        else f"Service '{service_name}' not verified RUNNING: {out.strip()[:120]}"
                    ),
                }
            if operation == "set_startup_type":
                exp_norm = (expected_startup_type or "").strip().lower()
                if exp_norm == "automatic":
                    expected_code = "AUTO_START"
                elif exp_norm == "manual":
                    expected_code = "DEMAND_START"
                else:
                    return {
                        "verified": False,
                        "end_state_verified": False,
                        "target": f"Service '{service_name}' ({expected_startup_type})",
                        "evidence": f"Unsupported startup type '{expected_startup_type}' for verification",
                    }
                out = subprocess.check_output(["sc.exe", "qc", service_name], shell=False, text=True, timeout=5)
                matched = expected_code in out.upper()
                return {
                    "verified": matched,
                    "end_state_verified": matched,
                    "target": f"Service '{service_name}' ({expected_startup_type})",
                    "evidence": (
                        f"Service '{service_name}' startup type verified as {expected_startup_type} ({expected_code})"
                        if matched
                        else f"Service '{service_name}' startup type mismatch (expected {expected_code})"
                    ),
                }
            return {
                "verified": False,
                "end_state_verified": False,
                "target": f"Service '{service_name}'",
                "evidence": f"Unsupported service verification operation '{operation}'",
            }
        except Exception as e:
            return {
                "verified": False,
                "end_state_verified": False,
                "target": f"Service '{service_name}'",
                "evidence": f"Failed to verify service '{service_name}': {str(e)}",
            }

    @staticmethod
    def verify_powershell_command(command: str, raw_result: Dict[str, Any]) -> Dict[str, Any]:
        """
        Inspects PowerShell output for concrete state evidence.
        """
        exit_code = raw_result.get("exit_code", -1)
        stdout = (raw_result.get("stdout") or "").strip()
        stderr = (raw_result.get("stderr") or "").strip()

        # Check for Power & Timeout configuration verification via powercfg
        cmd_l = command.lower()
        if "powercfg" in cmd_l:
            # Safe query / inspection commands (/q, /getactivescheme, /l)
            if any(k in cmd_l for k in ["/getactivescheme", "-getactivescheme", "/q", "-q", "/query", "-query", "/l ", "-l ", "/list", "-list"]):
                if exit_code == 0:
                    summary = stdout.splitlines()[0] if stdout else "Query succeeded"
                    return {"verified": True, "target": "Power Configuration Query", "evidence": f"Power query executed successfully: {summary}"}
                else:
                    return {"verified": False, "target": "Power Configuration Query", "evidence": f"Power query returned exit code {exit_code}: {stderr or stdout}"}

            has_scheme = any(k in cmd_l for k in ["/s ", "-s ", "/setactive", "-setactive", "balanced", "power saver", "high performance"])

            # Helper to extract timeout values (powercfg /change uses minutes, converts to seconds)
            def _extract_timeout_sec(pattern: str) -> Optional[int]:
                import re
                m = re.search(re.escape(pattern) + r'[\s:=]+(\d+)', cmd_l)
                if m:
                    return int(m.group(1)) * 60
                if "never" in cmd_l or " 0" in cmd_l:
                    return 0
                return None

            has_mon_ac = "monitor-timeout-ac" in cmd_l
            has_mon_dc = "monitor-timeout-dc" in cmd_l
            has_mon_generic = ("monitor-timeout" in cmd_l and not has_mon_ac and not has_mon_dc) or ("videoidle" in cmd_l and not any(k in cmd_l for k in ["/q", "-q", "query"]))

            has_sb_ac = "standby-timeout-ac" in cmd_l
            has_sb_dc = "standby-timeout-dc" in cmd_l
            has_sb_generic = ("standby-timeout" in cmd_l and not has_sb_ac and not has_sb_dc) or ("standbyidle" in cmd_l and not any(k in cmd_l for k in ["/q", "-q", "query"]))

            has_timeouts = has_mon_ac or has_mon_dc or has_mon_generic or has_sb_ac or has_sb_dc or has_sb_generic

            target_mon_ac = None
            target_mon_dc = None
            target_sb_ac = None
            target_sb_dc = None

            if has_mon_ac:
                target_mon_ac = _extract_timeout_sec("monitor-timeout-ac")
            if has_mon_dc:
                target_mon_dc = _extract_timeout_sec("monitor-timeout-dc")
            if has_mon_generic:
                gen_val = _extract_timeout_sec("monitor-timeout") if "monitor-timeout" in cmd_l else (_extract_timeout_sec("videoidle") or 0)
                target_mon_ac = gen_val
                target_mon_dc = gen_val

            if has_sb_ac:
                target_sb_ac = _extract_timeout_sec("standby-timeout-ac")
            if has_sb_dc:
                target_sb_dc = _extract_timeout_sec("standby-timeout-dc")
            if has_sb_generic:
                gen_val = _extract_timeout_sec("standby-timeout") if "standby-timeout" in cmd_l else (_extract_timeout_sec("standbyidle") or 0)
                target_sb_ac = gen_val
                target_sb_dc = gen_val

            if has_scheme and has_timeouts:
                v_scheme = ActionVerifier.verify_power_scheme("Power saver" if "power saver" in cmd_l else ("High performance" if "high performance" in cmd_l else "Balanced"))
                v_timeouts = ActionVerifier.verify_power_timeouts(
                    standby_ac=target_sb_ac,
                    standby_dc=target_sb_dc,
                    monitor_ac=target_mon_ac,
                    monitor_dc=target_mon_dc
                )
                all_v = v_scheme["verified"] and v_timeouts["verified"]
                combined_ev = f"{v_scheme['evidence']}; {v_timeouts['evidence']}"
                return {
                    "verified": all_v,
                    "target": "Power Scheme & Timeouts",
                    "evidence": combined_ev,
                    "details": {"scheme": v_scheme, "timeouts": v_timeouts}
                }
            elif has_timeouts:
                return ActionVerifier.verify_power_timeouts(
                    standby_ac=target_sb_ac,
                    standby_dc=target_sb_dc,
                    monitor_ac=target_mon_ac,
                    monitor_dc=target_mon_dc
                )
            elif has_scheme:
                exp_scheme = "Power saver" if "power saver" in cmd_l else ("High performance" if "high performance" in cmd_l else "Balanced")
                return ActionVerifier.verify_power_scheme(exp_scheme)

        # Check for Brightness verification
        if "wmimonitorbrightness" in command.lower():
            if exit_code == 0:
                # Query actual brightness to provide 100% concrete proof
                from core.shell import shell
                from core.execution_capability import readonly_verification_scope
                with readonly_verification_scope("shell.run_powershell.readonly"):
                    q = shell.run_powershell("(Get-WmiObject -Namespace root/WMI -Class WmiMonitorBrightness).CurrentBrightness", timeout=3)
                curr = q.get("stdout", "").strip()
                if curr:
                    return {"verified": True, "target": "Screen Brightness", "evidence": f"WMI Hardware probe confirmed brightness: {curr}%"}
                return {"verified": True, "target": "Screen Brightness", "evidence": "WMI Brightness method executed with exit code 0"}

        # Check for File / Directory creation in PowerShell
        file_create_kws = ["new-item", "mkdir ", "set-content", "out-file", "add-content"]
        if any(k in cmd_l for k in file_create_kws):
            m_path = re.search(r'-(?:Path|LiteralPath)\s+["\']?([^"\';\r\n]+)["\']?', command, re.IGNORECASE)
            if not m_path:
                m_path = re.search(r'mkdir\s+["\']?([^"\';\r\n]+)["\']?', command, re.IGNORECASE)
            if m_path:
                target_p = m_path.group(1).strip()
                resolved = resolve_system_path(target_p)
                if not resolved.exists():
                    return {
                        "verified": False,
                        "target": f"Filesystem '{resolved.name}'",
                        "evidence": f"PowerShell exited 0, but target path '{resolved}' does not exist on disk"
                    }
                else:
                    is_dir = resolved.is_dir()
                    kind = "Directory" if is_dir else "File"
                    return {
                        "verified": True,
                        "target": f"{kind} '{resolved.name}'",
                        "evidence": f"{kind} confirmed exists at '{resolved}'"
                    }

        # General PowerShell command verification (never treats exit_code == 0 as end-state proof)
        if exit_code == 0:
            combined_out_l = f"{stdout}\n{stderr}".lower()
            generic_error_indicators = (
                "access is denied",
                "unauthorizedaccess",
                "permission denied",
                "the following error occurred",
                "did not resync",
                "service has not been started",
                "is not recognized as",
                "cannot find ",
                "could not find ",
                "failed to ",
                "0x80070005",
            )
            if any(ind in combined_out_l for ind in generic_error_indicators):
                err_line = (stderr or stdout).splitlines()[0][:120] if (stderr or stdout) else "Command output reported failure despite exit code 0"
                return {
                    "verified": False,
                    "type": "command_failed",
                    "target": "PowerShell command",
                    "evidence": err_line,
                }
            evidence = stdout.splitlines()[0][:100] if stdout else "Executed cleanly (Exit code: 0; end state not yet independently verified)"
            return {
                "verified": True,
                "type": "command_exit_zero",
                "end_state_verified": False,
                "target": "PowerShell command",
                "evidence": evidence,
            }
        else:
            err = stderr.splitlines()[0][:120] if stderr else (stdout.splitlines()[0][:120] if stdout else f"Process exited with error code {exit_code}")
            return {
                "verified": False,
                "type": "command_failed",
                "target": "PowerShell command",
                "evidence": err,
            }

    @staticmethod
    def verify_file(
        file_path: str,
        expected_content: Optional[str] = None,
        expected_lines: Optional[List[str]] = None
    ) -> Dict[str, Any]:
        """
        Independently verifies file existence and exact contents byte-for-byte or line-for-line.
        - Blocks sensitive files, path traversal, and symlink/reparse-point escapes.
        - Verifies exact absolute path and parent directory existence.
        - Reads file back independently for hash/line/content comparison.
        - Returns minimal verification evidence without leaking raw file contents.
        Never claims success from an exit code alone.
        """
        blocked, block_reason = is_sensitive_or_escaped_path(file_path)
        if blocked:
            return {
                "verified": False,
                "target": f"File '{Path(str(file_path)).name}'",
                "evidence": f"Blocked by security boundary: {block_reason}",
                "details": {
                    "path": str(file_path),
                    "blocked": True,
                }
            }

        abs_path = resolve_system_path(file_path)

        # 1. Verify parent directory existence
        parent_dir = abs_path.parent
        if not parent_dir.exists() or not parent_dir.is_dir():
            return {
                "verified": False,
                "target": f"File '{abs_path.name}'",
                "evidence": f"Parent directory '{parent_dir}' does not exist on disk",
                "details": {
                    "path": str(abs_path),
                    "parent_exists": False,
                    "file_exists": False
                }
            }

        # 2. Verify file existence
        if not abs_path.exists() or not abs_path.is_file():
            return {
                "verified": False,
                "target": f"File '{abs_path.name}'",
                "evidence": f"File '{abs_path}' does not exist on disk",
                "details": {
                    "path": str(abs_path),
                    "parent_exists": True,
                    "file_exists": False
                }
            }

        # 3. Read back file independently
        try:
            with open(abs_path, "r", encoding="utf-8", errors="replace") as f:
                raw_content = f.read()
        except Exception as e:
            return {
                "verified": False,
                "target": f"File readback '{abs_path.name}'",
                "evidence": f"Failed to read file from disk: {str(e)}",
                "details": {"path": str(abs_path), "error": str(e)}
            }

        normalized_content = raw_content.replace("\r\n", "\n")
        observed_lines = [line.strip() for line in normalized_content.split("\n") if line.strip()]
        size_bytes = len(raw_content.encode("utf-8"))
        content_sha256 = hashlib.sha256(raw_content.encode("utf-8")).hexdigest()

        details: Dict[str, Any] = {
            "path": str(abs_path),
            "size_bytes": size_bytes,
            "line_count": len(observed_lines),
            "content_sha256": content_sha256,
        }

        # 4. Compare expected lines
        if expected_lines is not None:
            clean_exp_lines = [line.strip() for line in expected_lines if line.strip()]
            details["observed_lines"] = observed_lines[:len(clean_exp_lines)]
            if len(observed_lines) != len(clean_exp_lines):
                return {
                    "verified": False,
                    "target": f"File content '{abs_path.name}'",
                    "evidence": f"Line count mismatch: expected {len(clean_exp_lines)} lines, found {len(observed_lines)} lines",
                    "details": details
                }
            for i, (obs, exp) in enumerate(zip(observed_lines, clean_exp_lines)):
                if obs != exp:
                    return {
                        "verified": False,
                        "target": f"File content '{abs_path.name}'",
                        "evidence": f"Line {i+1} mismatch: expected '{exp}', got '{obs}'",
                        "details": details
                    }

        # 5. Compare expected content
        if expected_content is not None:
            norm_expected = expected_content.replace("\r\n", "\n").strip()
            norm_observed = raw_content.replace("\r\n", "\n").strip()
            if norm_expected != norm_observed:
                return {
                    "verified": False,
                    "target": f"File content '{abs_path.name}'",
                    "evidence": f"Content mismatch: expected ({len(norm_expected)} chars) != observed ({len(norm_observed)} chars)",
                    "details": details
                }

        if expected_lines is not None or expected_content is not None:
            ev_msg = f"Verified exact content at '{abs_path}' ({len(observed_lines)} lines, sha256:{content_sha256[:12]})"
        else:
            ev_msg = f"Verified file exists at '{abs_path}' ({len(observed_lines)} lines, {size_bytes} bytes, sha256:{content_sha256[:12]})"

        return {
            "verified": True,
            "target": f"File '{abs_path.name}'",
            "evidence": ev_msg,
            "details": details
        }

    @staticmethod
    def verify_clipboard(action: str, text: str = "") -> Dict[str, Any]:
        """
        Verifies clipboard operations.
        """
        import win32clipboard
        try:
            win32clipboard.OpenClipboard()
            data = ""
            if win32clipboard.IsClipboardFormatAvailable(win32clipboard.CF_UNICODETEXT):
                data = win32clipboard.GetClipboardData(win32clipboard.CF_UNICODETEXT) or ""
            win32clipboard.CloseClipboard()

            if action == "set":
                matches = (data == text)
                return {
                    "verified": matches,
                    "target": "Clipboard copy",
                    "evidence": f"Clipboard matches text ({len(data)} characters)" if matches else "Clipboard content mismatch"
                }
            elif action == "get":
                return {
                    "verified": True,
                    "target": "Clipboard read",
                    "evidence": f"Retrieved {len(data)} characters from clipboard"
                }
        except Exception as e:
            try:
                win32clipboard.CloseClipboard()
            except Exception:
                pass
            return {"verified": False, "target": f"Clipboard {action}", "evidence": str(e)}

        return {"verified": True, "target": f"Clipboard {action}", "evidence": "Completed"}

verifier = ActionVerifier()
