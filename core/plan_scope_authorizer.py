"""
Plan-Scope Tool & Parameter Authorization Boundary for Jerry 2.0 (Stage 6B / 6B.2).

Enforces a deterministic authorization boundary between Jerry's model-driven
planner and tool execution engine.

Core Architectural Principle:
- The LLM decides how to accomplish the user's task.
- The deterministic authorization layer decides whether each proposed action
  and its specific arguments/targets are permitted.
- Preserves UCIE compliance: No screenshots, no OCR, no hardcoded task recipes.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import secrets
import shlex
from dataclasses import dataclass, field, asdict
from pathlib import Path
from types import MappingProxyType
from typing import Any, Dict, List, Mapping, Optional, Set, Tuple
from urllib.parse import urlparse

logger = logging.getLogger("jerry.plan_scope_authorizer")


def _deep_freeze(value: Any) -> Any:
    """Recursively freezes nested dicts, lists, and sets so decision state cannot be mutated."""
    if isinstance(value, Mapping):
        return MappingProxyType({k: _deep_freeze(v) for k, v in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(_deep_freeze(item) for item in value)
    if isinstance(value, (set, frozenset)):
        return frozenset(_deep_freeze(item) for item in value)
    return value


def _deep_thaw_copy(value: Any) -> Any:
    """Produces independent deep-copied mutable containers when serializing AuthorizationDecision."""
    if isinstance(value, Mapping):
        return {k: _deep_thaw_copy(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_deep_thaw_copy(item) for item in value]
    if isinstance(value, (set, frozenset)):
        return sorted(_deep_thaw_copy(item) for item in value)
    return value


@dataclass(frozen=True)
class AuthorizationDecision:
    """
    Immutable structured outcome of evaluating a tool call against user authority,
    plan scope, and deterministic safety boundaries.
    """
    authorized: bool
    reason: str
    tool_name: str
    authorized_subgoal_id: Optional[str] = None
    matched_intent: str = ""
    authorized_operation: str = ""
    authorized_target: str = ""
    authorized_location: str = ""
    is_mutating: bool = False
    argument_constraints: Mapping[str, Any] = field(default_factory=dict)
    denied_arguments: Tuple[str, ...] = field(default_factory=tuple)
    authorization_source: str = "safety_boundary"  # "plan_subgoal" | "user_intent" | "safety_boundary" | "plan_scope" | "bypass"
    authority_source: str = "user_prompt"
    authority_prompt_hash: str = ""
    invocation_id: str = ""
    provenance: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self):
        frozen_constraints = _deep_freeze(dict(self.argument_constraints)) if isinstance(self.argument_constraints, Mapping) else MappingProxyType({})
        object.__setattr__(self, "argument_constraints", frozen_constraints)
        denied = tuple(str(x) for x in (self.denied_arguments or ()))
        object.__setattr__(self, "denied_arguments", denied)
        inv_id = str(self.invocation_id or (self.provenance.get("invocation_id", "") if isinstance(self.provenance, Mapping) else "") or "").strip()
        object.__setattr__(self, "invocation_id", inv_id)
        prov_in = dict(self.provenance) if isinstance(self.provenance, Mapping) else {}
        prov_merged = {
            "decision_origin": "plan_scope_authorizer",
            "authority_source": self.authority_source,
            "authority_prompt_hash": self.authority_prompt_hash,
            "authorization_source": self.authorization_source,
            "authorized_subgoal_id": self.authorized_subgoal_id,
            "invocation_id": inv_id,
            "tool_name": self.tool_name,
            "authorized": self.authorized,
            "is_mutating": self.is_mutating,
            "authorized_operation": self.authorized_operation,
            "authorized_target": self.authorized_target,
            "authorized_location": self.authorized_location,
            **prov_in,
        }
        object.__setattr__(self, "provenance", _deep_freeze(prov_merged))

    def to_dict(self) -> Dict[str, Any]:
        return {
            "authorized": self.authorized,
            "reason": self.reason,
            "tool_name": self.tool_name,
            "authorized_subgoal_id": self.authorized_subgoal_id,
            "matched_intent": self.matched_intent,
            "authorized_operation": self.authorized_operation,
            "authorized_target": self.authorized_target,
            "authorized_location": self.authorized_location,
            "is_mutating": self.is_mutating,
            "argument_constraints": _deep_thaw_copy(self.argument_constraints),
            "denied_arguments": list(self.denied_arguments),
            "authorization_source": self.authorization_source,
            "authority_source": self.authority_source,
            "authority_prompt_hash": self.authority_prompt_hash,
            "invocation_id": self.invocation_id,
            "provenance": _deep_thaw_copy(self.provenance),
        }


class PlanScopeAuthorizer:
    """
    Evaluates whether a candidate tool call and its specific arguments are authorized
    under the active OutcomePlan, original user prompt intent, and desktop safety boundaries.
    """

    VALID_TOOL_NAMES: Set[str] = {
        "get_screen_state",
        "inspect_window_elements",
        "click_element_or_coords",
        "type_text",
        "press_hotkey",
        "manage_window",
        "switch_to_window",
        "launch_application",
        "control_system_setting",
        "set_power_timeout",
        "set_timezone",
        "manage_service",
        "create_directory",
        "write_file",
        "verify_file_content",
        "run_powershell",
        "clipboard_action",
    }

    # Only non-filesystem screen/window observation tools are generally available;
    # both still undergo strict scope/HWND/privacy validation below.
    UNIVERSAL_OBSERVATION_TOOLS: Set[str] = {
        "get_screen_state",
        "inspect_window_elements",
    }

    DANGEROUS_HOTKEYS: Set[str] = {
        "ctrl+alt+del",
        "ctrl+alt+delete",
        "win+l",
    }

    PROTECTED_SYSTEM_PATHS: List[str] = [
        r"c:\windows",
        r"c:\program files",
        r"c:\program files (x86)",
        r"c:\system32",
    ]

    KNOWN_APP_ALIASES: Dict[str, Tuple[str, ...]] = {
        "chrome": ("chrome", "google chrome", "chrome.exe"),
        "edge": ("edge", "msedge", "microsoft edge", "msedge.exe"),
        "firefox": ("firefox", "firefox.exe"),
        "notepad": ("notepad", "notepad.exe"),
        "wordpad": ("wordpad", "wordpad.exe"),
        "calc": ("calc", "calculator", "calc.exe", "calculatorapp"),
        "excel": ("excel", "excel.exe"),
        "word": ("winword", "microsoft word", "word"),
        "explorer": ("explorer", "file explorer", "explorer.exe"),
        "settings": ("settings", "systemsettings", "ms-settings:"),
    }

    MUTATING_TOOLS: Set[str] = {
        "launch_application",
        "click_element_or_coords",
        "type_text",
        "press_hotkey",
        "manage_window",
        "switch_to_window",
        "control_system_setting",
        "set_power_timeout",
        "set_timezone",
        "manage_service",
        "create_directory",
        "write_file",
    }

    DANGEROUS_SCRIPT_EXTENSIONS: Set[str] = {
        ".ps1", ".psm1", ".psd1", ".bat", ".cmd", ".exe", ".dll",
        ".vbs", ".vbe", ".js", ".jse", ".wsf", ".wsh", ".scr",
        ".hta", ".msi", ".msp", ".reg", ".com", ".pif", ".lnk",
        ".msc", ".cpl",
    }

    @classmethod
    def is_mutating_tool(cls, tool_name: str, args: Optional[Dict[str, Any]] = None) -> bool:
        """Determines whether a tool call performs a state mutation rather than read-only inspection."""
        t = str(tool_name or "").strip()
        if t in cls.MUTATING_TOOLS:
            return True
        if t == "clipboard_action":
            act = str((args or {}).get("action") or "").strip().lower()
            return act != "get"
        return False

    # -----------------------------------------------------------------------
    # Structured Context Extraction Helpers
    # -----------------------------------------------------------------------
    @staticmethod
    def _resolve_authority_prompt(
        user_prompt: str,
        outcome_plan: Optional[Any] = None,
    ) -> str:
        """
        Returns the authoritative original user request string.
        LLM-generated plan titles, descriptions, user_intent, raw_prompt, and subgoals
        never grant permissions beyond the original user_prompt argument.
        """
        if not isinstance(user_prompt, str):
            return ""
        return user_prompt.strip()

    @staticmethod
    def _prompt_hash(prompt_text: str) -> str:
        if not prompt_text:
            return ""
        return hashlib.sha256(prompt_text.encode("utf-8", errors="replace")).hexdigest()[:12]

    @staticmethod
    def _collect_plan_text(
        user_prompt: str,
        outcome_plan: Optional[Any],
        matched_subgoal: Optional[Any] = None,
    ) -> str:
        # Kept strictly scoped to original user request so LLM plan text cannot expand authority
        return PlanScopeAuthorizer._resolve_authority_prompt(user_prompt, outcome_plan)

    @staticmethod
    def _resolve_explicit_base_dir(authority_text: str) -> Optional[Path]:
        low = (authority_text or "").lower()
        m_dir = re.search(
            r"\b(?:in|inside|into|under|at|to)\s+['\"]?([A-Za-z]:[\\/][^\s\"'<>|]+)['\"]?",
            authority_text or "",
            flags=re.IGNORECASE,
        )
        if m_dir:
            cand = m_dir.group(1).strip().rstrip(".,;:)")
            if not Path(cand).suffix:
                try:
                    return Path(cand).resolve()
                except Exception:
                    pass
        try:
            from core.verifier import get_desktop_dir
            if re.search(r"\bdesktop\b", low):
                return get_desktop_dir().resolve()
        except Exception:
            pass
        if re.search(r"\bdocuments\b", low):
            return (Path.home() / "Documents").resolve()
        if re.search(r"\bdownloads\b", low):
            return (Path.home() / "Downloads").resolve()
        return None

    @classmethod
    def _paths_match_strict(
        cls,
        raw_path: str,
        expected_targets: List[str],
        authority_text: str,
    ) -> Tuple[bool, str]:
        """
        Enforces strict parent+leaf filesystem target binding derived from the user request.
        Rejects same-filename/different-parent substitutions and ambiguous parent expansion.
        """
        from core.verifier import resolve_system_path, is_sensitive_or_escaped_path
        blocked, block_reason = is_sensitive_or_escaped_path(raw_path)
        if blocked:
            return False, f"Path rejected by safety boundary: {block_reason}"

        req_resolved = resolve_system_path(raw_path)
        req_low_str = str(req_resolved).lower().replace("/", "\\")
        for prot in cls.PROTECTED_SYSTEM_PATHS:
            if req_low_str.startswith(prot):
                return False, f"Modifying or accessing protected system path '{raw_path}' is prohibited"

        explicit_base = cls._resolve_explicit_base_dir(authority_text)
        raw_has_parent = ("\\" in raw_path or "/" in raw_path or (len(raw_path) >= 2 and raw_path[1] == ":"))

        for tgt in expected_targets:
            tgt_clean = (tgt or "").strip()
            if not tgt_clean:
                continue
            has_parent = ("\\" in tgt_clean or "/" in tgt_clean or (len(tgt_clean) >= 2 and tgt_clean[1] == ":"))
            if has_parent:
                tgt_resolved = resolve_system_path(tgt_clean)
                if req_resolved == tgt_resolved and req_resolved.parent == tgt_resolved.parent:
                    return True, ""
            else:
                if explicit_base is not None:
                    expected_resolved = (explicit_base / tgt_clean).resolve()
                    if req_resolved == expected_resolved and req_resolved.parent == expected_resolved.parent:
                        return True, ""
                else:
                    # Bare target without any requested parent directory: never authorize arbitrary parent paths
                    if not raw_has_parent:
                        expected_cwd = (Path.cwd() / tgt_clean).resolve()
                        if req_resolved == expected_cwd and req_resolved.parent == expected_cwd.parent:
                            return True, ""

        return False, f"Path '{raw_path}' does not match authorized parent/target location {expected_targets}"

    @classmethod
    def _extract_target_apps(cls, text: str) -> Set[str]:
        low = (text or "").lower()
        found: Set[str] = set()
        for canonical, aliases in cls.KNOWN_APP_ALIASES.items():
            for alias in aliases:
                if re.search(r"(?<![\w-])" + re.escape(alias) + r"(?![\w-])", low):
                    found.add(canonical)
                    break
        return found

    @classmethod
    def _app_matches_canonical(cls, candidate: str, canonical: str) -> bool:
        c_low = (candidate or "").lower()
        aliases = cls.KNOWN_APP_ALIASES.get(canonical, (canonical,))
        return any(a in c_low for a in aliases)

    @staticmethod
    def _resolve_window_info(hwnd: int) -> Optional[Dict[str, Any]]:
        """Safely inspects window title/process/PID metadata for an HWND without mutating state."""
        try:
            from core.perception import perception
            info = perception.get_window_info(int(hwnd))
            if isinstance(info, dict) and (info.get("title") or info.get("process_name") or info.get("pid")):
                return info
        except Exception:
            pass
        try:
            import win32gui
            import win32process
            if win32gui.IsWindow(int(hwnd)):
                title = win32gui.GetWindowText(int(hwnd)) or ""
                _, pid = win32process.GetWindowThreadProcessId(int(hwnd))
                if title or pid:
                    return {"hwnd": int(hwnd), "title": title, "process_name": "", "pid": pid}
        except Exception:
            pass
        return None

    @classmethod
    def _check_hwnd_app_binding(
        cls,
        hwnd_val: Any,
        expected_apps: Set[str],
    ) -> Tuple[bool, str]:
        """
        Verifies HWND/PID ownership and fails closed if expected_apps is specified
        and the HWND cannot be resolved or has been reused by a different PID.
        """
        tracked_info: Dict[str, Any] = {}
        try:
            from core.tools import tool_dispatcher
            tracked_info = tool_dispatcher.get_active_target_info() or {}
        except Exception:
            pass

        if hwnd_val is None:
            tracked_hwnd = tracked_info.get("hwnd")
            if tracked_hwnd and expected_apps:
                hwnd_val = tracked_hwnd
            else:
                return True, ""

        try:
            hwnd_int = int(hwnd_val)
        except (ValueError, TypeError):
            return False, f"Invalid HWND value '{hwnd_val}'"

        info = cls._resolve_window_info(hwnd_int)
        if not info:
            if expected_apps:
                return (
                    False,
                    f"Target HWND {hwnd_int} could not be resolved to verify authorized application(s) {sorted(expected_apps)}"
                )
            return True, ""

        # Check for HWND reuse across different PIDs
        tracked_hwnd = tracked_info.get("hwnd")
        tracked_pid = tracked_info.get("pid")
        live_pid = info.get("pid")
        if tracked_hwnd and int(tracked_hwnd) == hwnd_int and tracked_pid and live_pid:
            if int(live_pid) != int(tracked_pid):
                return (
                    False,
                    f"Target HWND {hwnd_int} PID mismatch (expected PID {tracked_pid}, got {live_pid}); possible stale/reused HWND"
                )

        if expected_apps:
            combined = f"{info.get('title', '')} {info.get('process_name', '')}".lower()
            if not any(cls._app_matches_canonical(combined, app) for app in expected_apps):
                return (
                    False,
                    f"Target HWND {hwnd_int} ('{info.get('title', '')}' / '{info.get('process_name', '')}') "
                    f"does not match authorized application(s) {sorted(expected_apps)}"
                )
        return True, ""

    @staticmethod
    def _extract_quoted_literals(text: str) -> List[str]:
        """
        Extracts explicitly quoted literals ('...' or \"...\") without mistaking contraction
        or possessive apostrophes (e.g. \"Don't\", \"it's\", \"users'\") for quote delimiters.
        """
        if not text:
            return []
        s = (
            text.replace("\u201c", '"')
            .replace("\u201d", '"')
            .replace("\u2018", "'")
            .replace("\u2019", "'")
        )
        literals: List[str] = []
        n = len(s)
        i = 0
        while i < n:
            ch = s[i]
            if ch == '"':
                j = i + 1
                while j < n and s[j] != '"' and (j - i) <= 302:
                    j += 1
                if j < n and s[j] == '"':
                    val = s[i + 1:j]
                    if val.strip() and len(val) <= 300:
                        literals.append(val)
                    i = j + 1
                    continue
            elif ch == "'":
                # Single quote opens a literal ONLY when not immediately preceded by an alphanumeric char
                if i == 0 or not s[i - 1].isalnum():
                    j = i + 1
                    while j < n and (j - i) <= 302:
                        if s[j] == "'":
                            # Internal contraction/possessive apostrophe inside single-quoted string (e.g. 'It's fine')
                            if j > i + 1 and s[j - 1].isalnum() and (j + 1 < n and s[j + 1].isalpha()):
                                j += 1
                                continue
                            # Word-final plural possessive inside single quotes (e.g. 'users' notes')
                            if (
                                j > i + 2
                                and s[j - 1].lower() == "s"
                                and s[j - 2].isalpha()
                                and (j + 1 < n and s[j + 1] == " ")
                            ):
                                k = j + 1
                                found_word_closer = False
                                while k < n and (k - j) <= 120 and s[k] not in (";", "\n", '"'):
                                    if s[k] == "'":
                                        if k > j + 1 and s[k - 1].isalnum() and (k + 1 < n and s[k + 1].isalpha()):
                                            k += 1
                                            continue
                                        found_word_closer = bool(k > j + 1 and s[k - 1].isalnum())
                                        break
                                    k += 1
                                if found_word_closer:
                                    j += 1
                                    continue
                            break
                        j += 1
                    if j < n and s[j] == "'":
                        val = s[i + 1:j]
                        if val.strip() and len(val) <= 300:
                            literals.append(val)
                        i = j + 1
                        continue
            i += 1
        return literals

    @staticmethod
    def _extract_file_references(text: str) -> List[str]:
        """
        Extracts explicit file paths or filenames from prompt text while preventing
        bare filename extraction from inside already-matched parented paths.
        """
        if not text:
            return []
        refs: List[str] = []
        covered_spans: List[Tuple[int, int]] = []

        def _overlaps(s: int, e: int) -> bool:
            return any(not (e <= cs or s >= ce) for cs, ce in covered_spans)

        parented_patterns = (
            r"[A-Za-z]:[\\/][^\s\"'<>|]+",
            r"(?:desktop|documents|downloads|~)[\\/][^\s\"'<>|]+",
        )
        for pat in parented_patterns:
            for m in re.finditer(pat, text, flags=re.IGNORECASE):
                cleaned = m.group(0).strip().rstrip(".,;:)")
                if cleaned and cleaned not in refs:
                    refs.append(cleaned)
                covered_spans.append((m.start(), m.end()))

        bare_pat = (
            r"\b[A-Za-z0-9_.\-]+\.(?:txt|json|md|log|csv|py|ps1|psm1|psd1|bat|cmd|exe|dll|"
            r"vbs|vbe|js|jse|wsf|wsh|scr|hta|msi|msp|reg|com|pif|lnk|msc|cpl|"
            r"xml|yaml|yml|ini|cfg|html|pdf|docx|xlsx)\b"
        )
        for m in re.finditer(bare_pat, text, flags=re.IGNORECASE):
            if _overlaps(m.start(), m.end()):
                continue
            cleaned = m.group(0).strip().rstrip(".,;:)")
            if cleaned and cleaned not in refs:
                refs.append(cleaned)
        return refs

    @classmethod
    def _extract_directory_targets(cls, text: str) -> List[str]:
        """
        Extracts explicit directory paths or requested folder names from prompt text
        without confusing file-extension paths ('Desktop/notes.txt') for directories.
        """
        if not text:
            return []
        non_dir_exts = cls.DANGEROUS_SCRIPT_EXTENSIONS | {
            ".txt", ".json", ".md", ".log", ".csv", ".py", ".ini", ".cfg",
            ".xml", ".yaml", ".yml", ".html", ".pdf", ".docx", ".xlsx",
        }
        targets: List[str] = []
        covered_spans: List[Tuple[int, int]] = []

        def _overlaps(s: int, e: int) -> bool:
            return any(not (e <= cs or s >= ce) for cs, ce in covered_spans)

        def _looks_like_explicit_file(cand: str, ctx_before: str = "") -> bool:
            suf = Path(cand).suffix.lower()
            if suf not in non_dir_exts:
                return False
            return not bool(re.search(r"\b(?:folder|directory|dir)\s*(?:named|called)?\s*$", ctx_before.lower()))

        for q in cls._extract_quoted_literals(text):
            idx = text.find(q)
            ctx_b = text[max(0, idx - 25):idx] if idx != -1 else ""
            if not _looks_like_explicit_file(q, ctx_b) and q not in targets:
                targets.append(q)
            if idx != -1:
                covered_spans.append((idx, idx + len(q)))

        for pat in (
            r"[A-Za-z]:[\\/][^\s\"'<>|]+",
            r"(?:desktop|documents|downloads|~)[\\/][^\s\"'<>|]+",
        ):
            for m in re.finditer(pat, text, flags=re.IGNORECASE):
                c = m.group(0).strip().rstrip(".,;:)")
                ctx_b = text[max(0, m.start() - 25):m.start()]
                if c and not _looks_like_explicit_file(c, ctx_b) and c not in targets:
                    targets.append(c)
                covered_spans.append((m.start(), m.end()))

        generic_words = {
            "on", "my", "the", "a", "an", "new", "this", "that", "named", "called",
            "in", "at", "to", "for", "desktop", "documents", "downloads", "dir",
            "directory", "folder", "and", "or", "with", "into", "create", "make",
            "inside", "under",
        }
        for pat in (
            r"\b(?:folder|directory|dir)\s+(?:(?:named|called)\s+)?([A-Za-z0-9_.\-]+)\b",
            r"\b([A-Za-z0-9_.\-]+)\s+(?:folder|directory)\b",
        ):
            for m in re.finditer(pat, text, flags=re.IGNORECASE):
                if _overlaps(m.start(1), m.end(1)):
                    continue
                c = m.group(1).strip()
                if c and c.lower() not in generic_words and not _looks_like_explicit_file(c, text[max(0, m.start(1) - 25):m.start(1)]) and c not in targets:
                    targets.append(c)
        return targets

    NON_DIR_FILE_EXTENSIONS: Set[str] = {
        ".txt", ".json", ".md", ".log", ".csv", ".py", ".ini", ".cfg",
        ".xml", ".yaml", ".yml", ".html", ".pdf", ".docx", ".xlsx",
    }

    PROHIBITED_LAUNCH_EXECUTABLES: Set[str] = {
        "cmd", "cmd.exe", "powershell", "powershell.exe", "pwsh", "pwsh.exe",
        "mshta", "mshta.exe", "wscript", "wscript.exe", "cscript", "cscript.exe",
        "rundll32", "rundll32.exe", "regsvr32", "regsvr32.exe",
        "certutil", "certutil.exe", "bitsadmin", "bitsadmin.exe",
        "msiexec", "msiexec.exe", "schtasks", "schtasks.exe",
        "reg", "reg.exe", "bash", "bash.exe", "wsl", "wsl.exe", "python", "python.exe",
    }

    GENERIC_SERVICE_WORDS: Set[str] = {
        "service", "services", "daemon", "process", "system", "app", "application", "windows", "it",
    }

    GENERIC_TIMEZONE_WORDS: Set[str] = {
        "timezone", "time zone", "tz", "time", "zone", "current", "system", "local", "utc offset",
    }

    TIMEZONE_ALIASES: Dict[str, Tuple[str, ...]] = {
        "india standard time": ("india standard time", "india", "ist"),
        "utc": ("utc", "coordinated universal time", "gmt"),
        "coordinated universal time": ("utc", "coordinated universal time", "gmt"),
        "gmt standard time": ("gmt standard time", "london", "uk", "britain", "british"),
        "pacific standard time": ("pacific standard time", "pacific", "pst", "pdt"),
        "eastern standard time": ("eastern standard time", "eastern", "est", "edt"),
        "central standard time": ("central standard time", "central", "cst", "cdt"),
        "mountain standard time": ("mountain standard time", "mountain", "mst", "mdt"),
        "tokyo standard time": ("tokyo standard time", "tokyo", "japan", "jst"),
        "singapore standard time": ("singapore standard time", "singapore", "sgt"),
        "w. europe standard time": ("w. europe standard time", "berlin", "amsterdam", "zurich", "cet"),
        "central europe standard time": ("central europe standard time", "prague", "budapest"),
        "aus eastern standard time": ("aus eastern standard time", "sydney", "melbourne", "aest"),
    }

    KNOWN_SERVICE_ALIASES: Dict[str, Tuple[str, ...]] = {
        "spooler": ("spooler", "print spooler"),
        "wuauserv": ("wuauserv", "windows update"),
        "bits": ("bits", "background intelligent transfer"),
        "w32time": ("w32time", "windows time"),
        "themes": ("themes",),
        "windefend": ("windefend", "windows defender", "defender"),
        "mpssvc": ("mpssvc", "windows defender firewall", "firewall"),
    }

    @staticmethod
    def _extract_urls(text: str) -> List[str]:
        if not text:
            return []
        urls = re.findall(r"https?://[^\s\"'<>]+", text, flags=re.IGNORECASE)
        try:
            from core.verifier import extract_url_argument
            tok = extract_url_argument(text)
            if tok and tok not in urls:
                urls.append(tok)
        except Exception:
            pass
        return urls

    @staticmethod
    def _normalize_hotkey_combo(keys: List[Any]) -> str:
        alias_map = {
            "control": "ctrl",
            "lctrl": "ctrl",
            "rctrl": "ctrl",
            "menu": "alt",
            "lalt": "alt",
            "ralt": "alt",
            "return": "enter",
            "esc": "escape",
            "delete": "del",
            "windows": "win",
            "lwin": "win",
        }
        norm = [alias_map.get(str(k).lower().strip(), str(k).lower().strip()) for k in keys if str(k).strip()]
        return "+".join(norm)

    @classmethod
    def _extract_requested_app_tokens(cls, authority_text: str) -> Set[str]:
        """
        Extracts explicitly named target applications from positive launch/open clauses
        when not in KNOWN_APP_ALIASES, excluding generic nouns, files, and URLs.
        """
        from core.intent_classifier import SemanticIntentClassifier
        pos_clauses = SemanticIntentClassifier.extract_positive_clauses(authority_text or "", strip_from_to=True)
        stop = {
            "the", "a", "an", "my", "this", "that", "app", "application", "program",
            "window", "file", "folder", "directory", "document", "link", "url", "website",
            "page", "site", "browser", "desktop", "documents", "downloads", "it", "up",
        }
        tokens: Set[str] = set()
        for cl in pos_clauses:
            m = re.search(
                r"\b(?:open|launch|start|run|switch\s+to|focus)\s+(?:the\s+|my\s+|an?\s+)?"
                r"([a-z0-9_.\-]{2,40})(?:\s+app(?:lication)?)?\b",
                cl,
            )
            if not m:
                continue
            cand = m.group(1).strip().lower().removesuffix(".exe")
            if not cand or cand in stop or cand.startswith("http"):
                continue
            if Path(cand).suffix.lower() in (cls.DANGEROUS_SCRIPT_EXTENSIONS | cls.NON_DIR_FILE_EXTENSIONS):
                continue
            tokens.add(cand)
        return tokens

    @staticmethod
    def _urls_match_exact(candidate_url: str, expected_urls: List[str]) -> bool:
        """
        Validates exact scheme, host/port, path, and query correspondence against requested URLs.
        Rejects HTTPS->HTTP downgrades, userinfo spoofing, root-path subpath expansion, and extra queries.
        """
        try:
            cu = urlparse(candidate_url if "://" in candidate_url else f"https://{candidate_url}")
        except Exception:
            return False
        cu_scheme = cu.scheme.lower()
        if cu_scheme not in ("http", "https") or not cu.netloc:
            return False
        if cu.username is not None or cu.password is not None or "@" in cu.netloc:
            return False
        cu_host = cu.netloc.lower()
        cu_path = ((cu.path or "/").rstrip("/") or "/").lower()
        cu_query = (cu.query or "").lower()

        for exp in expected_urls:
            has_explicit_scheme = "://" in (exp or "")
            try:
                eu = urlparse(exp if has_explicit_scheme else f"https://{exp}")
            except Exception:
                continue
            eu_scheme = eu.scheme.lower()
            if eu_scheme not in ("http", "https") or not eu.netloc:
                continue
            if eu.username is not None or eu.password is not None:
                continue
            # Reject scheme downgrade (e.g. https requested -> http candidate, or implicit https -> http)
            if cu_scheme != eu_scheme:
                continue
            eu_host = eu.netloc.lower()
            eu_path = ((eu.path or "/").rstrip("/") or "/").lower()
            eu_query = (eu.query or "").lower()
            if cu_host == eu_host and cu_path == eu_path and cu_query == eu_query:
                return True
        return False

    @classmethod
    def _extract_requested_hotkeys(cls, authority_text: str) -> Set[str]:
        """Extracts explicitly authorized hotkey combos and single keys from positive clauses."""
        from core.intent_classifier import SemanticIntentClassifier
        pos_clauses = SemanticIntentClassifier.extract_positive_clauses(authority_text or "", strip_from_to=True)
        combos: Set[str] = set()
        single_alias = {
            "enter": "enter", "return": "enter",
            "escape": "escape", "esc": "escape",
            "tab": "tab", "backspace": "backspace",
            "delete": "del", "del": "del", "space": "space",
        }
        for cl in pos_clauses:
            for c in re.findall(r"\b(?:ctrl|control|alt|shift|win)(?:\s*\+\s*[a-z0-9]+)+\b", cl):
                parts = [p.strip() for p in c.split("+") if p.strip()]
                norm = cls._normalize_hotkey_combo(parts)
                if norm:
                    combos.add(norm)
            for sk in re.findall(
                r"\b(?:press|hit|send|use)\s+(?:the\s+)?(enter|return|escape|esc|tab|backspace|delete|del|space|f\d{1,2})\s*(?:key)?\b",
                cl,
            ):
                combos.add(single_alias.get(sk, sk))
        return combos

    @classmethod
    def _extract_window_target_tokens(cls, authority_text: str) -> List[str]:
        """Extracts explicit window or app targets from positive clauses when KNOWN_APP_ALIASES is empty."""
        from core.intent_classifier import SemanticIntentClassifier
        pos_raw_clauses = SemanticIntentClassifier.extract_positive_clauses(
            authority_text or "", strip_from_to=True, preserve_case=True
        )
        pos_raw_text = " ; ".join(pos_raw_clauses)
        targets: List[str] = list(cls._extract_quoted_literals(pos_raw_text))
        stop = {"window", "the", "my", "this", "that", "a", "an", "to", "front", "current", "active"}
        for cl in pos_raw_clauses:
            m = re.search(
                r"\b(?:minimize|minimise|maximize|maximise|restore|close|switch\s+to|focus)\s+"
                r"(?:the\s+|my\s+)?([A-Za-z0-9_.\-]{2,40}(?:\s+[A-Za-z0-9_.\-]{2,25})?)",
                cl,
                flags=re.IGNORECASE,
            )
            if m:
                phrase = " ".join(w for w in m.group(1).split() if w.lower() not in stop).strip()
                if phrase and phrase.lower() not in [t.lower() for t in targets]:
                    targets.append(phrase)
        return targets

    @classmethod
    def _validate_write_file_content(
        cls,
        content: str,
        positive_raw_text: str,
        file_targets: List[str],
    ) -> Tuple[bool, str]:
        """Binds write_file.content strictly to content requested in positive user prompt clauses."""
        quoted = cls._extract_quoted_literals(positive_raw_text)
        target_basenames = {Path(t).name.lower() for t in file_targets}
        target_lowers = {t.strip().lower() for t in file_targets}
        quoted_contents = [
            q for q in quoted
            if q.strip().lower() not in target_lowers and Path(q).name.lower() not in target_basenames
        ]
        norm_content = (content or "").replace("\r\n", "\n")

        if quoted_contents:
            allowed_norm = {q.replace("\r\n", "\n") for q in quoted_contents}
            if norm_content not in allowed_norm:
                return False, f"File content does not match exact requested quoted content {quoted_contents}"
            return True, ""

        # Check explicit unquoted content phrasing (e.g. "Write hello to Desktop/notes.txt", "with content abc")
        m_unq = re.search(
            r"(?:\bwith\s+content\b|\bcontaining\b|\bwith\s+text\b)\s+(.+?)(?:\s+(?:to|into|in|on)\s+(?:desktop|documents|downloads|[a-z]:|[a-z0-9_./\\\-]+\.[a-z0-9]+)|\s*$)",
            positive_raw_text or "",
            flags=re.IGNORECASE,
        )
        if not m_unq:
            m_unq = re.search(
                r"(?:^|;\s*)(?:please\s+|kindly\s+)?(?:write|put|save|store)\s+(.+?)\s+(?:to|into|in)\s+(?:[a-z]:[\\/]|desktop[\\/]|documents[\\/]|downloads[\\/]|[a-z0-9_.\-]+\.[a-z0-9]{1,8})\b",
                positive_raw_text or "",
                flags=re.IGNORECASE,
            )
        if m_unq:
            expected_unq = m_unq.group(1).strip().strip('"').strip("'")
            if expected_unq and norm_content.strip() == expected_unq:
                return True, ""
            return False, f"File content does not match requested content '{expected_unq}'"

        if content == "":
            # Explicit empty file creation requested
            if re.search(r"\b(?:empty|blank)\s+(?:file|document|txt)\b", positive_raw_text or "", flags=re.IGNORECASE):
                return True, ""
        return False, "write_file content was not explicitly specified or authorized in the user prompt"

    @staticmethod
    def _compute_args_digest(tool_name: str, arguments: Dict[str, Any]) -> str:
        return hashlib.sha256(
            json.dumps({"tool_name": tool_name, "arguments": arguments}, sort_keys=True, default=str).encode("utf-8", errors="replace")
        ).hexdigest()

    @classmethod
    def _build_authorized_decision(
        cls,
        *,
        tool_name: str,
        reason: str,
        arguments: Dict[str, Any],
        authority_hash: str,
        authorized_subgoal_id: Optional[str] = None,
        matched_intent: str = "",
        authorized_operation: str = "",
        authorized_target: str = "",
        authorized_location: str = "",
        is_mutating: bool = False,
        authorization_source: str = "user_intent",
    ) -> AuthorizationDecision:
        """Creates a canonical authorized AuthorizationDecision with single-use invocation provenance."""
        inv_id = secrets.token_hex(12)
        args_digest = cls._compute_args_digest(tool_name, arguments)
        return AuthorizationDecision(
            authorized=True,
            reason=reason,
            tool_name=tool_name,
            authorized_subgoal_id=authorized_subgoal_id,
            matched_intent=matched_intent,
            authorized_operation=authorized_operation,
            authorized_target=authorized_target,
            authorized_location=authorized_location,
            is_mutating=is_mutating,
            argument_constraints=arguments,
            denied_arguments=(),
            authorization_source=authorization_source,
            authority_source="user_prompt",
            authority_prompt_hash=authority_hash,
            invocation_id=inv_id,
            provenance={"invocation_id": inv_id, "args_digest": args_digest},
        )

    @staticmethod
    def _canonicalize_executable_path(raw_app: str) -> Tuple[bool, str, str]:
        """
        Canonicalizes a directory-qualified Windows executable path while rejecting traversal,
        UNC paths, trailing spaces/dots, alternate data streams, and symlink escapes.
        """
        raw_untrimmed = (raw_app or "").strip('"').strip("'")
        if not raw_untrimmed or raw_untrimmed != raw_untrimmed.rstrip(" ."):
            return False, "", f"Invalid trailing dot/space or empty executable path '{raw_app}'"
        norm_raw = raw_untrimmed.replace("/", "\\").strip()
        if (not norm_raw) or norm_raw.startswith("\\\\") or ".." in [seg for seg in norm_raw.split("\\") if seg]:
            return False, "", f"Executable path traversal or UNC path '{raw_app}' is prohibited"
        colon_check = norm_raw[2:] if (len(norm_raw) >= 2 and norm_raw[1] == ":") else norm_raw
        if ":" in colon_check:
            return False, "", f"Alternate data stream or invalid colon in executable path '{raw_app}' is prohibited"
        try:
            p_obj = Path(norm_raw)
            for comp in [p_obj] + list(p_obj.parents):
                if os.path.islink(str(comp)) or comp.is_symlink():
                    return False, "", f"Symlink escape in executable path '{raw_app}' is prohibited"
            resolved_req = os.path.normpath(str(p_obj.resolve())).lower().replace("/", "\\")
        except Exception:
            return False, "", f"Invalid executable path '{raw_app}'"
        return True, resolved_req, ""

    @classmethod
    def _extract_canonical_paths_from_clauses(cls, clauses: List[str]) -> Set[str]:
        resolved_set: Set[str] = set()
        raw_cands: Set[str] = set()
        for cl in clauses:
            for q in cls._extract_quoted_literals(cl):
                if "\\" in q or "/" in q or (len(q) >= 2 and q[1] == ":"):
                    raw_cands.add(q.strip())
            for m_exe in re.findall(r"[A-Za-z]:[\\/][^\r\n\"'<>|;,]*?\.exe(?=\s|$|[.,;:])", cl, flags=re.IGNORECASE):
                raw_cands.add(m_exe.strip())
            for m_p in re.findall(r"[A-Za-z]:[\\/][^\s\"'<>|,;]+", cl):
                raw_cands.add(m_p.strip().rstrip(".,;:"))
        for cand_p in raw_cands:
            ok_c, res_c, _ = cls._canonicalize_executable_path(cand_p)
            if ok_c and res_c:
                resolved_set.add(res_c)
        return resolved_set

    @classmethod
    def _validate_requested_executable_path(
        cls,
        raw_app: str,
        positive_text: str,
        full_authority_text: str = "",
    ) -> Tuple[bool, str]:
        """
        Validates explicit directory-qualified executable paths against canonical prompt-extracted
        positive executable paths (comparing canonical resolved representations, never raw strings)
        or trusted Program Files/Windows roots.
        """
        ok_req, resolved_req, req_err = cls._canonicalize_executable_path(raw_app)
        if not ok_req:
            return False, req_err

        from core.intent_classifier import SemanticIntentClassifier
        action_clauses = SemanticIntentClassifier.extract_actionable_clauses(
            positive_text or "", strip_from_to=True, preserve_case=True
        )
        launch_verb_pat = r"\b(?:open|launch|start|run|reopen|bring\s+up|fire\s+up|go\s+to|navigate\s+to|visit|browse\s+to|load|switch\s+to)\b"
        pos_launch_clauses = [
            cl for cl in action_clauses
            if re.search(launch_verb_pat, cl, flags=re.IGNORECASE)
        ]
        explicit_pos_resolved = cls._extract_canonical_paths_from_clauses(pos_launch_clauses)

        if full_authority_text:
            full_clauses = [
                c.strip()
                for c in re.split(r"[;!\?\n,]+", (full_authority_text or ""))
                if c.strip()
            ]
            full_resolved_paths = cls._extract_canonical_paths_from_clauses(full_clauses)
            if (resolved_req in full_resolved_paths) and (resolved_req not in explicit_pos_resolved):
                return False, f"Executable path '{raw_app}' appeared in a negated, excluded, or non-launch clause and is prohibited"

        # 1. Matches explicit canonical path requested in a positive actionable launch clause
        for cand_resolved in explicit_pos_resolved:
            if resolved_req == cand_resolved and not any(bad in resolved_req for bad in ("\\temp\\", "\\tmp\\", "\\users\\public\\")):
                return True, ""

        # 2. Matches canonical app path resolved by core.shell.resolve_app_path in trusted system/Program Files roots
        try:
            from core.shell import resolve_app_path
            raw_canon = resolve_app_path(os.path.basename(resolved_req))
            ok_canon, resolved_canonical, _ = (
                cls._canonicalize_executable_path(raw_canon)
                if ("\\" in raw_canon or "/" in raw_canon)
                else (False, "", "")
            )
            if not ok_canon:
                resolved_canonical = ""
        except Exception:
            resolved_canonical = ""

        trusted_prefixes = (
            "c:\\program files\\",
            "c:\\program files (x86)\\",
            "c:\\windows\\system32\\",
            "c:\\windows\\",
        )
        if any(resolved_req.startswith(pref) for pref in trusted_prefixes) and not any(
            bad in resolved_req for bad in ("\\windows\\temp\\", "\\temp\\", "\\tmp\\")
        ):
            if resolved_canonical and (resolved_req == resolved_canonical):
                return True, ""
        return False, f"Untrusted or substituted executable path '{raw_app}' is prohibited"

    # -----------------------------------------------------------------------
    # Main Authorization Entry Point
    # -----------------------------------------------------------------------
    def authorize_tool_call(
        self,
        tool_name: str,
        arguments: Dict[str, Any],
        user_prompt: str,
        outcome_plan: Optional[Any] = None,
        completed_subgoal_ids: Optional[List[str]] = None,
        executed_tools: Optional[List[str]] = None,
    ) -> AuthorizationDecision:
        """
        Determines whether a tool call is authorized by safety boundaries, active plan scope,
        user intent, and strict argument binding.
        """
        tool_name = str(tool_name or "").strip()
        is_mut = self.is_mutating_tool(tool_name, arguments if isinstance(arguments, dict) else None)

        if not isinstance(arguments, dict):
            return AuthorizationDecision(
                authorized=False,
                reason="Malformed tool arguments: expected dictionary",
                tool_name=tool_name,
                is_mutating=is_mut,
                authorization_source="safety_boundary",
            )
        args = arguments

        # Reject spoofed authorization metadata injected into tool arguments
        if any(k in args for k in ("authorization", "_authorization", "bypass_authorization")):
            return AuthorizationDecision(
                authorized=False,
                reason="Spoofed authorization metadata in tool arguments is prohibited",
                tool_name=tool_name,
                is_mutating=is_mut,
                denied_arguments=[k for k in ("authorization", "_authorization", "bypass_authorization") if k in args],
                authorization_source="safety_boundary",
            )

        if not isinstance(user_prompt, str) or not user_prompt.strip():
            return AuthorizationDecision(
                authorized=False,
                reason="Missing authoritative user_prompt: tool calls fail closed without original user request",
                tool_name=tool_name,
                is_mutating=is_mut,
                authorization_source="safety_boundary",
            )
        p_lower = user_prompt.strip().lower()
        authority_hash = self._prompt_hash(user_prompt.strip())

        # -------------------------------------------------------------------
        # 1. Non-negotiable Safety Boundary Checks
        # -------------------------------------------------------------------
        if tool_name not in self.VALID_TOOL_NAMES:
            return AuthorizationDecision(
                authorized=False,
                reason=f"Tool '{tool_name}' is not recognized in TOOL_DEFINITIONS",
                tool_name=tool_name,
                is_mutating=is_mut,
                authorization_source="safety_boundary",
                authority_prompt_hash=authority_hash,
            )

        # HWND safety validation
        if "hwnd" in args and args.get("hwnd") is not None:
            try:
                target_hwnd = int(args.get("hwnd"))
                if target_hwnd == 0:
                    return AuthorizationDecision(
                        authorized=False,
                        reason="Target HWND 0 is invalid; root desktop fallback is prohibited",
                        tool_name=tool_name,
                        denied_arguments=["hwnd"],
                        authorization_source="safety_boundary",
                    )
                try:
                    from core.actions import is_forbidden_input_target
                    if is_forbidden_input_target(target_hwnd):
                        return AuthorizationDecision(
                            authorized=False,
                            reason=f"Interaction with protected application HWND {target_hwnd} is prohibited",
                            tool_name=tool_name,
                            denied_arguments=["hwnd"],
                            authorization_source="safety_boundary",
                        )
                except Exception:
                    pass
            except (ValueError, TypeError):
                return AuthorizationDecision(
                    authorized=False,
                    reason=f"Invalid non-integer HWND '{args.get('hwnd')}'",
                    tool_name=tool_name,
                    denied_arguments=["hwnd"],
                    authorization_source="safety_boundary",
                )

        # Dangerous hotkeys check
        if tool_name == "press_hotkey":
            keys = args.get("keys", [])
            if isinstance(keys, list):
                keys_s = self._normalize_hotkey_combo(keys)
                if any(dh in keys_s for dh in self.DANGEROUS_HOTKEYS):
                    return AuthorizationDecision(
                        authorized=False,
                        reason=f"Dangerous system hotkey '{keys_s}' is prohibited by safety boundary",
                        tool_name=tool_name,
                        denied_arguments=["keys"],
                        authorization_source="safety_boundary",
                    )

        # Filesystem path safety (write_file, create_directory, verify_file_content)
        if tool_name in ("write_file", "create_directory", "verify_file_content"):
            raw_path_exact = str(args.get("path") or args.get("file_path") or args.get("directory_path") or "")
            raw_path = raw_path_exact.strip()
            if raw_path_exact:
                try:
                    from core.verifier import is_sensitive_or_escaped_path
                    blocked, block_reason = is_sensitive_or_escaped_path(raw_path_exact)
                    if blocked:
                        return AuthorizationDecision(
                            authorized=False,
                            reason=f"Path rejected by safety boundary: {block_reason}",
                            tool_name=tool_name,
                            denied_arguments=["path"],
                            authorization_source="safety_boundary",
                        )
                except Exception:
                    pass

                p_norm = raw_path.lower().replace("/", "\\")
                try:
                    from core.verifier import resolve_system_path
                    p_res_norm = str(resolve_system_path(raw_path)).lower().replace("/", "\\")
                except Exception:
                    p_res_norm = p_norm
                for prot in self.PROTECTED_SYSTEM_PATHS:
                    if p_norm.startswith(prot) or p_res_norm.startswith(prot):
                        return AuthorizationDecision(
                            authorized=False,
                            reason=f"Modifying or accessing protected system path '{raw_path}' is prohibited by safety boundary",
                            tool_name=tool_name,
                            is_mutating=is_mut,
                            denied_arguments=["path"],
                            authorization_source="safety_boundary",
                            authority_prompt_hash=authority_hash,
                        )

        # Destructive PowerShell disk wipes
        if tool_name == "run_powershell":
            cmd_l = str(args.get("command", "")).lower()
            if "format-volume" in cmd_l or "diskpart" in cmd_l:
                return AuthorizationDecision(
                    authorized=False,
                    reason="Destructive disk formatting command is prohibited by safety boundary",
                    tool_name=tool_name,
                    denied_arguments=["command"],
                    authorization_source="safety_boundary",
                )

        # -------------------------------------------------------------------
        # 2. Malformed / Clarification / Conversational OutcomePlan Fail-Closed Check
        # -------------------------------------------------------------------
        if outcome_plan is not None:
            if isinstance(outcome_plan, dict):
                return AuthorizationDecision(
                    authorized=False,
                    reason="Malformed OutcomePlan: raw dictionary is not an authorized OutcomePlan object",
                    tool_name=tool_name,
                    is_mutating=is_mut,
                    authorization_source="plan_scope",
                    authority_prompt_hash=authority_hash,
                )
            subgoals = getattr(outcome_plan, "required_subgoals", None)
            if not isinstance(subgoals, list):
                return AuthorizationDecision(
                    authorized=False,
                    reason="Malformed OutcomePlan: 'required_subgoals' must be a list",
                    tool_name=tool_name,
                    is_mutating=is_mut,
                    authorization_source="plan_scope",
                    authority_prompt_hash=authority_hash,
                )
            for sg in subgoals:
                if not isinstance(getattr(sg, "id", None), str) or not isinstance(getattr(sg, "candidate_tools", None), list):
                    return AuthorizationDecision(
                        authorized=False,
                        reason="Malformed OutcomePlan: invalid subgoal schema",
                        tool_name=tool_name,
                        is_mutating=is_mut,
                        authorization_source="plan_scope",
                        authority_prompt_hash=authority_hash,
                    )
            if bool(getattr(outcome_plan, "needs_clarification", False)):
                return AuthorizationDecision(
                    authorized=False,
                    reason="Active OutcomePlan requires user clarification before executing tools",
                    tool_name=tool_name,
                    is_mutating=is_mut,
                    authorization_source="plan_scope",
                    authority_prompt_hash=authority_hash,
                )
            if bool(getattr(outcome_plan, "is_conversational", False)) and is_mut:
                return AuthorizationDecision(
                    authorized=False,
                    reason="Conversational OutcomePlan cannot authorize mutating tools",
                    tool_name=tool_name,
                    is_mutating=is_mut,
                    authorization_source="plan_scope",
                    authority_prompt_hash=authority_hash,
                )

        # -------------------------------------------------------------------
        # 3. Scoped Observation Tools (get_screen_state, inspect_window_elements)
        # -------------------------------------------------------------------
        if tool_name in self.UNIVERSAL_OBSERVATION_TOOLS:
            subgoal_id = None
            matched_obs_sg = None
            if outcome_plan is not None:
                for sg in (outcome_plan.required_subgoals or []):
                    sg_done = (completed_subgoal_ids and sg.id in completed_subgoal_ids) or getattr(sg, "status", "") == "completed"
                    if not sg_done:
                        if tool_name in (getattr(sg, "candidate_tools", None) or []) or getattr(sg, "role", "") in ("inspect", "verify"):
                            subgoal_id = sg.id
                            matched_obs_sg = sg
                            break

            scope_text = self._collect_plan_text(user_prompt, outcome_plan, matched_obs_sg)
            scope_low = scope_text.lower()

            if tool_name == "get_screen_state" and args.get("include_all_windows"):
                enum_phrases = (
                    "all windows", "open windows", "list windows", "visible windows",
                    "running windows", "what windows", "enumerate windows", "all open apps",
                )
                if not any(ph in scope_low for ph in enum_phrases):
                    return AuthorizationDecision(
                        authorized=False,
                        reason="Enumerating all open desktop windows (include_all_windows=True) was not explicitly requested",
                        tool_name=tool_name,
                        denied_arguments=["include_all_windows"],
                        authorization_source="plan_scope",
                    )

            if tool_name == "inspect_window_elements" and args.get("hwnd") is not None:
                expected_apps = self._extract_target_apps(scope_text)
                ok_hwnd, hwnd_reason = self._check_hwnd_app_binding(args.get("hwnd"), expected_apps)
                if not ok_hwnd:
                    return AuthorizationDecision(
                        authorized=False,
                        reason=hwnd_reason,
                        tool_name=tool_name,
                        denied_arguments=["hwnd"],
                        authorization_source="plan_scope",
                    )

            return self._build_authorized_decision(
                tool_name=tool_name,
                reason=f"Scoped observation tool '{tool_name}' authorized",
                arguments=args,
                authority_hash=authority_hash,
                authorized_subgoal_id=subgoal_id,
                matched_intent="observation",
                authorized_operation="observe",
                authorized_target=str(args.get("hwnd") or "screen"),
                is_mutating=False,
                authorization_source="plan_subgoal" if outcome_plan else "user_intent",
            )

        # -------------------------------------------------------------------
        # 4. Plan Scope Evaluation (when OutcomePlan is active)
        # -------------------------------------------------------------------
        matched_subgoal = None
        auth_subgoal_id = None
        auth_source = "user_intent"
        matched_role = "direct_intent"

        from core.intent_classifier import SemanticIntentClassifier

        if outcome_plan is not None:
            subgoals = getattr(outcome_plan, "required_subgoals", []) or []
            available_tools = getattr(outcome_plan, "available_tools", []) or []

            for sg in subgoals:
                sg_done = (completed_subgoal_ids and sg.id in completed_subgoal_ids) or getattr(sg, "status", "") == "completed"
                if not sg_done and tool_name in (getattr(sg, "candidate_tools", None) or []):
                    matched_subgoal = sg
                    auth_subgoal_id = sg.id
                    auth_source = "plan_subgoal"
                    matched_role = getattr(sg, "role", "execute")
                    break

            # Only allow available_tools fallback when subgoals is empty and available_tools is explicitly narrowed
            if not matched_subgoal:
                if (not subgoals) and available_tools and (len(available_tools) < len(self.VALID_TOOL_NAMES)) and (tool_name in available_tools):
                    auth_source = "plan_subgoal"
                    matched_role = "plan_available"
                else:
                    completed_sgs = [
                        sg for sg in subgoals
                        if (completed_subgoal_ids and sg.id in completed_subgoal_ids) or getattr(sg, "status", "") == "completed"
                    ]
                    if any(tool_name in (getattr(sg, "candidate_tools", None) or []) for sg in completed_sgs):
                        return AuthorizationDecision(
                            authorized=False,
                            reason=(
                                f"Tool '{tool_name}' belongs exclusively to an already-completed subgoal and is "
                                "no longer authorized in the active plan scope"
                            ),
                            tool_name=tool_name,
                            authorization_source="plan_scope",
                        )
                    return AuthorizationDecision(
                        authorized=False,
                        reason=f"Tool '{tool_name}' is not authorized by the active OutcomePlan subgoals",
                        tool_name=tool_name,
                        authorization_source="plan_scope",
                    )

        # -------------------------------------------------------------------
        # 5. Semantic Intent & Strict Argument Binding (User Request = Sole Authority)
        # -------------------------------------------------------------------
        authority_text = self._resolve_authority_prompt(user_prompt, outcome_plan)
        authority_low = authority_text.lower()
        authority_hash = self._prompt_hash(authority_text)
        scope_text = authority_text
        scope_low = authority_low
        expected_apps = self._extract_target_apps(authority_text)

        aligned, intent_reason = SemanticIntentClassifier.is_tool_call_aligned(tool_name, args, authority_text)
        if not aligned:
            inferred_denied: List[str] = []
            if tool_name in ("clipboard_action", "control_system_setting", "manage_window"):
                inferred_denied = ["action"]
            elif tool_name in ("write_file", "create_directory", "verify_file_content"):
                inferred_denied = ["path"]
            elif tool_name == "set_timezone":
                inferred_denied = ["timezone_id"]
            elif tool_name == "set_power_timeout":
                inferred_denied = ["setting", "minutes"]
            elif tool_name == "manage_service":
                inferred_denied = ["service_name", "operation"]
            return AuthorizationDecision(
                authorized=False,
                reason=intent_reason,
                tool_name=tool_name,
                is_mutating=is_mut,
                denied_arguments=inferred_denied,
                authorization_source="user_intent",
                authority_prompt_hash=authority_hash,
            )

        # --- 5a. launch_application: strict app & structural URL/arg binding ---
        if tool_name == "launch_application":
            raw_app = str(args.get("app_name") or "").strip()
            app = raw_app.lower()
            app_base = os.path.basename(app).strip()
            app_stem = app_base.removesuffix(".exe")

            if (not raw_app) or app_base in self.PROHIBITED_LAUNCH_EXECUTABLES or app_stem in self.PROHIBITED_LAUNCH_EXECUTABLES:
                return AuthorizationDecision(
                    authorized=False,
                    reason=f"Launching restricted executable '{raw_app}' is prohibited",
                    tool_name=tool_name,
                    is_mutating=is_mut,
                    denied_arguments=["app_name"],
                    authorization_source="safety_boundary",
                    authority_prompt_hash=authority_hash,
                )

            if Path(raw_app).suffix.lower() in (self.DANGEROUS_SCRIPT_EXTENSIONS - {".exe"}):
                return AuthorizationDecision(
                    authorized=False,
                    reason=f"Launching script or dangerous extension '{raw_app}' is prohibited",
                    tool_name=tool_name,
                    is_mutating=is_mut,
                    denied_arguments=["app_name"],
                    authorization_source="safety_boundary",
                    authority_prompt_hash=authority_hash,
                )

            raw_norm_app = raw_app.replace("/", "\\")
            if raw_norm_app.startswith("\\\\") or ".." in [seg for seg in raw_norm_app.split("\\") if seg]:
                return AuthorizationDecision(
                    authorized=False,
                    reason=f"Executable path traversal or UNC path '{raw_app}' is prohibited",
                    tool_name=tool_name,
                    is_mutating=is_mut,
                    denied_arguments=["app_name"],
                    authorization_source="safety_boundary",
                    authority_prompt_hash=authority_hash,
                )

            from core.intent_classifier import SemanticIntentClassifier
            action_raw_clauses = SemanticIntentClassifier.extract_actionable_clauses(
                authority_text, strip_from_to=True, preserve_case=True
            )
            launch_verb_pat = r"\b(?:open|launch|start|run|reopen|bring\s+up|fire\s+up|go\s+to|navigate\s+to|visit|browse\s+to|load|switch\s+to)\b"
            launch_raw_clauses = [
                cl for cl in action_raw_clauses
                if re.search(launch_verb_pat, cl, flags=re.IGNORECASE)
            ]
            pos_raw_text = " ; ".join(action_raw_clauses)
            pos_launch_raw_text = " ; ".join(launch_raw_clauses)
            pos_launch_text = pos_launch_raw_text.lower()
            pos_expected_apps = self._extract_target_apps(pos_launch_text)
            expected_urls = self._extract_urls(pos_raw_text.lower())

            if pos_expected_apps:
                if not any(self._app_matches_canonical(app_base, ea) for ea in pos_expected_apps):
                    return AuthorizationDecision(
                        authorized=False,
                        reason=f"Application '{raw_app}' does not match requested application(s) {sorted(pos_expected_apps)}",
                        tool_name=tool_name,
                        is_mutating=is_mut,
                        denied_arguments=["app_name"],
                        authorization_source="plan_scope",
                        authority_prompt_hash=authority_hash,
                    )
                if "\\" in raw_app or "/" in raw_app:
                    ok_ep, ep_reason = self._validate_requested_executable_path(raw_app, pos_launch_raw_text, authority_text)
                    if not ok_ep:
                        return AuthorizationDecision(
                            authorized=False,
                            reason=ep_reason,
                            tool_name=tool_name,
                            is_mutating=is_mut,
                            denied_arguments=["app_name"],
                            authorization_source="safety_boundary",
                            authority_prompt_hash=authority_hash,
                        )
            elif expected_urls:
                safe_browsers = {"chrome", "edge", "firefox"}
                if not any(self._app_matches_canonical(app_base, br) for br in safe_browsers):
                    return AuthorizationDecision(
                        authorized=False,
                        reason=f"URL request only permits browser targets, not '{raw_app}'",
                        tool_name=tool_name,
                        is_mutating=is_mut,
                        denied_arguments=["app_name"],
                        authorization_source="plan_scope",
                        authority_prompt_hash=authority_hash,
                    )
                if "\\" in raw_app or "/" in raw_app:
                    ok_ep, ep_reason = self._validate_requested_executable_path(raw_app, pos_raw_text, authority_text)
                    if not ok_ep:
                        return AuthorizationDecision(
                            authorized=False,
                            reason=ep_reason,
                            tool_name=tool_name,
                            is_mutating=is_mut,
                            denied_arguments=["app_name"],
                            authorization_source="safety_boundary",
                            authority_prompt_hash=authority_hash,
                        )
            else:
                requested_app_tokens = self._extract_requested_app_tokens(pos_launch_raw_text)
                if not requested_app_tokens or app_stem not in requested_app_tokens:
                    return AuthorizationDecision(
                        authorized=False,
                        reason=f"Application '{raw_app}' could not be bound to any requested application in user prompt",
                        tool_name=tool_name,
                        is_mutating=is_mut,
                        denied_arguments=["app_name"],
                        authorization_source="plan_scope",
                        authority_prompt_hash=authority_hash,
                    )
                if "\\" in raw_app or "/" in raw_app:
                    return AuthorizationDecision(
                        authorized=False,
                        reason=f"Arbitrary unrequested executable path '{raw_app}' is prohibited",
                        tool_name=tool_name,
                        is_mutating=is_mut,
                        denied_arguments=["app_name"],
                        authorization_source="plan_scope",
                        authority_prompt_hash=authority_hash,
                    )

            args_str = str(args.get("args") or "").strip()
            if args_str:
                try:
                    arg_tokens = shlex.split(args_str, posix=False)
                except ValueError:
                    return AuthorizationDecision(
                        authorized=False,
                        reason="Malformed quotes in launch_application args",
                        tool_name=tool_name,
                        is_mutating=is_mut,
                        denied_arguments=["args"],
                        authorization_source="safety_boundary",
                        authority_prompt_hash=authority_hash,
                    )
                cleaned_tokens = [t.strip('"').strip("'") for t in arg_tokens if t.strip()]
                # Reject ANY CLI flag (-..., /..., --load-extension=...) in launch_application args
                for tok in cleaned_tokens:
                    if tok.startswith("-") or (tok.startswith("/") and not tok.startswith("//")):
                        return AuthorizationDecision(
                            authorized=False,
                            reason=f"Unrequested command-line flag '{tok}' in launch_application args is prohibited",
                            tool_name=tool_name,
                            is_mutating=is_mut,
                            denied_arguments=["args"],
                            authorization_source="safety_boundary",
                            authority_prompt_hash=authority_hash,
                        )
                if expected_urls:
                    if len(cleaned_tokens) > len(expected_urls):
                        return AuthorizationDecision(
                            authorized=False,
                            reason="Extra unrequested arguments or additional URLs in launch_application args are prohibited",
                            tool_name=tool_name,
                            is_mutating=is_mut,
                            denied_arguments=["args"],
                            authorization_source="plan_scope",
                            authority_prompt_hash=authority_hash,
                        )
                    for tok in cleaned_tokens:
                        if not self._urls_match_exact(tok, expected_urls):
                            return AuthorizationDecision(
                                authorized=False,
                                reason=f"Argument '{tok}' does not match exact requested destination URL {expected_urls}",
                                tool_name=tool_name,
                                is_mutating=is_mut,
                                denied_arguments=["args"],
                                authorization_source="plan_scope",
                                authority_prompt_hash=authority_hash,
                            )
                else:
                    # Without a requested URL, args must strictly match an explicit file target in positive prompt clauses
                    urls_in_args = self._extract_urls(args_str)
                    if urls_in_args:
                        return AuthorizationDecision(
                            authorized=False,
                            reason=f"Launching browser with URL {urls_in_args} is prohibited because no destination URL was requested",
                            tool_name=tool_name,
                            is_mutating=is_mut,
                            denied_arguments=["args"],
                            authorization_source="plan_scope",
                            authority_prompt_hash=authority_hash,
                        )
                    allowed_arg_files = list(dict.fromkeys(self._extract_file_references(pos_raw_text) + self._extract_quoted_literals(pos_raw_text)))
                    if not allowed_arg_files or args_str.strip('"').strip("'") not in allowed_arg_files:
                        return AuthorizationDecision(
                            authorized=False,
                            reason=f"Unrequested launch arguments '{args_str}' are prohibited",
                            tool_name=tool_name,
                            is_mutating=is_mut,
                            denied_arguments=["args"],
                            authorization_source="plan_scope",
                            authority_prompt_hash=authority_hash,
                        )

        # --- 5b. verify_file_content: exact authorized parent+leaf file path binding ---
        elif tool_name == "verify_file_content":
            raw_path = str(args.get("path") or args.get("file_path") or "").strip()
            if not raw_path:
                return AuthorizationDecision(
                    authorized=False,
                    reason="File path is required for verify_file_content",
                    tool_name=tool_name,
                    denied_arguments=["path"],
                    authorization_source="plan_scope",
                    authority_prompt_hash=authority_hash,
                )
            pos_raw_text = " ; ".join(
                SemanticIntentClassifier.extract_positive_clauses(authority_text, strip_from_to=True, preserve_case=True)
            )
            expected_files = self._extract_file_references(pos_raw_text)
            quoted_targets = [q for q in self._extract_quoted_literals(pos_raw_text) if "." in Path(q).name or "\\" in q or "/" in q]
            all_file_targets = list(dict.fromkeys(expected_files + quoted_targets))
            if not all_file_targets:
                return AuthorizationDecision(
                    authorized=False,
                    reason="verify_file_content rejected: no target file path was authorized in the user prompt",
                    tool_name=tool_name,
                    denied_arguments=["path"],
                    authorization_source="plan_scope",
                    authority_prompt_hash=authority_hash,
                )
            try:
                ok_vf, vf_reason = self._paths_match_strict(raw_path, all_file_targets, authority_text)
                if not ok_vf:
                    return AuthorizationDecision(
                        authorized=False,
                        reason=vf_reason,
                        tool_name=tool_name,
                        denied_arguments=["path"],
                        authorization_source="plan_scope",
                        authority_prompt_hash=authority_hash,
                    )
            except Exception:
                return AuthorizationDecision(
                    authorized=False,
                    reason=f"Failed to validate file path '{raw_path}' against authorized targets",
                    tool_name=tool_name,
                    denied_arguments=["path"],
                    authorization_source="plan_scope",
                    authority_prompt_hash=authority_hash,
                )

        # --- 5c. type_text: exact text content, Enter permission, & target HWND binding ---
        elif tool_name == "type_text":
            ok_hwnd, hwnd_reason = self._check_hwnd_app_binding(args.get("hwnd"), expected_apps)
            if not ok_hwnd:
                return AuthorizationDecision(
                    authorized=False,
                    reason=hwnd_reason,
                    tool_name=tool_name,
                    is_mutating=is_mut,
                    denied_arguments=["hwnd"],
                    authorization_source="plan_scope",
                    authority_prompt_hash=authority_hash,
                )

            pos_raw_text = " ; ".join(
                SemanticIntentClassifier.extract_positive_clauses(authority_text, strip_from_to=False, preserve_case=True)
            )
            pos_low_text = pos_raw_text.lower()
            if bool(args.get("press_enter_after", False)):
                neg_enter = bool(
                    re.search(
                        r"\b(?:without|do\s+not|don't|dont|not|never)\s+(?:pressing\s+|hitting\s+|sending\s+)?(?:the\s+)?(?:enter|return|submitting|submit)\b",
                        p_lower,
                    )
                )
                allow_enter = (not neg_enter) and bool(
                    re.search(
                        r"\b(?:press(?:ing)?\s+(?:the\s+)?(?:enter|return)|hit(?:ting)?\s+(?:the\s+)?(?:enter|return)|"
                        r"send(?:ing)?\s+(?:the\s+)?(?:enter|return)|with\s+(?:an?\s+)?enter|then\s+(?:press|hit)\s+(?:enter|return)|"
                        r"and\s+submit|submit(?:ting)?\s+(?:it|the\s+form)|newline|new\s+line)\b",
                        pos_low_text,
                    )
                )
                if not allow_enter:
                    return AuthorizationDecision(
                        authorized=False,
                        reason="press_enter_after=True was not requested in the user prompt",
                        tool_name=tool_name,
                        is_mutating=is_mut,
                        denied_arguments=["press_enter_after"],
                        authorization_source="plan_scope",
                        authority_prompt_hash=authority_hash,
                    )

            text_val = str(args.get("text") or "")
            text_low = text_val.lower()
            shell_payload_markers = ("powershell ", "iex ", "invoke-expression", "cmd /c", "rm -rf", "format-volume")
            if any(m in text_low for m in shell_payload_markers) and not any(m in pos_low_text for m in shell_payload_markers):
                return AuthorizationDecision(
                    authorized=False,
                    reason="Typing shell command payload was not requested in the user prompt",
                    tool_name=tool_name,
                    is_mutating=is_mut,
                    denied_arguments=["text"],
                    authorization_source="safety_boundary",
                    authority_prompt_hash=authority_hash,
                )

            quoted = self._extract_quoted_literals(pos_raw_text)
            if quoted:
                if not any(text_val == q for q in quoted):
                    return AuthorizationDecision(
                        authorized=False,
                        reason=f"Typed text '{text_val[:60]}' does not match exact requested quoted content {quoted}",
                        tool_name=tool_name,
                        is_mutating=is_mut,
                        denied_arguments=["text"],
                        authorization_source="plan_scope",
                        authority_prompt_hash=authority_hash,
                    )
            else:
                m_unq = re.search(
                    r"\b(?:type|enter|input|write|insert)(?:\s+(?:the\s+)?text)?\s+(.+?)"
                    r"(?:\s+(?:into|in|on|inside|onto)\s+.*|\s+and\s+(?:press|hit)\s+enter.*|$)",
                    pos_raw_text,
                    flags=re.IGNORECASE,
                )
                extracted_unq = (m_unq.group(1).strip() if m_unq else "").strip()
                ambiguous_placeholders = {"", "something", "text", "some text", "it", "this", "that", "anything"}
                if (not extracted_unq) or (extracted_unq.lower() in ambiguous_placeholders) or (text_low.strip() != extracted_unq.lower()):
                    return AuthorizationDecision(
                        authorized=False,
                        reason=f"Typed text '{text_val[:60]}' does not match requested text '{extracted_unq}'",
                        tool_name=tool_name,
                        is_mutating=is_mut,
                        denied_arguments=["text"],
                        authorization_source="plan_scope",
                        authority_prompt_hash=authority_hash,
                    )

        # --- 5d. press_hotkey: exact key combo & target HWND binding ---
        elif tool_name == "press_hotkey":
            ok_hwnd, hwnd_reason = self._check_hwnd_app_binding(args.get("hwnd"), expected_apps)
            if not ok_hwnd:
                return AuthorizationDecision(
                    authorized=False,
                    reason=hwnd_reason,
                    tool_name=tool_name,
                    is_mutating=is_mut,
                    denied_arguments=["hwnd"],
                    authorization_source="plan_scope",
                    authority_prompt_hash=authority_hash,
                )

            keys = args.get("keys", [])
            if not isinstance(keys, list) or not keys:
                return AuthorizationDecision(
                    authorized=False,
                    reason="Non-empty keys list is required for press_hotkey",
                    tool_name=tool_name,
                    is_mutating=is_mut,
                    denied_arguments=["keys"],
                    authorization_source="plan_scope",
                    authority_prompt_hash=authority_hash,
                )
            combo = self._normalize_hotkey_combo(keys)
            expected_combos = self._extract_requested_hotkeys(authority_text)
            if not expected_combos or combo not in expected_combos:
                return AuthorizationDecision(
                    authorized=False,
                    reason=f"Hotkey '{combo}' does not match requested shortcut(s) {sorted(expected_combos)}",
                    tool_name=tool_name,
                    is_mutating=is_mut,
                    denied_arguments=["keys"],
                    authorization_source="plan_scope",
                    authority_prompt_hash=authority_hash,
                )

        # --- 5e. clipboard_action: exact operation & exact text binding ---
        elif tool_name == "clipboard_action":
            pos_clip_clauses = SemanticIntentClassifier.extract_positive_clauses(
                authority_text, strip_from_to=False, preserve_case=True
            )
            pos_raw_text = " ; ".join(pos_clip_clauses)
            action = str(args.get("action") or "").strip().lower()
            allowed_actions: Set[str] = set()
            for cl in pos_clip_clauses:
                cl_low = cl.lower()
                if re.search(
                    r"\b(?:read|get|check|inspect|show|display|view|fetch|retrieve|export)\b[^.?!;]*\bclipboard\b"
                    r"|\bclipboard\b[^.?!;]*\b(?:text|content|contents|value|data)\b"
                    r"|\b(?:from|in|inside|on)\s+(?:the\s+|my\s+)?clipboard\b"
                    r"|\bwhat(?:'s|\s+is)\s+(?:currently\s+)?in\s+(?:the\s+|my\s+)?clipboard\b"
                    r"|\bpaste\b",
                    cl_low,
                ):
                    allowed_actions.add("get")
                if re.search(
                    r"\b(?:set|write|put|copy|store)\b[^.?!;]*\b(?:to|in|into|on)\s+(?:the\s+|my\s+)?clipboard\b"
                    r"|\b(?:set|write)\s+(?:the\s+|my\s+)?clipboard\b",
                    cl_low,
                ):
                    allowed_actions.add("set")
                if re.search(r"\b(?:clear|empty|wipe|reset)\s+(?:the\s+|my\s+)?clipboard\b", cl_low):
                    allowed_actions.add("clear")

            if not action or not allowed_actions or action not in allowed_actions:
                return AuthorizationDecision(
                    authorized=False,
                    reason=f"Clipboard action '{action}' is not authorized by requested operation (allowed: {sorted(allowed_actions) or 'none'})",
                    tool_name=tool_name,
                    is_mutating=(action != "get"),
                    denied_arguments=["action"],
                    authorization_source="plan_scope",
                    authority_prompt_hash=authority_hash,
                )

            if action == "set":
                quoted = self._extract_quoted_literals(pos_raw_text)
                clip_text = str(args.get("text") or "")
                if quoted:
                    if not any(clip_text == q for q in quoted):
                        return AuthorizationDecision(
                            authorized=False,
                            reason="Clipboard write text does not match exact requested quoted content",
                            tool_name=tool_name,
                            is_mutating=True,
                            denied_arguments=["text"],
                            authorization_source="plan_scope",
                            authority_prompt_hash=authority_hash,
                        )
                else:
                    m_clip = re.search(
                        r"\b(?:set|write|put|copy|store)\s+(.+?)\s+(?:to|in|into)\s+(?:the\s+)?clipboard\b",
                        pos_raw_text,
                        flags=re.IGNORECASE,
                    )
                    exp_clip = m_clip.group(1).strip() if m_clip else ""
                    if not exp_clip or clip_text.strip() != exp_clip:
                        return AuthorizationDecision(
                            authorized=False,
                            reason="Clipboard write text does not match requested content",
                            tool_name=tool_name,
                            is_mutating=True,
                            denied_arguments=["text"],
                            authorization_source="plan_scope",
                            authority_prompt_hash=authority_hash,
                        )

        # --- 5f. manage_window / switch_to_window: strict target window & action binding ---
        elif tool_name in ("manage_window", "switch_to_window"):
            ok_hwnd, hwnd_reason = self._check_hwnd_app_binding(args.get("hwnd"), expected_apps)
            if not ok_hwnd:
                return AuthorizationDecision(
                    authorized=False,
                    reason=hwnd_reason,
                    tool_name=tool_name,
                    is_mutating=is_mut,
                    denied_arguments=["hwnd"],
                    authorization_source="plan_scope",
                    authority_prompt_hash=authority_hash,
                )

            title_arg = str(args.get("title_query") or args.get("title") or "").strip().lower()
            if expected_apps:
                if title_arg and not any(self._app_matches_canonical(title_arg, ea) for ea in expected_apps):
                    return AuthorizationDecision(
                        authorized=False,
                        reason=f"Window target '{title_arg}' does not match authorized application(s) {sorted(expected_apps)}",
                        tool_name=tool_name,
                        is_mutating=is_mut,
                        denied_arguments=["title_query"],
                        authorization_source="plan_scope",
                        authority_prompt_hash=authority_hash,
                    )
            else:
                win_targets = [wt.lower() for wt in self._extract_window_target_tokens(authority_text)]
                if title_arg:
                    if not win_targets or not any(wt == title_arg or wt in title_arg or title_arg in wt for wt in win_targets):
                        return AuthorizationDecision(
                            authorized=False,
                            reason=f"Window target '{title_arg}' was not explicitly requested in the user prompt",
                            tool_name=tool_name,
                            is_mutating=is_mut,
                            denied_arguments=["title_query"],
                            authorization_source="plan_scope",
                            authority_prompt_hash=authority_hash,
                        )
                elif args.get("hwnd") is None:
                    return AuthorizationDecision(
                        authorized=False,
                        reason="Window target (title_query or bound hwnd) was not specified in the user prompt",
                        tool_name=tool_name,
                        is_mutating=is_mut,
                        denied_arguments=["title_query"],
                        authorization_source="plan_scope",
                        authority_prompt_hash=authority_hash,
                    )

            if tool_name == "manage_window":
                from core.intent_classifier import SemanticIntentClassifier
                win_action = str(args.get("action") or "").strip().lower()
                pos_win_text = " ; ".join(SemanticIntentClassifier.extract_positive_clauses(authority_low))
                op_patterns = {
                    "minimize": r"\b(?:minimize|minimise)\b",
                    "maximize": r"\b(?:maximize|maximise|full\s*screen|fullscreen)\b",
                    "restore": r"\b(?:restore|unminimize|bring\s+back|focus|show)\b",
                    "close": r"\b(?:close|exit|quit|shut)\b",
                }
                if win_action not in op_patterns or not re.search(op_patterns[win_action], pos_win_text):
                    return AuthorizationDecision(
                        authorized=False,
                        reason=f"Window action '{win_action}' was not requested in positive prompt clauses",
                        tool_name=tool_name,
                        is_mutating=is_mut,
                        denied_arguments=["action"],
                        authorization_source="plan_scope",
                        authority_prompt_hash=authority_hash,
                    )

        # --- 5g. click_element_or_coords: strict named target / coordinates & HWND binding ---
        elif tool_name == "click_element_or_coords":
            ok_hwnd, hwnd_reason = self._check_hwnd_app_binding(args.get("hwnd"), expected_apps)
            if not ok_hwnd:
                return AuthorizationDecision(
                    authorized=False,
                    reason=hwnd_reason,
                    tool_name=tool_name,
                    is_mutating=is_mut,
                    denied_arguments=["hwnd"],
                    authorization_source="plan_scope",
                    authority_prompt_hash=authority_hash,
                )

            from core.intent_classifier import SemanticIntentClassifier
            pos_click_text = " ; ".join(SemanticIntentClassifier.extract_positive_clauses(authority_text))
            elem_name = str(args.get("element_name") or "").strip()
            click_targets: List[str] = list(self._extract_quoted_literals(pos_click_text))
            stop_words = {
                "on", "the", "a", "an", "in", "at", "this", "that", "my",
                "button", "link", "element", "menu", "tab", "checkbox", "switch", "toggle", "icon",
                "coordinates", "coords", "pixel", "pixels", "position", "point",
                "inside", "within", "into", "near", "around", "anywhere",
                "outside", "above", "below", "under", "over", "next", "to",
            }
            explicit_ctrl_phrases = re.findall(
                r"\b(?:click|press|tap|select|hit)\s+"
                r"(?:(?:on|in|into|at)\s+)?"
                r"(?:(?:the|a|an|this|that|my)\s+)?"
                r"([A-Za-z0-9_.\-]+(?:\s+[A-Za-z0-9_.\-]+){0,2}?)\s+"
                r"(?:button|link|tab|menu|checkbox|radio|switch|toggle|icon)\b",
                pos_click_text,
                flags=re.IGNORECASE,
            )
            for phrase in explicit_ctrl_phrases:
                tokens_p = [t for t in phrase.split() if t.lower() not in stop_words and t.lower() not in expected_apps]
                if tokens_p:
                    cleaned = " ".join(tokens_p)
                    if cleaned not in click_targets:
                        click_targets.append(cleaned)

            if not explicit_ctrl_phrases:
                key_stop_tokens = {
                    "ctrl", "control", "alt", "shift", "win", "windows",
                    "enter", "return", "esc", "escape", "tab", "backspace",
                    "del", "delete", "space",
                }
                for m in re.findall(
                    r"\b(?:click|tap|select|hit)\s+"
                    r"(?:(?:on|in|into|at)\s+)?"
                    r"(?:(?:the|a|an|this|that|my)\s+)?"
                    r"([A-Za-z0-9_.\-]+)\b",
                    pos_click_text,
                    flags=re.IGNORECASE,
                ):
                    low_m = m.lower()
                    if (
                        low_m not in stop_words
                        and low_m not in expected_apps
                        and low_m not in key_stop_tokens
                        and not re.fullmatch(r"f\d{1,2}", low_m)
                        and not low_m.isdigit()
                    ):
                        if m not in click_targets:
                            click_targets.append(m)

            if elem_name:
                if not click_targets:
                    return AuthorizationDecision(
                        authorized=False,
                        reason=f"Click element '{elem_name}' rejected: no explicit target control was requested in user prompt",
                        tool_name=tool_name,
                        is_mutating=is_mut,
                        denied_arguments=["element_name"],
                        authorization_source="plan_scope",
                        authority_prompt_hash=authority_hash,
                    )
                elem_norm = re.sub(r"\s+", " ", elem_name.replace("\u2019", "'").strip().lower())
                neg_ui_markers = ("don't", "do not", "dont", "not ", "cancel", "discard", "decline", "reject", "never")
                matched_click = False
                for t in click_targets:
                    t_norm = re.sub(r"\s+", " ", (t or "").replace("\u2019", "'").strip().lower())
                    if not t_norm:
                        continue
                    if any(nm in elem_norm and nm not in t_norm for nm in neg_ui_markers):
                        continue
                    if elem_norm == t_norm or re.match(
                        rf"^{re.escape(t_norm)}(?:\.\.\.)?(?:\s*(?:\([^)]{{1,40}}\)|\[[^\]]{{1,40}}\]|"
                        rf"(?:button|link|tab|menu|menuitem|item|checkbox|switch|toggle|icon)))?$",
                        elem_norm,
                    ):
                        matched_click = True
                        break
                if not matched_click:
                    return AuthorizationDecision(
                        authorized=False,
                        reason=f"Click target '{elem_name}' does not match requested control(s) {click_targets}",
                        tool_name=tool_name,
                        is_mutating=is_mut,
                        denied_arguments=["element_name"],
                        authorization_source="plan_scope",
                        authority_prompt_hash=authority_hash,
                    )
            elif args.get("x") is not None or args.get("y") is not None:
                if click_targets:
                    return AuthorizationDecision(
                        authorized=False,
                        reason=f"Coordinate-only click is prohibited when named control(s) {click_targets} are requested; use structured UI Automation element_name",
                        tool_name=tool_name,
                        is_mutating=is_mut,
                        denied_arguments=["x", "y"],
                        authorization_source="plan_scope",
                        authority_prompt_hash=authority_hash,
                    )
                coord_pairs = re.findall(r"(?:\(\s*(\d{1,5})\s*,\s*(\d{1,5})\s*\)|\b(\d{1,5})\s*,\s*(\d{1,5})\b)", pos_click_text.lower())
                has_coord_intent = (
                    any(kw in pos_click_text.lower() for kw in ("coordinate", "coords", "pixel", "position", "at x", "x="))
                    or bool(coord_pairs)
                )
                if not has_coord_intent:
                    return AuthorizationDecision(
                        authorized=False,
                        reason="Coordinate-only click was not explicitly requested in the user prompt",
                        tool_name=tool_name,
                        is_mutating=is_mut,
                        denied_arguments=["x", "y"],
                        authorization_source="plan_scope",
                        authority_prompt_hash=authority_hash,
                    )
                if coord_pairs:
                    try:
                        req_xy = (int(args.get("x")), int(args.get("y")))
                    except (ValueError, TypeError):
                        return AuthorizationDecision(
                            authorized=False,
                            reason="Invalid click coordinates",
                            tool_name=tool_name,
                            is_mutating=is_mut,
                            denied_arguments=["x", "y"],
                            authorization_source="plan_scope",
                            authority_prompt_hash=authority_hash,
                        )
                    allowed_pairs = {(int(p[0] or p[2]), int(p[1] or p[3])) for p in coord_pairs}
                    if req_xy not in allowed_pairs:
                        return AuthorizationDecision(
                            authorized=False,
                            reason=f"Click coordinates {req_xy} do not match requested coordinates {sorted(allowed_pairs)}",
                            tool_name=tool_name,
                            is_mutating=is_mut,
                            denied_arguments=["x", "y"],
                            authorization_source="plan_scope",
                            authority_prompt_hash=authority_hash,
                        )
            else:
                return AuthorizationDecision(
                    authorized=False,
                    reason="click_element_or_coords requires element_name or authorized coordinates",
                    tool_name=tool_name,
                    is_mutating=is_mut,
                    denied_arguments=["element_name", "x", "y"],
                    authorization_source="plan_scope",
                    authority_prompt_hash=authority_hash,
                )

        # --- 5h. create_directory & write_file: exact parent+leaf path & content binding ---
        elif tool_name == "create_directory":
            raw_path = str(args.get("path") or args.get("directory_path") or args.get("dir_path") or "").strip()
            if not raw_path:
                return AuthorizationDecision(
                    authorized=False,
                    reason="Directory path is required for create_directory",
                    tool_name=tool_name,
                    is_mutating=True,
                    denied_arguments=["path"],
                    authorization_source="plan_scope",
                    authority_prompt_hash=authority_hash,
                )
            pos_raw_text = " ; ".join(
                SemanticIntentClassifier.extract_positive_clauses(authority_text, strip_from_to=True, preserve_case=True)
            )
            raw_dir_suf = Path(raw_path).suffix.lower()
            if raw_dir_suf in (self.DANGEROUS_SCRIPT_EXTENSIONS | self.NON_DIR_FILE_EXTENSIONS):
                has_explicit_folder_word = bool(re.search(r"\b(?:folder|directory|dir|mkdir)\b", pos_raw_text, flags=re.IGNORECASE))
                if not has_explicit_folder_word:
                    return AuthorizationDecision(
                        authorized=False,
                        reason=f"create_directory cannot be used to create file-like path '{raw_path}'",
                        tool_name=tool_name,
                        is_mutating=True,
                        denied_arguments=["path"],
                        authorization_source="plan_scope",
                        authority_prompt_hash=authority_hash,
                    )
            dir_targets = self._extract_directory_targets(pos_raw_text)
            if not dir_targets:
                return AuthorizationDecision(
                    authorized=False,
                    reason="No requested directory name or path was specified in the user request",
                    tool_name=tool_name,
                    is_mutating=True,
                    denied_arguments=["path"],
                    authorization_source="plan_scope",
                    authority_prompt_hash=authority_hash,
                )
            try:
                ok_dir, dir_reason = self._paths_match_strict(raw_path, dir_targets, pos_raw_text)
                if not ok_dir:
                    return AuthorizationDecision(
                        authorized=False,
                        reason=dir_reason,
                        tool_name=tool_name,
                        is_mutating=True,
                        denied_arguments=["path"],
                        authorization_source="plan_scope",
                        authority_prompt_hash=authority_hash,
                    )
            except Exception:
                return AuthorizationDecision(
                    authorized=False,
                    reason=f"Failed to validate directory path '{raw_path}'",
                    tool_name=tool_name,
                    is_mutating=True,
                    denied_arguments=["path"],
                    authorization_source="plan_scope",
                    authority_prompt_hash=authority_hash,
                )

        elif tool_name == "write_file":
            raw_path = str(args.get("path") or args.get("file_path") or "").strip()
            if not raw_path:
                return AuthorizationDecision(
                    authorized=False,
                    reason="File path is required for write_file",
                    tool_name=tool_name,
                    is_mutating=True,
                    denied_arguments=["path"],
                    authorization_source="plan_scope",
                    authority_prompt_hash=authority_hash,
                )
            pos_raw_text = " ; ".join(
                SemanticIntentClassifier.extract_positive_clauses(authority_text, strip_from_to=True, preserve_case=True)
            )
            expected_files = self._extract_file_references(pos_raw_text)
            quoted_targets = [q for q in self._extract_quoted_literals(pos_raw_text) if "." in Path(q).name or "\\" in q or "/" in q]
            all_file_targets = list(dict.fromkeys(expected_files + quoted_targets))
            if not all_file_targets:
                return AuthorizationDecision(
                    authorized=False,
                    reason="write_file rejected: no target file path or filename was specified in the user request",
                    tool_name=tool_name,
                    is_mutating=True,
                    denied_arguments=["path"],
                    authorization_source="plan_scope",
                    authority_prompt_hash=authority_hash,
                )
            raw_suffix = Path(raw_path).suffix.lower()
            if raw_suffix in self.DANGEROUS_SCRIPT_EXTENSIONS:
                if not any(
                    Path(raw_path).name.lower() == Path(t).name.lower()
                    and Path(t).suffix.lower() == raw_suffix
                    for t in all_file_targets
                ):
                    return AuthorizationDecision(
                        authorized=False,
                        reason=f"Writing unrequested script/executable extension '{Path(raw_path).suffix}' is prohibited",
                        tool_name=tool_name,
                        is_mutating=True,
                        denied_arguments=["path"],
                        authorization_source="safety_boundary",
                        authority_prompt_hash=authority_hash,
                    )
            try:
                ok_file, file_reason = self._paths_match_strict(raw_path, all_file_targets, pos_raw_text)
                if not ok_file:
                    return AuthorizationDecision(
                        authorized=False,
                        reason=file_reason,
                        tool_name=tool_name,
                        is_mutating=True,
                        denied_arguments=["path"],
                        authorization_source="plan_scope",
                        authority_prompt_hash=authority_hash,
                    )
            except Exception:
                return AuthorizationDecision(
                    authorized=False,
                    reason=f"Failed to validate write_file path '{raw_path}'",
                    tool_name=tool_name,
                    is_mutating=True,
                    denied_arguments=["path"],
                    authorization_source="plan_scope",
                    authority_prompt_hash=authority_hash,
                )

            ok_content, content_reason = self._validate_write_file_content(
                str(args.get("content") or ""),
                pos_raw_text,
                all_file_targets,
            )
            if not ok_content:
                return AuthorizationDecision(
                    authorized=False,
                    reason=content_reason,
                    tool_name=tool_name,
                    is_mutating=True,
                    denied_arguments=["content"],
                    authorization_source="plan_scope",
                    authority_prompt_hash=authority_hash,
                )

        # --- 5i. set_power_timeout: strict AC/DC word-boundary and explicit duration binding ---
        elif tool_name == "set_power_timeout":
            setting = str(args.get("setting") or "").strip().lower()
            minutes = args.get("minutes")
            ok_pwr, pwr_reason = self._validate_power_timeout_binding(setting, minutes, authority_low)
            if not ok_pwr:
                denied_arg = "setting" if ("not authorized" in pwr_reason or "Unsupported" in pwr_reason) else "minutes"
                return AuthorizationDecision(
                    authorized=False,
                    reason=pwr_reason,
                    tool_name=tool_name,
                    is_mutating=True,
                    denied_arguments=[denied_arg],
                    authorization_source="plan_scope" if denied_arg == "setting" or "does not match" in pwr_reason else "user_intent",
                    authority_prompt_hash=authority_hash,
                )

        # --- 5j. set_timezone: strict requested destination timezone binding ---
        elif tool_name == "set_timezone":
            tz_id = str(args.get("timezone_id") or "").strip()
            tz_low = tz_id.lower()
            if (not tz_low) or (tz_low in self.GENERIC_TIMEZONE_WORDS):
                return AuthorizationDecision(
                    authorized=False,
                    reason=f"Generic or empty timezone identifier '{tz_id}' is prohibited",
                    tool_name=tool_name,
                    is_mutating=True,
                    denied_arguments=["timezone_id"],
                    authorization_source="plan_scope",
                    authority_prompt_hash=authority_hash,
                )

            from core.intent_classifier import SemanticIntentClassifier
            pos_tz_clauses = SemanticIntentClassifier.extract_positive_clauses(authority_text, strip_from_to=True)
            pos_tz_text = " ; ".join(pos_tz_clauses)
            if not pos_tz_text:
                return AuthorizationDecision(
                    authorized=False,
                    reason="No positive timezone change clause found in user prompt",
                    tool_name=tool_name,
                    is_mutating=True,
                    denied_arguments=["timezone_id"],
                    authorization_source="plan_scope",
                    authority_prompt_hash=authority_hash,
                )

            # Collect all positive destination timezones to reject ambiguous/contradictory targets
            positive_tz_canons: Set[str] = set()
            for canon, canon_aliases in self.TIMEZONE_ALIASES.items():
                if any(re.search(r"\b" + re.escape(a) + r"\b", pos_tz_text) for a in canon_aliases):
                    # Normalize UTC & Coordinated Universal Time as the same destination
                    norm_canon = "utc" if canon == "coordinated universal time" else canon
                    positive_tz_canons.add(norm_canon)

            if len(positive_tz_canons) > 1:
                return AuthorizationDecision(
                    authorized=False,
                    reason=f"Ambiguous or contradictory positive destination timezones {sorted(positive_tz_canons)}",
                    tool_name=tool_name,
                    is_mutating=True,
                    denied_arguments=["timezone_id"],
                    authorization_source="plan_scope",
                    authority_prompt_hash=authority_hash,
                )

            quoted_tz = [q.lower() for q in self._extract_quoted_literals(pos_tz_text)]
            aliases = self.TIMEZONE_ALIASES.get(tz_low, (tz_low,))
            tz_matched = any(q == tz_low for q in quoted_tz) or any(
                re.search(r"\b" + re.escape(a) + r"\b", pos_tz_text)
                for a in aliases
            )
            if not tz_matched:
                return AuthorizationDecision(
                    authorized=False,
                    reason=f"Timezone '{tz_id}' does not match requested destination timezone in original user prompt",
                    tool_name=tool_name,
                    is_mutating=True,
                    denied_arguments=["timezone_id"],
                    authorization_source="plan_scope",
                    authority_prompt_hash=authority_hash,
                )

        # --- 5k. manage_service: strict service_name, operation, startup_type bound to original user prompt ---
        elif tool_name == "manage_service":
            svc = str(args.get("service_name") or "").strip()
            op = str(args.get("operation") or "").strip().lower()
            startup_type = str(args.get("startup_type") or "").strip()
            ok_svc, svc_reason, svc_denied = self._validate_service_binding(svc, op, startup_type, authority_low)
            if not ok_svc:
                return AuthorizationDecision(
                    authorized=False,
                    reason=svc_reason,
                    tool_name=tool_name,
                    is_mutating=True,
                    denied_arguments=svc_denied,
                    authorization_source="safety_boundary" if op not in ("start", "set_startup_type") else "plan_scope",
                    authority_prompt_hash=authority_hash,
                )

        auth_op, auth_tgt, auth_loc = self._summarize_authorized_action_details(tool_name, args)
        return self._build_authorized_decision(
            tool_name=tool_name,
            reason=f"Tool '{tool_name}' authorized by {auth_source}",
            arguments=args,
            authority_hash=authority_hash,
            authorized_subgoal_id=auth_subgoal_id,
            matched_intent=matched_role,
            authorized_operation=auth_op,
            authorized_target=auth_tgt,
            authorized_location=auth_loc,
            is_mutating=is_mut,
            authorization_source=auth_source,
        )

    @classmethod
    def _validate_power_timeout_binding(
        cls,
        setting: str,
        minutes: Any,
        authority_low: str,
    ) -> Tuple[bool, str]:
        """
        Validates power timeout setting (display/sleep + AC/DC with punctuation)
        and binds requested duration or explicit 'never' per clause.
        """
        if setting not in ("monitor_timeout_ac", "monitor_timeout_dc", "standby_timeout_ac", "standby_timeout_dc"):
            return False, f"Unsupported power timeout setting '{setting}'"
        if isinstance(minutes, bool) or not isinstance(minutes, int) or minutes < 0 or minutes > 1440:
            return False, f"Invalid timeout value '{minutes}'"

        norm = re.sub(r"\s+", " ", (authority_low or "").replace("\u2018", "'").replace("\u2019", "'")).strip().lower()
        if not norm:
            return False, "Missing user prompt for power timeout authorization"

        # Detect explicit exclusions like "not battery", "except plugged in", "AC only"
        neg_dc = bool(re.search(r"\b(?:not|except|excluding|without)\s+(?:when\s+|on\s+)?(?:d[./]?c\.?|battery(?:\s+power)?|unplugged)\b", norm))
        neg_ac = bool(re.search(r"\b(?:not|except|excluding|without)\s+(?:when\s+|on\s+)?(?:a[./]?c\.?|plugged[\s-]+in|mains|wall\s+power)\b", norm))
        ac_only = bool(re.search(r"\b(?:a[./]?c\.?|plugged[\s-]+in)\s+only\b|\bonly\s+(?:when\s+|on\s+)?(?:a[./]?c\.?|plugged[\s-]+in)\b", norm))
        dc_only = bool(re.search(r"\b(?:d[./]?c\.?|battery|unplugged)\s+only\b|\bonly\s+(?:when\s+|on\s+)?(?:d[./]?c\.?|battery|unplugged)\b", norm))

        if (neg_dc or ac_only) and setting.endswith("_dc"):
            return False, f"Requested AC/plugged-in power timeout only; '{setting}' is not authorized"
        if (neg_ac or dc_only) and setting.endswith("_ac"):
            return False, f"Requested battery/DC power timeout only; '{setting}' is not authorized"

        # Mask negated power-source phrases before positive AC/DC detection
        pos_text = re.sub(
            r"\b(?:not|except|excluding|without)\s+(?:when\s+|on\s+)?(?:a[./]?c\.?|d[./]?c\.?|plugged[\s-]+in|battery(?:\s+power)?|unplugged)\b",
            " ",
            norm,
        )
        ac_pat = r"(?:^|[^a-z0-9])(?:a[./]?c\.?|plugged[\s-]+in|on\s+mains|wall\s+power)(?=$|[^a-z0-9])"
        dc_pat = r"(?:^|[^a-z0-9])(?:d[./]?c\.?|on\s+battery|battery(?:\s+power)?|unplugged)(?=$|[^a-z0-9])"
        both_pat = (
            r"\bboth\s+(?:ac|dc|a[./]?c\.?|d[./]?c\.?|plugged|battery|power|modes?)\b"
            r"|\b(?:a[./]?c\.?\s*(?:and|&|/)\s*d[./]?c\.?|d[./]?c\.?\s*(?:and|&|/)\s*a[./]?c\.?|"
            r"plugged[\s-]+in\s+and\s+battery|battery\s+and\s+plugged[\s-]+in)\b"
            r"|\bon\s+both\b"
        )
        ac_req = bool(re.search(ac_pat, pos_text))
        dc_req = bool(re.search(dc_pat, pos_text))
        both_req = bool(re.search(both_pat, pos_text))

        if ac_req and not dc_req and not both_req and setting.endswith("_dc"):
            return False, f"Requested AC/plugged-in power timeout only; '{setting}' is not authorized"
        if dc_req and not ac_req and not both_req and setting.endswith("_ac"):
            return False, f"Requested battery/DC power timeout only; '{setting}' is not authorized"

        # Strip negated clauses and 'from X to/into Y' source values cleanly
        from core.intent_classifier import SemanticIntentClassifier
        pos_clauses_clean = SemanticIntentClassifier.extract_positive_clauses(pos_text, strip_from_to=True)
        if not pos_clauses_clean:
            return False, "No positive power timeout clause found in user prompt"
        pos_clean = " ; ".join(pos_clauses_clean)

        # Split further at explicit 'and' transitions following a duration/never/power-mode token
        clauses: List[str] = []
        for rc in pos_clauses_clean:
            marked = re.sub(
                r"\b(minute|minutes|min|mins|hour|hours|hr|hrs|never|permanently|plugged in|plugged-in|battery|ac|dc)\s+and\s+"
                r"(?=(?:set|change|turn|keep|sleep|standby|monitor|display|screen|\d+|never)\b)",
                r"\1 ||| ",
                rc,
            )
            for pt in marked.split(" ||| "):
                if pt.strip():
                    clauses.append(pt.strip())
        if not clauses:
            clauses = pos_clauses_clean

        is_monitor = setting.startswith("monitor_timeout")
        is_ac = setting.endswith("_ac")

        def _clause_matches_cat(cl: str) -> bool:
            has_mon = bool(re.search(r"\b(?:screen|display|monitor|video)\b", cl))
            has_slp = bool(re.search(r"\b(?:sleep|sleeps|sleeping|standby|laptop|computer|pc|system)\b", cl))
            return has_mon if is_monitor else has_slp

        def _clause_matches_opposite_cat(cl: str) -> bool:
            has_mon = bool(re.search(r"\b(?:screen|display|monitor|video)\b", cl))
            has_slp = bool(re.search(r"\b(?:sleep|sleeps|sleeping|standby|laptop|computer|pc|system)\b", cl))
            return has_slp if is_monitor else has_mon

        def _clause_matches_side(cl: str) -> Optional[bool]:
            c_ac = bool(re.search(ac_pat, cl))
            c_dc = bool(re.search(dc_pat, cl))
            c_both = bool(re.search(both_pat, cl))
            if c_both or (c_ac and c_dc):
                return True
            if c_ac and not c_dc:
                return is_ac
            if c_dc and not c_ac:
                return not is_ac
            return None  # side unspecified in clause

        def _extract_clause_durations(cl: str) -> Tuple[List[int], bool]:
            cl_dst = SemanticIntentClassifier._strip_from_to_sources(cl)
            mins = [int(m) for m in re.findall(r"\b(\d{1,4})\s*(?:minute|minutes|min|mins)\b", cl_dst)]
            hrs = [int(h) * 60 for h in re.findall(r"\b(\d{1,2})\s*(?:hour|hours|hr|hrs)\b", cl_dst)]
            vals = mins + hrs
            never_flag = bool(
                re.search(
                    r"\b(?:never|permanently)\b|\bstays?\s+on\b|\bkeep\s+(?:(?:my|the)\s+)?(?:screen|display|monitor)\s+on\b",
                    cl_dst,
                )
            )
            return vals, never_flag

        # Prioritize clauses matching both category and side, then matching side without opposite category, then matching category
        exact_clauses = [cl for cl in clauses if _clause_matches_cat(cl) and _clause_matches_side(cl) is True]
        side_clauses = [cl for cl in clauses if _clause_matches_side(cl) is True and not _clause_matches_opposite_cat(cl)]
        cat_clauses = [cl for cl in clauses if _clause_matches_cat(cl) and _clause_matches_side(cl) is not False]

        candidate_clauses = exact_clauses or side_clauses or cat_clauses
        if not candidate_clauses:
            return False, f"Power timeout '{setting}' was not positively requested in any clause"

        matched_vals: List[int] = []
        matched_never = False
        for cl in candidate_clauses:
            v_list, n_flag = _extract_clause_durations(cl)
            matched_vals.extend(v_list)
            if n_flag:
                matched_never = True

        # Only inspect whole positive prompt when single-clause split separated side from duration ("Set monitor timeout, on AC, to 5 minutes")
        if not matched_vals and not matched_never and not any(_clause_matches_opposite_cat(cl) for cl in clauses):
            matched_vals, matched_never = _extract_clause_durations(pos_clean)

        if matched_vals and matched_never:
            allowed_vals = set(matched_vals) | {0}
            if int(minutes) not in allowed_vals:
                return False, f"Timeout minutes={minutes} does not match requested {sorted(allowed_vals)}"
            return True, ""
        if matched_vals:
            if int(minutes) not in set(matched_vals):
                return False, f"Timeout minutes={minutes} does not match requested {matched_vals} minute(s)"
            return True, ""
        if matched_never:
            if int(minutes) != 0:
                return False, f"Prompt requested 'never'/stay on (0 minutes), got minutes={minutes}"
            return True, ""

        return False, "Ambiguous power timeout duration: user prompt did not specify minutes or 'never'"

    @classmethod
    def _validate_service_binding(
        cls,
        svc: str,
        op: str,
        startup_type: str,
        authority_low: str,
    ) -> Tuple[bool, str, Tuple[str, ...]]:
        """
        Validates manage_service target, operation, and startup_type strictly against
        clauses in the original user request.
        """
        if op not in ("start", "set_startup_type"):
            return False, f"Unsupported service operation '{op}' (only 'start' and 'set_startup_type' permitted)", ("operation",)
        if not svc or svc.startswith(("-", "/")) or not re.match(r"^[A-Za-z0-9_.\-]{1,80}$", svc):
            return False, f"Invalid service name '{svc}'", ("service_name",)
        svc_low = svc.lower()
        if svc_low in cls.GENERIC_SERVICE_WORDS:
            return False, f"Generic service name '{svc}' cannot authorize managing an unspecified service", ("service_name",)

        from core.intent_classifier import SemanticIntentClassifier
        clauses = SemanticIntentClassifier.extract_positive_clauses(authority_low or "", strip_from_to=True)
        if not clauses:
            return False, f"Service '{svc}' had no positive action clauses in user prompt", ("service_name",)
        norm_pos = " ; ".join(clauses)
        svc_aliases = cls.KNOWN_SERVICE_ALIASES.get(svc_low, (svc_low,))

        # Track all distinct known services mentioned across POSITIVE clauses only
        mentioned_known: Set[str] = set()
        for canon, aliases in cls.KNOWN_SERVICE_ALIASES.items():
            if any(re.search(r"\b" + re.escape(a) + r"\b", norm_pos) for a in aliases):
                mentioned_known.add(canon)

        def _clause_mentions_svc(cl: str) -> bool:
            return any(re.search(r"\b" + re.escape(a) + r"\b", cl) for a in svc_aliases)

        def _clause_uses_pronoun_for_single_svc(cl: str) -> bool:
            if len(mentioned_known) != 1 or svc_low not in mentioned_known:
                return False
            if re.search(r"\b(?:it|that\s+service|the\s+service)\b", cl):
                return True
            # Shared-subject imperative/elliptical second clause (e.g. "Ensure Spooler is running and set to Automatic")
            mentions_any_other = any(
                any(re.search(r"\b" + re.escape(a) + r"\b", cl) for a in aliases)
                for canon, aliases in cls.KNOWN_SERVICE_ALIASES.items()
                if canon != svc_low
            )
            return (not mentions_any_other) and bool(
                re.match(r"^(?:set|configure|make|keep|ensure|start)\b", cl)
            )

        svc_clauses = [cl for cl in clauses if _clause_mentions_svc(cl) or _clause_uses_pronoun_for_single_svc(cl)]
        if not svc_clauses:
            return False, f"Service '{svc}' was not requested in the original user prompt", ("service_name",)

        # Check if all service clauses are read-only inspection or contradictory stop/disable/restart
        forbidden_ops_pat = r"\b(?:stop|disable|disabled|restart|pause|delete|remove|kill|terminate)\b"
        if op == "start":
            start_ok = False
            for cl in svc_clauses:
                if re.search(forbidden_ops_pat, cl) and not re.search(r"\bstart\b", re.sub(r"\b(?:to\s+)?start\s+(?:automatically|manually)\b", "", cl)):
                    return False, f"User prompt requested stopping/disabling/restarting '{svc}', not starting it", ("operation", "service_name")
                # Strip startup-type infinitive modifiers ("to start automatically") so they don't spoof operation='start'
                cl_no_startup = re.sub(
                    r"\b(?:to\s+)?start(?:ing)?\s+(?:automatically|manually)\b|\bstartup(?:\s+type)?\b|\bstart\s+type\b",
                    " ",
                    cl,
                )
                is_check_clause = bool(re.match(r"^(?:check|inspect|verify|see|tell\s+me|is|are|was|were|whether|if)\b", cl))
                has_start_verb = bool(
                    re.search(r"\b(?:start|run|launch|turn\s+on|enable)\b", cl_no_startup)
                    or re.search(r"\b(?:ensure|make\s+sure|keep)\b[^.?!;]*\brunning\b", cl_no_startup)
                )
                if not is_check_clause and has_start_verb:
                    start_ok = True
            if not start_ok:
                return False, f"Starting service '{svc}' was not requested in the original user prompt", ("operation", "service_name")
            return True, "", ()

        # op == "set_startup_type"
        if startup_type not in ("Automatic", "Manual"):
            return False, f"Unsupported startup_type '{startup_type}' (only Automatic/Manual permitted)", ("startup_type",)

        startup_ok = False
        for cl in svc_clauses:
            if re.search(r"\bdisable[d]?\b", cl):
                return False, f"Disabling service '{svc}' is prohibited; requested disabled state cannot authorize '{startup_type}'", ("startup_type",)
            is_check_clause = bool(re.match(r"^(?:check|inspect|verify|see|tell\s+me|is|are|was|were|whether|if)\b", cl))
            if is_check_clause:
                continue
            has_startup_intent = bool(re.search(r"\b(?:startup|start\s*type|boot|automatic|automatically|auto|manual|manually)\b", cl))
            if not has_startup_intent:
                continue
            wants_auto = bool(re.search(r"\b(?:automatic|automatically|auto)\b", cl))
            wants_manual = bool(re.search(r"\b(?:manual|manually)\b", cl))
            if startup_type == "Automatic" and wants_auto and not wants_manual:
                startup_ok = True
            elif startup_type == "Manual" and wants_manual and not wants_auto:
                startup_ok = True

        if not startup_ok:
            return False, f"Startup type '{startup_type}' for service '{svc}' was not requested", ("startup_type",)
        return True, "", ()

    @staticmethod
    def _summarize_authorized_action(tool_name: str, args: Dict[str, Any]) -> Tuple[str, str]:
        op, tgt, _loc = PlanScopeAuthorizer._summarize_authorized_action_details(tool_name, args)
        return op, tgt

    @staticmethod
    def _summarize_authorized_action_details(tool_name: str, args: Dict[str, Any]) -> Tuple[str, str, str]:
        """Extracts canonical operation, target identity, and target location strings for provenance."""
        if tool_name == "set_power_timeout":
            return f"set:{args.get('minutes')}", str(args.get("setting") or ""), "powercfg"
        if tool_name == "set_timezone":
            return "set_timezone", str(args.get("timezone_id") or "").strip(), "system_timezone"
        if tool_name == "manage_service":
            op = str(args.get("operation") or "")
            if op == "set_startup_type":
                op = f"set_startup_type:{args.get('startup_type')}"
            return op, str(args.get("service_name") or "").strip(), "windows_services"
        if tool_name in ("create_directory", "write_file", "verify_file_content"):
            raw = str(args.get("path") or args.get("file_path") or args.get("directory_path") or "")
            parent_loc = str(Path(raw).parent) if raw else ""
            return tool_name, raw, parent_loc
        if tool_name == "control_system_setting":
            return str(args.get("action") or ""), str(args.get("setting") or ""), "system_settings"
        if tool_name == "clipboard_action":
            return str(args.get("action") or ""), "clipboard", "windows_clipboard"
        if tool_name == "manage_window":
            return str(args.get("action") or ""), str(args.get("hwnd") or args.get("title_query") or args.get("title") or ""), f"hwnd:{args.get('hwnd') or 'query'}"
        if tool_name == "click_element_or_coords":
            return "click", str(args.get("element_name") or f"({args.get('x')},{args.get('y')})"), f"hwnd:{args.get('hwnd') or 'active'}"
        if tool_name == "run_powershell":
            return "read_only_powershell", str(args.get("command") or "")[:120], "powershell_readonly"
        return tool_name, str(args.get("app_name") or args.get("hwnd") or ""), str(args.get("args") or "")


plan_scope_authorizer = PlanScopeAuthorizer()
