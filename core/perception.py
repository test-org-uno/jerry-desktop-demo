from collections import deque
import ctypes
from ctypes import wintypes
import psutil
import re
import time
from typing import Dict, Any, List, Optional, Set, Tuple
import win32gui
import win32process
import win32con
import uiautomation as auto

# Ensure high DPI awareness so coordinate calculations match screen exactly
try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2) # Per-monitor DPI aware
except Exception:
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


class WindowsPerception:
    """
    Perception engine that inspects the Windows desktop without taking any screenshots.
    Uses native Win32 APIs and Windows UI Automation (UIA) to discover windows,
    elements, text, states, and coordinates.
    """

    DEFAULT_OUTER_MAX_NODES = 200
    DEFAULT_OUTER_MAX_DEPTH = 6
    DEFAULT_BROWSER_OUTER_MAX_DEPTH = 8
    DEFAULT_DOC_MAX_NODES = 500
    DEFAULT_DOC_MAX_DEPTH = 18
    DEFAULT_HEADING_DESCENDANT_MAX_DEPTH = 4
    DEFAULT_HEADING_DESCENDANT_MAX_NODES = 30
    DEFAULT_MAX_HEADINGS = 10
    DEFAULT_TIME_BUDGET_SEC = 3.5

    ACTIONABLE_TYPES = {
        "ButtonControl", "EditControl", "HyperlinkControl",
        "MenuItemControl", "CheckBoxControl", "RadioButtonControl",
        "ComboBoxControl", "TabItemControl", "ListItemControl",
        "TreeItemControl", "TextControl", "CustomControl", "PaneControl",
        "DocumentControl", "HeadingControl",
    }
    CONTAINER_ONLY_TYPES = {"PaneControl", "CustomControl", "GroupControl", "ThumbControl"}
    SECONDARY_DOC_CONTAINERS = {
        "ListControl", "MenuControl", "MenuBarControl", "ToolBarControl",
        "TreeControl", "TabControl", "TableControl", "DataGridControl",
        "HeaderControl", "StatusBarControl", "ScrollBarControl",
    }
    TERMINAL_LEAF_CONTROL_TYPES = {
        "TextControl",
        "HyperlinkControl",
        "ButtonControl",
        "ImageControl",
        "SeparatorControl",
        "ProgressBarControl",
        "EditControl",
        "CheckBoxControl",
        "RadioButtonControl",
        "SliderControl",
        "ScrollBarControl",
    }

    # Standard Windows UIA Property IDs & Enum Identifiers (validated against uiautomation)
    UIA_LOCALIZED_CONTROL_TYPE_PROP = 30004
    UIA_ARIA_ROLE_PROP = 30101
    UIA_ARIA_PROPERTIES_PROP = 30102
    UIA_LEVEL_PROP = 30154
    UIA_LANDMARK_TYPE_PROP = 30157
    UIA_LOCALIZED_LANDMARK_TYPE_PROP = 30158
    UIA_HEADING_LEVEL_PROP = 30173  # IUIAutomationElement5::CurrentHeadingLevel
    UIA_HEADING_LEVEL_NONE = 80050
    UIA_HEADING_LEVEL_MIN = 80051
    UIA_HEADING_LEVEL_MAX = 80059
    UIA_LANDMARK_FORM = 80001
    UIA_LANDMARK_MAIN = 80002
    UIA_LANDMARK_NAVIGATION = 80003
    UIA_LANDMARK_SEARCH = 80004

    @classmethod
    def get_foreground_window(cls) -> Optional[int]:
        """Returns the HWND of the currently focused/active window on the interactive desktop."""
        hwnd = win32gui.GetForegroundWindow()
        if hwnd and win32gui.IsWindow(hwnd):
            return hwnd
        try:
            from core.actions import run_on_interactive_desktop
            h_inter = run_on_interactive_desktop(win32gui.GetForegroundWindow)
            if h_inter and win32gui.IsWindow(h_inter):
                return h_inter
        except Exception:
            pass
        return None

    @staticmethod
    def get_window_info(hwnd: int) -> Optional[Dict[str, Any]]:
        """Extracts title, process, geometry, and state for a window handle."""
        if not hwnd or not win32gui.IsWindow(hwnd):
            return None
        try:
            title = win32gui.GetWindowText(hwnd)
            class_name = win32gui.GetClassName(hwnd)
            rect = win32gui.GetWindowRect(hwnd) # (left, top, right, bottom)
            width = rect[2] - rect[0]
            height = rect[3] - rect[1]

            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            proc_name = "unknown"
            try:
                proc = psutil.Process(pid)
                proc_name = proc.name()
            except Exception:
                pass

            is_minimized = bool(ctypes.windll.user32.IsIconic(hwnd))
            is_maximized = bool(ctypes.windll.user32.IsZoomed(hwnd))

            return {
                "hwnd": hwnd,
                "title": title,
                "process_name": proc_name,
                "pid": pid,
                "class_name": class_name,
                "rect": {
                    "left": rect[0],
                    "top": rect[1],
                    "right": rect[2],
                    "bottom": rect[3],
                    "width": width,
                    "height": height
                },
                "state": "minimized" if is_minimized else ("maximized" if is_maximized else "normal")
            }
        except Exception as e:
            return {"hwnd": hwnd, "error": str(e)}

    @classmethod
    def get_active_window(cls) -> Optional[Dict[str, Any]]:
        """Returns information about the user's currently active window."""
        hwnd = cls.get_foreground_window()
        return cls.get_window_info(hwnd) if hwnd else None

    @classmethod
    def list_visible_windows(cls, exclude_empty_titles: bool = True) -> List[Dict[str, Any]]:
        """Returns a list of all visible top-level windows on the desktop."""
        results = []

        def enum_handler(hwnd, _):
            if win32gui.IsWindowVisible(hwnd):
                title = win32gui.GetWindowText(hwnd).strip()
                if exclude_empty_titles and not title:
                    return
                # Filter out tooltips, hidden overlays, and zero-size windows
                rect = win32gui.GetWindowRect(hwnd)
                if rect[2] - rect[0] > 10 and rect[3] - rect[1] > 10:
                    info = cls.get_window_info(hwnd)
                    if info:
                        results.append(info)

        try:
            win32gui.EnumWindows(enum_handler, None)
        except Exception:
            pass

        # If zero windows found on current desktop (e.g. background execution context), query interactive desktop
        if not results:
            try:
                from core.actions import run_on_interactive_desktop
                def query_interactive():
                    inter_res = []
                    def inter_enum(hwnd, _):
                        if win32gui.IsWindowVisible(hwnd):
                            title = win32gui.GetWindowText(hwnd).strip()
                            if exclude_empty_titles and not title:
                                return
                            rect = win32gui.GetWindowRect(hwnd)
                            if rect[2] - rect[0] > 10 and rect[3] - rect[1] > 10:
                                info = cls.get_window_info(hwnd)
                                if info:
                                    inter_res.append(info)
                    win32gui.EnumWindows(inter_enum, None)
                    return inter_res

                inter_wins = run_on_interactive_desktop(query_interactive)
                if inter_wins:
                    results = inter_wins
            except Exception:
                pass

        return results

    @staticmethod
    def _safe_str_attr(ctrl: Any, attr_name: str) -> str:
        """Safely reads a string attribute on a UIA node (never treats MagicMock as a string)."""
        try:
            val = getattr(ctrl, attr_name, None)
            if isinstance(val, str):
                return val.strip()
        except Exception:
            pass
        return ""

    @staticmethod
    def _safe_str_prop(ctrl: Any, attr_name: Optional[str], prop_id: Optional[int] = None) -> str:
        """Safely reads a UIA string property via attribute or GetPropertyValue."""
        if attr_name:
            try:
                val = getattr(ctrl, attr_name, None)
                if isinstance(val, str):
                    return val.strip()
            except Exception:
                pass
        if prop_id is not None:
            try:
                gval = ctrl.GetPropertyValue(prop_id)
                if isinstance(gval, str):
                    return gval.strip()
            except Exception:
                pass
        return ""

    @staticmethod
    def _safe_int_attr(ctrl: Any, attr_name: Optional[str], prop_id: Optional[int] = None) -> Optional[int]:
        """Safely reads an int UIA property (strictly rejecting bools and unconfigured MagicMocks)."""
        if prop_id is not None:
            try:
                gval = ctrl.GetPropertyValue(prop_id)
                if isinstance(gval, int) and not isinstance(gval, bool):
                    return gval
            except Exception:
                pass
        if attr_name:
            try:
                val = getattr(ctrl, attr_name, None)
                if isinstance(val, int) and not isinstance(val, bool):
                    return val
            except Exception:
                pass
        return None

    @staticmethod
    def _parse_aria_properties(raw: str) -> Dict[str, str]:
        """Parses semicolon-separated UIA AriaProperties (e.g. 'level=1;...') safely."""
        parsed: Dict[str, str] = {}
        if not raw or not isinstance(raw, str):
            return parsed
        for part in raw.split(";"):
            item = part.strip()
            if not item or "=" not in item:
                continue
            k, v = item.split("=", 1)
            kl = k.strip().lower()
            vl = v.strip()
            if kl:
                parsed[kl] = vl
        return parsed

    @classmethod
    def _classify_heading_control(cls, ctrl: Any) -> Dict[str, Any]:
        """
        Deterministically classifies whether a UIA element carries genuine semantic heading status.
        Supports both standard Windows UIA properties (AriaRole, HeadingLevel, AriaProperties,
        corroborated LocalizedControlType) and explicit mock HeadingControl compatibility.
        Never promotes ordinary TextControls, HyperlinkControls, or table HeaderControls.
        """
        ctype = cls._safe_str_attr(ctrl, "ControlTypeName")
        aria_role = cls._safe_str_prop(ctrl, "AriaRole", cls.UIA_ARIA_ROLE_PROP)
        aria_role_l = aria_role.lower()
        aria_props_raw = cls._safe_str_prop(ctrl, "AriaProperties", cls.UIA_ARIA_PROPERTIES_PROP)
        aria_props = cls._parse_aria_properties(aria_props_raw)
        loc_type = cls._safe_str_prop(ctrl, "LocalizedControlType", cls.UIA_LOCALIZED_CONTROL_TYPE_PROP)
        loc_type_l = loc_type.lower()
        raw_hlevel = cls._safe_int_attr(ctrl, "HeadingLevel", cls.UIA_HEADING_LEVEL_PROP)
        raw_level = cls._safe_int_attr(ctrl, "Level", cls.UIA_LEVEL_PROP)

        norm_level: Optional[int] = None
        has_explicit_uia_hlevel = False
        if raw_hlevel is not None:
            if cls.UIA_HEADING_LEVEL_MIN <= raw_hlevel <= cls.UIA_HEADING_LEVEL_MAX:
                norm_level = raw_hlevel - cls.UIA_HEADING_LEVEL_NONE
                has_explicit_uia_hlevel = True
            elif 1 <= raw_hlevel <= 9:
                norm_level = raw_hlevel
                has_explicit_uia_hlevel = True

        aria_level_val: Optional[int] = None
        if "level" in aria_props:
            try:
                lv = int(str(aria_props["level"]).strip())
                if 1 <= lv <= 9:
                    aria_level_val = lv
            except Exception:
                pass
        if norm_level is None and aria_level_val is not None:
            norm_level = aria_level_val
        if norm_level is None and aria_role_l == "heading" and raw_level is not None and 1 <= raw_level <= 9:
            norm_level = raw_level
        loc_level_match = re.search(r"\bheading\s+level\s+([1-9])\b", loc_type_l)
        if norm_level is None and loc_level_match:
            norm_level = int(loc_level_match.group(1))

        base_meta = {
            "is_heading": False,
            "semantic_source": "",
            "control_type": ctype,
            "aria_role": aria_role,
            "aria_properties": aria_props_raw,
            "heading_level": norm_level,
            "localized_control_type": loc_type,
        }

        # Strict exclusions: table/column HeaderControls, Documents/Windows, and navigation links
        if ctype in ("HeaderControl", "HeaderItemControl", "DocumentControl", "WindowControl"):
            return base_meta
        if ctype in ("HyperlinkControl", "MenuItemControl", "TabItemControl", "TreeItemControl", "ListItemControl"):
            if aria_role_l != "heading" and not has_explicit_uia_hlevel:
                return base_meta

        # Signal 1: Explicit mock/custom UIA HeadingControl
        if ctype == "HeadingControl":
            return {**base_meta, "is_heading": True, "semantic_source": "heading_control"}

        # Signal 2: Explicit W3C/UIA AriaRole == "heading"
        if aria_role_l == "heading":
            return {**base_meta, "is_heading": True, "semantic_source": "aria_role"}

        # Signal 3: Explicit UIA HeadingLevel (30173: Heading1..Heading9, excluding HeadingLevel_None=80050)
        if has_explicit_uia_hlevel:
            return {**base_meta, "is_heading": True, "semantic_source": "uia_heading_level"}

        # Signal 4: Explicit role=heading inside AriaProperties, or level in AriaProperties corroborated by heading text
        aria_props_role = (aria_props.get("role") or "").strip().lower()
        has_heading_word = bool(re.search(r"\bheading\b", loc_type_l)) and "header" not in loc_type_l
        if aria_props_role == "heading":
            return {**base_meta, "is_heading": True, "semantic_source": "aria_properties"}
        if aria_level_val is not None and has_heading_word:
            return {**base_meta, "is_heading": True, "semantic_source": "aria_properties"}

        # Signal 5: LocalizedControlType only when corroborated by level semantics and non-link/non-widget container
        if has_heading_word and ctype in ("TextControl", "GroupControl", "CustomControl", "PaneControl"):
            if loc_level_match or (raw_level is not None and 1 <= raw_level <= 9):
                if norm_level is None and raw_level is not None and 1 <= raw_level <= 9:
                    base_meta["heading_level"] = raw_level
                return {**base_meta, "is_heading": True, "semantic_source": "localized_control_type"}

        return base_meta

    @staticmethod
    def _select_primary_heading(
        headings: List[Dict[str, Any]],
        heading_provenance: List[Dict[str, Any]],
    ) -> Tuple[Optional[str], Optional[Dict[str, Any]]]:
        """
        Deterministically selects the primary heading from extracted semantic headings:
        1. Prefer genuine level-1 heading (heading_level == 1), preserving encounter order.
        2. If no level-1 heading exists, prefer the lowest valid heading level (2..9),
           preserving encounter order among headings sharing that level.
        3. If no heading levels are available (e.g. unlevelled HeadingControl mocks),
           fall back to the first extracted semantic heading in encounter order.
        4. Never promotes non-headings (returns (None, None) when headings is empty).
        """
        if not headings:
            return None, None

        best_idx = 0
        best_rank: Tuple[int, int] = (999, 0)
        for idx, h in enumerate(headings):
            prov = heading_provenance[idx] if idx < len(heading_provenance) else {}
            lvl = h.get("heading_level")
            if lvl is None:
                lvl = prov.get("heading_level")
            if isinstance(lvl, int) and not isinstance(lvl, bool) and 1 <= lvl <= 9:
                rank = (lvl, idx)
            else:
                rank = (100, idx)
            if rank < best_rank:
                best_rank = rank
                best_idx = idx

        chosen_h = headings[best_idx]
        chosen_prov = heading_provenance[best_idx] if best_idx < len(heading_provenance) else None
        return chosen_h.get("text"), chosen_prov

    @classmethod
    def _classify_landmark_tier(
        cls,
        ctrl: Any,
        ctype: str,
        auto_id: str,
        aria_role: str = "",
    ) -> str:
        """
        Classifies a document container node into UCIE traversal tiers using generic UIA
        landmark properties (never app/site-specific selectors).
        Returns: 'nested_doc' | 'main' | 'secondary_landmark' | 'secondary_widget' | 'primary'
        """
        if cls._is_document_node(ctype, auto_id):
            return "nested_doc"

        aria_role_l = (aria_role or cls._safe_str_prop(ctrl, "AriaRole", cls.UIA_ARIA_ROLE_PROP)).lower()
        lm_type = cls._safe_int_attr(ctrl, "LandmarkType", cls.UIA_LANDMARK_TYPE_PROP)
        loc_lm = cls._safe_str_prop(ctrl, "LocalizedLandmarkType", cls.UIA_LOCALIZED_LANDMARK_TYPE_PROP).lower()

        if aria_role_l == "main" or lm_type == cls.UIA_LANDMARK_MAIN or loc_lm == "main":
            return "main"

        sec_roles = ("navigation", "banner", "complementary", "contentinfo", "search", "form")
        if (
            aria_role_l in sec_roles
            or lm_type in (cls.UIA_LANDMARK_NAVIGATION, cls.UIA_LANDMARK_SEARCH, cls.UIA_LANDMARK_FORM)
            or loc_lm in sec_roles
        ):
            return "secondary_landmark"

        if ctype in cls.SECONDARY_DOC_CONTAINERS:
            return "secondary_widget"

        return "primary"

    @classmethod
    def _is_terminal_leaf_node(
        cls,
        ctrl: Any,
        ctype: str,
        name: str,
        aria_role: str,
        is_heading: bool,
        heading_text_source: str,
    ) -> bool:
        """
        Identifies terminal leaf UIA controls that should be recorded as evidence but
        should not be pushed to a container traversal frontier unless they expose meaningful descendants.
        """
        if is_heading and heading_text_source == "descendant_text":
            return True
        if ctype not in cls.TERMINAL_LEAF_CONTROL_TYPES:
            return False

        aria_role_l = aria_role.lower()
        if aria_role_l in ("main", "navigation", "banner", "complementary", "contentinfo", "region", "group", "article", "document"):
            return False

        # Atomic UIA leaf controls without semantic container roles are terminal leaves
        if ctype in (
            "TextControl",
            "ImageControl",
            "SeparatorControl",
            "ProgressBarControl",
            "EditControl",
            "CheckBoxControl",
            "RadioButtonControl",
            "SliderControl",
            "ScrollBarControl",
        ):
            return True

        # Named HyperlinkControl/ButtonControl (unless explicitly wrapping non-trivial mock children)
        # avoid pointless queueing on standard links/buttons.
        if ctype in ("HyperlinkControl", "ButtonControl"):
            if name:
                return True
            try:
                raw_ch = ctrl.GetChildren()
                if isinstance(raw_ch, list) and len(raw_ch) == 0:
                    return True
            except Exception:
                return True
            return False

        return False

    @staticmethod
    def _get_node_visit_key(ctrl: Any) -> Tuple[str, Any]:
        """Returns a deterministic deduplication key for a UIA node using RuntimeId or object identity."""
        try:
            rid = ctrl.GetRuntimeId()
            if (
                isinstance(rid, (tuple, list))
                and rid
                and all(isinstance(x, int) and not isinstance(x, bool) for x in rid)
            ):
                return ("rid", tuple(rid))
        except Exception:
            pass
        return ("pyid", id(ctrl))

    @classmethod
    def _get_ancestor_wrapper_sig(cls, ctrl: Any, ctype: str, name: str, auto_id: str, handle: int) -> Tuple[Any, ...]:
        """Builds an ancestor-chain loop signature to halt cycles across RuntimeId-less UIA wrappers."""
        rect_sig = None
        try:
            r = ctrl.BoundingRectangle
            if r:
                rect_sig = (int(r.left), int(r.top), int(r.width()), int(r.height()))
        except Exception:
            rect_sig = None
        return (ctype, auto_id[:48], name[:64], handle, rect_sig)

    @staticmethod
    def _is_document_node(ctype: str, auto_id: str) -> bool:
        """Identifies generic UIA document containers (DocumentControl or RootWebArea)."""
        return ("document" in (ctype or "").lower()) or ((auto_id or "").strip().lower() == "rootwebarea")

    @staticmethod
    def _is_control_safe(
        ctrl: Any,
        target_hwnd: int,
        target_root: int,
        is_forbidden_fn: Any,
        is_pid_forbidden_fn: Any,
        windows_actions: Any,
    ) -> Tuple[bool, int, int, str]:
        """Validates HWND/PID ownership and protected-window restrictions on a UIA node."""
        try:
            handle = int(getattr(ctrl, "NativeWindowHandle", 0) or 0)
        except Exception:
            handle = 0
        try:
            c_pid = int(getattr(ctrl, "ProcessId", 0) or 0)
        except Exception:
            c_pid = 0

        if c_pid and is_pid_forbidden_fn(c_pid):
            return False, handle, c_pid, "protected_pid"

        if handle:
            if is_forbidden_fn(handle):
                return False, handle, c_pid, "protected_target"
            try:
                c_root = win32gui.GetAncestor(handle, win32con.GA_ROOT) or handle
            except Exception:
                c_root = handle
            if is_forbidden_fn(c_root):
                return False, handle, c_pid, "protected_target"
            if (
                handle != target_hwnd
                and c_root != target_root
                and windows_actions
                and not windows_actions.is_same_process(handle, target_hwnd)
            ):
                return False, handle, c_pid, "foreign_process"

        return True, handle, c_pid, ""

    @classmethod
    def _extract_heading_text_from_control(
        cls,
        heading_ctrl: Any,
        target_hwnd: int,
        target_root: int,
        is_forbidden_fn: Any,
        is_pid_forbidden_fn: Any,
        windows_actions: Any,
        max_depth: int = DEFAULT_HEADING_DESCENDANT_MAX_DEPTH,
        max_descendant_nodes: int = DEFAULT_HEADING_DESCENDANT_MAX_NODES,
        deadline: Optional[float] = None,
        shared_visited_keys: Optional[Set[Tuple[str, Any]]] = None,
        metrics: Optional[Dict[str, Any]] = None,
    ) -> Tuple[str, str]:
        """
        Extracts heading text strictly from a semantically classified heading control.
        Uses accessible Name when present; otherwise walks bounded descendant
        TextControl nodes inside that heading control. Never reads DocumentControl.Name.
        """
        direct_name = cls._safe_str_attr(heading_ctrl, "Name")
        if direct_name:
            return direct_name, "name"

        collected: List[str] = []
        visited_count = 0
        local_visited: Set[Tuple[str, Any]] = {cls._get_node_visit_key(heading_ctrl)}

        def _walk_text(node: Any, depth: int):
            nonlocal visited_count
            if deadline is not None and time.monotonic() >= deadline:
                if metrics is not None:
                    metrics["time_budget_exhausted"] = True
                return
            if depth > max_depth:
                if metrics is not None:
                    metrics["descendant_depth_limit_reached"] = True
                return
            if visited_count >= max_descendant_nodes:
                if metrics is not None:
                    metrics["descendant_node_limit_reached"] = True
                return
            try:
                children = node.GetChildren()
            except Exception:
                return
            for ch in children:
                if deadline is not None and time.monotonic() >= deadline:
                    if metrics is not None:
                        metrics["time_budget_exhausted"] = True
                    break
                if visited_count >= max_descendant_nodes:
                    if metrics is not None:
                        metrics["descendant_node_limit_reached"] = True
                    break
                ch_key = cls._get_node_visit_key(ch)
                if ch_key in local_visited or (shared_visited_keys is not None and ch_key in shared_visited_keys):
                    if metrics is not None:
                        metrics["duplicate_nodes_skipped"] = metrics.get("duplicate_nodes_skipped", 0) + 1
                    continue
                local_visited.add(ch_key)
                if shared_visited_keys is not None:
                    shared_visited_keys.add(ch_key)
                visited_count += 1
                try:
                    allowed, _, _, skip_reason = cls._is_control_safe(
                        ch, target_hwnd, target_root, is_forbidden_fn, is_pid_forbidden_fn, windows_actions
                    )
                    if not allowed:
                        if metrics is not None:
                            metrics["unsafe_nodes_skipped"] = metrics.get("unsafe_nodes_skipped", 0) + 1
                            if skip_reason:
                                sr = metrics.setdefault("skip_reasons", {})
                                sr[skip_reason] = sr.get(skip_reason, 0) + 1
                        continue

                    ctype = cls._safe_str_attr(ch, "ControlTypeName")
                    cname = cls._safe_str_attr(ch, "Name")
                    if ctype == "TextControl" and cname:
                        if not collected or collected[-1] != cname:
                            collected.append(cname)
                    else:
                        _walk_text(ch, depth + 1)
                except Exception:
                    continue

        _walk_text(heading_ctrl, 1)
        if metrics is not None:
            metrics["descendant_nodes_visited"] = metrics.get("descendant_nodes_visited", 0) + visited_count
        joined = " ".join(collected).strip()
        return (joined, "descendant_text") if joined else ("", "")

    @staticmethod
    def _build_inspect_failure(hwnd: Optional[int], err_msg: str, win_info: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Builds a uniform failure envelope for aborted or failed UIA inspections."""
        target = f"UI inspection (HWND {hwnd})" if hwnd is not None else "UI inspection"
        res: Dict[str, Any] = {
            "success": False,
            "verified": False,
            "observation_success": False,
            "evidence_observed": False,
            "elements": [],
            "error": err_msg,
            "verification_target": target,
            "evidence": err_msg,
            "verification": {
                "verified": False,
                "type": "verification_failed",
                "observation_success": False,
                "evidence_observed": False,
                "end_state_verified": False,
                "target": target,
                "evidence": err_msg,
            },
        }
        if win_info is not None:
            res["window"] = win_info
        return res

    @classmethod
    def get_ui_elements(
        cls,
        hwnd: Optional[int] = None,
        max_depth: int = 3,
        max_elements: int = 35,
        outer_max_nodes: Optional[int] = None,
        outer_max_depth: Optional[int] = None,
        doc_max_nodes: Optional[int] = None,
        doc_max_depth: Optional[int] = None,
        heading_descendant_max_depth: Optional[int] = None,
        heading_descendant_max_nodes: Optional[int] = None,
        max_headings: Optional[int] = None,
        time_budget_sec: Optional[float] = None,
    ) -> Dict[str, Any]:
        """
        Extracts actionable UI controls and semantic headings via two-phase bounded UIA:
        1) Outer window discovery (locating controls and DocumentControl/RootWebArea subtrees).
        2) Isolated, landmark-prioritized document subtree traversal using real Windows UIA
           heading properties (AriaRole, HeadingLevel, AriaProperties, HeadingControl mocks).
        Enforces strict HWND/PID ownership, protected-window blocks, node/wrapper deduplication,
        leaf-queue pruning, and per-inspection node/depth/heading/time budgets.
        """
        if not hwnd or not win32gui.IsWindow(hwnd):
            return cls._build_inspect_failure(
                None,
                "Explicit valid target hwnd is required for UI element inspection; foreground fallback is disabled.",
            )

        try:
            from core.actions import is_forbidden_input_target, WindowsActions, _is_pid_forbidden
        except Exception:
            is_forbidden_input_target = lambda h: False
            WindowsActions = None
            _is_pid_forbidden = lambda p: False

        win_info = cls.get_window_info(hwnd) or {}
        win_pid = int(win_info.get("pid") or 0)
        if is_forbidden_input_target(hwnd) or (win_pid and _is_pid_forbidden(win_pid)):
            if not win_info:
                win_info = {"hwnd": hwnd}
            err_msg = f"UI inspection aborted: target window (HWND {hwnd}) is a protected application (Antigravity/IDE/Terminal)."
            return cls._build_inspect_failure(hwnd, err_msg, win_info=win_info)

        import threading
        if threading.current_thread().name != "_InteractiveDesktopWorker":
            try:
                from core.actions import run_on_interactive_desktop
                return run_on_interactive_desktop(
                    cls.get_ui_elements,
                    hwnd=hwnd,
                    max_depth=max_depth,
                    max_elements=max_elements,
                    outer_max_nodes=outer_max_nodes,
                    outer_max_depth=outer_max_depth,
                    doc_max_nodes=doc_max_nodes,
                    doc_max_depth=doc_max_depth,
                    heading_descendant_max_depth=heading_descendant_max_depth,
                    heading_descendant_max_nodes=heading_descendant_max_nodes,
                    max_headings=max_headings,
                    time_budget_sec=time_budget_sec,
                )
            except Exception:
                pass

        proc_name = (win_info.get("process_name") or "").lower()
        is_browser = any(b in proc_name for b in ("chrome", "edge", "firefox", "brave"))

        eff_outer_max_nodes = max(1, int(outer_max_nodes)) if outer_max_nodes is not None else cls.DEFAULT_OUTER_MAX_NODES
        eff_outer_max_depth = (
            max(1, int(outer_max_depth))
            if outer_max_depth is not None
            else max(int(max_depth or 3), cls.DEFAULT_BROWSER_OUTER_MAX_DEPTH if is_browser else cls.DEFAULT_OUTER_MAX_DEPTH)
        )
        eff_doc_max_nodes = max(0, int(doc_max_nodes)) if doc_max_nodes is not None else cls.DEFAULT_DOC_MAX_NODES
        eff_doc_max_depth = max(0, int(doc_max_depth)) if doc_max_depth is not None else cls.DEFAULT_DOC_MAX_DEPTH
        eff_heading_desc_depth = (
            max(0, int(heading_descendant_max_depth))
            if heading_descendant_max_depth is not None
            else cls.DEFAULT_HEADING_DESCENDANT_MAX_DEPTH
        )
        eff_heading_desc_nodes = (
            max(0, int(heading_descendant_max_nodes))
            if heading_descendant_max_nodes is not None
            else cls.DEFAULT_HEADING_DESCENDANT_MAX_NODES
        )
        eff_max_headings = max(1, int(max_headings)) if max_headings is not None else cls.DEFAULT_MAX_HEADINGS
        eff_time_budget = max(0.001, float(time_budget_sec)) if time_budget_sec is not None else cls.DEFAULT_TIME_BUDGET_SEC
        effective_max_elements = max(1, min(int(max_elements or 35), 40))

        try:
            root_ctrl = auto.ControlFromHandle(hwnd)
            if not root_ctrl or not root_ctrl.Exists(0, 0):
                fail_res = cls._build_inspect_failure(hwnd, "Could not attach UIA to window", win_info=win_info)
                fail_res["message"] = "Could not attach UIA to window"
                return fail_res

            try:
                target_root = win32gui.GetAncestor(hwnd, win32con.GA_ROOT) or hwnd
            except Exception:
                target_root = hwnd

            root_allowed, _, _, _ = cls._is_control_safe(
                root_ctrl, hwnd, target_root, is_forbidden_input_target, _is_pid_forbidden, WindowsActions
            )
            if not root_allowed:
                err_msg = f"UI inspection aborted: target window (HWND {hwnd}) failed ownership/safety validation."
                return cls._build_inspect_failure(hwnd, err_msg, win_info=win_info)

            deadline = time.monotonic() + eff_time_budget
            elements: List[Dict[str, Any]] = []
            detected_url = ""
            document_title = ""
            doc_title_from_root_web_area = False
            headings: List[Dict[str, Any]] = []
            heading_provenance: List[Dict[str, Any]] = []
            seen_heading_keys: Set[str] = set()
            discovered_documents: List[Dict[str, Any]] = []
            discovered_doc_keys: Set[Tuple[str, Any]] = set()

            outer_nodes_visited = 0
            doc_nodes_visited = 0
            max_outer_depth_reached = 0
            max_doc_depth_reached = 0
            duplicate_nodes_skipped = 0
            unsafe_nodes_skipped = 0
            leaf_nodes_not_queued = 0
            heading_candidates_inspected = 0
            outer_budget_exhausted = False
            doc_budget_exhausted = False
            outer_depth_limit_reached = False
            doc_depth_limit_reached = False
            heading_limit_reached = False
            time_budget_exhausted = False

            control_type_counts: Dict[str, int] = {}
            skip_reasons: Dict[str, int] = {}
            queue_pops: Dict[str, int] = {
                "root": 0,
                "main": 0,
                "primary": 0,
                "nested_doc": 0,
                "secondary_landmark": 0,
                "secondary_widget": 0,
            }
            per_document_nodes: List[Dict[str, Any]] = []
            desc_metrics: Dict[str, Any] = {}

            def _inc_skip(reason: str):
                if reason:
                    skip_reasons[reason] = skip_reasons.get(reason, 0) + 1

            def _record_element_with_priority(elem_data: Dict[str, Any], priority_role: str = "normal"):
                if len(elements) < effective_max_elements:
                    elements.append(elem_data)
                    return
                if priority_role == "heading":
                    for rev_idx in range(len(elements) - 1, -1, -1):
                        if elements[rev_idx].get("type") not in ("Heading", "Document"):
                            elements[rev_idx] = elem_data
                            return
                    for rev_idx in range(len(elements) - 1, -1, -1):
                        if elements[rev_idx].get("type") != "Heading":
                            elements[rev_idx] = elem_data
                            return
                elif priority_role == "document":
                    for rev_idx in range(len(elements) - 1, -1, -1):
                        if elements[rev_idx].get("type") not in ("Heading", "Document"):
                            elements[rev_idx] = elem_data
                            return

            def _inspect_single_node(
                ctrl: Any,
                node_hwnd: int,
                node_pid: int,
                shared_visited_keys: Set[Tuple[str, Any]],
            ) -> Dict[str, Any]:
                nonlocal detected_url, document_title, doc_title_from_root_web_area
                nonlocal heading_limit_reached, heading_candidates_inspected, time_budget_exhausted

                name = cls._safe_str_attr(ctrl, "Name")
                ctype = cls._safe_str_attr(ctrl, "ControlTypeName")
                auto_id = cls._safe_str_attr(ctrl, "AutomationId")
                control_type_counts[ctype or "Unknown"] = control_type_counts.get(ctype or "Unknown", 0) + 1

                is_doc_node = cls._is_document_node(ctype, auto_id)
                is_root_web_area = (auto_id.lower() == "rootwebarea")

                if is_browser and not detected_url:
                    if "edit" in ctype.lower() or "address" in name.lower():
                        try:
                            vp = ctrl.GetValuePattern()
                            if vp and isinstance(vp.Value, str) and vp.Value.strip():
                                detected_url = vp.Value.strip()
                        except Exception:
                            pass

                elem_val = None
                if is_doc_node or ctype in ("EditControl", "HyperlinkControl", "ComboBoxControl"):
                    try:
                        val_pattern = ctrl.GetValuePattern()
                        if val_pattern and isinstance(val_pattern.Value, str) and val_pattern.Value:
                            elem_val = val_pattern.Value[:160]
                            if is_browser and is_doc_node and not detected_url:
                                detected_url = val_pattern.Value.strip()
                    except Exception:
                        pass

                # DocumentControl.Name / RootWebArea.Name -> document_title (kept strictly separate from headings)
                if is_doc_node and name:
                    if not document_title or (is_root_web_area and not doc_title_from_root_web_area):
                        document_title = name
                        doc_title_from_root_web_area = is_root_web_area

                # Semantic Heading Classification (AriaRole, HeadingLevel, AriaProperties, HeadingControl mocks)
                h_cls = cls._classify_heading_control(ctrl)
                is_heading_ctrl = bool(h_cls["is_heading"])
                aria_role = h_cls["aria_role"]
                heading_text = ""
                heading_text_source = ""
                if is_heading_ctrl:
                    heading_candidates_inspected += 1
                    if len(headings) >= eff_max_headings:
                        heading_limit_reached = True
                    else:
                        heading_text, heading_text_source = cls._extract_heading_text_from_control(
                            ctrl,
                            hwnd,
                            target_root,
                            is_forbidden_input_target,
                            _is_pid_forbidden,
                            WindowsActions,
                            max_depth=eff_heading_desc_depth,
                            max_descendant_nodes=eff_heading_desc_nodes,
                            deadline=deadline,
                            shared_visited_keys=shared_visited_keys,
                            metrics=desc_metrics,
                        )
                        if desc_metrics.get("time_budget_exhausted"):
                            time_budget_exhausted = True
                        if heading_text:
                            norm_key = heading_text.strip().lower()
                            if norm_key not in seen_heading_keys:
                                if len(headings) < eff_max_headings:
                                    seen_heading_keys.add(norm_key)
                                    h_hwnd = node_hwnd or hwnd
                                    h_pid = node_pid or win_pid
                                    prov_rec = {
                                        "text": heading_text[:200],
                                        "semantic_source": h_cls["semantic_source"],
                                        "control_type": ctype,
                                        "aria_role": aria_role or None,
                                        "aria_properties": h_cls["aria_properties"] or None,
                                        "heading_level": h_cls["heading_level"],
                                        "text_source": heading_text_source,
                                        "hwnd": h_hwnd,
                                        "pid": h_pid,
                                    }
                                    heading_provenance.append(prov_rec)

                                    h_entry: Dict[str, Any] = {
                                        "text": heading_text[:200],
                                        "source_type": ctype or "HeadingControl",
                                        "text_source": heading_text_source,
                                    }
                                    if h_cls["semantic_source"] != "heading_control":
                                        h_entry["semantic_source"] = h_cls["semantic_source"]
                                        if aria_role:
                                            h_entry["aria_role"] = aria_role
                                        if h_cls["aria_properties"]:
                                            h_entry["aria_properties"] = h_cls["aria_properties"]
                                        if h_cls["heading_level"] is not None:
                                            h_entry["heading_level"] = h_cls["heading_level"]
                                        h_entry["hwnd"] = h_hwnd
                                        h_entry["pid"] = h_pid
                                    headings.append(h_entry)
                                else:
                                    heading_limit_reached = True

                display_name = heading_text if (is_heading_ctrl and heading_text) else name
                is_empty_container = (
                    ctype in cls.CONTAINER_ONLY_TYPES
                    and not display_name
                    and not auto_id
                    and not elem_val
                )

                area = 0
                try:
                    rect = ctrl.BoundingRectangle
                    width = rect.width() if rect else 0
                    height = rect.height() if rect else 0
                    if isinstance(width, int) and isinstance(height, int) and width > 0 and height > 0:
                        area = width * height
                except Exception:
                    rect = None
                    width = 0
                    height = 0

                if rect and area > 0 and not is_empty_container:
                    if (ctype in cls.ACTIONABLE_TYPES) or display_name or is_heading_ctrl:
                        center_x = rect.left + width // 2
                        center_y = rect.top + height // 2
                        elem_type = (
                            "Heading"
                            if (is_heading_ctrl and heading_text)
                            else ("Document" if is_doc_node else (ctype.replace("Control", "") or "Custom"))
                        )
                        elem_data: Dict[str, Any] = {
                            "name": display_name if len(display_name) <= 100 else display_name[:97] + "...",
                            "type": elem_type,
                            "rect": {
                                "x": rect.left,
                                "y": rect.top,
                                "width": width,
                                "height": height,
                                "center": [center_x, center_y],
                            },
                            "is_enabled": getattr(ctrl, "IsEnabled", True),
                        }
                        if auto_id:
                            elem_data["automation_id"] = auto_id
                        if elem_val:
                            elem_data["value"] = elem_val
                        if is_heading_ctrl and heading_text:
                            elem_data["source_type"] = ctype or "HeadingControl"
                            elem_data["semantic_source"] = h_cls["semantic_source"]
                            elem_data["text_source"] = heading_text_source
                            if aria_role:
                                elem_data["aria_role"] = aria_role
                            if h_cls["heading_level"] is not None:
                                elem_data["heading_level"] = h_cls["heading_level"]

                        prio = (
                            "heading"
                            if (is_heading_ctrl and bool(heading_text))
                            else ("document" if is_doc_node else "normal")
                        )
                        _record_element_with_priority(elem_data, priority_role=prio)

                return {
                    "is_doc_node": is_doc_node,
                    "is_root_web_area": is_root_web_area,
                    "is_heading_ctrl": is_heading_ctrl,
                    "heading_text_source": heading_text_source,
                    "name": name,
                    "ctype": ctype,
                    "auto_id": auto_id,
                    "aria_role": aria_role,
                    "elem_val": elem_val or "",
                    "area": area,
                }

            # ------------------------------------------------------------------
            # Phase 1: Outer Window Discovery (breadth-first, outer-bounded)
            # Locates controls & DocumentControl / RootWebArea subtrees without
            # descending inside document interiors.
            # ------------------------------------------------------------------
            root_key = cls._get_node_visit_key(root_ctrl)
            outer_visited_keys: Set[Tuple[str, Any]] = {root_key}
            outer_queue = deque([(root_ctrl, 0, {})])

            while outer_queue:
                if time.monotonic() >= deadline:
                    time_budget_exhausted = True
                    break
                if outer_nodes_visited >= eff_outer_max_nodes:
                    outer_budget_exhausted = True
                    break

                curr_ctrl, curr_depth, anc_sigs = outer_queue.popleft()
                if curr_depth >= eff_outer_max_depth:
                    outer_depth_limit_reached = True
                    _inc_skip("outer_depth_limit")
                    continue

                try:
                    children = curr_ctrl.GetChildren()
                except Exception:
                    continue

                child_depth = curr_depth + 1
                if children and child_depth > max_outer_depth_reached:
                    max_outer_depth_reached = child_depth

                for child in children:
                    if time.monotonic() >= deadline:
                        time_budget_exhausted = True
                        break
                    if outer_nodes_visited >= eff_outer_max_nodes:
                        outer_budget_exhausted = True
                        break

                    node_key = cls._get_node_visit_key(child)
                    if node_key in outer_visited_keys:
                        duplicate_nodes_skipped += 1
                        _inc_skip("duplicate")
                        continue
                    outer_visited_keys.add(node_key)
                    outer_nodes_visited += 1

                    try:
                        allowed, c_hwnd, c_pid, skip_reason = cls._is_control_safe(
                            child, hwnd, target_root, is_forbidden_input_target, _is_pid_forbidden, WindowsActions
                        )
                        if not allowed:
                            unsafe_nodes_skipped += 1
                            _inc_skip(skip_reason)
                            continue

                        info = _inspect_single_node(child, c_hwnd, c_pid, outer_visited_keys)

                        if node_key[0] == "pyid":
                            w_sig = cls._get_ancestor_wrapper_sig(
                                child, info["ctype"], info["name"], info["auto_id"], c_hwnd
                            )
                            if anc_sigs.get(w_sig, 0) >= 2:
                                duplicate_nodes_skipped += 1
                                _inc_skip("wrapper_cycle")
                                continue
                            next_anc = dict(anc_sigs)
                            next_anc[w_sig] = next_anc.get(w_sig, 0) + 1
                        else:
                            next_anc = anc_sigs

                        if info["is_doc_node"]:
                            if node_key not in discovered_doc_keys:
                                discovered_doc_keys.add(node_key)
                                discovered_documents.append({
                                    "ctrl": child,
                                    "node_key": node_key,
                                    "hwnd": c_hwnd or hwnd,
                                    "pid": c_pid or win_pid,
                                    "is_root_web_area": info["is_root_web_area"],
                                    "title": info["name"],
                                    "url": info["elem_val"],
                                    "area": info["area"],
                                })
                        elif cls._is_terminal_leaf_node(
                            child,
                            info["ctype"],
                            info["name"],
                            info["aria_role"],
                            info["is_heading_ctrl"],
                            info["heading_text_source"],
                        ):
                            leaf_nodes_not_queued += 1
                        else:
                            outer_queue.append((child, child_depth, next_anc))
                    except Exception:
                        continue

            # ------------------------------------------------------------------
            # Phase 2: Isolated, Landmark-Prioritized Document Subtree Traversal
            # Each active document drains main -> primary -> nested_doc ->
            # secondary_landmark -> secondary_widget before touching empty fallback docs.
            # ------------------------------------------------------------------
            if discovered_documents and eff_doc_max_nodes > 0 and eff_doc_max_depth > 0 and not time_budget_exhausted:
                for d in discovered_documents:
                    if d["is_root_web_area"] and (d["title"] or d["url"]):
                        d["tier"] = 0
                    elif d["is_root_web_area"] or d["title"] or d["url"]:
                        d["tier"] = 1
                    else:
                        d["tier"] = 2

                discovered_documents.sort(key=lambda d: (d["tier"], -int(d.get("area") or 0)))
                has_active_titled_doc = any(d["tier"] in (0, 1) for d in discovered_documents)
                active_doc_count = sum(1 for d in discovered_documents if d["tier"] in (0, 1))
                active_docs_seen = 0

                doc_visited_keys: Set[Tuple[str, Any]] = {root_key}
                doc_visited_keys.update(d["node_key"] for d in discovered_documents)

                for doc_entry in discovered_documents:
                    if time.monotonic() >= deadline:
                        time_budget_exhausted = True
                        break
                    if doc_nodes_visited >= eff_doc_max_nodes:
                        doc_budget_exhausted = True
                        break

                    remaining_global = eff_doc_max_nodes - doc_nodes_visited
                    is_empty_fallback = (doc_entry["tier"] == 2)
                    if has_active_titled_doc and is_empty_fallback:
                        doc_local_budget = min(remaining_global, max(20, eff_doc_max_nodes // 16))
                    elif not is_empty_fallback:
                        active_docs_remaining = max(1, active_doc_count - active_docs_seen)
                        active_docs_seen += 1
                        if active_docs_remaining == 1:
                            doc_local_budget = remaining_global
                        else:
                            doc_local_budget = max(remaining_global * 3 // 4, remaining_global - 80)
                            doc_local_budget = min(remaining_global, max(1, doc_local_budget))
                    else:
                        doc_local_budget = remaining_global

                    doc_entry_visited = 0
                    doc_entry_budget_exhausted = False
                    doc_root_queue = deque([(doc_entry["ctrl"], 0, False, {}, is_empty_fallback)])
                    main_landmark_queue = deque()
                    primary_doc_queue = deque()
                    nested_doc_queue = deque()
                    secondary_landmark_queue = deque()
                    secondary_widget_queue = deque()

                    while (
                        doc_root_queue
                        or main_landmark_queue
                        or primary_doc_queue
                        or nested_doc_queue
                        or secondary_landmark_queue
                        or secondary_widget_queue
                    ):
                        if time.monotonic() >= deadline:
                            time_budget_exhausted = True
                            break
                        if doc_nodes_visited >= eff_doc_max_nodes:
                            doc_budget_exhausted = True
                            doc_entry_budget_exhausted = True
                            break
                        if doc_entry_visited >= doc_local_budget:
                            doc_entry_budget_exhausted = True
                            if not is_empty_fallback or not has_active_titled_doc:
                                doc_budget_exhausted = True
                            break

                        if doc_root_queue:
                            doc_node, d_depth, in_main, anc_sigs, from_empty_doc = doc_root_queue.popleft()
                            queue_pops["root"] += 1
                        elif main_landmark_queue:
                            doc_node, d_depth, in_main, anc_sigs, from_empty_doc = main_landmark_queue.popleft()
                            queue_pops["main"] += 1
                        elif primary_doc_queue:
                            doc_node, d_depth, in_main, anc_sigs, from_empty_doc = primary_doc_queue.popleft()
                            queue_pops["primary"] += 1
                        elif nested_doc_queue:
                            doc_node, d_depth, in_main, anc_sigs, from_empty_doc = nested_doc_queue.popleft()
                            queue_pops["nested_doc"] += 1
                        elif secondary_landmark_queue:
                            doc_node, d_depth, in_main, anc_sigs, from_empty_doc = secondary_landmark_queue.popleft()
                            queue_pops["secondary_landmark"] += 1
                        else:
                            doc_node, d_depth, in_main, anc_sigs, from_empty_doc = secondary_widget_queue.popleft()
                            queue_pops["secondary_widget"] += 1

                        if d_depth >= eff_doc_max_depth:
                            doc_depth_limit_reached = True
                            _inc_skip("doc_depth_limit")
                            continue

                        try:
                            doc_children = doc_node.GetChildren()
                        except Exception:
                            continue

                        child_depth = d_depth + 1
                        if doc_children and child_depth > max_doc_depth_reached:
                            max_doc_depth_reached = child_depth

                        for child in doc_children:
                            if time.monotonic() >= deadline:
                                time_budget_exhausted = True
                                break
                            if doc_nodes_visited >= eff_doc_max_nodes:
                                doc_budget_exhausted = True
                                doc_entry_budget_exhausted = True
                                break
                            if doc_entry_visited >= doc_local_budget:
                                doc_entry_budget_exhausted = True
                                if not is_empty_fallback or not has_active_titled_doc:
                                    doc_budget_exhausted = True
                                break

                            node_key = cls._get_node_visit_key(child)
                            if node_key in doc_visited_keys:
                                duplicate_nodes_skipped += 1
                                _inc_skip("duplicate")
                                continue
                            doc_visited_keys.add(node_key)
                            doc_nodes_visited += 1
                            doc_entry_visited += 1

                            try:
                                allowed, c_hwnd, c_pid, skip_reason = cls._is_control_safe(
                                    child, hwnd, target_root, is_forbidden_input_target, _is_pid_forbidden, WindowsActions
                                )
                                if not allowed:
                                    unsafe_nodes_skipped += 1
                                    _inc_skip(skip_reason)
                                    continue

                                info = _inspect_single_node(child, c_hwnd, c_pid, doc_visited_keys)

                                if node_key[0] == "pyid":
                                    w_sig = cls._get_ancestor_wrapper_sig(
                                        child, info["ctype"], info["name"], info["auto_id"], c_hwnd
                                    )
                                    if anc_sigs.get(w_sig, 0) >= 2:
                                        duplicate_nodes_skipped += 1
                                        _inc_skip("wrapper_cycle")
                                        continue
                                    next_anc = dict(anc_sigs)
                                    next_anc[w_sig] = next_anc.get(w_sig, 0) + 1
                                else:
                                    next_anc = anc_sigs

                                if cls._is_terminal_leaf_node(
                                    child,
                                    info["ctype"],
                                    info["name"],
                                    info["aria_role"],
                                    info["is_heading_ctrl"],
                                    info["heading_text_source"],
                                ):
                                    leaf_nodes_not_queued += 1
                                    continue

                                lm_tier = cls._classify_landmark_tier(
                                    child, info["ctype"], info["auto_id"], aria_role=info["aria_role"]
                                )
                                child_is_empty_doc = (
                                    not info["is_root_web_area"]
                                    and not info["name"]
                                    and not info["elem_val"]
                                )
                                if lm_tier == "nested_doc":
                                    if from_empty_doc:
                                        doc_root_queue.append(
                                            (child, child_depth, False, next_anc, child_is_empty_doc)
                                        )
                                    else:
                                        nested_doc_queue.append(
                                            (child, child_depth, False, next_anc, child_is_empty_doc)
                                        )
                                elif lm_tier == "main":
                                    main_landmark_queue.append((child, child_depth, True, next_anc, False))
                                elif lm_tier == "secondary_landmark":
                                    secondary_landmark_queue.append((child, child_depth, False, next_anc, False))
                                elif lm_tier == "secondary_widget":
                                    secondary_widget_queue.append((child, child_depth, in_main, next_anc, False))
                                elif in_main:
                                    main_landmark_queue.append((child, child_depth, True, next_anc, False))
                                else:
                                    primary_doc_queue.append((child, child_depth, False, next_anc, False))
                            except Exception:
                                continue

                    if len(per_document_nodes) < 6:
                        per_document_nodes.append({
                            "title": doc_entry["title"][:80],
                            "url": doc_entry["url"][:120],
                            "is_root_web_area": doc_entry["is_root_web_area"],
                            "tier": doc_entry["tier"],
                            "nodes_visited": doc_entry_visited,
                            "budget_allocated": doc_local_budget,
                            "budget_exhausted": doc_entry_budget_exhausted,
                        })

            duplicate_nodes_skipped += int(desc_metrics.get("duplicate_nodes_skipped", 0) or 0)
            unsafe_nodes_skipped += int(desc_metrics.get("unsafe_nodes_skipped", 0) or 0)
            for sr_k, sr_v in (desc_metrics.get("skip_reasons") or {}).items():
                skip_reasons[sr_k] = skip_reasons.get(sr_k, 0) + int(sr_v or 0)
            if duplicate_nodes_skipped and "duplicate" not in skip_reasons:
                skip_reasons["duplicate"] = duplicate_nodes_skipped

            termination_reasons: List[str] = []
            if time_budget_exhausted:
                termination_reasons.append("time_budget_exhausted")
            if outer_budget_exhausted:
                termination_reasons.append("outer_budget_exhausted")
            if doc_budget_exhausted:
                termination_reasons.append("doc_budget_exhausted")
            if outer_depth_limit_reached:
                termination_reasons.append("outer_depth_limit_reached")
            if doc_depth_limit_reached:
                termination_reasons.append("doc_depth_limit_reached")
            if desc_metrics.get("descendant_depth_limit_reached"):
                termination_reasons.append("descendant_depth_limit_reached")
            if heading_limit_reached:
                termination_reasons.append("heading_limit_reached")
            if not termination_reasons:
                termination_reasons.append("completed")

            primary_heading, primary_heading_prov = cls._select_primary_heading(headings, heading_provenance)
            win_title = str(win_info.get("title") or "").strip()
            active_doc_summary = (
                {
                    "title": discovered_documents[0]["title"][:120],
                    "url": discovered_documents[0]["url"][:160],
                    "hwnd": discovered_documents[0]["hwnd"],
                    "pid": discovered_documents[0]["pid"],
                    "is_root_web_area": discovered_documents[0]["is_root_web_area"],
                }
                if discovered_documents
                else None
            )

            sorted_ctypes = dict(sorted(control_type_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:15])
            secondary_total_pops = queue_pops["secondary_landmark"] + queue_pops["secondary_widget"]

            res = {
                "window": win_info,
                "document_title": document_title,
                "headings": headings,
                "heading_provenance": heading_provenance,
                "primary_heading": primary_heading,
                "current_url": detected_url,
                "total_actionable_elements": len(elements),
                "elements": elements,
                "document_subtrees": [
                    {
                        "title": d["title"][:120],
                        "url": d["url"][:160],
                        "hwnd": d["hwnd"],
                        "pid": d["pid"],
                        "is_root_web_area": d["is_root_web_area"],
                    }
                    for d in discovered_documents[:5]
                ],
                "traversal_stats": {
                    "outer_nodes_visited": outer_nodes_visited,
                    "document_nodes_visited": doc_nodes_visited,
                    "total_nodes_visited": outer_nodes_visited + doc_nodes_visited,
                    "documents_discovered": len(discovered_documents),
                    "active_document": active_doc_summary,
                    "per_document_nodes": per_document_nodes,
                    "queue_pops": {
                        "root_queue_pops": queue_pops["root"],
                        "main_landmark_queue_pops": queue_pops["main"],
                        "primary_queue_pops": queue_pops["primary"],
                        "nested_doc_queue_pops": queue_pops["nested_doc"],
                        "secondary_landmark_queue_pops": queue_pops["secondary_landmark"],
                        "secondary_widget_queue_pops": queue_pops["secondary_widget"],
                        "secondary_queue_pops": secondary_total_pops,
                    },
                    "root_queue_pops": queue_pops["root"],
                    "primary_queue_pops": queue_pops["primary"] + queue_pops["main"],
                    "secondary_queue_pops": secondary_total_pops,
                    "control_type_counts": sorted_ctypes,
                    "max_depth_reached": {
                        "outer": max_outer_depth_reached,
                        "document": max_doc_depth_reached,
                    },
                    "leaf_nodes_not_queued": leaf_nodes_not_queued,
                    "heading_candidates_inspected": heading_candidates_inspected,
                    "headings_extracted": len(headings),
                    "duplicate_nodes_skipped": duplicate_nodes_skipped,
                    "unsafe_nodes_skipped": unsafe_nodes_skipped,
                    "skip_reasons": skip_reasons,
                    "outer_budget_exhausted": outer_budget_exhausted,
                    "doc_budget_exhausted": doc_budget_exhausted,
                    "outer_depth_limit_reached": outer_depth_limit_reached,
                    "doc_depth_limit_reached": doc_depth_limit_reached,
                    "heading_limit_reached": heading_limit_reached,
                    "descendant_depth_limit_reached": bool(desc_metrics.get("descendant_depth_limit_reached", False)),
                    "descendant_node_limit_reached": bool(desc_metrics.get("descendant_node_limit_reached", False)),
                    "time_budget_exhausted": time_budget_exhausted,
                    "termination_reasons": termination_reasons,
                    "limits": {
                        "outer_max_nodes": eff_outer_max_nodes,
                        "outer_max_depth": eff_outer_max_depth,
                        "doc_max_nodes": eff_doc_max_nodes,
                        "doc_max_depth": eff_doc_max_depth,
                        "heading_descendant_max_depth": eff_heading_desc_depth,
                        "heading_descendant_max_nodes": eff_heading_desc_nodes,
                        "max_headings": eff_max_headings,
                        "time_budget_sec": eff_time_budget,
                        "max_elements": effective_max_elements,
                    },
                },
            }

            if is_browser and (detected_url or document_title or headings or win_title):
                res["browser_info"] = {
                    "current_url": detected_url,
                    "document_title": document_title,
                    "headings": headings,
                    "primary_heading": primary_heading,
                    "heading": primary_heading,
                    "window_title": win_title,
                }

            evidence_observed = bool(elements or document_title or headings or res.get("browser_info") or win_title)
            verif_target = f"UI inspection (HWND {hwnd})"
            ev_parts = [f"Observed {len(elements)} UI elements"]
            if win_title:
                ev_parts.append(f"Window: '{win_title[:80]}' (HWND {hwnd})")
            else:
                ev_parts.append(f"HWND {hwnd}")
            if detected_url:
                ev_parts.append(f"URL: '{detected_url[:80]}'")
            if document_title:
                ev_parts.append(f"DocumentTitle: '{document_title[:80]}'")
            if primary_heading and (primary_heading_prov or heading_provenance):
                p0 = primary_heading_prov or heading_provenance[0]
                if p0.get("semantic_source") == "heading_control":
                    ev_parts.append(f"Heading: '{primary_heading[:80]}' (HeadingControl)")
                else:
                    role_s = f", AriaRole={p0['aria_role']}" if p0.get("aria_role") else ""
                    lvl_s = f", Level={p0['heading_level']}" if p0.get("heading_level") else ""
                    ev_parts.append(f"Heading: '{primary_heading[:80]}' ({p0.get('control_type') or 'UIA'}{role_s}{lvl_s})")
            ev_text = "; ".join(ev_parts)

            res["success"] = True
            res["verified"] = True
            res["observation_success"] = True
            res["evidence_observed"] = evidence_observed
            res["verification_target"] = verif_target
            res["evidence"] = ev_text
            res["verification"] = {
                "verified": True,
                "type": "verified_observation",
                "observation_success": True,
                "evidence_observed": evidence_observed,
                "end_state_verified": False,
                "target": verif_target,
                "evidence": ev_text,
            }
            return res
        except Exception as e:
            err_msg = f"UIA inspection failed: {e}"
            return {
                "success": False,
                "verified": False,
                "observation_success": False,
                "evidence_observed": False,
                "window": win_info,
                "elements": [],
                "error": err_msg,
                "verification_target": f"UI inspection (HWND {hwnd})",
                "evidence": err_msg,
                "verification": {
                    "verified": False,
                    "type": "verification_failed",
                    "observation_success": False,
                    "evidence_observed": False,
                    "end_state_verified": False,
                    "target": f"UI inspection (HWND {hwnd})",
                    "evidence": err_msg,
                },
            }

    @classmethod
    def get_system_status(cls) -> Dict[str, Any]:
        """Provides high-level system state: CPU, Memory, Active Window, Screen Resolution."""
        active = cls.get_active_window()
        cpu = psutil.cpu_percent(interval=None)
        mem = psutil.virtual_memory()

        # Get primary monitor resolution
        user32 = ctypes.windll.user32
        screen_w = user32.GetSystemMetrics(0)
        screen_h = user32.GetSystemMetrics(1)

        # Get clipboard text preview
        clipboard_text = ""
        try:
            import win32clipboard
            win32clipboard.OpenClipboard()
            if win32clipboard.IsClipboardFormatAvailable(win32clipboard.CF_UNICODETEXT):
                clipboard_text = win32clipboard.GetClipboardData(win32clipboard.CF_UNICODETEXT)
            win32clipboard.CloseClipboard()
            if clipboard_text:
                try:
                    from config import redact_secrets
                    clipboard_text = redact_secrets(clipboard_text)
                except Exception:
                    pass
                if len(clipboard_text) > 200:
                    clipboard_text = clipboard_text[:197] + "..."
        except Exception:
            pass

        return {
            "screen_resolution": f"{screen_w}x{screen_h}",
            "cpu_percent": f"{cpu}%",
            "memory_used": f"{mem.percent}% ({round(mem.used / (1024**3), 1)}GB / {round(mem.total / (1024**3), 1)}GB)",
            "active_window": active.get("title") if active else "None",
            "active_process": active.get("process_name") if active else "None",
            "clipboard_preview": clipboard_text
        }

perception = WindowsPerception()
