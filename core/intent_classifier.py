import re
from typing import Dict, Any, Tuple, List, Optional

class SemanticIntentClassifier:
    """
    Centralized Semantic Intent Authorization Boundary for Jerry 2.0.
    Inspects, classifies, and authorizes every tool call before execution.
    Guarantees that unrequested actions (Notepad launch, text typing, powercfg,
    file creation, or file deletion) cannot bypass intent enforcement.
    Separates power-management categories: Display timeout, Sleep timeout,
    Hibernation, Power schemes, and General system settings.
    """

    # General fallback power keywords
    POWER_KEYWORDS = {
        "power", "sleep", "timeout", "scheme", "plan", "battery",
        "balanced", "standby", "hibernate", "screen timer", "powercfg"
    }

    # Distinct categories for power management
    HIBERNATION_KEYWORDS = {
        "hibernate", "hibernation", "hybrid sleep", "hybrid-sleep"
    }

    POWER_SCHEME_KEYWORDS = {
        "power plan", "power scheme", "balanced", "power saver", "power saving",
        "high performance", "ultimate performance", "setactive", "plan", "scheme"
    }

    DISPLAY_NOUNS = {
        "screen", "display", "monitor", "screens", "displays", "monitors"
    }

    BRIGHTNESS_KEYWORDS = {
        "brightness", "screen brightness", "dim", "display brightness"
    }

    NOTEPAD_KEYWORDS = {
        "notepad", "wordpad", "open notepad", "launch notepad", "start notepad"
    }

    TYPING_KEYWORDS = {
        "type", "type text", "write into", "enter text", "input text", "fill",
        "fill into", "type into", "write in", "enter in", "insert text"
    }

    CLIPBOARD_KEYWORDS = {
        "clipboard", "copy", "paste", "cut", "clip", "clipboard text"
    }

    HOTKEY_KEYWORDS = {
        "hotkey", "shortcut", "keyboard shortcut", "keystroke", "key combination", "combo",
        "press enter", "hit enter", "press escape", "hit escape", "press esc",
        "press tab", "press backspace", "press delete", "press del",
        "ctrl+", "alt+", "shift+", "win+", "ctrl +", "alt +", "shift +", "win +",
    }

    FILESYSTEM_CREATE_KEYWORDS = {
        "create", "make", "write", "folder", "directory", "file", "save",
        "content", "desktop", "txt", "log", "document", "mkdir", "new"
    }

    FILESYSTEM_DELETE_KEYWORDS = {
        "delete", "remove", "erase", "trash", "clean", "rmdir", "clear"
    }

    PROCESS_KILL_KEYWORDS = {
        "kill", "close", "stop", "terminate", "quit", "exit", "end task"
    }

    SYSTEM_AUDIO_KEYWORDS = {
        "volume", "sound", "audio", "mute", "unmute"
    }

    SYSTEM_WIFI_KEYWORDS = {
        "wifi", "wi-fi", "network", "wireless", "internet"
    }

    SYSTEM_BLUETOOTH_KEYWORDS = {
        "bluetooth", "bt"
    }

    CLICK_ACTION_KEYWORDS = {
        "click", "tap", "toggle", "select", "choose", "hit", "check", "uncheck"
    }

    @classmethod
    def has_ui_click_intent(cls, prompt_lower: str) -> bool:
        """
        Determines whether positive text requests clicking/tapping a UI control rather than
        pressing a keyboard key/hotkey ('press Ctrl+S', 'press the Enter key').
        """
        p = cls._normalize_prompt(prompt_lower)
        if not p:
            return False
        if cls._prompt_matches(p, cls.CLICK_ACTION_KEYWORDS):
            return True
        return bool(
            re.search(
                r"\bpress\s+(?:on\s+)?(?:the\s+|my\s+|this\s+|that\s+)?"
                r"[a-z0-9_.\-]+(?:\s+[a-z0-9_.\-]+){0,2}\s+"
                r"(?:button|link|tab|menu|menuitem|checkbox|radio|switch|toggle|icon)\b",
                p,
            )
        )

    PROHIBITED_LAUNCH_EXECUTABLES = {
        "cmd", "cmd.exe", "powershell", "powershell.exe", "pwsh", "pwsh.exe",
        "mshta", "mshta.exe", "wscript", "wscript.exe", "cscript", "cscript.exe",
        "rundll32", "rundll32.exe", "regsvr32", "regsvr32.exe",
        "certutil", "certutil.exe", "bitsadmin", "bitsadmin.exe",
        "msiexec", "msiexec.exe", "schtasks", "schtasks.exe",
    }

    PS_CMDLET_PROMPT_TOPICS = {
        "get-process": ("process", "processes", "running", "app", "apps", "program", "programs", "task", "tasks", "pid", "cpu", "memory", "ram", "port", "listening"),
        "get-service": ("service", "services", "spooler", "wuauserv", "bits", "w32time", "windefend", "mpssvc", "daemon"),
        "get-nettcpconnection": ("port", "ports", "tcp", "connection", "connections", "listening", "network", "socket", "netstat"),
        "get-netadapter": ("network", "adapter", "adapters", "wifi", "wi-fi", "ethernet", "nic", "interface"),
        "get-date": ("date", "time", "today", "day", "clock", "now"),
        "get-timezone": ("timezone", "time zone", "tzutil", "time and date", "date and time", "local time", "computer time", "system time"),
        "get-uptime": ("uptime", "boot", "up time", "how long", "started", "restarted"),
        "get-computerinfo": ("computer", "system", "os", "windows", "hardware", "spec", "specs", "version", "info", "cpu", "ram", "memory", "host"),
        "write-output": ("output", "print", "echo", "powershell", "diagnostic", "script", "status", "system", "version"),
    }

    PROTECTED_UI_TARGETS = {
        "antigravity", "customizations", "cursor", "vscode", "visual studio code",
        "windowsterminal", "terminal", "powershell", "cmd"
    }

    @classmethod
    def _prompt_matches(cls, prompt_lower: str, keyword_set: set) -> bool:
        """Checks if any keyword or phrase in the set appears in the prompt."""
        for kw in keyword_set:
            if " " in kw:
                if kw in prompt_lower:
                    return True
            else:
                if re.search(r'\b' + re.escape(kw) + r'\b', prompt_lower):
                    return True
        return False

    @classmethod
    def is_display_timeout_intent(cls, prompt_lower: str) -> bool:
        """
        Determines whether the prompt explicitly requests display/screen timeout configuration.
        Handles natural language variations, phrasing differences, and common typos
        (e.g., 'timeputs', 'time out', 'screen timer', 'never turn off screen').
        """
        if not prompt_lower:
            return False

        p = prompt_lower.strip().lower()

        # 1. Explicit display-timeout phrasing
        explicit_phrases = [
            "screen timeout", "screen timeouts", "screen timeputs", "screen time-out",
            "monitor timeout", "monitor timeouts", "monitor timeputs", "monitor time-out",
            "display timeout", "display timeouts", "display timeputs", "display time-out",
            "turn screen off", "turn off screen", "turn the screen off",
            "turn display off", "turn off display", "turn the display off",
            "turn monitor off", "turn off monitor", "turn the monitor off",
            "screen turns off", "display turns off", "monitor turns off",
            "screen turn off", "display turn off", "monitor turn off",
            "never turn off screen", "never turn off the screen",
            "never turn off display", "never turn off the display",
            "never turn off monitor", "never turn off the monitor",
            "keep display on", "keep screen on", "keep monitor on",
            "keep my display on", "keep my screen on", "keep my monitor on",
            "keep the display on", "keep the screen on", "keep the monitor on",
            "display should stay on", "screen should stay on", "monitor should stay on",
            "display stay on", "screen stay on", "monitor stay on",
            "display stays on", "screen stays on", "monitor stays on",
            "never turn off the display", "never turn off the screen",
            "screen timer", "display timer", "monitor timer"
        ]
        if any(phrase in p for phrase in explicit_phrases):
            return True

        # 2. Check presence of display noun (screen, display, monitor)
        has_display_noun = any(re.search(r'\b' + re.escape(dn) + r'\b', p) for dn in cls.DISPLAY_NOUNS)

        if has_display_noun:
            # A. Timeout noun variations with typo tolerance (timeout, timeouts, timeput, timeputs, time out, timer)
            timeout_pattern = r'\b(?:time[op]uts?|time[\s-]?outs?|timers?|tiemouts?|timouts?)\b'
            if re.search(timeout_pattern, p):
                return True

            # B. State variations: "keep ... on", "stay on", "never turn off", "turn off", "turns off"
            display_state_patterns = [
                r'\bkeep\s+(?:(?:my|the)\s+)?(?:screen|display|monitor)\s+on(?:\s+permanently)?\b',
                r'\b(?:screen|display|monitor)\s+(?:should\s+)?stay\s+on\b',
                r'\bnever\s+turn\s+off\s+(?:(?:the|my)\s+)?(?:screen|display|monitor)\b',
                r'\bturn\s+(?:(?:the|my)\s+)?(?:screen|display|monitor)\s+off\b',
                r'\bturn\s+off\s+(?:(?:the|my)\s+)?(?:screen|display|monitor)\b',
                r'\b(?:screen|display|monitor)\s+turns?\s+off\b',
                r'\b(?:screen|display|monitor)\s+(?:to\s+)?never\s+sleep\b',
                r'\bleave\s+(?:(?:my|the)\s+)?(?:screen|display|monitor)\s+on\b'
            ]
            if any(re.search(pattern, p) for pattern in display_state_patterns):
                return True

        return False

    @classmethod
    def is_sleep_timeout_intent(cls, prompt_lower: str) -> bool:
        """
        Determines whether the prompt requests system standby / sleep timeout changes.
        Sleep intent is distinct from display timeout intent.
        """
        if not prompt_lower:
            return False

        p = prompt_lower.strip().lower()

        # Phrases specifically indicating sleep/standby
        sleep_phrases = [
            "standby timeout", "standby timeouts", "standby timeput", "standby timeputs",
            "sleep timeout", "sleep timeouts", "sleep timeput", "sleep timeputs",
            "standby timer", "sleep timer",
            "never let my laptop sleep", "never let my pc sleep", "never let my computer sleep",
            "laptop sleep", "computer sleep", "pc sleep", "system sleep",
            "never sleep", "never sleeps", "stop sleeping", "prevent sleep", "disable sleep",
            "don't sleep", "dont sleep", "never go to sleep", "not sleep"
        ]
        # Avoid matching display-only prompts like "screen never sleeps"
        display_only_context = cls.is_display_timeout_intent(p) and not any(
            w in p for w in ("computer", "laptop", "pc", "system", "standby", "hibernat", "sleep mode")
        )
        if not display_only_context and any(phrase in p for phrase in sleep_phrases):
            return True

        # Check regex for sleep/standby + timeout variants or "<device> never sleeps"
        if re.search(r'\b(?:standby|sleep)\s+(?:time[op]uts?|time[\s-]?outs?|timers?)\b', p):
            return True
        if re.search(r'\b(?:computer|laptop|pc|system)\b.*\b(?:never|not|don\'?t)\s+sleeps?\b', p):
            return True

        # Standby / sleep keywords present without being solely attached to "screen"
        if re.search(r'\bstandby\b', p):
            return True

        if re.search(r'\bsleep\b', p):
            # If prompt is solely about screen (e.g. "screen timer to never sleep"),
            # it indicates display timeout unless system/laptop sleep is also specified.
            if not cls.is_display_timeout_intent(p):
                return True
            # If both display and general sleep are present (e.g. "turn screen off and sleep to never")
            if any(term in p for term in ("laptop", "system", "pc", "computer", "standby")) or "and sleep" in p:
                return True

        return False

    @classmethod
    def is_hibernation_intent(cls, prompt_lower: str) -> bool:
        """Determines whether hibernation commands were requested."""
        if not prompt_lower:
            return False
        return cls._prompt_matches(prompt_lower, cls.HIBERNATION_KEYWORDS)

    @classmethod
    def is_power_scheme_intent(cls, prompt_lower: str) -> bool:
        """Determines whether power scheme / plan changes were requested."""
        if not prompt_lower:
            return False
        return cls._prompt_matches(prompt_lower, cls.POWER_SCHEME_KEYWORDS)

    @staticmethod
    def _has_disallowed_ps_chars(text: str) -> Optional[str]:
        """Rejects control characters (CR, LF, NUL, etc.) and Unicode curly/smart quotes U+2018-U+201F."""
        for ch in text or "":
            code = ord(ch)
            if code < 0x20 or code == 0x7F:
                return f"Control characters (0x{code:02x}, e.g. CR/LF/NUL) are prohibited in PowerShell commands"
            if 0x2018 <= code <= 0x201F:
                return f"Unicode curly/smart quotation marks (U+{code:04X}) are prohibited in PowerShell commands"
        return None

    @classmethod
    def split_powershell_commands(cls, command: str) -> List[str]:
        """Quote-aware splitter for PowerShell statement chains and pipelines."""
        cmd = command or ""
        parts: List[str] = []
        buf: List[str] = []
        quote: Optional[str] = None
        i = 0
        n = len(cmd)
        while i < n:
            ch = cmd[i]
            if quote:
                buf.append(ch)
                if ch == quote:
                    quote = None
                i += 1
                continue
            if ch in ("'", '"'):
                quote = ch
                buf.append(ch)
                i += 1
                continue
            if cmd[i:i + 2] in ("&&", "||"):
                seg = "".join(buf).strip()
                if seg:
                    parts.append(seg)
                buf = []
                i += 2
                continue
            if ch in (";", "\r", "\n", "|"):
                seg = "".join(buf).strip()
                if seg:
                    parts.append(seg)
                buf = []
                i += 1
                continue
            buf.append(ch)
            i += 1
        tail = "".join(buf).strip()
        if tail:
            parts.append(tail)
        return parts or [cmd.strip()]

    @classmethod
    def _has_empty_pipeline_or_chain_segment(cls, command: str) -> bool:
        """Detects trailing/leading/empty pipeline or statement-chain segments outside quotes."""
        cmd = command or ""
        quote: Optional[str] = None
        last_non_ws = ""
        seen_content = False
        i = 0
        n = len(cmd)
        while i < n:
            ch = cmd[i]
            if quote:
                if ch == quote:
                    quote = None
                i += 1
                continue
            if ch in ("'", '"'):
                quote = ch
                seen_content = True
                last_non_ws = ch
                i += 1
                continue
            if cmd[i:i + 2] in ("&&", "||"):
                if not seen_content:
                    return True
                seen_content = False
                last_non_ws = cmd[i:i + 2]
                i += 2
                continue
            if ch == "|":
                if not seen_content:
                    return True
                seen_content = False
                last_non_ws = "|"
                i += 1
                continue
            if not ch.isspace() and ch not in (";", "\r", "\n"):
                seen_content = True
                last_non_ws = ch
            i += 1
        if quote is not None:
            return True
        if last_non_ws in ("|", "&&", "||"):
            return True
        return False

    @classmethod
    def _tokenize_ps_subcommand(cls, subcmd: str) -> Tuple[bool, List[Tuple[str, bool]], str]:
        """
        Strict quote-aware tokenizer for a single PowerShell subcommand.
        Rejects control chars, curly quotes, doubled quotes, backticks, mixed quoting, and expansions.
        Returns (ok, [(token, was_quoted), ...], reason).
        """
        s = (subcmd or "").strip()
        if not s:
            return False, [], "Empty PowerShell subcommand"

        bad_char_err = cls._has_disallowed_ps_chars(s)
        if bad_char_err:
            return False, [], bad_char_err

        tokens: List[Tuple[str, bool]] = []
        i = 0
        n = len(s)
        while i < n:
            while i < n and s[i].isspace():
                i += 1
            if i >= n:
                break

            ch = s[i]
            if ch in ("'", '"'):
                q = ch
                i += 1
                start = i
                while i < n and s[i] != q:
                    if s[i] == "`":
                        return False, [], "Backtick escape characters in PowerShell commands are prohibited"
                    if q == '"' and s[i] == "$":
                        return False, [], "Variable or subexpression expansion inside double quotes is prohibited"
                    i += 1
                if i >= n:
                    return False, [], "Unclosed quote in PowerShell command"
                val = s[start:i]
                i += 1
                if i < n and not s[i].isspace():
                    return False, [], "Mixed or doubled quoted token syntax is not permitted"
                tokens.append((val, True))
            else:
                start = i
                while i < n and not s[i].isspace():
                    if s[i] in ("'", '"'):
                        return False, [], "Mixed quotes inside unquoted PowerShell token are prohibited"
                    if s[i] == "`":
                        return False, [], "Backtick obfuscation in PowerShell commands is prohibited"
                    i += 1
                val = s[start:i]
                if val == "--%":
                    return False, [], "PowerShell stop-parsing operator (--%) is prohibited"
                tokens.append((val, False))

        if not tokens:
            return False, [], "No PowerShell command token found"

        cmd_val, cmd_quoted = tokens[0]
        if cmd_quoted:
            return False, [], "Quoted PowerShell command names are prohibited"
        if cmd_val.startswith(("&", ".", "$", "(", "{", "@")):
            return False, [], f"Dynamic, call-operator, or dot-sourced command '{cmd_val}' is prohibited"

        return True, tokens, ""

    @classmethod
    def _authorize_where_object(cls, subcmd: str) -> Tuple[bool, str]:
        """Strictly validates Where-Object against safe single-comparison grammars only."""
        s = (subcmd or "").strip()
        bad_char_err = cls._has_disallowed_ps_chars(s)
        if bad_char_err:
            return False, bad_char_err
        # Reject doubled quote escaping inside Where-Object literals
        if "''" in s or '""' in s or "`" in s:
            return False, "Escaped or doubled quotes in Where-Object expressions are prohibited"
        # Grammar 1: Safe narrow scriptblock: Where-Object { $_.Prop -op literal }
        sb_pat = (
            r"^where-object\s+\{\s*\$_\.[A-Za-z_][A-Za-z0-9_]*\s+"
            r"-(?:eq|ne|gt|lt|ge|le|like|notlike|match|notmatch)\s+"
            r"(?:'[^']*'|\"[^\"$`]*\"|\d+|\$true|\$false)\s*\}$"
        )
        if re.match(sb_pat, s, flags=re.IGNORECASE):
            return True, ""

        # Grammar 2: Comparison statement without braces: Where-Object Prop -op literal
        stmt_pat = (
            r"^where-object\s+[A-Za-z_][A-Za-z0-9_]*\s+"
            r"-(?:eq|ne|gt|lt|ge|le|like|notlike|match|notmatch)\s+"
            r"(?:'[^']*'|\"[^\"$`]*\"|[A-Za-z0-9_.-]+|\$true|\$false)$"
        )
        if re.match(stmt_pat, s, flags=re.IGNORECASE):
            return True, ""

        return False, "Where-Object expression does not match the allowed safe comparison grammar"

    @classmethod
    def _check_powershell_structural_safety(cls, command: str) -> Tuple[bool, str]:
        """
        Conservative structural pre-check for PowerShell commands before splitting.
        Rejects control chars, curly quotes, obfuscation, encoded commands, dynamic
        invocation, variable-based invocation, nested subexpressions, redirections,
        and unparsed syntax.
        """
        cmd = command or ""
        if not cmd.strip():
            return False, "Empty PowerShell command"

        bad_char_err = cls._has_disallowed_ps_chars(cmd)
        if bad_char_err:
            return False, bad_char_err

        cmd_l = cmd.lower()

        if "`" in cmd:
            return False, "Backtick obfuscation in PowerShell commands is prohibited"

        if cls._has_empty_pipeline_or_chain_segment(cmd):
            return False, "Unclosed quotes or empty pipeline/statement segment in PowerShell command"

        if re.search(r"(?:^|\s)-(?:e|ec|en|enc|enco|encod|encode|encoded|encodedcommand)\b", cmd_l) or "frombase64string" in cmd_l:
            return False, "Encoded PowerShell commands (-EncodedCommand / FromBase64String) are prohibited"

        if re.search(r"(?<![-\w])(?:invoke-expression|iex|invoke-command|icm)\b", cmd_l) or "[scriptblock]::create" in cmd_l:
            return False, "Dynamic PowerShell invocation (Invoke-Expression / Invoke-Command) is prohibited"

        unquoted_chars: List[str] = []
        q_state: Optional[str] = None
        for ch in cmd_l:
            if q_state:
                if ch == q_state:
                    q_state = None
                    unquoted_chars.append(ch)
                continue
            if ch in ("'", '"'):
                q_state = ch
                unquoted_chars.append(ch)
                continue
            unquoted_chars.append(ch)
        unquoted_l = "".join(unquoted_chars)
        unquoted_no_and = unquoted_l.replace("&&", ";")

        if re.search(r"&", unquoted_no_and) or re.search(r"(?:^|[;\s|])\.(?:\s|['\"$]|$)", unquoted_l):
            return False, "PowerShell call (&) and dot-sourcing (.) operators are prohibited"

        return True, ""

    @classmethod
    def _validate_ps_flag_args(
        cls,
        arg_tokens: List[Tuple[str, bool]],
        allowed_flags: set,
        allow_positional: bool = True,
        max_positional: int = 2,
    ) -> Tuple[bool, str]:
        """Validates tokens for read-only cmdlets against strict flag allowlists and safe characters."""
        pos_count = 0
        expect_val = False
        for val, _quoted in arg_tokens:
            bad_char_err = cls._has_disallowed_ps_chars(val)
            if bad_char_err:
                return False, bad_char_err
            low = val.lower()
            for bad in ("$", "(", ")", "{", "}", ";", "|", "&", ">", "<", "`"):
                if bad in val:
                    return False, f"Disallowed syntax '{bad}' in PowerShell argument '{val}'"
            if low.startswith("-") and not expect_val:
                if low not in allowed_flags:
                    return False, f"Argument flag '{val}' is not in the cmdlet allowlist"
                expect_val = True
            else:
                if not expect_val:
                    if not allow_positional:
                        return False, f"Unexpected positional argument '{val}'"
                    pos_count += 1
                    if pos_count > max_positional:
                        return False, "Too many positional arguments in PowerShell command"
                expect_val = False
        if expect_val:
            return False, "Trailing flag missing value in PowerShell command"
        return True, ""

    @classmethod
    def _prompt_matches_cmdlet_topic(cls, cmd: str, p_lower: str) -> Tuple[bool, str]:
        """Binds read-only PowerShell inspection cmdlets to relevant user request domains."""
        topics = cls.PS_CMDLET_PROMPT_TOPICS.get(cmd)
        if not topics:
            return True, ""
        # Allow numeric ports (e.g., port 8080 / local port) alongside topic keywords
        if cls._prompt_matches(p_lower, set(topics)) or "powershell" in p_lower:
            return True, ""
        return False, f"PowerShell inspection command '{cmd}' is unrelated to the user prompt"

    @classmethod
    def authorize_powershell_subcommand(cls, subcmd: str, p_lower: str) -> Tuple[bool, str]:
        """
        Authorizes a single PowerShell sub-command (or safe read-only pipeline) strictly
        against a conservative read-only allowlist bound to the user prompt topic.
        """
        ok_struct, struct_reason = cls._check_powershell_structural_safety(subcmd)
        if not ok_struct:
            return False, struct_reason

        sub_s = (subcmd or "").strip()
        sub_l = sub_s.lower()

        # If called directly on a pipeline string containing '|', validate each pipe stage cleanly
        if "|" in sub_s and not re.match(r"^where-object(?:\s+|$)", sub_l):
            pipe_parts = cls.split_powershell_commands(sub_s)
            if len(pipe_parts) > 1 and all(";" not in p and "&&" not in p and "||" not in p for p in [sub_s]):
                # Require at least one concrete primary read-only command (not formatting-only)
                for stage in pipe_parts:
                    ok_st, st_err = cls.authorize_powershell_subcommand(stage, p_lower)
                    if not ok_st:
                        return False, st_err
                return True, ""

        # Special narrow grammar for Where-Object (supports safe { $_.Prop -eq 'lit' } only)
        if re.match(r"^where-object(?:\s+|$)", sub_l):
            return cls._authorize_where_object(sub_s)

        ok_tok, tokens, tok_err = cls._tokenize_ps_subcommand(sub_s)
        if not ok_tok:
            return False, tok_err

        cmd = tokens[0][0].lower()
        arg_tokens = tokens[1:]

        # Reject any subexpressions, script blocks, variables, or redirections in standard commands
        for val, _q in tokens:
            for bad in ("$", "(", ")", "{", "}", ">", "<", ";", "|", "&", "`"):
                if bad in val:
                    return False, f"Disallowed expression syntax '{bad}' in PowerShell token '{val}'"

        # Descriptive rejections for prohibited system-changing / dangerous categories
        if cmd in ("format-volume", "format-partition", "clear-disk", "initialize-disk", "diskpart", "diskpart.exe"):
            return False, "Destructive system operations (e.g. disk formatting) are rejected"
        if cmd in ("remove-item", "rmdir", "clear-content", "del", "del.exe", "erase", "ri", "rm", "rd"):
            return False, "File or directory deletion is prohibited via PowerShell"
        if cmd in ("stop-process", "taskkill", "taskkill.exe", "kill", "spps"):
            return False, "Terminating processes is prohibited via PowerShell"
        if cmd in ("start-process", "saps", "cmd", "cmd.exe", "powershell", "powershell.exe", "pwsh", "pwsh.exe"):
            return False, "Spawning nested processes or shells via PowerShell is prohibited"
        if "wmimonitorbrightness" in sub_l or "setbrightness" in sub_l:
            return False, "Display brightness adjustments were not requested in the user prompt"
        if cmd in (
            "set-content", "add-content", "out-file", "copy-item", "cpi", "cp",
            "move-item", "mi", "mv", "rename-item", "rni", "ren",
            "mkdir", "md", "new-item", "ni",
        ):
            return False, f"Filesystem mutation or directory creation via PowerShell ('{cmd}') is prohibited; use structured filesystem tools (create_directory / write_file)"
        if cmd in ("set-itemproperty", "new-itemproperty", "remove-itemproperty", "sp", "set-item", "si", "reg", "reg.exe"):
            return False, f"Registry or provider modification via PowerShell ('{cmd}') is prohibited"
        if cmd in ("start-service", "stop-service", "restart-service", "set-service", "sasv", "spsv", "sc", "sc.exe"):
            return False, f"Modifying Windows services via PowerShell ('{cmd}') is prohibited; use structured manage_service"
        if cmd in ("invoke-webrequest", "iwr", "invoke-restmethod", "irm", "curl", "curl.exe", "wget", "wget.exe", "bitsadmin", "certutil"):
            return False, f"Network requests via free-form PowerShell ('{cmd}') are prohibited"

        # -------------------------------------------------------------------
        # A. Conservative Read-Only Inspection Allowlist
        # -------------------------------------------------------------------
        read_only_specs = {
            "get-date": ({"-format", "-uformat", "-displayhint"}, False, 0),
            "get-service": ({"-name", "-displayname", "-include", "-exclude"}, True, 1),
            "get-process": ({"-name", "-id"}, True, 1),
            "get-nettcpconnection": ({"-localport", "-localaddress", "-remoteport", "-remoteaddress", "-state", "-owningprocess"}, False, 0),
            "get-netadapter": ({"-name"}, True, 1),
            "get-computerinfo": ({"-property"}, False, 0),
            "get-uptime": (set(), False, 0),
            "get-timezone": ({"-name", "-id"}, False, 0),
            "select-object": ({"-property", "-first", "-last", "-unique", "-expandproperty"}, True, 6),
            "write-output": (set(), True, 4),
            "format-table": ({"-property", "-autosize"}, True, 6),
            "format-list": ({"-property"}, True, 6),
            "sort-object": ({"-property", "-descending"}, True, 4),
            "measure-object": ({"-property", "-sum", "-average", "-minimum", "-maximum"}, True, 2),
        }
        if cmd in read_only_specs:
            flags, allow_pos, max_pos = read_only_specs[cmd]
            if cmd == "write-output":
                for val, quoted in arg_tokens:
                    if not quoted and val.startswith("-"):
                        return False, f"Unsupported flag '{val}' in Write-Output"
                    if not re.match(r"^[A-Za-z0-9 _.,:;!?/\-+=()]*$", val):
                        return False, f"Disallowed characters in Write-Output literal '{val}'"
            ok_args, arg_err = cls._validate_ps_flag_args(arg_tokens, flags, allow_positional=allow_pos, max_positional=max_pos)
            if not ok_args:
                return False, arg_err
            ok_topic, topic_err = cls._prompt_matches_cmdlet_topic(cmd, p_lower)
            if not ok_topic:
                return False, topic_err
            return True, ""

        # Strictly read-only powercfg inspection only (/getactivescheme, /list, /q with GUID/alias tokens)
        if cmd in ("powercfg", "powercfg.exe"):
            arg_vals_l = [v.lower() for v, _q in arg_tokens]
            if not arg_vals_l:
                return False, "Missing arguments for read-only powercfg query"
            op = arg_vals_l[0]
            read_ops = {"/getactivescheme", "-getactivescheme", "/l", "-l", "/list", "-list", "/q", "-q", "/query", "-query"}
            if op not in read_ops:
                return False, f"Mutating or unsupported powercfg operation '{arg_tokens[0][0]}' is prohibited via free-form PowerShell; use structured set_power_timeout"
            if op in ("/getactivescheme", "-getactivescheme", "/l", "-l", "/list", "-list"):
                if len(arg_vals_l) != 1:
                    return False, "Unexpected trailing arguments in powercfg query"
            else:
                if len(arg_vals_l) > 4 or any(not re.match(r"^[A-Za-z0-9_\-]+$", av) for av in arg_vals_l[1:]):
                    return False, "Unsupported or unsafe arguments in powercfg /q query"
            query_allowed = (
                cls.is_display_timeout_intent(p_lower)
                or cls.is_sleep_timeout_intent(p_lower)
                or cls.is_power_scheme_intent(p_lower)
                or cls.is_hibernation_intent(p_lower)
                or cls._prompt_matches(p_lower, cls.POWER_KEYWORDS)
            )
            if not query_allowed:
                return False, "Power configuration queries (powercfg) were not requested in the user prompt"
            return True, ""

        # Strictly read-only tzutil /g inspection only (mutating tzutil /s is prohibited)
        if cmd in ("tzutil", "tzutil.exe"):
            if len(arg_tokens) == 1 and arg_tokens[0][0].lower() in ("/g", "-g"):
                if not any(
                    kw in p_lower
                    for kw in (
                        "timezone", "time zone", "tzutil",
                        "time and date", "date and time", "computer time", "system time", "local time",
                    )
                ):
                    return False, "Timezone query was not requested in the user prompt"
                return True, ""
            return False, "Mutating tzutil timezone changes via free-form PowerShell are prohibited; use structured set_timezone"

        # Default deny for all unknown or unsupported commands
        return False, f"PowerShell command '{cmd}' is not in the conservative read-only allowlist"

    READONLY_LEAD_PATTERNS = (
        r"^(?:(?:hey\s+jerry|jerry|please|kindly|just)\s*[,:]?\s*)*"
        r"(?:what(?:'s|\s+is|\s+are)?|which|who|when|where|why|how|is|are|was|were|"
        r"do(?!\s+not\b)|does(?!\s+not\b)|did(?!\s+not\b)|has|have|had|will|would|should|"
        r"check|inspect|verify|confirm|tell\s+me|let\s+me\s+know|"
        r"show(?:\s+me)?|get|display|list|query|read|report|find\s+out|see)\b",
        r"^(?:(?:hey\s+jerry|jerry|please|kindly|just)\s*[,:]?\s*)*"
        r"(?:can|could|would)\s+(?:you\s+)?(?:please\s+)?"
        r"(?:tell|check|show|inspect|verify|confirm|list|read|get|see|find\s+out|let\s+me\s+know)\b",
        r"^(?:can|could|would|should|do(?!\s+not\b)|does(?!\s+not\b)|did(?!\s+not\b)|will)\s+(?:my|the|a|an|this|that|it)\b",
    )

    IMPERATIVE_ACTION_VERBS = (
        r"set|change|switch|update|modify|configure|turn|keep|make|ensure|prevent|stop|"
        r"disable|enable|mute|unmute|silence|increase|decrease|raise|lower|adjust|"
        r"boost|reduce|start|restart|create|write|save|type|enter|input|click|"
        r"press|tap|open|launch|close|minimize|maximize|restore|clear|put|store|copy|leave"
    )

    POLITE_IMPERATIVE_PATTERN = (
        r"^(?:(?:hey\s+jerry|jerry)\s*[,:]?\s*)?"
        r"(?:(?:can|could|would)\s+you\s+)?(?:please\s+|kindly\s+|just\s+)?"
        r"(?:" + IMPERATIVE_ACTION_VERBS + r")\b"
    )

    INTERROGATIVE_CLAUSE_START = (
        r"^(?:please\s+|kindly\s+|just\s+)?"
        r"(?:what(?:'s|\s+is|\s+are)?|which|who|when|where|why|how|is|are|was|were|"
        r"do|does|did|has|have|had|can|could|would|will|should|if|whether|"
        r"check|inspect|verify|confirm|tell\s+me|let\s+me\s+know|show(?:\s+me)?|"
        r"get|display|list|query|read|report|find\s+out|see)\b"
    )

    @classmethod
    def _normalize_prompt(cls, prompt: str, preserve_case: bool = False) -> str:
        text = (
            (prompt or "")
            .replace("\u2018", "'")
            .replace("\u2019", "'")
            .replace("\u201c", '"')
            .replace("\u201d", '"')
        )
        collapsed = re.sub(r"\s+", " ", text).strip()
        return collapsed if preserve_case else collapsed.lower()

    @classmethod
    def _strip_from_to_sources(cls, clause_text: str, preserve_case: bool = False) -> str:
        """Removes source X in 'from X to/into Y' transitions so only destination Y binds."""
        cl = cls._normalize_prompt(clause_text, preserve_case=preserve_case)
        cl = re.sub(
            r"\bfrom\s+[^,.;!?\n]+?\s+(?=(?:to|into)\s+)",
            "",
            cl,
            flags=re.IGNORECASE,
        )
        return re.sub(r"\s+", " ", cl).strip()

    @classmethod
    def _strip_parenthetical_negations(cls, text: str) -> str:
        """Removes parenthetical exclusion/negation clauses like '(not Chrome)' or '(except UTC)'."""
        if not text:
            return ""
        return re.sub(
            r"\(\s*(?:not|no|never|without|except(?:\s+for)?|excluding|apart\s+from|"
            r"other\s+than|rather\s+than|instead\s+of|aside\s+from|barring|save\s+for)\b[^)]*\)",
            " ",
            text,
            flags=re.IGNORECASE,
        )

    @classmethod
    def extract_positive_clauses(
        cls,
        prompt: str,
        strip_from_to: bool = True,
        preserve_case: bool = False,
    ) -> List[str]:
        """
        Splits prompt into non-negated imperative/target clauses while preserving dotted tokens
        (URLs, filenames, versions, 'a.c.'), contraction apostrophes, and shared-noun phrases.
        Drops negative/exclusion clauses including 'other than', 'apart from', 'except for',
        'anything but', 'everything but', 'all but', 'aside from', 'save for', 'barring',
        'with the exception of', 'rather than', 'instead of', 'excluding', and parenthetical
        '(not ...)' / '(except ...)'.
        """
        p = cls._normalize_prompt(cls._strip_parenthetical_negations(prompt), preserve_case=preserve_case)
        if not p:
            return []
        excl_alts = (
            r"everything\s+but|all\s+but|anything\s+but|nothing\s+but|"
            r"with\s+the\s+exception\s+of|aside\s+from|save\s+for|barring|"
            r"except(?:\s+for)?|excluding|apart\s+from|other\s+than|rather\s+than|instead\s+of"
        )
        split_pat = (
            r"[;!\?\n]+|\s*,\s*|(?<=[A-Za-z0-9\"'\)/\\]{2})\.(?=\s|$)"
            r"|\s+\b(?:then|while|however)\b\s+"
            r"|\s+(?<!anything\s)(?<!everything\s)(?<!all\s)(?<!nothing\s)\bbut\b\s+"
            r"|\s+\band\s+(?=(?:do\s+not|don't|dont|not|never|avoid|skip|without|"
            + excl_alts
            + r"|start|stop|restart|set|change|switch|update|modify|configure|turn|keep|make|ensure|"
            r"enable|disable|mute|unmute|silence|open|launch|close|minimize|maximize|restore|"
            r"create|write|type|press|click|copy|put|store|clear|verify|check|inspect)\b)"
        )
        raw_clauses = [c.strip() for c in re.split(split_pat, p, flags=re.IGNORECASE) if c.strip()]
        positives: List[str] = []
        neg_lead_pat = (
            r"^(?:do\s+not|don't|dont|not|avoid|skip|without|"
            + excl_alts
            + r")\b"
        )
        leading_excl_before_verb_pat = (
            r"^(?:" + excl_alts + r")\s+[^,;!\?\n]+?\s+"
            r"(?=(?:" + cls.IMPERATIVE_ACTION_VERBS + r")\b)"
        )
        for rc in raw_clauses:
            rc_stripped = re.sub(leading_excl_before_verb_pat, "", rc, flags=re.IGNORECASE).strip()
            if not rc_stripped:
                continue
            rc = rc_stripped
            rc_low = rc.lower()
            # Drop negated or exclusion-only clauses unless positive power-timeout 'never ...'
            if re.match(neg_lead_pat, rc_low):
                continue
            if rc_low.startswith("never ") and not re.search(
                r"^never\s+(?:turn\s+off|let\s+(?:my|the)\s+(?:laptop|pc|computer)\s+sleep|sleep)\b",
                rc_low,
            ):
                continue
            # Trim inline exclusions ("... everything but Y", "... all but Y", "... aside from Y", etc.)
            cl = re.sub(
                r"\b(?:" + excl_alts + r")\b.*$",
                "",
                rc,
                flags=re.IGNORECASE,
            ).strip()
            cl = re.sub(
                r"\s+\b(?:do\s+not|don't|dont)\s+(?:start|stop|enable|disable|set|change|turn|mute|unmute|"
                r"touch|modify|open|launch|write|type|copy|paste|create|click|press|close)\b.*$",
                "",
                cl,
                flags=re.IGNORECASE,
            ).strip()
            cl = re.sub(
                r"\s+\bnot\s+(?!only\b|on\b|off\b|turn\b|muted\b).+$",
                "",
                cl,
                flags=re.IGNORECASE,
            ).strip()
            if strip_from_to and cl:
                cl = cls._strip_from_to_sources(cl, preserve_case=preserve_case)
            if cl:
                positives.append(cl)
        return positives

    @classmethod
    def extract_actionable_clauses(
        cls,
        prompt: str,
        strip_from_to: bool = True,
        preserve_case: bool = False,
    ) -> List[str]:
        """
        Extracts positive clauses strictly from actionable sentences/clauses, excluding
        whole read-only question sentences, hypothetical/deferral sentences, and leading
        read-only inspection clauses ('Check Notepad title').
        """
        p = cls._normalize_prompt(prompt or "", preserve_case=preserve_case)
        if not p:
            return []
        sent_parts = re.split(
            r"([;!\?\n]+|(?<=[A-Za-z0-9\"'\)/\\]{2})\.(?=\s|$))",
            p,
        )
        action_clauses: List[str] = []
        idx = 0
        while idx < len(sent_parts):
            body = (sent_parts[idx] or "").strip()
            punct = (sent_parts[idx + 1] or "") if idx + 1 < len(sent_parts) else ""
            idx += 2
            if not body:
                continue
            full_sent = f"{body}{punct}".strip()
            # Filter out sentences whose grammatical frame is purely read-only / hypothetical / deferral
            if cls.is_readonly_question_or_check(full_sent):
                continue
            for cl in cls.extract_positive_clauses(body, strip_from_to=strip_from_to, preserve_case=preserve_case):
                cl_low = cl.lower()
                if re.match(
                    r"^(?:check|inspect|verify|compare|test|see|read|show(?:\s+me)?|list|query|"
                    r"tell\s+me|find\s+out|what(?:'s|\s+is|\s+are)?|which|is|are|was|were)\b",
                    cl_low,
                ):
                    continue
                action_clauses.append(cl)
        return action_clauses

    @classmethod
    def _strip_negated_clauses(cls, prompt_lower: str) -> str:
        """Removes negated directive fragments so 'don't mute' does not authorize muting."""
        clauses = cls.extract_positive_clauses(prompt_lower, strip_from_to=False)
        joined = " ; ".join(clauses) if clauses else ""
        joined = re.sub(
            r"\b(?:do\s+not|don't|dont|without|never|not)\s+(?:(?:the|my|it|to)\s+)*"
            r"(?:muting|mute|unmuting|unmute|starting|start|stopping|stop|disabling|disable|"
            r"enabling|enable|turning\s+on|turning\s+off|turn\s+on|turn\s+off|"
            r"on\s+battery|battery(?:\s+power)?|unplugged|on\s+ac|plugged[\s-]+in|a[./]?c\.?|d[./]?c\.?)\b",
            " ",
            joined,
        )
        return re.sub(r"\s+", " ", joined).strip()

    @classmethod
    def is_readonly_question_or_check(cls, prompt_lower: str) -> bool:
        """
        Detects interrogative / hypothetical / status-inspection queries while preserving
        the grammatical frame of each sentence so coordinated clauses inside questions
        ('What if I launch notepad, write hello, and press ctrl+s?',
         'Did you open Chrome and set timezone to UTC?') cannot leak imperative authorization.
        Genuine imperatives and polite requests ('Can you set...', 'Check X; then open Y') remain supported.
        """
        p = cls._normalize_prompt(prompt_lower)
        if not p:
            return False

        # Split into sentences while retaining trailing punctuation ('?' etc.) and protecting dotted tokens
        sent_parts = re.split(
            r"([;!\?\n]+|(?<=[a-z0-9\"'\)/\\]{2})\.(?=\s|$))",
            p,
        )
        sentences: List[Tuple[str, bool]] = []
        idx = 0
        while idx < len(sent_parts):
            body = (sent_parts[idx] or "").strip()
            punct = (sent_parts[idx + 1] or "") if idx + 1 < len(sent_parts) else ""
            if body:
                sentences.append((body, "?" in punct))
            idx += 2

        interrogative_frame_patterns = (
            # Hypothetical / conditional / scenario questions
            r"^(?:(?:hey\s+jerry|jerry|so|well|and|then)\s*[,:]?\s*)*"
            r"(?:what\s+if|what'd|suppose(?:\s+that)?|assuming(?:\s+that)?|in\s+case|"
            r"if\s+(?:i|we|someone|a\s+user|one|they|he|she|it|you\s+(?:did|didn't|had|hadn't|have|haven't|were|weren't|already)))\b",
            # Wh-interrogatives
            r"^(?:(?:hey\s+jerry|jerry|so|well)\s*[,:]?\s*)*"
            r"(?:what(?:'s|'d|'ll|'re|\s+is|\s+are|\s+was|\s+were|\s+would|\s+does|\s+did|\s+didn't|\s+will|\s+happens?)?|"
            r"which|who(?:'s|'d)?|whom|whose|when(?:'s)?|where(?:'s)?|why(?:'s)?|how(?:'s|'d)?)\b",
            # Past / progressive / copular / contracted questions
            r"^(?:(?:hey\s+jerry|jerry)\s*[,:]?\s*)?"
            r"(?:did|didn't|didnt|had|hadn't|hadnt|have|haven't|havent|has|hasn't|hasnt|"
            r"was|wasn't|wasnt|were|weren't|werent|is|isn't|isnt|are|aren't|arent|am)\b",
            r"^(?:(?:hey\s+jerry|jerry)\s*[,:]?\s*)?"
            r"(?:do|don't|dont|does|doesn't|doesnt|should|shouldn't|shouldnt|would|wouldn't|wouldnt|"
            r"could|couldn't|couldnt|can|can't|cant|will|won't|wont|might|may)\s+"
            r"(?:i|we|they|he|she|it|my|the|a|an|this|that|there|anyone|someone|"
            r"you\s+(?:know|think|remember|recall|believe|suppose)|[a-z]+ing)\b",
            r"^(?:(?:hey\s+jerry|jerry)\s*[,:]?\s*)?do\s+you\b",
            # Reported-question / explanation / check-whether frames whose coordinated clauses are object clauses
            r"^(?:(?:hey\s+jerry|jerry|please|kindly|just)\s*[,:]?\s*)*"
            r"(?:tell\s+me|let\s+me\s+know|explain|i\s+wonder|i(?:'m|\s+am)\s+wondering|wondering)\b",
            r"^(?:(?:hey\s+jerry|jerry|please|kindly|just)\s*[,:]?\s*)*"
            r"(?:check|inspect|verify|confirm|see|find\s+out|show(?:\s+me)?|query|report)\s+"
            r"(?:if|whether|what|which|who|when|where|why|how)\b",
        )

        non_exec_frame_patterns = (
            # Hypothetical / scenario / epistemic framing
            r"^(?:(?:hey\s+jerry|jerry|so|well|please|kindly|just)\s*[,:]?\s*)*"
            r"(?:imagine(?:\s+that)?|suppose(?:\s+that)?|supposing(?:\s+that)?|"
            r"assume(?:\s+that)?|assuming(?:\s+that)?|pretend(?:\s+that)?|"
            r"consider|discuss|explain|describe|demonstrate|think\s+about|wonder(?:ing)?)\b",
            # Confirmation / deferral / permission-gating frames
            r"^(?:(?:hey\s+jerry|jerry|please|kindly|just)\s*[,:]?\s*)*"
            r"(?:ask\s+me\s+(?:before|first)|confirm\s+with\s+me|check\s+with\s+me|"
            r"wait\s+(?:and\s+ask\s+me|for\s+(?:my\s+)?(?:confirmation|permission|approval)|before|until)|"
            r"don't\s+[^.?!;]*\buntil\s+i\s+(?:say|confirm|approve)|"
            r"do\s+not\s+[^.?!;]*\buntil\s+i\s+(?:say|confirm|approve))\b",
            # Preceding 'Before <doing X>, wait / ask / confirm ...'
            r"^(?:(?:hey\s+jerry|jerry)\s*[,:]?\s*)?before\s+(?:you\s+)?[a-z][^.!?\n]*,\s*"
            r"(?:wait|ask|confirm|check\s+with\s+me|tell\s+me|let\s+me\s+know|pause|hold)\b",
        )

        def _has_modal_conditional_or_deferral(sent_str: str) -> bool:
            if any(re.match(pat, sent_str) for pat in non_exec_frame_patterns):
                return True
            if re.search(
                r"\b(?:wait\s+and\s+ask\s+me|ask\s+me\s+(?:before|first)|confirm\s+with\s+me\s+(?:before|first)|"
                r"check\s+with\s+me\s+(?:before|first)|for\s+my\s+(?:confirmation|permission|approval)\s+(?:before|first))\b",
                sent_str,
            ):
                return True
            # Modal conditional questions like "Would you open Notepad if I asked you to?"
            if re.match(
                r"^(?:(?:hey\s+jerry|jerry)\s*[,:]?\s*)?(?:can|could|would)\s+you\b",
                sent_str,
            ) and re.search(
                r"\b(?:if\s+(?:i|we|you|someone|a\s+user|they|he|she|it)|unless\s+i|assuming|supposing|in\s+case|or\s+not)\b",
                sent_str,
            ):
                return True
            return False

        def _is_polite_direct_command(cl: str) -> bool:
            if _has_modal_conditional_or_deferral(cl):
                return False
            if any(re.match(pat, cl) for pat in interrogative_frame_patterns):
                return False
            if not re.match(
                r"^(?:(?:hey\s+jerry|jerry)\s*[,:]?\s*)?(?:(?:can|could|would)\s+you\s+)?(?:please\s+|kindly\s+|just\s+)?"
                r"(?:" + cls.IMPERATIVE_ACTION_VERBS + r")\b",
                cl,
            ):
                return False
            # Strip polite modal prefix to ensure the core verb is not itself an inspection/interrogative opener
            core = re.sub(
                r"^(?:(?:hey\s+jerry|jerry)\s*[,:]?\s*)?(?:(?:can|could|would)\s+you\s+)?(?:please\s+|kindly\s+|just\s+)?",
                "",
                cl,
            ).strip()
            if re.match(cls.INTERROGATIVE_CLAUSE_START, core):
                return False
            if re.match(r"^make\s+sure\s+(?:whether|if)\b", core):
                return False
            return True

        has_independent_imperative = False
        has_question_or_check = False

        for sent, has_qmark in sentences:
            if not sent:
                continue
            is_tag_q = bool(re.search(r",\s*(?:right|correct|is\s+it|isn't\s+it|would\s+it|won't\s+it|did\s+i|should\s+i)\s*$", sent))
            if is_tag_q:
                has_question_or_check = True
                continue

            # Whole-sentence hypothetical, deferral, conditional, or interrogative frame takes precedence
            # over nested imperative-like verbs so sub-clauses never authorize execution.
            if _has_modal_conditional_or_deferral(sent) or any(re.match(pat, sent) for pat in interrogative_frame_patterns):
                has_question_or_check = True
                continue

            # Explicit polite command: "Can you set timeout to 5 minutes?" or direct imperative sentence
            if _is_polite_direct_command(sent):
                has_independent_imperative = True
                continue

            # Otherwise inspect clauses within a declarative/command sentence (e.g. "Check screen state and open Notepad")
            sub_clauses = [
                c.strip()
                for c in re.split(r"\s*,\s*|\s+\b(?:and\s+then|then|and|after\s+that|afterwards)\b\s*", sent)
                if c.strip()
            ]
            sent_has_imperative = False
            sent_is_question = has_qmark or any(re.match(pat, sent) for pat in cls.READONLY_LEAD_PATTERNS)
            for idx_c, cl in enumerate(sub_clauses):
                if idx_c == 0 and any(re.match(pat, cl) for pat in cls.READONLY_LEAD_PATTERNS):
                    sent_is_question = True
                    continue
                if (not has_qmark) and _is_polite_direct_command(cl):
                    sent_has_imperative = True

            if sent_has_imperative:
                has_independent_imperative = True
            elif sent_is_question or re.search(
                r"\b(?:is|are|was|were|whether|if)\b[^.?!;]*\b"
                r"(?:set\s+to|turned\s+on|turned\s+off|on\s+or\s+off|enabled|disabled|"
                r"running|stopped|active|inactive|automatic|manual|never|muted|unmuted|"
                r"on\s+mute|exists?|present|configured|currently|utc|ist)\b",
                sent,
            ):
                has_question_or_check = True

        if has_question_or_check and not has_independent_imperative:
            return True

        return False

    @classmethod
    def classify_intent_mode(cls, prompt_lower: str) -> str:
        """Classifies prompt intent into 'read_only', 'mutating', or 'ambiguous'."""
        p = cls._normalize_prompt(prompt_lower)
        if not p:
            return "ambiguous"
        if cls.is_readonly_question_or_check(p):
            return "read_only"
        if cls.is_setting_change_intent(p) or re.search(r"\b(?:" + cls.IMPERATIVE_ACTION_VERBS + r")\b", p):
            return "mutating"
        return "ambiguous"

    @classmethod
    def is_setting_change_intent(cls, prompt_lower: str) -> bool:
        """Determines whether the prompt asks to modify/set a system setting rather than inspect it."""
        p = cls._normalize_prompt(prompt_lower)
        if not p:
            return False
        if cls.is_readonly_question_or_check(p):
            return False
        change_markers = (
            r"\b(?:set|change|switch|update|modify|configure|turn|keep|make|ensure|prevent|stop|disable|enable|"
            r"mute|unmute|silence|increase|decrease|raise|lower|adjust|boost|reduce|start|restart|leave)\b",
            r"\b(?:never|permanently|don't|dont)\b",
            r"\bstays?\s+on\b",
        )
        return any(re.search(pat, p) for pat in change_markers)

    @classmethod
    def is_tool_call_aligned(cls, tool_name: str, args: Dict[str, Any], user_prompt: str) -> Tuple[bool, str]:
        """
        Enforces semantic authorization BEFORE every tool executes.
        Returns (True, "") if authorized, or (False, rejection_reason).
        """
        p_lower = cls._normalize_prompt(user_prompt or "")
        if not p_lower:
            return False, "Missing authoritative user prompt"
        if not isinstance(args, dict):
            return False, "Malformed tool arguments (expected dictionary)"

        is_readonly_prompt = cls.is_readonly_question_or_check(p_lower)

        # --- 1. launch_application ---
        if tool_name == "launch_application":
            if is_readonly_prompt:
                return False, "Launching an application is prohibited for read-only inspection queries"
            app = (args.get("app_name") or "").lower().strip()
            app_base = app.replace("\\", "/").split("/")[-1]
            if app_base in cls.PROHIBITED_LAUNCH_EXECUTABLES or app_base.removesuffix(".exe") in cls.PROHIBITED_LAUNCH_EXECUTABLES:
                return False, f"Launching restricted system shell or script interpreter '{args.get('app_name')}' is prohibited"
            pos_launch_clauses = cls.extract_actionable_clauses(p_lower, strip_from_to=True)
            launch_verb_pat = r"\b(?:open|launch|start|run|reopen|bring\s+up|fire\s+up|switch\s+to)\b"
            pos_launch_only = " ; ".join(cl for cl in pos_launch_clauses if re.search(launch_verb_pat, cl))
            if "notepad" in app or "wordpad" in app:
                if not cls._prompt_matches(pos_launch_only, cls.NOTEPAD_KEYWORDS):
                    return False, "Launching Notepad was not requested in an actionable launch clause (reading/inspecting/creating a file does not authorize launching GUI Notepad)"
            elif "calc" in app:
                if not any(kw in pos_launch_only for kw in ("calc", "calculator", "math", "add", "sum")):
                    return False, f"Launching '{app}' was not requested in the user prompt"

        # --- 2. type_text ---
        elif tool_name == "type_text":
            if is_readonly_prompt:
                return False, "Typing text is prohibited for read-only inspection queries"
            target_hwnd_arg = args.get("hwnd")
            if target_hwnd_arg:
                try:
                    from core.actions import is_forbidden_input_target
                    if is_forbidden_input_target(int(target_hwnd_arg)):
                        return False, f"Typing inside protected application HWND {target_hwnd_arg} is prohibited"
                except Exception:
                    pass
            if not cls._prompt_matches(p_lower, cls.TYPING_KEYWORDS):
                return False, "Typing text into an application window was not requested in the user prompt"

        # --- 2b. press_hotkey ---
        elif tool_name == "press_hotkey":
            if is_readonly_prompt:
                return False, "Pressing hotkeys is prohibited for read-only inspection queries"
            target_hwnd_arg = args.get("hwnd")
            if target_hwnd_arg:
                try:
                    from core.actions import is_forbidden_input_target
                    if is_forbidden_input_target(int(target_hwnd_arg)):
                        return False, f"Dispatching hotkeys to protected application HWND {target_hwnd_arg} is prohibited"
                except Exception:
                    pass
            keys = args.get("keys", [])
            if isinstance(keys, list):
                keys_s = "+".join(str(k).lower().strip() for k in keys)
                if any(dh in keys_s for dh in ("ctrl+alt+del", "ctrl+alt+delete", "win+l")):
                    return False, f"Dangerous system hotkey '{keys_s}' is prohibited"
            explicit_hk = cls._prompt_matches(p_lower, cls.HOTKEY_KEYWORDS) or bool(
                re.search(r"\b(?:press|hit|send|use)\s+(?:the\s+)?(?:enter|return|escape|esc|tab|backspace|delete|del|space|f\d{1,2})\s*(?:key)?\b", p_lower)
                or re.search(r"\b(?:ctrl|control|alt|shift|win)\s*\+\s*[a-z0-9]+\b", p_lower)
            )
            if not explicit_hk:
                return False, "Pressing hotkeys or keyboard shortcuts was not requested in the user prompt"

        # --- 2c. clipboard_action ---
        elif tool_name == "clipboard_action":
            clip_action = str(args.get("action") or "").strip().lower()
            if clip_action in ("set", "clear") and is_readonly_prompt:
                return False, "Modifying clipboard is prohibited for read-only inspection queries"
            if not cls._prompt_matches(p_lower, cls.CLIPBOARD_KEYWORDS):
                return False, "Clipboard operations were not requested in the user prompt"

        # --- 2d. click_element_or_coords ---
        elif tool_name == "click_element_or_coords":
            if is_readonly_prompt:
                return False, "Clicking UI controls is prohibited for read-only inspection queries"
            elem_name = (args.get("element_name") or "").lower().strip()
            target_hwnd_arg = args.get("hwnd")
            if target_hwnd_arg:
                try:
                    from core.actions import is_forbidden_input_target
                    if is_forbidden_input_target(int(target_hwnd_arg)):
                        return False, f"Clicking inside protected application HWND {target_hwnd_arg} is prohibited"
                except Exception:
                    pass
            if elem_name:
                for p_ui in cls.PROTECTED_UI_TARGETS:
                    if p_ui in elem_name and p_ui not in p_lower:
                        return False, f"Clicking protected/unrequested UI control '{args.get('element_name')}' was not requested in the user prompt"
            pos_click_text = " ; ".join(cls.extract_positive_clauses(p_lower))
            if not cls.has_ui_click_intent(pos_click_text):
                return False, "Clicking UI elements or screen coordinates was not requested in the user prompt"

        # --- 3. manage_window / switch_to_window ---
        elif tool_name in ("manage_window", "switch_to_window"):
            if is_readonly_prompt:
                return False, "Window management mutations are prohibited for read-only inspection queries"
            title = (args.get("title_query") or args.get("title") or "").lower()
            if "notepad" in title:
                if not cls._prompt_matches(p_lower, cls.NOTEPAD_KEYWORDS):
                    return False, "Window operations on Notepad were not requested in the user prompt"
            elif "calc" in title:
                if not any(kw in p_lower for kw in ("calc", "calculator")):
                    return False, f"Window operations on '{title}' were not requested in the user prompt"
            if tool_name == "manage_window":
                win_act = str(args.get("action") or "").strip().lower()
                pos_win_text = " ; ".join(cls.extract_positive_clauses(p_lower)) or ""
                op_map = {
                    "minimize": r"\b(?:minimize|minimise)\b",
                    "maximize": r"\b(?:maximize|maximise|full\s*screen|fullscreen)\b",
                    "restore": r"\b(?:restore|unminimize|bring\s+back|focus|show)\b",
                    "close": r"\b(?:close|exit|quit|shut)\b",
                }
                if win_act not in op_map or not re.search(op_map[win_act], pos_win_text):
                    return False, f"Window action '{win_act}' was not explicitly requested in the user prompt"

        # --- 4. run_powershell ---
        elif tool_name == "run_powershell":
            command = args.get("command", "")
            ok_struct, struct_reason = cls._check_powershell_structural_safety(command)
            if not ok_struct:
                return False, f"PowerShell command rejected: {struct_reason}"
            subcommands = cls.split_powershell_commands(command)
            for sub in subcommands:
                aligned, reason = cls.authorize_powershell_subcommand(sub, p_lower)
                if not aligned:
                    return False, f"PowerShell command '{sub}' rejected: {reason}"

        # --- 5. control_system_setting ---
        elif tool_name == "control_system_setting":
            setting = (args.get("setting") or "").lower().strip()
            raw_action = args.get("action")
            action = str(raw_action or "").lower().strip()
            if not action:
                return False, "Explicit 'action' parameter is required for control_system_setting"
            if not cls.is_setting_change_intent(p_lower):
                return False, f"Modifying system setting '{setting}' was not requested (inspection only or ambiguous)"

            pos_clauses = cls.extract_positive_clauses(p_lower)
            if not pos_clauses:
                return False, f"Modifying system setting '{setting}' was negated or absent in user prompt"
            p_clean = " ; ".join(pos_clauses)

            if setting in ("volume_up", "volume_down", "volume_mute"):
                audio_kws = cls.SYSTEM_AUDIO_KEYWORDS | {"silence"}
                has_pronoun_ref = bool(re.search(r"\bit\b", p_clean)) and cls._prompt_matches(p_lower, audio_kws)
                if not (cls._prompt_matches(p_clean, audio_kws) or has_pronoun_ref):
                    return False, "Audio/volume controls were not requested in the user prompt"
                audio_clauses = [cl for cl in pos_clauses if cls._prompt_matches(cl, audio_kws) or (has_pronoun_ref and re.search(r"\bit\b", cl))] or [p_clean]
                a_text = " ; ".join(audio_clauses)
                wants_up = bool(re.search(r"\b(?:up|increase|raise|louder|higher|boost|turn\s+(?:\w+\s+)?up)\b", a_text))
                wants_down = bool(re.search(r"\b(?:down|decrease|lower|quieter|softer|reduce|turn\s+(?:\w+\s+)?down)\b", a_text))
                wants_mute = bool(re.search(r"\b(?:mute|silence)\b", a_text))
                wants_unmute = bool(re.search(r"\bunmute\b", a_text))
                wants_toggle = bool(re.search(r"\btoggle\b", a_text))

                if setting == "volume_up":
                    if action != "increase" or not wants_up or wants_down:
                        return False, "Volume increase was not explicitly requested (or contradictory) in the user prompt"
                elif setting == "volume_down":
                    if action != "decrease" or not wants_down or wants_up:
                        return False, "Volume decrease was not explicitly requested (or contradictory) in the user prompt"
                elif setting == "volume_mute":
                    if wants_mute and wants_unmute:
                        return False, "Contradictory mute and unmute instructions detected"
                    if action == "mute":
                        if not wants_mute:
                            return False, "Volume mute was not explicitly requested in the user prompt"
                    elif action == "unmute":
                        if not wants_unmute:
                            return False, "Volume unmute was not explicitly requested in the user prompt"
                    elif action == "toggle":
                        if not wants_toggle:
                            return False, "Ambiguous toggle action rejected when explicit mute/unmute/toggle was not requested"
                    else:
                        return False, f"Unsupported volume_mute action '{action}'"
            elif setting in ("wifi", "bluetooth"):
                domain_kws = cls.SYSTEM_WIFI_KEYWORDS if setting == "wifi" else cls.SYSTEM_BLUETOOTH_KEYWORDS
                if not cls._prompt_matches(p_clean, domain_kws):
                    label = "Wi-Fi" if setting == "wifi" else "Bluetooth"
                    return False, f"{label} controls were not requested in the user prompt"
                if action not in ("on", "off", "toggle"):
                    return False, f"Unsupported {setting} action '{action}'"

                # Bind actions STRICTLY per matching domain clause so multi-clause prompts never leak across domains
                domain_clauses = [cl for cl in pos_clauses if cls._prompt_matches(cl, domain_kws)]
                d_text = " ; ".join(domain_clauses)
                wants_on = bool(re.search(r"\b(?:turn|switch|set|power|keep)\b[^.?!;]*\b(?:on|enable|enabled)\b|\benable\b", d_text))
                wants_off = bool(re.search(r"\b(?:turn|switch|set|power)\b[^.?!;]*\b(?:off|disable|disabled)\b|\bdisable\b", d_text))
                wants_toggle = bool(re.search(r"\btoggle\b", d_text))
                if wants_on and wants_off:
                    return False, f"Contradictory on/off instructions detected for '{setting}'"
                if action in ("on", "enable") and (not wants_on or wants_off):
                    return False, f"Turning '{setting}' on was not explicitly requested"
                if action in ("off", "disable") and (not wants_off or wants_on):
                    return False, f"Turning '{setting}' off was not explicitly requested"
                if action == "toggle" and (wants_on != wants_off or not wants_toggle):
                    return False, "Explicit on/off state or toggle request is required rather than ambiguous toggle"
            else:
                return False, f"Unsupported control_system_setting target '{setting}'"

        # --- 5b. set_power_timeout ---
        elif tool_name == "set_power_timeout":
            setting = str(args.get("setting") or "").strip().lower()
            minutes = args.get("minutes")
            if setting not in ("monitor_timeout_ac", "monitor_timeout_dc", "standby_timeout_ac", "standby_timeout_dc"):
                return False, f"Unsupported power timeout setting '{setting}'"
            if isinstance(minutes, bool) or not isinstance(minutes, int) or minutes < 0 or minutes > 1440:
                return False, f"Invalid timeout value '{minutes}'"
            if not cls.is_setting_change_intent(p_lower):
                return False, "Power timeout changes were not requested in the user prompt (inspection only or ambiguous)"
            p_pos = " ; ".join(cls.extract_positive_clauses(p_lower, strip_from_to=True))
            if setting.startswith("monitor_timeout"):
                if not p_pos or not cls.is_display_timeout_intent(p_pos):
                    return False, "Display timeout changes were not requested in the user prompt"
            elif setting.startswith("standby_timeout"):
                if not p_pos or not cls.is_sleep_timeout_intent(p_pos):
                    return False, "Sleep/standby timeout changes were not requested in the user prompt"
            from core.plan_scope_authorizer import PlanScopeAuthorizer
            ok_pwr, pwr_reason = PlanScopeAuthorizer._validate_power_timeout_binding(setting, minutes, p_lower)
            if not ok_pwr:
                return False, pwr_reason

        # --- 5c. set_timezone ---
        elif tool_name == "set_timezone":
            tz_id = str(args.get("timezone_id") or "").strip()
            if not tz_id:
                return False, "Missing timezone_id argument"
            if is_readonly_prompt or not cls.is_setting_change_intent(p_lower):
                return False, "Changing system timezone was not requested (read-only status query or ambiguous)"
            has_tz_domain = any(
                kw in p_lower
                for kw in (
                    "timezone", "time zone", "tzutil",
                    "computer time", "time and date", "date and time",
                )
            )
            has_change_verb = bool(re.search(r"\b(?:set|change|switch|update)\b", p_lower))
            if not (has_tz_domain and has_change_verb):
                return False, "Changing system timezone was not explicitly requested in the user prompt"

        # --- 5d. manage_service ---
        elif tool_name == "manage_service":
            op = str(args.get("operation") or "").strip().lower()
            svc = str(args.get("service_name") or "").strip()
            startup_type = str(args.get("startup_type") or "").strip()
            if op not in ("start", "set_startup_type"):
                return False, f"Unsupported service operation '{op}' (only 'start' and 'set_startup_type' permitted)"
            if is_readonly_prompt or not cls.is_setting_change_intent(p_lower):
                return False, "Modifying Windows services was not requested (read-only status query or ambiguous)"
            from core.plan_scope_authorizer import PlanScopeAuthorizer
            ok_svc, svc_reason, _denied = PlanScopeAuthorizer._validate_service_binding(svc, op, startup_type, p_lower)
            if not ok_svc:
                return False, svc_reason

        # --- 6. Filesystem Tools ---
        elif tool_name == "create_directory":
            if is_readonly_prompt:
                return False, "Creating directories is prohibited for read-only inspection queries"
            if not cls._prompt_matches(p_lower, {"folder", "directory", "dir", "mkdir", "create", "make"}):
                return False, f"Filesystem operation '{tool_name}' was not requested in the user prompt"
        elif tool_name == "write_file":
            if is_readonly_prompt:
                return False, "Writing files is prohibited for read-only inspection queries"
            if not cls._prompt_matches(p_lower, cls.FILESYSTEM_CREATE_KEYWORDS):
                return False, f"Filesystem operation '{tool_name}' was not requested in the user prompt"

        return True, ""

# Export singleton convenience function
is_tool_call_aligned = SemanticIntentClassifier.is_tool_call_aligned

