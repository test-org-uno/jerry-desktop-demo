import hashlib
import os
import re
import json
import secrets
import time
import subprocess
import threading
from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Dict, Any, List, Optional, Set
import win32gui
import win32clipboard

from core.perception import perception
from core.actions import actions
from core.shell import shell
from core.verifier import verifier
from core.execution_capability import dispatcher_capability_scope, require_capability

# The JSON schemas for tools provided to the LLM (compacted to optimize token consumption)
TOOL_DEFINITIONS = [
    {
        "type": "function",
        "function": {
            "name": "get_screen_state",
            "description": "Get active window, system stats, and open windows without screenshots.",
            "parameters": {
                "type": "object",
                "properties": {
                    "include_all_windows": {
                        "type": "boolean",
                        "description": "Include list of visible open windows."
                    }
                }
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "inspect_window_elements",
            "description": "Inspect UIA controls (buttons, headings, links, text) for a valid HWND directly without switch_to_window.",
            "parameters": {
                "type": "object",
                "properties": {
                    "hwnd": {
                        "type": "integer",
                        "description": "Explicit target HWND (uses active session target if omitted)."
                    },
                    "max_elements": {
                        "type": "integer",
                        "description": "Max controls to return (default 35)."
                    }
                }
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "click_element_or_coords",
            "description": "Click a UI element by name or coordinates in an explicit non-protected HWND.",
            "parameters": {
                "type": "object",
                "properties": {
                    "hwnd": {"type": "integer", "description": "Explicit non-protected target HWND."},
                    "x": {"type": "integer", "description": "Screen X (or window-relative if relative=true)."},
                    "y": {"type": "integer", "description": "Screen Y (or window-relative if relative=true)."},
                    "relative": {"type": "boolean", "description": "Coordinates are client-relative."},
                    "element_name": {"type": "string", "description": "UI element name/text."},
                    "button": {"type": "string", "enum": ["left", "right"], "description": "Mouse button."},
                    "double_click": {"type": "boolean", "description": "Double click."}
                }
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "type_text",
            "description": "Type exact text into the focused non-protected target window.",
            "parameters": {
                "type": "object",
                "properties": {
                    "text": {"type": "string", "description": "Text to type."},
                    "press_enter_after": {"type": "boolean", "description": "Press Enter after typing."},
                    "hwnd": {"type": "integer", "description": "Target HWND."}
                },
                "required": ["text"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "press_hotkey",
            "description": "Press a key shortcut combination (e.g. ['ctrl', 's'], ['enter']).",
            "parameters": {
                "type": "object",
                "properties": {
                    "keys": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Keys to combine."
                    },
                    "hwnd": {"type": "integer", "description": "Target HWND."}
                },
                "required": ["keys"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "switch_to_window",
            "description": "Bring an unfocused or background window to foreground by title substring or HWND when focus is needed.",
            "parameters": {
                "type": "object",
                "properties": {
                    "title_query": {"type": "string", "description": "Title substring."},
                    "hwnd": {"type": "integer", "description": "Exact HWND."}
                }
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "manage_window",
            "description": "Minimize, maximize, restore, or close a non-protected window.",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["minimize", "maximize", "restore", "close"],
                        "description": "Window action."
                    },
                    "title_query": {"type": "string", "description": "Window title substring."},
                    "hwnd": {"type": "integer", "description": "Target HWND."}
                },
                "required": ["action"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "run_powershell",
            "description": "Run a PowerShell command/script; exit code 0 alone does not prove end state.",
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {"type": "string", "description": "PowerShell command."},
                    "timeout": {"type": "integer", "description": "Timeout seconds (default 30)."}
                },
                "required": ["command"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "launch_application",
            "description": "Launch app or URI; binds HWND, may reuse window, and verifies URL independently of window title.",
            "parameters": {
                "type": "object",
                "properties": {
                    "app_name": {"type": "string", "description": "Executable name, path, or URI."},
                    "args": {"type": "string", "description": "Optional CLI arguments or URL."},
                    "force_new": {"type": "boolean", "description": "Force spawning a new process."}
                },
                "required": ["app_name"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "control_system_setting",
            "description": "Control Bluetooth, Wi-Fi, or system volume.",
            "parameters": {
                "type": "object",
                "properties": {
                    "setting": {
                        "type": "string",
                        "enum": ["bluetooth", "wifi", "volume_mute", "volume_up", "volume_down"],
                        "description": "Setting name."
                    },
                    "action": {
                        "type": "string",
                        "enum": ["on", "off", "toggle", "increase", "decrease", "mute", "unmute"],
                        "description": "Action."
                    }
                },
                "required": ["setting", "action"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "set_power_timeout",
            "description": "Set AC/DC display or sleep timeout (minutes).",
            "parameters": {
                "type": "object",
                "properties": {
                    "setting": {
                        "type": "string",
                        "enum": ["monitor_timeout_ac", "monitor_timeout_dc", "standby_timeout_ac", "standby_timeout_dc"],
                        "description": "Timeout key."
                    },
                    "minutes": {
                        "type": "integer",
                        "description": "Minutes (0=Never)."
                    }
                },
                "required": ["setting", "minutes"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "set_timezone",
            "description": "Set Windows timezone ID and verify via readback.",
            "parameters": {
                "type": "object",
                "properties": {
                    "timezone_id": {
                        "type": "string",
                        "description": "Timezone ID."
                    }
                },
                "required": ["timezone_id"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "manage_service",
            "description": "Start a Windows service or set startup type.",
            "parameters": {
                "type": "object",
                "properties": {
                    "service_name": {
                        "type": "string",
                        "description": "Service name."
                    },
                    "operation": {
                        "type": "string",
                        "enum": ["start", "set_startup_type"],
                        "description": "Operation."
                    },
                    "startup_type": {
                        "type": "string",
                        "enum": ["Automatic", "Manual"],
                        "description": "Startup type."
                    }
                },
                "required": ["service_name", "operation"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "clipboard_action",
            "description": "Read or write text in the Windows clipboard.",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["get", "set"],
                        "description": "'get' or 'set'."
                    },
                    "text": {"type": "string", "description": "Text to copy (when action='set')."}
                },
                "required": ["action"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "create_directory",
            "description": "Create a filesystem directory (supports 'Desktop/...').",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Directory path."}
                },
                "required": ["path"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "write_file",
            "description": "Write exact text to a file (ensures parent dirs and verifies content).",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "File path."},
                    "content": {"type": "string", "description": "Exact text content."},
                    "overwrite": {"type": "boolean", "description": "Overwrite existing file (default true)."}
                },
                "required": ["path", "content"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "verify_file_content",
            "description": "Read back and verify file existence, path, and exact contents.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "File path."},
                    "expected_content": {"type": "string", "description": "Expected exact text."},
                    "expected_lines": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Expected ordered lines."
                    }
                },
                "required": ["path"]
            }
        }
    }
]


@dataclass
class _ExecutionLease:
    """Single-use dispatcher-issued execution context checked by tool handlers."""
    invocation_id: str
    tool_name: str
    args_digest: str
    authority_prompt_hash: str
    decision: Any
    consumed: bool = False


class ToolDispatcher:
    """Dispatches tool calls to native Windows handlers with session target tracking and launch idempotency."""
    _typed_history: List[str] = []
    _launched_instances: Dict[str, Dict[str, Any]] = {}
    _launch_lock: threading.Lock = threading.Lock()
    _active_target_hwnd: Optional[int] = None
    _active_target_app: Optional[str] = None
    _active_target_pid: Optional[int] = None
    _auth_state: threading.local = threading.local()
    _consumed_invocation_ids: Set[str] = set()
    _consumed_invocation_order: deque = deque()
    _lease_lock: threading.Lock = threading.Lock()
    _MAX_CONSUMED_LEASES: int = 4096

    @classmethod
    @contextmanager
    def model_turn_scope(cls):
        """Marks the current thread as inside a model-driven execution turn (disables test-only bypass)."""
        depth = getattr(cls._auth_state, "model_turn_depth", 0)
        cls._auth_state.model_turn_depth = depth + 1
        try:
            yield
        finally:
            cls._auth_state.model_turn_depth = max(0, getattr(cls._auth_state, "model_turn_depth", 1) - 1)

    @classmethod
    def is_in_model_turn(cls) -> bool:
        return getattr(cls._auth_state, "model_turn_depth", 0) > 0

    @classmethod
    @contextmanager
    def test_bypass_scope(cls):
        """Narrow explicit test-harness opt-in allowing bypass_authorization=True outside model turns."""
        if cls.is_in_model_turn():
            raise RuntimeError("test_bypass_scope is prohibited during model-driven execution")
        depth = getattr(cls._auth_state, "test_bypass_depth", 0)
        cls._auth_state.test_bypass_depth = depth + 1
        try:
            yield
        finally:
            cls._auth_state.test_bypass_depth = max(0, getattr(cls._auth_state, "test_bypass_depth", 1) - 1)

    @classmethod
    def is_in_test_bypass_scope(cls) -> bool:
        return getattr(cls._auth_state, "test_bypass_depth", 0) > 0 and not cls.is_in_model_turn()

    @staticmethod
    def _compute_args_digest(tool_name: str, arguments: Dict[str, Any]) -> str:
        payload = {"tool_name": str(tool_name or ""), "arguments": arguments}
        return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode("utf-8", errors="replace")).hexdigest()

    @classmethod
    def _record_consumed_invocation(cls, invocation_id: str) -> bool:
        """Atomically records a single-use invocation_id; returns False if already consumed."""
        with cls._lease_lock:
            if invocation_id in cls._consumed_invocation_ids:
                return False
            cls._consumed_invocation_ids.add(invocation_id)
            cls._consumed_invocation_order.append(invocation_id)
            while len(cls._consumed_invocation_order) > cls._MAX_CONSUMED_LEASES:
                oldest = cls._consumed_invocation_order.popleft()
                cls._consumed_invocation_ids.discard(oldest)
            return True

    @classmethod
    def _mint_execution_lease(cls, decision: Any, tool_name: str, arguments: Dict[str, Any]) -> _ExecutionLease:
        from core.plan_scope_authorizer import AuthorizationDecision
        if not isinstance(decision, AuthorizationDecision) or not decision.authorized:
            raise PermissionError("Cannot mint execution lease for unauthorized or malformed decision")
        inv_id = str(getattr(decision, "invocation_id", "") or "").strip()
        if not inv_id:
            raise PermissionError("AuthorizationDecision is missing invocation_id")
        with cls._lease_lock:
            if inv_id in cls._consumed_invocation_ids:
                raise PermissionError(f"Replay detected for invocation_id '{inv_id}'")
        if str(decision.tool_name or "") != str(tool_name or ""):
            raise PermissionError(f"Tool mismatch in execution lease: expected '{decision.tool_name}', got '{tool_name}'")
        lease = _ExecutionLease(
            invocation_id=inv_id,
            tool_name=str(tool_name),
            args_digest=cls._compute_args_digest(tool_name, arguments),
            authority_prompt_hash=str(getattr(decision, "authority_prompt_hash", "") or ""),
            decision=decision,
            consumed=False,
        )
        cls._auth_state.active_lease = lease
        return lease

    @classmethod
    def _clear_active_lease(cls):
        cls._auth_state.active_lease = None

    @classmethod
    def _require_execution_lease(cls, tool_name: str, args: Any) -> Optional[Dict[str, Any]]:
        """
        Revalidates and atomically consumes the dispatcher-issued single-use execution lease
        inside every tool handler before performing any system or observation side effects.
        Returns None when authorized, or a fail-closed rejection dictionary on mismatch/bypass.
        """
        from core.plan_scope_authorizer import AuthorizationDecision

        def _deny(reason: str) -> Dict[str, Any]:
            denied = AuthorizationDecision(
                authorized=False,
                reason=reason,
                tool_name=tool_name,
                authorization_source="safety_boundary",
            )
            return {
                "success": False,
                "verified": False,
                "aborted": True,
                "rejected_by_intent_guard": True,
                "authorization": denied.to_dict(),
                "error": f"Handler rejected execution: {reason}",
            }

        if not isinstance(args, dict):
            return _deny("Malformed handler arguments: expected dictionary")
        if any(k in args for k in ("authorization", "_authorization", "bypass_authorization")):
            return _deny("Spoofed authorization metadata in handler arguments is prohibited")

        lease: Optional[_ExecutionLease] = getattr(cls._auth_state, "active_lease", None)
        if not isinstance(lease, _ExecutionLease):
            return _deny("Direct handler invocation prohibited: missing dispatcher execution lease")
        if lease.consumed:
            return _deny("Execution lease replay prohibited: lease already consumed")
        if lease.tool_name != tool_name:
            return _deny(f"Tool substitution detected: lease is bound to '{lease.tool_name}', not '{tool_name}'")

        dec = lease.decision
        if not isinstance(dec, AuthorizationDecision) or not dec.authorized:
            return _deny("Execution lease does not carry a valid authorized decision")
        if dec.tool_name != tool_name or getattr(dec, "invocation_id", "") != lease.invocation_id:
            return _deny("Execution lease decision identity mismatch")

        if dec.authorization_source == "bypass":
            if cls.is_in_model_turn() or not cls.is_in_test_bypass_scope():
                return _deny("Bypass execution lease outside explicit test harness is prohibited")
        else:
            if dec.authority_source != "user_prompt" or not dec.authority_prompt_hash:
                return _deny("Execution lease missing authoritative user_prompt provenance")
            if lease.authority_prompt_hash != dec.authority_prompt_hash:
                return _deny("Execution lease prompt hash mismatch")
            prov = dec.provenance
            if prov.get("decision_origin") != "plan_scope_authorizer" or prov.get("invocation_id") != lease.invocation_id:
                return _deny("Execution lease provenance integrity check failed")

        actual_digest = cls._compute_args_digest(tool_name, args)
        if lease.args_digest != actual_digest:
            return _deny("Argument substitution detected between authorization and handler execution")

        # Mark lease consumed immediately to prevent reuse/replay
        lease.consumed = True
        if not cls._record_consumed_invocation(lease.invocation_id):
            return _deny("Invocation ID replay prohibited")

        return None

    @classmethod
    @contextmanager
    def authorization_context(
        cls,
        user_prompt: Optional[str] = None,
        outcome_plan: Optional[Any] = None,
        completed_subgoal_ids: Optional[List[str]] = None,
        executed_tools: Optional[List[str]] = None,
    ):
        """Binds authorization context to the current thread for ToolDispatcher.execute calls."""
        stack = getattr(cls._auth_state, "ctx_stack", None)
        if stack is None:
            stack = []
            cls._auth_state.ctx_stack = stack
        stack.append({
            "user_prompt": user_prompt,
            "outcome_plan": outcome_plan,
            "completed_subgoal_ids": completed_subgoal_ids,
            "executed_tools": executed_tools,
        })
        try:
            yield
        finally:
            if stack:
                stack.pop()

    @classmethod
    def _get_current_auth_context(cls) -> Optional[Dict[str, Any]]:
        stack = getattr(cls._auth_state, "ctx_stack", None)
        if stack:
            return stack[-1]
        return None

    @classmethod
    def reset_session_state(cls):
        cls._typed_history = []
        cls._launched_instances = {}
        cls._active_target_hwnd = None
        cls._active_target_app = None
        cls._active_target_pid = None

    @classmethod
    def reset_typing_history(cls):
        cls._typed_history = []

    @classmethod
    def get_active_target_hwnd(cls) -> Optional[int]:
        if cls._active_target_hwnd:
            if win32gui.IsWindow(cls._active_target_hwnd) and not actions.is_forbidden_input_target(cls._active_target_hwnd):
                return cls._active_target_hwnd
            cls._active_target_hwnd = None
        return None

    @classmethod
    def get_active_target_info(cls) -> Dict[str, Any]:
        return {
            "hwnd": cls.get_active_target_hwnd(),
            "app": cls._active_target_app,
            "pid": cls._active_target_pid
        }

    @classmethod
    def set_active_target(cls, hwnd: Optional[int], app_name: Optional[str] = None, pid: Optional[int] = None):
        if hwnd and win32gui.IsWindow(hwnd) and not actions.is_forbidden_input_target(hwnd):
            cls._active_target_hwnd = int(hwnd)
            if app_name:
                cls._active_target_app = str(app_name)
            if pid:
                cls._active_target_pid = int(pid)
        else:
            cls._active_target_hwnd = None

    @classmethod
    def clear_active_target(cls):
        cls._active_target_hwnd = None
        cls._active_target_app = None
        cls._active_target_pid = None

    @classmethod
    def get_launched_instances(cls) -> Dict[str, Dict[str, Any]]:
        return dict(cls._launched_instances)

    @classmethod
    def execute(
        cls,
        tool_name: str,
        arguments: Dict[str, Any],
        user_prompt: Optional[str] = None,
        outcome_plan: Optional[Any] = None,
        bypass_authorization: bool = False,
        completed_subgoal_ids: Optional[List[str]] = None,
        executed_tools: Optional[List[str]] = None,
    ) -> Any:
        """
        Executes a tool with fail-closed plan-scope and safety authorization enforcement.

        Args:
            tool_name: Name of tool from TOOL_DEFINITIONS.
            arguments: Arguments dictionary for the tool handler.
            user_prompt: Original user intent string (or supplied via authorization_context).
            outcome_plan: Active OutcomePlan from OutcomeReasoner (or supplied via authorization_context).
            bypass_authorization: Explicit flag reserved strictly for isolated unit testing outside model turns.
            completed_subgoal_ids: Optional list of completed subgoal IDs.
            executed_tools: Optional list of tools already executed in this turn.
        """
        try:
            handler = getattr(cls, f"_tool_{tool_name}", None)
            if not handler:
                return {"error": f"Tool '{tool_name}' not found."}

            from core.plan_scope_authorizer import plan_scope_authorizer, AuthorizationDecision

            if not isinstance(arguments, dict):
                denied = AuthorizationDecision(
                    authorized=False,
                    reason="Malformed tool arguments: expected dictionary",
                    tool_name=tool_name,
                    authorization_source="safety_boundary",
                )
                return {
                    "success": False,
                    "verified": False,
                    "rejected_by_intent_guard": True,
                    "authorization": denied.to_dict(),
                    "error": f"Tool call rejected by dispatcher: {denied.reason}",
                }

            if bypass_authorization:
                if cls.is_in_model_turn() or not cls.is_in_test_bypass_scope():
                    reason_bypass = (
                        "bypass_authorization=True is prohibited during model-driven execution"
                        if cls.is_in_model_turn()
                        else "bypass_authorization=True is prohibited outside explicit test_bypass_scope"
                    )
                    denied = AuthorizationDecision(
                        authorized=False,
                        reason=reason_bypass,
                        tool_name=tool_name,
                        authorization_source="safety_boundary",
                    )
                    return {
                        "success": False,
                        "verified": False,
                        "rejected_by_intent_guard": True,
                        "authorization": denied.to_dict(),
                        "error": f"Tool call rejected by dispatcher: {denied.reason}",
                    }
                inv_id = secrets.token_hex(12)
                args_dig = cls._compute_args_digest(tool_name, arguments)
                bypass_decision = AuthorizationDecision(
                    authorized=True,
                    reason="Isolated test bypass enabled inside explicit test_bypass_scope",
                    tool_name=tool_name,
                    invocation_id=inv_id,
                    authorization_source="bypass",
                    argument_constraints=arguments,
                    provenance={"invocation_id": inv_id, "args_digest": args_dig},
                )
                cls._mint_execution_lease(bypass_decision, tool_name, arguments)
                try:
                    result = handler(arguments)
                finally:
                    cls._clear_active_lease()
                if isinstance(result, dict):
                    result["authorization"] = bypass_decision.to_dict()
                return result

            ctx = cls._get_current_auth_context() or {}
            eff_prompt = user_prompt if user_prompt is not None else ctx.get("user_prompt")
            eff_plan = outcome_plan if outcome_plan is not None else ctx.get("outcome_plan")
            eff_completed = completed_subgoal_ids if completed_subgoal_ids is not None else ctx.get("completed_subgoal_ids")
            eff_executed = executed_tools if executed_tools is not None else ctx.get("executed_tools")

            # Fail closed when authoritative user_prompt is missing, empty, or malformed
            if not isinstance(eff_prompt, str) or not eff_prompt.strip():
                reason_msg = (
                    "Missing authorization context: user_prompt is required"
                    if (eff_prompt is None and eff_plan is None)
                    else "Missing or invalid authoritative user_prompt: OutcomePlan alone cannot authorize execution"
                )
                denied = AuthorizationDecision(
                    authorized=False,
                    reason=reason_msg,
                    tool_name=tool_name,
                    authorization_source="safety_boundary",
                )
                return {
                    "success": False,
                    "verified": False,
                    "rejected_by_intent_guard": True,
                    "authorization": denied.to_dict(),
                    "error": f"Tool call rejected by dispatcher: {denied.reason}",
                }

            auth_decision = plan_scope_authorizer.authorize_tool_call(
                tool_name=tool_name,
                arguments=arguments,
                user_prompt=eff_prompt,
                outcome_plan=eff_plan,
                completed_subgoal_ids=eff_completed,
                executed_tools=eff_executed,
            )
            if not auth_decision.authorized:
                return {
                    "success": False,
                    "verified": False,
                    "rejected_by_intent_guard": True,
                    "authorization": auth_decision.to_dict(),
                    "error": f"Tool call rejected by dispatcher: {auth_decision.reason}",
                }

            cls._mint_execution_lease(auth_decision, tool_name, arguments)
            try:
                result = handler(arguments)
            finally:
                cls._clear_active_lease()
            if isinstance(result, dict):
                # Authoritatively overwrite any handler-supplied authorization field
                result["authorization"] = auth_decision.to_dict()
            return result
        except Exception as e:
            return {"error": f"Execution error in '{tool_name}': {str(e)}"}

    @classmethod
    def execute_with_authorization(
        cls,
        tool_name: str,
        arguments: Dict[str, Any],
        user_prompt: str,
        outcome_plan: Optional[Any] = None,
        completed_subgoal_ids: Optional[List[str]] = None,
        executed_tools: Optional[List[str]] = None,
    ) -> Any:
        """Explicit entry point requiring authorization evaluation."""
        return cls.execute(
            tool_name=tool_name,
            arguments=arguments,
            user_prompt=user_prompt,
            outcome_plan=outcome_plan,
            bypass_authorization=False,
            completed_subgoal_ids=completed_subgoal_ids,
            executed_tools=executed_tools,
        )

    @classmethod
    def _tool_get_screen_state(cls, args: Dict[str, Any]) -> Dict[str, Any]:
        lease_err = cls._require_execution_lease("get_screen_state", args)
        if lease_err:
            return lease_err
        include_all = args.get("include_all_windows", False)
        active = perception.get_active_window()
        status = perception.get_system_status()
        if isinstance(active, dict) and active.get("hwnd"):
            try:
                if actions.is_forbidden_input_target(int(active["hwnd"])):
                    active = {
                        "hwnd": active.get("hwnd"),
                        "title": "[Protected Application]",
                        "process_name": active.get("process_name"),
                        "protected": True,
                    }
            except Exception:
                pass
        res = {
            "active_window": active,
            "system_overview": status
        }
        if include_all:
            raw_wins = perception.list_visible_windows()
            compact_wins = []
            for w in raw_wins:
                wh = w.get("hwnd")
                try:
                    if wh and actions.is_forbidden_input_target(int(wh)):
                        continue
                except Exception:
                    pass
                title = str(w.get("title") or "")
                compact_wins.append({
                    "hwnd": wh,
                    "title": title if len(title) <= 60 else title[:57] + "...",
                    "process_name": w.get("process_name"),
                    "state": w.get("state"),
                })
            res["visible_windows"] = compact_wins

        active_title = str(active.get("title") or "").strip() if isinstance(active, dict) else ""
        active_hwnd = active.get("hwnd") if isinstance(active, dict) else None
        active_proc = str(active.get("process_name") or "").strip() if isinstance(active, dict) else ""
        res_str = str(status.get("screen_resolution") or "").strip() if isinstance(status, dict) else ""
        evidence_observed = bool(active or status)

        ev_parts = ["Observed desktop screen state"]
        if active_title:
            ev_parts.append(f"Active window: '{active_title[:80]}' [{active_proc or 'unknown'}, HWND {active_hwnd}]")
        if res_str:
            ev_parts.append(f"Resolution: {res_str}")
        ev_text = "; ".join(ev_parts)
        verif_target = "Desktop screen state"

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

    @classmethod
    def _tool_inspect_window_elements(cls, args: Dict[str, Any]) -> Dict[str, Any]:
        lease_err = cls._require_execution_lease("inspect_window_elements", args)
        if lease_err:
            return lease_err
        target_hwnd = args.get("hwnd") or cls.get_active_target_hwnd()
        max_elems = args.get("max_elements", 35)
        if not target_hwnd:
            err_msg = "Inspect aborted: explicit target hwnd or active non-protected session target is required; foreground fallback is disabled."
            return {
                "success": False,
                "verified": False,
                "observation_success": False,
                "evidence_observed": False,
                "elements": [],
                "error": err_msg,
                "verification_target": "UI inspection",
                "evidence": err_msg,
                "verification": {
                    "verified": False,
                    "type": "verification_failed",
                    "observation_success": False,
                    "evidence_observed": False,
                    "end_state_verified": False,
                    "target": "UI inspection",
                    "evidence": err_msg,
                },
            }
        return perception.get_ui_elements(hwnd=int(target_hwnd), max_elements=max_elems)

    @classmethod
    def _tool_click_element_or_coords(cls, args: Dict[str, Any]) -> Dict[str, Any]:
        lease_err = cls._require_execution_lease("click_element_or_coords", args)
        if lease_err:
            return lease_err
        x = args.get("x")
        y = args.get("y")
        elem_name = args.get("element_name")
        button = args.get("button", "left")
        double_click = bool(args.get("double_click", False))
        relative = bool(args.get("relative", False))

        # Strictly require explicit hwnd OR established non-protected session active target.
        # NEVER fall back to perception.get_foreground_window().
        target_hwnd = args.get("hwnd") or cls.get_active_target_hwnd()
        hwnd_check = actions.validate_mouse_target_hwnd(target_hwnd, "Click")
        if not hwnd_check.get("valid"):
            return {
                "success": False,
                "aborted": True,
                "verified": False,
                "error": hwnd_check["error"],
                "verification_target": "Mouse Click Target",
                "evidence": hwnd_check["error"]
            }
        hwnd_int = hwnd_check["hwnd"]

        # Get the consumed lease for capability scope
        lease: Optional[_ExecutionLease] = getattr(cls._auth_state, "active_lease", None)
        if not isinstance(lease, _ExecutionLease):
            return {"success": False, "aborted": True, "verified": False, "error": "Missing execution lease for capability scope"}

        if elem_name:
            # Never fall through to raw coordinates if element lookup/invocation fails
            with dispatcher_capability_scope(lease, frozenset({"actions.uia_invoke", "actions.mouse"})):
                res = actions.invoke_element_by_name(hwnd_int, elem_name)
            ok = bool(res.get("success")) if isinstance(res, dict) else bool(res)
            err = res.get("error", "") if isinstance(res, dict) else ""
            method = res.get("method", "uia_invoke") if isinstance(res, dict) else "uia_invoke"
            if ok:
                ev = f"Verified click/invoke on element '{elem_name}' in HWND {hwnd_int} via {method}"
                return {
                    "success": True,
                    "verified": True,
                    "hwnd": hwnd_int,
                    "method": method,
                    "message": f"Clicked element matching '{elem_name}'",
                    "verification_target": f"Element '{elem_name}' (HWND {hwnd_int})",
                    "evidence": ev
                }
            return {
                "success": False,
                "aborted": True,
                "verified": False,
                "hwnd": hwnd_int,
                "error": err or f"Click aborted: element '{elem_name}' failed in target HWND {hwnd_int}.",
                "verification_target": f"Element '{elem_name}' (HWND {hwnd_int})",
                "evidence": err or f"Click aborted for element '{elem_name}'"
            }

        if x is not None and y is not None:
            with dispatcher_capability_scope(lease, frozenset({"actions.mouse"})):
                res = actions.click_at(
                    int(x),
                    int(y),
                    button=button,
                    double_click=double_click,
                    target_hwnd=hwnd_int,
                    relative=relative
                )
            ok = bool(res.get("success")) if isinstance(res, dict) else False
            if ok:
                sx = res.get("x", x)
                sy = res.get("y", y)
                ev = f"Verified {button} click at ({sx}, {sy}) on target HWND {hwnd_int}"
                return {
                    "success": True,
                    "verified": True,
                    "hwnd": hwnd_int,
                    "x": sx,
                    "y": sy,
                    "method": res.get("method", "verified_mouse_click"),
                    "message": f"Clicked at coordinates ({sx}, {sy})",
                    "verification_target": f"Mouse Click (HWND {hwnd_int})",
                    "evidence": ev
                }
            err = res.get("error", f"Click aborted at ({x}, {y}).") if isinstance(res, dict) else "Click aborted."
            return {
                "success": False,
                "aborted": True,
                "verified": False,
                "hwnd": hwnd_int,
                "error": err,
                "verification_target": f"Mouse Click (HWND {hwnd_int})",
                "evidence": err
            }

        return {
            "success": False,
            "aborted": True,
            "verified": False,
            "error": "Must provide either element_name or (x, y) coordinates."
        }

    @classmethod
    def _tool_type_text(cls, args: Dict[str, Any]) -> Dict[str, Any]:
        lease_err = cls._require_execution_lease("type_text", args)
        if lease_err:
            return lease_err
        text = args.get("text", "")
        press_enter = args.get("press_enter_after", False)
        target_hwnd = args.get("hwnd") or cls.get_active_target_hwnd()

        lease: Optional[_ExecutionLease] = getattr(cls._auth_state, "active_lease", None)
        if not isinstance(lease, _ExecutionLease) or not lease.consumed:
            return {
                "success": False,
                "aborted": True,
                "verified": False,
                "typed_length": 0,
                "enter_pressed": False,
                "error": "Missing or invalid execution lease for capability scope",
            }

        # Closed-loop hybrid input delivery with strict target tracking and focus guarding
        with dispatcher_capability_scope(lease, frozenset({"actions.keyboard"})):
            deliv = actions.deliver_text_input(text=text, press_enter_after=press_enter, target_hwnd=target_hwnd)

        if not deliv.get("success"):
            return {
                "success": False,
                "verified": False,
                "typed_length": deliv.get("typed_length", 0),
                "enter_pressed": False,
                "error": deliv.get("error", "Input delivery failed."),
                "verification_target": "Text Input",
                "evidence": deliv.get("error", "Input delivery failed.")
            }

        # Independently verify that newly entered text is present and previous text preserved
        prior_entries = list(cls._typed_history)
        v = verifier.verify_text_input(expected_text=text, prior_texts=prior_entries)
        if v["verified"]:
            cls._typed_history.append(text)

        method = deliv.get("method", "send_input")
        if deliv.get("method") == "uia_value_pattern" and deliv.get("verified"):
            v["verified"] = True
            v["evidence"] = f"Verified via UIA ValuePattern in '{deliv.get('control_name', 'Document')}': {repr(deliv.get('readback', ''))[:60]}"

        return {
            "success": v["verified"],
            "typed_length": len(text),
            "enter_pressed": deliv.get("enter_pressed", False),
            "method": method,
            "verified": v["verified"],
            "verification_target": v["target"],
            "evidence": v["evidence"],
            "verification": v
        }

    @classmethod
    def _tool_press_hotkey(cls, args: Dict[str, Any]) -> Dict[str, Any]:
        lease_err = cls._require_execution_lease("press_hotkey", args)
        if lease_err:
            return lease_err
        keys = args.get("keys", [])
        target_hwnd = args.get("hwnd") or cls.get_active_target_hwnd()
        if not keys:
            return {"success": False, "error": "No keys provided"}
        lease: Optional[_ExecutionLease] = getattr(cls._auth_state, "active_lease", None)
        if not isinstance(lease, _ExecutionLease) or not lease.consumed:
            return {"success": False, "aborted": True, "verified": False, "error": "Missing or invalid execution lease for capability scope"}
        with dispatcher_capability_scope(lease, frozenset({"actions.keyboard"})):
            res = actions.press_hotkey(*keys, target_hwnd=target_hwnd)
        if not res.get("success"):
            return {
                "success": False,
                "verified": False,
                "error": res.get("error", "Hotkey failed."),
                "verification_target": f"Hotkey {keys}",
                "evidence": res.get("error", "Hotkey failed.")
            }
        ev_hk = f"Dispatched keystroke sequence: {' + '.join(keys)} (no independent end-state verification)"
        return {
            "success": True,
            "pressed": keys,
            "verified": False,
            "verification_target": f"Hotkey {keys}",
            "evidence": ev_hk,
            "verification": {
                "verified": False,
                "type": "key_dispatched_unverified",
                "end_state_verified": False,
                "target": f"Hotkey {keys}",
                "evidence": ev_hk,
            },
        }

    @classmethod
    def _tool_switch_to_window(cls, args: Dict[str, Any]) -> Dict[str, Any]:
        lease_err = cls._require_execution_lease("switch_to_window", args)
        if lease_err:
            return lease_err
        hwnd = args.get("hwnd")
        title_query = args.get("title_query")

        if not hwnd and title_query:
            windows = perception.list_visible_windows(exclude_empty_titles=True)
            for w in windows:
                if title_query.lower() in w.get("title", "").lower():
                    hwnd = w.get("hwnd")
                    break

        if hwnd:
            if actions.is_forbidden_input_target(hwnd):
                return {"success": False, "verified": False, "error": f"Cannot switch to protected application window (HWND {hwnd})"}
            success = actions.focus_window(hwnd)
            if success:
                cls.set_active_target(hwnd, app_name=title_query)
            v = verifier.verify_window_state(hwnd, "restore")
            return {
                "success": success,
                "hwnd": hwnd,
                "title": title_query,
                "verified": v["verified"],
                "verification_target": f"Switch to window '{title_query or hwnd}'",
                "evidence": v["evidence"]
            }
        return {"success": False, "verified": False, "error": f"Could not find window matching '{title_query}'"}

    @classmethod
    def _tool_manage_window(cls, args: Dict[str, Any]) -> Dict[str, Any]:
        lease_err = cls._require_execution_lease("manage_window", args)
        if lease_err:
            return lease_err
        action_name = (args.get("action") or "").lower().strip()
        hwnd = args.get("hwnd")
        title_query = args.get("title_query") or args.get("title")

        # Require explicitly verified HWND, title_query match, or tracked active target.
        # Implicit foreground and top-window fallbacks are disabled.
        if hwnd is None and title_query:
            windows = perception.list_visible_windows(exclude_empty_titles=True)
            protected_match = None
            for w in windows:
                w_hwnd = w.get("hwnd")
                if not w_hwnd:
                    continue
                if title_query.lower() in w.get("title", "").lower():
                    if actions.is_forbidden_input_target(w_hwnd):
                        if protected_match is None:
                            protected_match = int(w_hwnd)
                        continue
                    hwnd = int(w_hwnd)
                    break
            if hwnd is None:
                if protected_match is not None:
                    return {
                        "success": False,
                        "aborted": True,
                        "verified": False,
                        "error": f"Cannot {action_name} protected application window matching '{title_query}' (HWND {protected_match})",
                        "action": action_name,
                        "hwnd": protected_match
                    }
                return {
                    "success": False,
                    "aborted": True,
                    "verified": False,
                    "error": f"Window matching '{title_query}' not found; implicit window fallbacks are disabled.",
                    "action": action_name,
                    "hwnd": None
                }

        if hwnd is None:
            hwnd = cls.get_active_target_hwnd()

        if hwnd is None:
            return {
                "success": False,
                "aborted": True,
                "verified": False,
                "error": "Window action aborted: explicit target hwnd, title_query, or tracked session target is required; implicit foreground and top-window fallbacks are disabled.",
                "action": action_name,
                "hwnd": None
            }

        try:
            original_hwnd = int(hwnd)
        except (ValueError, TypeError):
            return {
                "success": False,
                "aborted": True,
                "verified": False,
                "error": f"Invalid HWND format: {hwnd}",
                "action": action_name,
                "hwnd": hwnd
            }

        if original_hwnd <= 0:
            return {
                "success": False,
                "aborted": True,
                "verified": False,
                "error": f"Invalid window handle provided: {original_hwnd}",
                "action": action_name,
                "hwnd": original_hwnd
            }

        if actions.is_forbidden_input_target(original_hwnd):
            return {
                "success": False,
                "aborted": True,
                "verified": False,
                "error": f"Cannot {action_name} protected application window (HWND {original_hwnd})",
                "action": action_name,
                "hwnd": original_hwnd
            }

        if win32gui.IsWindow(original_hwnd):
            if action_name == "minimize":
                actions.minimize_window(original_hwnd)
            elif action_name == "maximize":
                actions.maximize_window(original_hwnd)
                cls.set_active_target(original_hwnd)
            elif action_name == "restore":
                actions.restore_window(original_hwnd)
                cls.set_active_target(original_hwnd)
            elif action_name == "close":
                actions.close_window(original_hwnd)
                if cls.get_active_target_hwnd() == original_hwnd:
                    cls.clear_active_target()

        # Independently verify the outcome via Win32 APIs without LLM interpretation
        v = verifier.verify_window_state(original_hwnd, action_name, timeout=2.0)

        return {
            "success": v["verified"],
            "action": action_name,
            "hwnd": original_hwnd,
            "verified": v["verified"],
            "verification_target": v["target"],
            "evidence": v["evidence"],
            "verification": v
        }

    @classmethod
    def _tool_run_powershell(cls, args: Dict[str, Any]) -> Dict[str, Any]:
        lease_err = cls._require_execution_lease("run_powershell", args)
        if lease_err:
            return lease_err
        cmd = args.get("command", "")
        cmd_l = (cmd or "").lower()
        destructive = ["format-volume", "format-partition", "clear-disk", "initialize-disk", "diskpart"]
        if any(ind in cmd_l for ind in destructive):
            err_msg = "PowerShell command rejected: Destructive disk operations are prohibited"
            return {
                "success": False,
                "verified": False,
                "error": err_msg,
                "verification_target": "PowerShell command",
                "evidence": err_msg,
                "verification": {
                    "verified": False,
                    "type": "command_failed",
                    "end_state_verified": False,
                    "target": "PowerShell command",
                    "evidence": err_msg,
                },
            }
        timeout = args.get("timeout", 30)

        lease: Optional[_ExecutionLease] = getattr(cls._auth_state, "active_lease", None)
        if not isinstance(lease, _ExecutionLease) or not lease.consumed:
            return {
                "success": False,
                "aborted": True,
                "verified": False,
                "error": "Missing or invalid execution lease for capability scope",
            }

        with dispatcher_capability_scope(lease, frozenset({"shell.run_powershell"})):
            res = shell.run_powershell(cmd, timeout=timeout)

        v = verifier.verify_powershell_command(cmd, res)
        verification_payload = dict(v) if isinstance(v, dict) else {}
        v_verified = bool(verification_payload.get("verified", False))
        v_type = str(
            verification_payload.get("type")
            or ("verified_observation" if v_verified else "command_failed")
        ).strip()
        v_end_state = verification_payload.get("end_state_verified")
        if v_end_state is None:
            v_end_state = bool(v_verified and v_type != "command_exit_zero")
        verification_payload["verified"] = v_verified
        verification_payload["type"] = v_type
        verification_payload["end_state_verified"] = bool(v_end_state)
        verification_payload.setdefault("target", "PowerShell command")
        verification_payload.setdefault("evidence", "")
        res["verified"] = verification_payload["verified"]
        res["verification_target"] = verification_payload["target"]
        res["evidence"] = verification_payload["evidence"]
        res["verification"] = verification_payload
        return res

    @classmethod
    def _activate_and_build_reused_launch_result(
        cls,
        hwnd: int,
        app_name: str,
        app_clean: str,
        pid: Optional[int],
        title: str,
        scope_label: str,
    ) -> Dict[str, Any]:
        """Activates a validated pre-existing window and builds a unified verified reuse payload."""
        actions.activate_and_focus_window(hwnd)
        cls.set_active_target(hwnd, app_clean, pid)
        cls._launched_instances[app_clean] = {
            "hwnd": hwnd,
            "pid": pid,
            "title": title,
            "timestamp": time.time(),
            "app_name": app_clean,
        }
        ev = f"Reused {scope_label} '{app_clean}' window (HWND {hwnd}, PID {pid})"
        verif_target = f"Launch '{app_name}'"
        return {
            "success": True,
            "verified": True,
            "process_launched": False,
            "reused": True,
            "is_new_instance": False,
            "hwnd": hwnd,
            "pid": pid,
            "title": title,
            "verification_target": verif_target,
            "evidence": ev,
            "verification": {
                "verified": True,
                "type": "verified_observation",
                "end_state_verified": True,
                "process_launched": False,
                "is_new_instance": False,
                "reused": True,
                "target": verif_target,
                "evidence": ev,
            },
        }

    @classmethod
    def _tool_launch_application(cls, args: Dict[str, Any]) -> Dict[str, Any]:
        lease_err = cls._require_execution_lease("launch_application", args)
        if lease_err:
            return lease_err
        lease: Optional[_ExecutionLease] = getattr(cls._auth_state, "active_lease", None)
        if not isinstance(lease, _ExecutionLease) or not lease.consumed:
            return {
                "success": False,
                "aborted": True,
                "verified": False,
                "process_launched": False,
                "error": "Missing or invalid execution lease for application launch capability",
            }
        from core.verifier import extract_url_argument, _matches_app_window

        app_name = (args.get("app_name") or "").strip()
        args_str = (args.get("args") or "").strip()
        force_new = bool(args.get("force_new", False))

        if not app_name:
            return {
                "success": False,
                "verified": False,
                "process_launched": False,
                "is_new_instance": False,
                "reused": False,
                "error": "No application name provided",
            }

        app_clean = os.path.basename(app_name).lower().replace(".exe", "")
        url_arg = extract_url_argument(args_str)
        has_args = bool(args_str)

        aliases = {
            "notepad": ["notepad", "untitled"],
            "calc": ["calculator", "calc"],
            "mspaint": ["paint", "mspaint"],
            "cmd": ["command prompt", "cmd"],
            "powershell": ["powershell", "terminal"],
            "explorer": ["file explorer", "explorer"],
            "chrome": ["chrome", "google chrome"],
            "msedge": ["msedge", "microsoft edge", "edge"]
        }
        search_terms = aliases.get(app_clean, [app_clean])

        # Step 1: Reuse existing instance only when no launch arguments were supplied;
        # when URL/file arguments exist, never drop them during reuse.
        if not force_new and not has_args:
            # 1a. Check session instance registry
            if app_clean in cls._launched_instances:
                inst = cls._launched_instances[app_clean]
                inst_hwnd = inst.get("hwnd")
                if inst_hwnd and win32gui.IsWindow(inst_hwnd) and not actions.is_forbidden_input_target(inst_hwnd):
                    return cls._activate_and_build_reused_launch_result(
                        inst_hwnd, app_name, app_clean, inst.get("pid"), inst.get("title", ""), "existing session"
                    )

            # 1b. Inspect visible desktop windows for matching running instance
            try:
                visible_wins = perception.list_visible_windows(exclude_empty_titles=True)
                for w in visible_wins:
                    w_hwnd = w.get("hwnd")
                    if not w_hwnd or not win32gui.IsWindow(w_hwnd) or actions.is_forbidden_input_target(w_hwnd):
                        continue
                    if _matches_app_window(w, search_terms):
                        return cls._activate_and_build_reused_launch_result(
                            w_hwnd, app_name, app_clean, w.get("pid"), w.get("title", ""), "existing running"
                        )
            except Exception:
                pass

        # Step 2: Thread-locked atomic process launch & unified end-state verification
        with cls._launch_lock:
            if not force_new and not has_args and app_clean in cls._launched_instances:
                inst = cls._launched_instances[app_clean]
                inst_hwnd = inst.get("hwnd")
                if inst_hwnd and win32gui.IsWindow(inst_hwnd) and not actions.is_forbidden_input_target(inst_hwnd):
                    return cls._activate_and_build_reused_launch_result(
                        inst_hwnd, app_name, app_clean, inst.get("pid"), inst.get("title", ""), "existing"
                    )

            pre_hwnds = set()
            try:
                pre_wins = perception.list_visible_windows(exclude_empty_titles=True)
                pre_hwnds = {w["hwnd"] for w in pre_wins if "hwnd" in w}
            except Exception:
                pass

            with dispatcher_capability_scope(lease, frozenset({"shell.launch_app"})):
                res = shell.launch_app(app_name, args=args_str)
            process_launched = bool(res.get("success", False))
            res["process_launched"] = process_launched

            if not process_launched:
                err_msg = res.get("error") or res.get("stderr") or f"Failed to launch '{app_name}'"
                res["verified"] = False
                res["success"] = False
                res["is_new_instance"] = False
                res["reused"] = False
                res["error"] = err_msg
                res["verification_target"] = f"Launch '{app_name}'"
                res["evidence"] = err_msg
                res["verification"] = {
                    "verified": False,
                    "type": "launch_failed",
                    "end_state_verified": False,
                    "process_launched": False,
                    "is_new_instance": False,
                    "reused": False,
                    "target": res["verification_target"],
                    "evidence": err_msg,
                }
                return res

            target_pid = res.get("pid")
            v = verifier.verify_app_launch(
                app_name,
                pre_launch_hwnds=pre_hwnds,
                target_pid=target_pid,
                expected_args=args_str
            )

            is_new_instance = bool(v.get("is_new_instance", False))
            v_nav = v.get("browser_navigation") if isinstance(v.get("browser_navigation"), dict) else None
            if url_arg and not (v_nav and v_nav.get("verified")):
                v_nav = verifier.verify_browser_navigation(
                    expected_url=url_arg,
                    browser_name=app_name,
                    target_hwnd=v.get("hwnd"),
                    timeout=3.5,
                )

            resolved_hwnd = (
                v_nav.get("hwnd") if (v_nav and v_nav.get("verified") and v_nav.get("hwnd")) else v.get("hwnd")
            )
            resolved_title = (
                v_nav.get("window_title") if (v_nav and v_nav.get("verified") and v_nav.get("window_title")) else v.get("title", "")
            )
            resolved_pid = v.get("pid") or target_pid
            reused = bool(v.get("reused", (not is_new_instance) and bool(resolved_hwnd)))

            if url_arg:
                nav_verified = bool(v_nav and v_nav.get("verified"))
                outcome_verified = nav_verified
                verif_target = (v_nav.get("target") if v_nav else None) or v.get("target") or f"Launch '{app_name}'"
                if nav_verified:
                    instance_desc = (
                        f"Launched new '{app_name}' window '{resolved_title}' (HWND {resolved_hwnd})"
                        if is_new_instance
                        else f"Delegated to existing '{app_name}' instance (HWND {resolved_hwnd})"
                    )
                    evidence = f"{instance_desc}; {v_nav['evidence']}"
                    reused = not is_new_instance
                else:
                    nav_ev = v_nav.get("evidence", "") if v_nav else ""
                    v_ev = v.get("evidence", "")
                    evidence = f"{v_ev}; {nav_ev}".strip("; ") if (v_ev and nav_ev and nav_ev not in v_ev) else (nav_ev or v_ev)
            else:
                outcome_verified = bool(v.get("verified", False))
                verif_target = v.get("target") or f"Launch '{app_name}'"
                evidence = v.get("evidence", "")

            if resolved_hwnd and not actions.is_forbidden_input_target(resolved_hwnd):
                res["hwnd"] = resolved_hwnd
                cls.set_active_target(resolved_hwnd, app_clean, resolved_pid)
                cls._launched_instances[app_clean] = {
                    "hwnd": resolved_hwnd,
                    "pid": resolved_pid,
                    "title": resolved_title,
                    "timestamp": time.time(),
                    "app_name": app_clean
                }

            if v_nav:
                res["browser_navigation"] = v_nav

            res["success"] = outcome_verified
            res["verified"] = outcome_verified
            res["is_new_instance"] = is_new_instance
            res["reused"] = reused
            res["verification_target"] = verif_target
            res["evidence"] = evidence
            if not outcome_verified:
                res["error"] = evidence or f"Launch verification failed for '{app_name}'"

            res["verification"] = {
                "verified": outcome_verified,
                "type": "verified_observation" if outcome_verified else "launch_verification_failed",
                "end_state_verified": outcome_verified,
                "process_launched": process_launched,
                "is_new_instance": is_new_instance,
                "reused": reused,
                "target": verif_target,
                "evidence": evidence,
            }

            return res

    @classmethod
    def _tool_control_system_setting(cls, args: Dict[str, Any]) -> Dict[str, Any]:
        lease_err = cls._require_execution_lease("control_system_setting", args)
        if lease_err:
            return lease_err
        setting = str(args.get("setting") or "").lower().strip()
        raw_action = args.get("action")
        if not raw_action or not str(raw_action).strip():
            return {"success": False, "verified": False, "error": "Explicit 'action' parameter is required for control_system_setting"}
        action = str(raw_action).lower().strip()
        import ctypes
        user32 = ctypes.windll.user32

        def _dispatch_volume_keys(vk_code: int, count: int) -> Optional[Dict[str, Any]]:
            lease: Optional[_ExecutionLease] = getattr(cls._auth_state, "active_lease", None)
            if not isinstance(lease, _ExecutionLease):
                return {"success": False, "aborted": True, "verified": False, "error": "Missing execution lease for capability scope"}
            with dispatcher_capability_scope(lease, frozenset({"actions.keyboard"})):
                for _ in range(count):
                    user32.keybd_event(vk_code, 0, 0, 0)
                    time.sleep(0.02)
                    user32.keybd_event(vk_code, 0, 2, 0)
            return None

        if setting == "volume_mute":
            if action not in ("mute", "unmute", "toggle"):
                return {"success": False, "verified": False, "error": f"Unsupported action '{action}' for volume_mute"}
            lease_cap_err = _dispatch_volume_keys(0xAD, 1)
            if lease_cap_err:
                return lease_cap_err
            res = {"success": True, "action": action, "message": f"Dispatched volume mute media key (action={action})"}
        elif setting == "volume_up":
            if action != "increase":
                return {"success": False, "verified": False, "error": f"Unsupported action '{action}' for volume_up (requires 'increase')"}
            lease_cap_err = _dispatch_volume_keys(0xAF, 3)
            if lease_cap_err:
                return lease_cap_err
            res = {"success": True, "action": action, "message": "Dispatched volume-up media key"}
        elif setting == "volume_down":
            if action != "decrease":
                return {"success": False, "verified": False, "error": f"Unsupported action '{action}' for volume_down (requires 'decrease')"}
            lease_cap_err = _dispatch_volume_keys(0xAE, 3)
            if lease_cap_err:
                return lease_cap_err
            res = {"success": True, "action": action, "message": "Dispatched volume-down media key"}
        elif setting in ("bluetooth", "wifi"):
            lease: Optional[_ExecutionLease] = getattr(cls._auth_state, "active_lease", None)
            if not isinstance(lease, _ExecutionLease):
                return {"success": False, "aborted": True, "verified": False, "error": "Missing execution lease for capability scope"}
            uri = "ms-settings:bluetooth" if setting == "bluetooth" else "ms-settings:network-wifi"
            queries = ["bluetooth"] if setting == "bluetooth" else ["wi-fi", "wifi"]
            display_name = "Bluetooth" if setting == "bluetooth" else "Wi-Fi"
            with dispatcher_capability_scope(lease, frozenset({"actions.uia_invoke", "actions.mouse"})):
                return cls._toggle_windows_setting(setting, display_name, uri, queries, action)
        else:
            return {"success": False, "verified": False, "error": f"Unsupported setting: {setting}"}

        v = verifier.verify_system_setting(setting, action, res)
        res["verified"] = bool(v.get("verified", False))
        res["verification_target"] = v["target"]
        res["evidence"] = v["evidence"]
        res["verification"] = {
            "verified": bool(v.get("verified", False)),
            "type": v.get("type", "key_dispatched_unverified"),
            "end_state_verified": bool(v.get("end_state_verified", False)),
            "target": v["target"],
            "evidence": v["evidence"],
        }
        return res

    @staticmethod
    def _run_powercfg_change(cli_flag: str, minutes: int, setting: str) -> Optional[Dict[str, Any]]:
        """Executes mutating `powercfg.exe /change` only when `actions.power_config` capability is active."""
        cap = require_capability("actions.power_config")
        if not cap.authorized:
            return {
                "success": False,
                "aborted": True,
                "verified": False,
                "rejected_by_intent_guard": True,
                "error": cap.reason,
            }
        try:
            proc = subprocess.run(
                ["powercfg.exe", "/change", cli_flag, str(minutes)],
                shell=False,
                capture_output=True,
                text=True,
                timeout=10,
            )
            if proc.returncode != 0:
                err = (proc.stderr or proc.stdout or f"powercfg exited {proc.returncode}").strip()
                return {
                    "success": False,
                    "verified": False,
                    "error": err,
                    "verification_target": f"Power timeout '{setting}'",
                    "evidence": err,
                    "verification": {
                        "verified": False,
                        "type": "command_failed",
                        "end_state_verified": False,
                        "target": f"Power timeout '{setting}'",
                        "evidence": err,
                    },
                }
        except Exception as e:
            return {"success": False, "verified": False, "error": str(e)}
        return None

    @classmethod
    def _tool_set_power_timeout(cls, args: Dict[str, Any]) -> Dict[str, Any]:
        lease_err = cls._require_execution_lease("set_power_timeout", args)
        if lease_err:
            return lease_err
        setting = str(args.get("setting") or "").strip().lower()
        raw_minutes = args.get("minutes")
        setting_map = {
            "monitor_timeout_ac": ("monitor-timeout-ac", "monitor_ac"),
            "monitor_timeout_dc": ("monitor-timeout-dc", "monitor_dc"),
            "standby_timeout_ac": ("standby-timeout-ac", "standby_ac"),
            "standby_timeout_dc": ("standby-timeout-dc", "standby_dc"),
        }
        if setting not in setting_map:
            return {"success": False, "verified": False, "error": f"Unsupported power timeout setting '{setting}'"}
        if isinstance(raw_minutes, bool) or not isinstance(raw_minutes, int) or raw_minutes < 0 or raw_minutes > 1440:
            return {"success": False, "verified": False, "error": f"Invalid timeout minutes '{raw_minutes}' (expected integer 0..1440)"}

        lease: Optional[_ExecutionLease] = getattr(cls._auth_state, "active_lease", None)
        if not isinstance(lease, _ExecutionLease) or not lease.consumed:
            return {
                "success": False,
                "aborted": True,
                "verified": False,
                "error": "Missing or invalid execution lease for capability scope",
            }

        cli_flag, verif_kw = setting_map[setting]
        with dispatcher_capability_scope(lease, frozenset({"actions.power_config"})):
            exec_err = cls._run_powercfg_change(cli_flag, raw_minutes, setting)
        if exec_err:
            return exec_err

        v = verifier.verify_power_timeouts(**{verif_kw: raw_minutes * 60})
        v_ok = bool(v.get("verified"))
        return {
            "success": v_ok,
            "verified": v_ok,
            "setting": setting,
            "minutes": raw_minutes,
            "verification_target": v.get("target", f"Power timeout '{setting}'"),
            "evidence": v.get("evidence", ""),
            "details": v.get("details", {}),
            "verification": {
                "verified": v_ok,
                "type": "verified_observation" if v_ok else "verification_failed",
                "end_state_verified": v_ok,
                "target": v.get("target", f"Power timeout '{setting}'"),
                "evidence": v.get("evidence", ""),
            },
        }

    @staticmethod
    def _run_tzutil_set(tz_id: str) -> Optional[Dict[str, Any]]:
        """Executes mutating `tzutil.exe /s` only when `actions.timezone_config` capability is active."""
        cap = require_capability("actions.timezone_config")
        if not cap.authorized:
            return {
                "success": False,
                "aborted": True,
                "verified": False,
                "rejected_by_intent_guard": True,
                "error": cap.reason,
            }
        try:
            proc = subprocess.run(
                ["tzutil.exe", "/s", tz_id],
                shell=False,
                capture_output=True,
                text=True,
                timeout=10,
            )
            if proc.returncode != 0:
                err = (proc.stderr or proc.stdout or f"tzutil exited {proc.returncode}").strip()
                return {
                    "success": False,
                    "verified": False,
                    "error": err,
                    "verification_target": f"Timezone '{tz_id}'",
                    "evidence": err,
                    "verification": {
                        "verified": False,
                        "type": "command_failed",
                        "end_state_verified": False,
                        "target": f"Timezone '{tz_id}'",
                        "evidence": err,
                    },
                }
        except Exception as e:
            return {"success": False, "verified": False, "error": str(e)}
        return None

    @classmethod
    def _tool_set_timezone(cls, args: Dict[str, Any]) -> Dict[str, Any]:
        lease_err = cls._require_execution_lease("set_timezone", args)
        if lease_err:
            return lease_err
        tz_id = str(args.get("timezone_id") or "").strip()
        if not tz_id or not re.match(r"^[A-Za-z0-9 _+\-()]{1,80}$", tz_id):
            return {"success": False, "verified": False, "error": f"Invalid timezone ID '{tz_id}'"}

        lease: Optional[_ExecutionLease] = getattr(cls._auth_state, "active_lease", None)
        if not isinstance(lease, _ExecutionLease) or not lease.consumed:
            return {
                "success": False,
                "aborted": True,
                "verified": False,
                "error": "Missing or invalid execution lease for capability scope",
            }

        with dispatcher_capability_scope(lease, frozenset({"actions.timezone_config"})):
            exec_err = cls._run_tzutil_set(tz_id)
        if exec_err:
            return exec_err

        v = verifier.verify_timezone(tz_id)
        v_ok = bool(v.get("verified"))
        return {
            "success": v_ok,
            "verified": v_ok,
            "timezone_id": tz_id,
            "verification_target": v.get("target", f"Timezone '{tz_id}'"),
            "evidence": v.get("evidence", ""),
            "details": v.get("details", {}),
            "verification": {
                "verified": v_ok,
                "type": "verified_observation" if v_ok else "verification_failed",
                "end_state_verified": v_ok,
                "target": v.get("target", f"Timezone '{tz_id}'"),
                "evidence": v.get("evidence", ""),
            },
        }

    @staticmethod
    def _run_service_command(argv: List[str], op: str, service_name: str) -> Optional[Dict[str, Any]]:
        """Executes mutating `sc.exe` commands only when `actions.service_management` capability is active."""
        cap = require_capability("actions.service_management")
        if not cap.authorized:
            return {
                "success": False,
                "aborted": True,
                "verified": False,
                "rejected_by_intent_guard": True,
                "error": cap.reason,
            }
        try:
            proc = subprocess.run(argv, shell=False, capture_output=True, text=True, timeout=10)
            if proc.returncode != 0:
                err = (proc.stderr or proc.stdout or f"sc.exe exited {proc.returncode}").strip()
                return {
                    "success": False,
                    "verified": False,
                    "error": err,
                    "verification_target": f"Service '{service_name}'",
                    "evidence": err,
                    "verification": {
                        "verified": False,
                        "type": "command_failed",
                        "end_state_verified": False,
                        "target": f"Service '{service_name}'",
                        "evidence": err,
                    },
                }
        except Exception as e:
            return {"success": False, "verified": False, "error": str(e)}
        return None

    @classmethod
    def _tool_manage_service(cls, args: Dict[str, Any]) -> Dict[str, Any]:
        lease_err = cls._require_execution_lease("manage_service", args)
        if lease_err:
            return lease_err
        svc = str(args.get("service_name") or "").strip()
        op = str(args.get("operation") or "").strip().lower()
        startup_type = str(args.get("startup_type") or "").strip()
        if not svc or svc.startswith(("-", "/")) or not re.match(r"^[A-Za-z0-9_.\-]{1,80}$", svc):
            return {"success": False, "verified": False, "error": f"Invalid service name '{svc}'"}
        if op == "start":
            argv = ["sc.exe", "start", svc]
        elif op == "set_startup_type":
            if startup_type.lower() == "automatic":
                sc_mode = "auto"
                norm_st = "Automatic"
            elif startup_type.lower() == "manual":
                sc_mode = "demand"
                norm_st = "Manual"
            else:
                return {"success": False, "verified": False, "error": f"Disallowed startup_type '{startup_type}' (only Automatic/Manual permitted)"}
            argv = ["sc.exe", "config", svc, "start=", sc_mode]
            startup_type = norm_st
        else:
            return {"success": False, "verified": False, "error": f"Unsupported service operation '{op}'"}

        lease: Optional[_ExecutionLease] = getattr(cls._auth_state, "active_lease", None)
        if not isinstance(lease, _ExecutionLease) or not lease.consumed:
            return {
                "success": False,
                "aborted": True,
                "verified": False,
                "error": "Missing or invalid execution lease for capability scope",
            }

        with dispatcher_capability_scope(lease, frozenset({"actions.service_management"})):
            exec_err = cls._run_service_command(argv, op, svc)
        if exec_err:
            return exec_err

        v = verifier.verify_service(svc, op, expected_startup_type=startup_type if op == "set_startup_type" else None)
        v_ok = bool(v.get("verified"))
        return {
            "success": v_ok,
            "verified": v_ok,
            "service_name": svc,
            "operation": op,
            "verification_target": v.get("target", f"Service '{svc}'"),
            "evidence": v.get("evidence", ""),
            "verification": {
                "verified": v_ok,
                "type": "verified_observation" if v_ok else "verification_failed",
                "end_state_verified": v_ok,
                "target": v.get("target", f"Service '{svc}'"),
                "evidence": v.get("evidence", ""),
            },
        }

    @classmethod
    def _find_settings_window_hwnd(cls) -> Optional[int]:
        """Resolves an explicit non-protected Windows Settings (ApplicationFrameWindow) HWND."""
        try:
            wins = perception.list_visible_windows(exclude_empty_titles=True)
            for w in wins:
                wh = w.get("hwnd")
                if not wh or actions.is_forbidden_input_target(wh):
                    continue
                t_l = (w.get("title") or "").lower()
                p_l = (w.get("process_name") or "").lower()
                c_l = (w.get("class_name") or "").lower()
                if "settings" in t_l and ("applicationframe" in c_l or "applicationframehost" in p_l or "systemsettings" in p_l):
                    return int(wh)
        except Exception:
            pass
        return None

    @classmethod
    def _toggle_windows_setting(
        cls,
        setting: str,
        display_name: str,
        uri: str,
        queries: List[str],
        action: str
    ) -> Dict[str, Any]:
        """
        Toggles Bluetooth or Wi-Fi via explicit Windows Settings window HWND without
        desktop-root UIA scanning (GetRootControl) or unprotected foreground fallbacks.
        """
        desired_state = "off" if action in ("off", "disable", "stop") else "on"

        lease: Optional[_ExecutionLease] = getattr(cls._auth_state, "active_lease", None)
        if not isinstance(lease, _ExecutionLease) or not lease.consumed:
            return {
                "success": False,
                "aborted": True,
                "verified": False,
                "error": "Missing or invalid execution lease for Windows Settings launch capability",
            }
        with dispatcher_capability_scope(lease, frozenset({"shell.launch_app"})):
            shell.launch_app(uri)

        settings_hwnd = None
        for _ in range(10):
            time.sleep(0.25)
            settings_hwnd = cls._find_settings_window_hwnd()
            if settings_hwnd:
                break

        if not settings_hwnd:
            res = {
                "success": False,
                "error": f"Could not resolve explicit Windows Settings window HWND for {display_name}."
            }
            v = verifier.verify_system_setting(setting, desired_state, res)
            res["verification_target"] = v["target"]
            res["evidence"] = v["evidence"]
            return res

        actions.activate_and_focus_window(settings_hwnd)

        target_ctrl = None
        for q in queries:
            target_ctrl = (
                actions.find_element(window_hwnd=settings_hwnd, name_query=q, control_type="ToggleSwitch", max_depth=6) or
                actions.find_element(window_hwnd=settings_hwnd, name_query=q, control_type="Button", max_depth=6) or
                actions.find_element(window_hwnd=settings_hwnd, name_query=q, max_depth=6)
            )
            if target_ctrl:
                break

        if target_ctrl:
            res = actions.toggle_and_verify_control(target_ctrl, desired_state=desired_state, target_hwnd=settings_hwnd)
            time.sleep(0.2)
            actions.close_window(settings_hwnd)
            res["method"] = "windows_settings"
            res["hwnd"] = settings_hwnd
            if res.get("success"):
                res["message"] = f"Opened Windows {display_name} Settings (HWND {settings_hwnd}), set {display_name} to {desired_state.upper()}, and verified."
            v = verifier.verify_system_setting(setting, desired_state, res)
            res["verification_target"] = v["target"]
            res["evidence"] = v["evidence"]
            return res

        actions.close_window(settings_hwnd)
        res = {
            "success": False,
            "hwnd": settings_hwnd,
            "error": f"{display_name} toggle not found in Windows Settings (HWND {settings_hwnd}). No adapter or driver detected."
        }
        v = verifier.verify_system_setting(setting, desired_state, res)
        res["verification_target"] = v["target"]
        res["evidence"] = v["evidence"]
        return res

    @classmethod
    def _tool_clipboard_action(cls, args: Dict[str, Any]) -> Dict[str, Any]:
        lease_err = cls._require_execution_lease("clipboard_action", args)
        if lease_err:
            return lease_err
        action_type = args.get("action", "get")
        text = args.get("text", "")
        lease: Optional[_ExecutionLease] = getattr(cls._auth_state, "active_lease", None)
        if not isinstance(lease, _ExecutionLease) or not lease.consumed:
            return {
                "success": False,
                "aborted": True,
                "verified": False,
                "error": "Missing or invalid execution lease for capability scope",
            }
        if action_type not in ("get", "set"):
            return {"success": False, "error": f"Unknown action {action_type}"}

        with dispatcher_capability_scope(lease, frozenset({"actions.clipboard"})):
            clipboard_opened = False
            try:
                win32clipboard.OpenClipboard()
                clipboard_opened = True
                if action_type == "get":
                    data = ""
                    if win32clipboard.IsClipboardFormatAvailable(win32clipboard.CF_UNICODETEXT):
                        data = win32clipboard.GetClipboardData(win32clipboard.CF_UNICODETEXT)
                    win32clipboard.CloseClipboard()
                    clipboard_opened = False
                    res = {"success": True, "clipboard_text": data}
                else:
                    win32clipboard.EmptyClipboard()
                    win32clipboard.SetClipboardText(text, win32clipboard.CF_UNICODETEXT)
                    win32clipboard.CloseClipboard()
                    clipboard_opened = False
                    res = {"success": True, "message": "Copied to clipboard"}
                v = verifier.verify_clipboard(action_type, text)
                res["verified"] = v["verified"]
                res["verification_target"] = v["target"]
                res["evidence"] = v["evidence"]
                return res
            except Exception as e:
                return {"success": False, "verified": False, "error": str(e)}
            finally:
                if clipboard_opened:
                    try:
                        win32clipboard.CloseClipboard()
                    except Exception:
                        pass

    @classmethod
    def _tool_create_directory(cls, args: Dict[str, Any]) -> Dict[str, Any]:
        lease_err = cls._require_execution_lease("create_directory", args)
        if lease_err:
            return lease_err
        from core.verifier import resolve_system_path, is_sensitive_or_escaped_path
        raw_path = args.get("path") or args.get("directory_path") or args.get("dir_path") or ""
        if not raw_path:
            return {"success": False, "verified": False, "error": "No directory path provided"}
        blocked, block_reason = is_sensitive_or_escaped_path(raw_path)
        if blocked:
            return {"success": False, "verified": False, "error": f"Blocked by security boundary: {block_reason}"}

        target = resolve_system_path(raw_path)
        try:
            target.mkdir(parents=True, exist_ok=True)
            is_dir = target.exists() and target.is_dir()
            return {
                "success": is_dir,
                "verified": is_dir,
                "path": str(target),
                "verification_target": f"Directory '{target.name}'",
                "evidence": f"Directory successfully created and verified on disk: '{target}'"
            }
        except Exception as e:
            return {
                "success": False,
                "verified": False,
                "path": str(target),
                "error": f"Failed to create directory: {str(e)}"
            }

    @classmethod
    def _tool_write_file(cls, args: Dict[str, Any]) -> Dict[str, Any]:
        lease_err = cls._require_execution_lease("write_file", args)
        if lease_err:
            return lease_err
        from core.verifier import resolve_system_path, is_sensitive_or_escaped_path, verifier
        raw_path = args.get("path") or args.get("file_path") or ""
        content = args.get("content", "")
        overwrite = args.get("overwrite", True)

        if not raw_path:
            return {"success": False, "verified": False, "error": "No file path provided"}
        blocked, block_reason = is_sensitive_or_escaped_path(raw_path)
        if blocked:
            return {"success": False, "verified": False, "error": f"Blocked by security boundary: {block_reason}"}

        target = resolve_system_path(raw_path)
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.exists() and not overwrite:
                return {"success": False, "verified": False, "error": f"File '{target}' already exists and overwrite=False"}

            target.write_text(content, encoding="utf-8")
            v = verifier.verify_file(str(target), expected_content=content)
            return {
                "success": v["verified"],
                "verified": v["verified"],
                "path": str(target),
                "verification_target": v["target"],
                "evidence": v["evidence"],
                "details": v.get("details", {})
            }
        except Exception as e:
            return {
                "success": False,
                "verified": False,
                "path": str(target),
                "error": f"Failed to write file: {str(e)}"
            }

    @classmethod
    def _tool_verify_file_content(cls, args: Dict[str, Any]) -> Dict[str, Any]:
        lease_err = cls._require_execution_lease("verify_file_content", args)
        if lease_err:
            return lease_err
        from core.verifier import verifier
        raw_path = args.get("path") or args.get("file_path") or ""
        expected_content = args.get("expected_content") or args.get("expected_text")
        expected_lines = args.get("expected_lines")

        if not raw_path:
            return {"success": False, "verified": False, "error": "No file path provided"}

        v = verifier.verify_file(raw_path, expected_content=expected_content, expected_lines=expected_lines)
        raw_details = v.get("details", {}) if isinstance(v.get("details"), dict) else {}
        safe_details = {
            k: raw_details[k]
            for k in ("path", "size_bytes", "line_count", "content_sha256", "parent_exists", "file_exists", "blocked")
            if k in raw_details
        }
        if expected_lines is not None and "observed_lines" in raw_details:
            safe_details["observed_lines"] = raw_details["observed_lines"]
        return {
            "success": v["verified"],
            "verified": v["verified"],
            "verification_target": v["target"],
            "evidence": v["evidence"],
            "details": safe_details,
        }

tool_dispatcher = ToolDispatcher()
