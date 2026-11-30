import ctypes
import os
import re
import subprocess
import sys
from ctypes import wintypes
from typing import Any, Dict, List, Optional, Tuple

class STARTUPINFOW(ctypes.Structure):
    _fields_ = [
        ('cb', wintypes.DWORD), ('lpReserved', wintypes.LPWSTR), ('lpDesktop', wintypes.LPWSTR),
        ('lpTitle', wintypes.LPWSTR), ('dwX', wintypes.DWORD), ('dwY', wintypes.DWORD),
        ('dwXSize', wintypes.DWORD), ('dwYSize', wintypes.DWORD), ('dwXCountChars', wintypes.DWORD),
        ('dwYCountChars', wintypes.DWORD), ('dwFillAttribute', wintypes.DWORD), ('dwFlags', wintypes.DWORD),
        ('wShowWindow', wintypes.WORD), ('cbReserved2', wintypes.WORD), ('lpReserved2', ctypes.c_char_p),
        ('hStdInput', wintypes.HANDLE), ('hStdOutput', wintypes.HANDLE), ('hStdError', wintypes.HANDLE)
    ]

class PROCESS_INFORMATION(ctypes.Structure):
    _fields_ = [
        ('hProcess', wintypes.HANDLE), ('hThread', wintypes.HANDLE),
        ('dwProcessId', wintypes.DWORD), ('dwThreadId', wintypes.DWORD)
    ]


def resolve_app_path(app_name: str) -> str:
    """Resolves short app names (e.g. chrome.exe, notepad.exe) via Windows App Paths or standard paths."""
    clean = (app_name or "").strip()
    if not clean:
        return clean
    if os.path.isabs(clean) and os.path.exists(clean):
        return clean

    # Check App Paths in Registry
    import winreg
    target_exe = clean if clean.lower().endswith(".exe") else f"{clean}.exe"
    for hkey in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        try:
            with winreg.OpenKey(hkey, rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{target_exe}") as k:
                val, _ = winreg.QueryValueEx(k, "")
                if val and os.path.exists(val):
                    return val
        except Exception:
            pass

    # Check common system paths
    for base in [
        r"C:\Program Files\Google\Chrome\Application",
        r"C:\Program Files (x86)\Google\Chrome\Application",
        r"C:\Program Files\Microsoft\Edge\Application",
        r"C:\Windows\System32",
        r"C:\Windows"
    ]:
        candidate = os.path.join(base, target_exe)
        if os.path.exists(candidate):
            return candidate

    return clean


class PowerShellExecutor:
    """
    Executes PowerShell and shell commands cleanly on Windows,
    capturing exit codes, stdout, stderr, and execution time.
    Provides desktop-aware application launching targeted to the
    active interactive window station (WinSta0\\Default).
    """

    @staticmethod
    def _is_safe_readonly_verify_command(command: str) -> Tuple[bool, str]:
        """Validates read-only internal verification PowerShell queries strictly before execution."""
        cmd_s = (command or "").strip()
        if not cmd_s:
            return False, "Empty verification command"
        cmd_l = cmd_s.lower()
        for bad in ("\r", "\n", ";", "|", "&", "`", "$", ">", "<"):
            if bad in cmd_s:
                return False, f"Disallowed syntax '{bad}' in read-only verification command"
        if re.search(
            r"\b(?:set-|remove-|start-|stop-|restart-|new-|clear-|add-content|set-content|"
            r"out-file|invoke-expression|iex|invoke-command|icm|start-process|saps|"
            r"sc(?:\.exe)?|tzutil(?:\.exe)?\s+/s|powercfg(?:\.exe)?\s+/change)\b",
            cmd_l,
        ):
            return False, "Mutating cmdlet prohibited under read-only verification capability"
        # Allow narrow read-only WMI/CIM property queries used by ActionVerifier
        if re.fullmatch(
            r"\((?:Get-WmiObject|Get-CimInstance)\s+-Namespace\s+[A-Za-z0-9_/\\]+\s+-Class\s+[A-Za-z0-9_]+\)\.[A-Za-z0-9_]+",
            cmd_s,
            flags=re.IGNORECASE,
        ):
            return True, ""
        # Otherwise defer to SemanticIntentClassifier strict read-only PowerShell validation
        try:
            from core.intent_classifier import SemanticIntentClassifier
            ok_s, err_s = SemanticIntentClassifier._check_powershell_structural_safety(cmd_s)
            if not ok_s:
                return False, err_s
            return SemanticIntentClassifier.authorize_powershell_subcommand(cmd_s, cmd_l)
        except Exception as e:
            return False, f"Read-only PowerShell verification check failed: {e}"

    @staticmethod
    def run_powershell(command: str, timeout: int = 30, cwd: Optional[str] = None) -> Dict[str, Any]:
        """
        Executes a PowerShell script or command. Requires an active internal execution capability
        (full 'shell.run_powershell' from ToolDispatcher or narrow 'shell.run_powershell.readonly'
        from ActionVerifier) before invoking powershell.exe.
        """
        from core.execution_capability import require_capability
        cap = require_capability(
            "shell.run_powershell",
            allow_readonly_op="shell.run_powershell.readonly",
        )
        if not cap.authorized:
            return {
                "success": False,
                "exit_code": -1,
                "aborted": True,
                "rejected_by_intent_guard": True,
                "stdout": "",
                "stderr": cap.reason,
                "error": cap.reason,
                "command": command,
            }
        if cap.is_readonly_only:
            ok_ro, ro_reason = PowerShellExecutor._is_safe_readonly_verify_command(command)
            if not ok_ro:
                return {
                    "success": False,
                    "exit_code": -1,
                    "aborted": True,
                    "rejected_by_intent_guard": True,
                    "stdout": "",
                    "stderr": ro_reason,
                    "error": ro_reason,
                    "command": command,
                }

        if not cwd:
            cwd = os.getcwd()

        # Wrap with UTF8 output encoding to avoid garbled Windows text
        ps_script = f"""
        [Console]::OutputEncoding = [System.Text.Encoding]::UTF8
        $OutputEncoding = [System.Text.Encoding]::UTF8
        {command}
        """

        try:
            process = subprocess.Popen(
                ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", ps_script],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                stdin=subprocess.DEVNULL,
                cwd=cwd,
                text=True,
                encoding="utf-8",
                errors="replace"
            )

            stdout, stderr = process.communicate(timeout=timeout)
            return {
                "success": process.returncode == 0,
                "exit_code": process.returncode,
                "stdout": stdout.strip(),
                "stderr": stderr.strip(),
                "command": command
            }
        except subprocess.TimeoutExpired:
            process.kill()
            return {
                "success": False,
                "exit_code": -1,
                "stdout": "",
                "stderr": f"Command timed out after {timeout} seconds",
                "command": command
            }
        except Exception as e:
            return {
                "success": False,
                "exit_code": -1,
                "stdout": "",
                "stderr": str(e),
                "command": command
            }

    DISALLOWED_SCRIPT_LAUNCH_EXTS = {
        ".ps1", ".psm1", ".psd1", ".bat", ".cmd", ".vbs", ".vbe",
        ".js", ".jse", ".wsf", ".wsh", ".hta", ".scr", ".pif", ".lnk",
        ".reg", ".msi", ".msp", ".cpl", ".dll",
        ".py", ".pyw", ".pyc", ".pyd",
    }

    DISALLOWED_LAUNCH_EXECUTABLES = {
        "cmd", "cmd.exe", "powershell", "powershell.exe", "pwsh", "pwsh.exe",
        "mshta", "mshta.exe", "wscript", "wscript.exe", "cscript", "cscript.exe",
        "rundll32", "rundll32.exe", "regsvr32", "regsvr32.exe",
        "certutil", "certutil.exe", "bitsadmin", "bitsadmin.exe",
        "msiexec", "msiexec.exe", "schtasks", "schtasks.exe",
        "reg", "reg.exe", "bash", "bash.exe", "wsl", "wsl.exe",
        "python", "python.exe", "pythonw", "pythonw.exe", "py", "py.exe",
    }

    @classmethod
    def _validate_app_target(cls, app_name_or_path: str) -> Tuple[bool, str, str]:
        """Validates an executable name, path, or URI without shell interpolation."""
        raw = (app_name_or_path or "").strip()
        if not raw:
            return False, "", "No application name or path provided"
        if (raw.startswith('"') and raw.endswith('"')) or (raw.startswith("'") and raw.endswith("'")):
            if len(raw) >= 2:
                raw = raw[1:-1].strip()
        if not raw:
            return False, "", "No application name or path provided"
        if any(ord(ch) < 32 for ch in raw):
            return False, "", "Control characters or newlines are prohibited in application name"
        for bad in (";", "|", "&", "`", "$", "<", ">", "{", "}", "'", '"'):
            if bad in raw:
                return False, "", f"Disallowed character '{bad}' in application name"
        if raw.startswith("\\\\") or raw.startswith("//"):
            return False, "", "UNC network executable paths are prohibited"
        if ".." in [seg for seg in re.split(r"[\\/]+", raw) if seg]:
            return False, "", "Path traversal ('..') is prohibited in application name"
        base_low = os.path.basename(raw.replace("/", "\\")).lower()
        stem_low = base_low[:-4] if base_low.endswith(".exe") else base_low
        if base_low in cls.DISALLOWED_LAUNCH_EXECUTABLES or stem_low in cls.DISALLOWED_LAUNCH_EXECUTABLES:
            return False, "", f"Launching restricted shell or script interpreter '{raw}' is prohibited"
        ext = os.path.splitext(raw.lower())[1]
        if ext in cls.DISALLOWED_SCRIPT_LAUNCH_EXTS:
            return False, "", f"Launching script or dangerous file type '{ext}' is prohibited"
        # Allow standard Windows '(x86)' directory segment, reject arbitrary shell parens
        cleaned_parens = re.sub(r"\(x86\)", "", raw, flags=re.IGNORECASE)
        if "(" in cleaned_parens or ")" in cleaned_parens:
            return False, "", "Parentheses are prohibited in application name"
        return True, raw, ""

    @staticmethod
    def _parse_safe_launch_argv(args_str: str) -> Tuple[bool, List[str], str]:
        """
        Parses application launch arguments into an explicit argv list suitable for shell=False
        process creation. Rejects PowerShell/cmd injection syntax, newlines, single quotes,
        semicolons, command substitutions, and nested shell invocation flags.
        """
        raw = (args_str or "").strip()
        if not raw:
            return True, [], ""
        if any(ord(ch) < 32 for ch in raw):
            return False, [], "Control characters or newlines are prohibited in launch arguments"
        for marker in ("`", "$(", "${", ";", "<", ">", "{", "}", "'"):
            if marker in raw:
                return False, [], f"Disallowed syntax '{marker}' in launch arguments"
        if "(" in raw or ")" in raw:
            return False, [], "Parentheses are prohibited in launch arguments"
        if "&&" in raw or "||" in raw or "|" in raw:
            return False, [], "Shell chaining or pipe operators are prohibited in launch arguments"

        tokens: List[str] = []
        i = 0
        n = len(raw)
        while i < n:
            while i < n and raw[i].isspace():
                i += 1
            if i >= n:
                break
            if raw[i] == '"':
                i += 1
                start = i
                while i < n and raw[i] != '"':
                    i += 1
                if i >= n:
                    return False, [], "Unclosed double quote in launch arguments"
                tok = raw[start:i]
                i += 1
                if i < n and not raw[i].isspace():
                    return False, [], "Malformed quoted token in launch arguments"
                tokens.append(tok)
            else:
                start = i
                while i < n and not raw[i].isspace():
                    if raw[i] == '"':
                        return False, [], "Mixed quote syntax in launch arguments is prohibited"
                    i += 1
                tokens.append(raw[start:i])

        for tok in tokens:
            if "$" in tok:
                return False, [], "Variable or expansion syntax '$' is prohibited in launch arguments"
            tok_l = tok.lower()
            is_http_url = bool(re.match(r"^https?://[^\s]+$", tok_l))
            if "&" in tok and not is_http_url:
                return False, [], "Command separator '&' is prohibited in non-URL arguments"
            if tok_l in ("/c", "/k", "-enc", "-encodedcommand", "-command", "-nop", "-noprofile"):
                return False, [], f"Nested shell flag '{tok}' is prohibited in launch arguments"
            if any(interp in tok_l for interp in ("cmd.exe", "powershell", "pwsh", "mshta", "wscript", "cscript", "iex ", "invoke-expression")):
                return False, [], f"Nested interpreter reference '{tok}' is prohibited in launch arguments"

        return True, tokens, ""

    @classmethod
    def launch_app(
        cls,
        app_name_or_path: str,
        args: str = "",
        target_desktop: str = "WinSta0\\Default"
    ) -> Dict[str, Any]:
        """
        Launches a Windows desktop application via explicit argv without PowerShell string interpolation.
        Routes interactive GUI processes to target_desktop ('WinSta0\\Default') via CreateProcessW
        and falls back strictly to shell=False subprocess.Popen with validated argv lists.
        Requires an active internal 'shell.launch_app' execution capability.
        """
        from core.execution_capability import require_capability
        cap = require_capability("shell.launch_app")
        if not cap.authorized:
            return {
                "success": False,
                "exit_code": -1,
                "aborted": True,
                "rejected_by_intent_guard": True,
                "stdout": "",
                "stderr": cap.reason,
                "error": cap.reason,
                "command": "",
                "interactive": False,
            }

        ok_app, app_clean, app_err = cls._validate_app_target(app_name_or_path)
        if not ok_app:
            return {
                "success": False,
                "exit_code": -1,
                "stdout": "",
                "stderr": app_err,
                "error": app_err,
                "command": "",
                "interactive": False,
            }

        ok_args, arg_list, arg_err = cls._parse_safe_launch_argv(args)
        if not ok_args:
            return {
                "success": False,
                "exit_code": -1,
                "stdout": "",
                "stderr": arg_err,
                "error": arg_err,
                "command": "",
                "interactive": False,
            }

        # URIs (e.g. ms-settings:..., https://...) launched strictly via explorer.exe argv list with shell=False
        app_low = app_clean.lower()
        is_drive_path = len(app_clean) >= 2 and app_clean[0].isalpha() and app_clean[1] == ":"
        is_uri_candidate = bool(re.match(r"^[a-z][a-z0-9+\-.]*:", app_low)) and not is_drive_path and not os.path.exists(app_clean)
        if is_uri_candidate:
            if app_low.startswith("ms-settings:"):
                if not re.match(r"^ms-settings:[a-z0-9\-]{1,64}$", app_low):
                    err_uri = f"Malformed ms-settings URI '{app_clean}'"
                    return {"success": False, "exit_code": -1, "stdout": "", "stderr": err_uri, "error": err_uri, "command": "", "interactive": False}
                if arg_list:
                    err_uri_args = "Arguments are prohibited when launching ms-settings URIs"
                    return {"success": False, "exit_code": -1, "stdout": "", "stderr": err_uri_args, "error": err_uri_args, "command": "", "interactive": False}
            elif re.match(r"^https?://[^\s]+$", app_low):
                if arg_list:
                    err_uri_args = "Extra arguments are prohibited when launching a URI target"
                    return {"success": False, "exit_code": -1, "stdout": "", "stderr": err_uri_args, "error": err_uri_args, "command": "", "interactive": False}
            else:
                err_scheme = f"Unsupported URI scheme '{app_clean}'"
                return {"success": False, "exit_code": -1, "stdout": "", "stderr": err_scheme, "error": err_scheme, "command": "", "interactive": False}

            argv_uri = ["explorer.exe", app_clean]
            try:
                proc = subprocess.Popen(
                    argv_uri,
                    shell=False,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    stdin=subprocess.DEVNULL,
                )
                return {
                    "success": True,
                    "exit_code": 0,
                    "pid": proc.pid,
                    "interactive": True,
                    "desktop": target_desktop,
                    "argv": argv_uri,
                    "command": subprocess.list2cmdline(argv_uri),
                    "stdout": f"Launched URI '{app_clean}' safely via explorer.exe (PID {proc.pid})",
                    "stderr": "",
                }
            except Exception as e:
                return {
                    "success": False,
                    "exit_code": -1,
                    "interactive": False,
                    "desktop": target_desktop,
                    "argv": argv_uri,
                    "command": subprocess.list2cmdline(argv_uri),
                    "stdout": "",
                    "stderr": str(e),
                    "error": str(e),
                }

        # Resolve app paths (e.g. chrome.exe -> C:\Program Files\Google\Chrome\Application\chrome.exe)
        resolved_path = resolve_app_path(app_clean)
        ok_res, resolved_clean, res_err = cls._validate_app_target(resolved_path)
        if not ok_res:
            return {
                "success": False,
                "exit_code": -1,
                "stdout": "",
                "stderr": res_err,
                "error": res_err,
                "command": "",
                "interactive": False,
            }

        argv = [resolved_clean, *arg_list]
        cmd_line = subprocess.list2cmdline(argv)

        # Attempt explicit desktop placement via CreateProcessW
        kernel32 = ctypes.windll.kernel32
        si = STARTUPINFOW()
        si.cb = ctypes.sizeof(STARTUPINFOW)
        si.lpDesktop = target_desktop
        pi = PROCESS_INFORMATION()

        ok = kernel32.CreateProcessW(
            None,
            cmd_line,
            None,
            None,
            False,
            0,
            None,
            None,
            ctypes.byref(si),
            ctypes.byref(pi)
        )

        if ok:
            pid = int(pi.dwProcessId)
            kernel32.CloseHandle(pi.hThread)
            kernel32.CloseHandle(pi.hProcess)
            return {
                "success": True,
                "exit_code": 0,
                "pid": pid,
                "interactive": True,
                "desktop": target_desktop,
                "argv": argv,
                "stdout": f"Spawned process {pid} on interactive desktop '{target_desktop}'",
                "stderr": "",
                "command": cmd_line,
            }

        err = kernel32.GetLastError()
        if err == 5:  # ERROR_ACCESS_DENIED
            return {
                "success": False,
                "exit_code": 5,
                "interactive": False,
                "desktop": target_desktop,
                "argv": argv,
                "stdout": "",
                "stderr": f"CreateProcessW access denied (error 5) targeting desktop '{target_desktop}'. Insufficient privileges to cross desktops.",
                "command": cmd_line,
                "error": f"Access denied to interactive desktop '{target_desktop}'",
            }

        # Direct shell=False argv fallback (strictly no PowerShell Start-Process interpolation)
        try:
            proc = subprocess.Popen(
                argv,
                shell=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                stdin=subprocess.DEVNULL,
            )
            return {
                "success": True,
                "exit_code": 0,
                "pid": proc.pid,
                "interactive": False,
                "desktop": "inherited",
                "argv": argv,
                "stdout": f"Spawned process {proc.pid} via shell=False argv",
                "stderr": "",
                "command": cmd_line,
                "warning": f"CreateProcessW on '{target_desktop}' returned error code {err}; fell back to direct shell=False Popen",
            }
        except Exception as e:
            return {
                "success": False,
                "exit_code": -1,
                "interactive": False,
                "desktop": "inherited",
                "argv": argv,
                "stdout": "",
                "stderr": str(e),
                "error": str(e),
                "command": cmd_line,
            }


shell = PowerShellExecutor()
