"""
Generic Model-Driven Intent-to-Outcome Reasoning Layer for Jerry 2.0.

Implements the provider-agnostic pipeline:
  UNDERSTAND INTENT -> DEFINE OUTCOME -> DECOMPOSE -> PLAN -> EXECUTE -> INDEPENDENTLY VERIFY -> REPORT

Design principles:
- Zero task-specific workflows, phrase tables, keyword buckets, or domain branches.
- Dynamically introspects actual TOOL_DEFINITIONS and minimal safe runtime state.
- Uses the active LLM provider to formulate an OutcomePlan before execution and
  to audit actual execution observations against that plan afterwards.
- Enforces hard programmatic invariants so command exit_code == 0 or optimistic
  prose can never falsify task completion.
"""

from __future__ import annotations

import ctypes
import json
import logging
import platform
import random
import re
import time
from dataclasses import dataclass, field, asdict
from typing import Any, Callable, Dict, List, Optional, Tuple

import httpx

from config import config, redact_secrets
from core.rate_limiter import rate_limit_tracker, estimate_payload_tokens

logger = logging.getLogger("jerry.outcome_reasoner")


# ---------------------------------------------------------------------------
# Generic Error Type
# ---------------------------------------------------------------------------
class OutcomeReasoningError(RuntimeError):
    """Raised when Planner or Auditor fails cleanly (never silently falls back to hardcoded recipes)."""

    def __init__(self, message: str, status_code: Optional[int] = None, stage: str = "planning"):
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.stage = stage


# ---------------------------------------------------------------------------
# Dynamic Tool Capability Introspection (Grounded Strictly in TOOL_DEFINITIONS)
# ---------------------------------------------------------------------------
# Purely tool-level operational semantics (never task or domain rules).
READ_ONLY_TOOLS = {
    "get_screen_state",
    "inspect_window_elements",
    "verify_file_content",
}

NATIVE_SELF_VERIFYING_TOOLS = {
    "get_screen_state",
    "inspect_window_elements",
    "verify_file_content",
    "create_directory",
    "write_file",
    "launch_application",
    "manage_window",
    "switch_to_window",
    "type_text",
    "control_system_setting",
    "set_power_timeout",
    "set_timezone",
    "manage_service",
    "clipboard_action",
}

WINDOW_TARGET_TOOLS = {
    "inspect_window_elements",
    "click_element_or_coords",
    "type_text",
    "press_hotkey",
    "manage_window",
    "switch_to_window",
}


@dataclass
class ToolCapability:
    name: str
    description: str
    required_params: List[str]
    all_params: List[str]
    mode: str  # "inspection" | "native_verified_action" | "arbitrary_shell" | "unverified_input"
    side_effecting: bool
    provides_independent_verification: bool
    requires_window_target: bool

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class ToolCapabilityCatalog:
    """Dynamically constructs a verified tool capability catalog from live TOOL_DEFINITIONS."""

    def __init__(self, capabilities: List[ToolCapability]):
        self.capabilities = capabilities
        self.by_name: Dict[str, ToolCapability] = {c.name: c for c in capabilities}

    @classmethod
    def from_definitions(cls, tool_definitions: Optional[List[Dict[str, Any]]] = None) -> "ToolCapabilityCatalog":
        if tool_definitions is None:
            from core.tools import TOOL_DEFINITIONS
            tool_definitions = TOOL_DEFINITIONS

        caps: List[ToolCapability] = []
        for entry in tool_definitions:
            if not isinstance(entry, dict):
                continue
            fn = entry.get("function", entry)
            name = str(fn.get("name", "")).strip()
            if not name:
                continue
            desc = str(fn.get("description", "")).strip()
            params_obj = fn.get("parameters", {}) if isinstance(fn.get("parameters"), dict) else {}
            props = params_obj.get("properties", {}) if isinstance(params_obj.get("properties"), dict) else {}
            req = list(params_obj.get("required", [])) if isinstance(params_obj.get("required"), list) else []

            if name == "run_powershell":
                mode = "arbitrary_shell"
                side_effecting = True
                provides_verif = False  # Shell exit code 0 does not guarantee outcome state
            elif name in READ_ONLY_TOOLS:
                mode = "inspection"
                side_effecting = False
                provides_verif = True
            elif name in NATIVE_SELF_VERIFYING_TOOLS:
                mode = "native_verified_action"
                side_effecting = True
                provides_verif = True
            else:
                mode = "action"
                side_effecting = True
                provides_verif = False

            caps.append(
                ToolCapability(
                    name=name,
                    description=desc,
                    required_params=req,
                    all_params=list(props.keys()),
                    mode=mode,
                    side_effecting=side_effecting,
                    provides_independent_verification=provides_verif,
                    requires_window_target=name in WINDOW_TARGET_TOOLS,
                )
            )
        return cls(caps)

    @property
    def tool_names(self) -> List[str]:
        return [c.name for c in self.capabilities]

    def render_for_prompt(self) -> str:
        lines = []
        for c in self.capabilities:
            req_set = set(c.required_params)
            param_tokens = [f"{p}*" if p in req_set else p for p in c.all_params]
            params_s = ", ".join(param_tokens) if param_tokens else "none"
            if c.mode == "inspection":
                tag = "readonly"
            elif c.mode == "arbitrary_shell":
                tag = "shell,exit0!=verified"
            elif c.provides_independent_verification:
                tag = "self_verifies"
            else:
                tag = "action"
            hwnd_tag = ",hwnd" if c.requires_window_target else ""
            lines.append(f"- {c.name} [{tag}{hwnd_tag}]: {c.description} ({params_s})")
        return "\n".join(lines)


# ---------------------------------------------------------------------------
# Minimal, Safe Runtime System Context Inspector (Privacy-Conscious)
# ---------------------------------------------------------------------------
class SystemContextInspector:
    """
    Collects strictly minimal, non-sensitive OS capability/constraint context.
    Deliberately avoids dumping full window lists, titles of unrelated apps,
    environment variables, or process tables to external LLM providers.
    """

    @staticmethod
    def inspect() -> Dict[str, Any]:
        is_admin: Any = "unknown"
        try:
            is_admin = bool(ctypes.windll.shell32.IsUserAnAdmin())
        except Exception:
            is_admin = "unknown"

        active_target_info: Dict[str, Any] = {"has_active_target": False}
        try:
            from core.tools import tool_dispatcher
            t_info = tool_dispatcher.get_active_target_info()
            if t_info.get("hwnd") and t_info.get("app"):
                active_target_info = {
                    "has_active_target": True,
                    "app": str(t_info.get("app")),
                }
        except Exception:
            pass

        return {
            "os": f"{platform.system()} {platform.release()}",
            "is_admin": is_admin,
            "session_target": active_target_info,
        }


# ---------------------------------------------------------------------------
# Core Outcome Data Structures
# ---------------------------------------------------------------------------
@dataclass
class Subgoal:
    id: str
    title: str
    description: str
    role: str = "execute"  # "inspect" | "configure" | "execute" | "verify"
    candidate_tools: List[str] = field(default_factory=list)
    preconditions: List[str] = field(default_factory=list)
    verification_strategy: str = ""
    success_criteria: List[str] = field(default_factory=list)
    required: bool = True
    requires_independent_verification: bool = True
    status: str = "pending"
    evidence: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: Dict[str, Any], valid_tools: Optional[set] = None, idx: int = 1) -> "Subgoal":
        cand_raw = raw.get("candidate_tools") or raw.get("suggested_tools") or []
        if isinstance(cand_raw, str):
            cand_raw = [cand_raw]
        cand_tools = [str(t).strip() for t in cand_raw if str(t).strip()]
        if valid_tools is not None:
            cand_tools = [t for t in cand_tools if t in valid_tools]

        role = str(raw.get("role") or raw.get("kind") or "execute").strip().lower()
        if role not in ("inspect", "configure", "execute", "verify"):
            role = "execute"

        pre = raw.get("preconditions") or []
        if isinstance(pre, str):
            pre = [pre]
        crit = raw.get("success_criteria") or raw.get("verification_criteria") or []
        if isinstance(crit, str):
            crit = [crit]

        sg_id = str(raw.get("id") or f"subgoal_{idx}").strip()
        title = str(raw.get("title") or sg_id).strip()
        desc = str(raw.get("description") or title).strip()
        verif_strat = str(raw.get("verification_strategy") or "").strip()

        return cls(
            id=sg_id,
            title=title,
            description=desc,
            role=role,
            candidate_tools=cand_tools,
            preconditions=[str(p).strip() for p in pre if str(p).strip()],
            verification_strategy=verif_strat,
            success_criteria=[str(c).strip() for c in crit if str(c).strip()],
            required=bool(raw.get("required", True)),
            requires_independent_verification=bool(
                raw.get("requires_independent_verification", role in ("configure", "execute", "verify"))
            ),
        )


@dataclass
class OutcomePlan:
    raw_prompt: str
    user_intent: str
    desired_end_state: str
    required_subgoals: List[Subgoal] = field(default_factory=list)
    available_tools: List[str] = field(default_factory=list)
    preconditions_and_constraints: List[str] = field(default_factory=list)
    verification_criteria: List[str] = field(default_factory=list)
    clarification_policy: Dict[str, Any] = field(
        default_factory=lambda: {
            "needs_clarification": False,
            "reason": "",
            "question": "",
            "options": [],
        }
    )
    is_conversational: bool = False
    is_single_atomic: bool = False
    system_context: Dict[str, Any] = field(default_factory=dict)
    planner_provider: str = ""
    planner_model: str = ""
    completion_status: str = "pending"

    @property
    def needs_clarification(self) -> bool:
        return bool(self.clarification_policy.get("needs_clarification", False))

    @property
    def clarification_question(self) -> str:
        return str(self.clarification_policy.get("question", "")).strip()

    @property
    def is_multi_subgoal(self) -> bool:
        return len(self.required_subgoals) > 1 or not self.is_single_atomic

    def to_dict(self) -> Dict[str, Any]:
        return {
            "raw_prompt": self.raw_prompt,
            "user_intent": self.user_intent,
            "desired_end_state": self.desired_end_state,
            "required_subgoals": [sg.to_dict() for sg in self.required_subgoals],
            "available_tools": list(self.available_tools),
            "preconditions_and_constraints": list(self.preconditions_and_constraints),
            "verification_criteria": list(self.verification_criteria),
            "clarification_policy": dict(self.clarification_policy),
            "is_conversational": self.is_conversational,
            "is_single_atomic": self.is_single_atomic,
            "system_context": dict(self.system_context),
            "planner_provider": self.planner_provider,
            "planner_model": self.planner_model,
            "completion_status": self.completion_status,
        }

    @classmethod
    def from_dict(
        cls,
        raw: Dict[str, Any],
        raw_prompt: str,
        tool_catalog: ToolCapabilityCatalog,
        system_context: Optional[Dict[str, Any]] = None,
        provider: str = "",
        model: str = "",
    ) -> "OutcomePlan":
        if not isinstance(raw, dict):
            raise OutcomeReasoningError("Planner returned non-object JSON payload.", stage="planning")

        user_intent = str(raw.get("user_intent", "")).strip()
        desired_end_state = str(raw.get("desired_end_state", "")).strip()
        if not user_intent or not desired_end_state:
            raise OutcomeReasoningError(
                "Planner output missing required 'user_intent' or 'desired_end_state'.",
                stage="planning",
            )

        clar_raw = raw.get("clarification_policy") if isinstance(raw.get("clarification_policy"), dict) else {}
        needs_clar = bool(clar_raw.get("needs_clarification", False))
        clar_question = str(clar_raw.get("question", "")).strip()
        if needs_clar and not clar_question:
            raise OutcomeReasoningError(
                "Planner flagged needs_clarification=true without providing a clarification question.",
                stage="planning",
            )

        clar_opts = clar_raw.get("options") or []
        if isinstance(clar_opts, str):
            clar_opts = [clar_opts]

        is_conv = bool(raw.get("is_conversational", False))
        valid_set = set(tool_catalog.tool_names)
        raw_sgs = raw.get("required_subgoals") or []
        if not isinstance(raw_sgs, list):
            raise OutcomeReasoningError("Planner field 'required_subgoals' must be a list.", stage="planning")

        subgoals = [
            Subgoal.from_dict(sg, valid_tools=valid_set, idx=i)
            for i, sg in enumerate(raw_sgs, 1)
            if isinstance(sg, dict)
        ]

        if not needs_clar and not is_conv and not subgoals:
            raise OutcomeReasoningError(
                "Planner produced no required_subgoals for an actionable non-conversational request.",
                stage="planning",
            )

        pre = raw.get("preconditions_and_constraints") or []
        if isinstance(pre, str):
            pre = [pre]
        vcrit = raw.get("overall_verification_criteria") or raw.get("verification_criteria") or []
        if isinstance(vcrit, str):
            vcrit = [vcrit]

        is_single = bool(raw.get("is_single_atomic", len(subgoals) <= 1 and not needs_clar))
        if len(subgoals) > 1:
            is_single = False

        return cls(
            raw_prompt=raw_prompt,
            user_intent=user_intent,
            desired_end_state=desired_end_state,
            required_subgoals=subgoals,
            available_tools=tool_catalog.tool_names,
            preconditions_and_constraints=[str(x).strip() for x in pre if str(x).strip()],
            verification_criteria=[str(x).strip() for x in vcrit if str(x).strip()],
            clarification_policy={
                "needs_clarification": needs_clar,
                "reason": str(clar_raw.get("reason", "")).strip(),
                "question": clar_question,
                "options": [str(o).strip() for o in clar_opts if str(o).strip()],
            },
            is_conversational=is_conv,
            is_single_atomic=is_single,
            system_context=dict(system_context or {}),
            planner_provider=provider,
            planner_model=model,
            completion_status="needs_clarification" if needs_clar else "pending",
        )

    def to_audit_dict(self) -> Dict[str, Any]:
        """Minimal OutcomePlan projection containing only fields needed for independent auditing."""
        return {
            "user_intent": self.user_intent,
            "desired_end_state": self.desired_end_state,
            "required_subgoals": [
                {
                    "id": sg.id,
                    "title": sg.title,
                    "role": sg.role,
                    "candidate_tools": list(sg.candidate_tools),
                    "success_criteria": list(sg.success_criteria),
                    "required": sg.required,
                    "requires_independent_verification": sg.requires_independent_verification,
                }
                for sg in self.required_subgoals
            ],
            "verification_criteria": list(self.verification_criteria),
        }

    def to_prompt_context(self) -> str:
        """Serializes the dynamic OutcomePlan concisely for the executor loop."""
        if self.is_conversational and not self.required_subgoals:
            return f"[OUTCOME PLAN]\n- Intent: {self.user_intent}\n- EndState: {self.desired_end_state}"

        lines = [
            "[OUTCOME PLAN]",
            f"- Intent: {self.user_intent}",
            f"- EndState: {self.desired_end_state}",
        ]
        if self.preconditions_and_constraints:
            lines.append(f"- Constraints: {'; '.join(self.preconditions_and_constraints)}")

        if self.required_subgoals:
            lines.append("- Subgoals:")
            for idx, sg in enumerate(self.required_subgoals, 1):
                tools_s = ",".join(sg.candidate_tools) if sg.candidate_tools else "any"
                crit_s = "; ".join(sg.success_criteria) if sg.success_criteria else sg.verification_strategy or "verify state"
                req_tag = "req" if sg.required else "opt"
                lines.append(f"  {idx}. [{sg.id}|{sg.role}|{req_tag}] {sg.title} ({tools_s}) -> {crit_s}")

        if self.verification_criteria:
            lines.append(f"- Verify: {'; '.join(self.verification_criteria)}")

        lines.append(
            "- Discipline: Shell exit 0 proves execution only; verify resulting OS/UI/file state before finishing."
        )
        return "\n".join(lines)


@dataclass
class OutcomeEvaluation:
    completion_status: str  # "complete" | "partial" | "failed" | "blocked" | "needs_clarification"
    desired_end_state_met: bool
    completed_subgoals: List[Dict[str, str]] = field(default_factory=list)
    failed_subgoals: List[Dict[str, str]] = field(default_factory=list)
    blocked_subgoals: List[Dict[str, str]] = field(default_factory=list)
    remaining_subgoals: List[Dict[str, str]] = field(default_factory=list)
    unverified_operations: List[str] = field(default_factory=list)
    subgoal_states: List[Dict[str, Any]] = field(default_factory=list)
    summary_text: str = ""
    auditor_reasoning: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


# ---------------------------------------------------------------------------
# Purely Abstract Cognitive Prompts (Zero Task-Specific Recipes)
# ---------------------------------------------------------------------------
PLANNER_SYSTEM_PROMPT = """You are the Intent-to-Outcome Planner for a Windows desktop agent.
Translate USER_REQUEST into a minimal, verifiable OutcomePlan grounded in USER_REQUEST, SYSTEM_CONTEXT, and TOOL_CATALOG.

RULES:
- Desired End State: Infer what must be true afterwards (config, sync/activation, readback), not just the literal verb.
- Minimal Steps: Keep `required_subgoals` minimal. Omit unnecessary focus/prep subgoals (e.g. `switch_to_window`) when prior actions bind an `HWND` and inspection works by `HWND`; use `required=false` unless foreground focus is explicitly needed.
- Navigation Criteria: Judge URL/navigation by valid `HWND` + observed URL/document state; NEVER require a window title substring as sole proof (titles are metadata that may lag or differ from the URL).
- Independent Verification: Exit code 0 never proves end state; shell tools require explicit readback criteria.
- Tool Grounding: Use ONLY exact tool names from TOOL_CATALOG in `candidate_tools`; check preconditions (`is_admin`, window/service state).
- Clarification & Conversational: Set `needs_clarification=true` ONLY for material ambiguity or missing targets. If no desktop/file/OS action or inspection is needed, set `is_conversational=true`, `required_subgoals=[]`.

Return ONLY valid JSON:
{
  "user_intent": "string",
  "desired_end_state": "string",
  "is_conversational": boolean,
  "is_single_atomic": boolean,
  "clarification_policy": {"needs_clarification": boolean, "reason": "string", "question": "string", "options": ["string"]},
  "preconditions_and_constraints": ["string"],
  "required_subgoals": [
    {
      "id": "snake_case_id",
      "title": "short imperative goal",
      "description": "what this achieves",
      "role": "inspect | configure | execute | verify",
      "candidate_tools": ["exact_tool_name"],
      "preconditions": ["string"],
      "verification_strategy": "how to verify",
      "success_criteria": ["observable condition"],
      "required": boolean,
      "requires_independent_verification": boolean
    }
  ],
  "overall_verification_criteria": ["string"]
}"""


AUDITOR_SYSTEM_PROMPT = """You are the Independent Outcome Auditor. Evaluate strictly from EXECUTION_RECORDS whether DESIRED_END_STATE and every planned subgoal succeeded and verified.

RULES:
1. Plan != Truth: Only EXECUTION_RECORDS prove what occurred; never assume unexecuted/unverified steps succeeded.
2. Exit Code 0 != Verified: Mark `verification_type="command_exit_zero"` without readback as `"executed_unverified"` in `unverified_operations`.
3. Navigation Proof: Valid `hwnd` + observed URL (`observed_url`/`url_verified`/`current_url`) proves navigation even if `window_title` is stale or differs from URL; titles are metadata only.
4. Title vs Heading: Distinguish `document_title`, `HeadingControl` (`headings`/`primary_heading`), and unrelated text; only heading evidence satisfies a main-heading criterion.
5. Errors & Blocks: Safety rejections/failures are `"failed"`; Access Denied, elevation, disabled service, offline, or policy blocks are `"blocked"`.
6. Honest Status: `"complete"` ONLY when all required subgoals are `"verified"` post-execution; else `"partial"`, `"blocked"`, or `"failed"`.

Return ONLY valid JSON:
{
  "completion_status": "complete | partial | failed | blocked",
  "desired_end_state_met": boolean,
  "auditor_reasoning": "concise evidence-grounded assessment",
  "subgoal_assessments": [{"id": "id", "title": "title", "status": "verified | executed_unverified | blocked | failed | pending", "evidence": "observation or gap"}],
  "unverified_operations": ["string"],
  "summary_text": "honest user response"
}"""


# ---------------------------------------------------------------------------
# Generic Outcome Reasoner Engine (Provider-Agnostic)
# ---------------------------------------------------------------------------
class OutcomeReasoner:
    """
    Model-driven Intent-to-Outcome Reasoner:
    1. formulates dynamic OutcomePlans grounded in TOOL_DEFINITIONS and runtime context.
    2. audits actual execution records strictly against dynamic plan criteria.
    """

    @staticmethod
    def _extract_json_object(raw_text: str) -> Dict[str, Any]:
        if not raw_text or not isinstance(raw_text, str):
            raise OutcomeReasoningError("Model returned empty response instead of JSON.")
        cleaned = re.sub(r"<(?:thought|think|reasoning|plan)>[\s\S]*?</(?:thought|think|reasoning|plan)>", "", raw_text, flags=re.IGNORECASE).strip()
        # Strip markdown fences if present
        fence_match = re.search(r"```(?:json)?\s*([\s\S]*?)\s*```", cleaned, re.IGNORECASE)
        if fence_match:
            cleaned = fence_match.group(1).strip()
        try:
            obj = json.loads(cleaned)
            if isinstance(obj, dict):
                return obj
        except Exception:
            pass
        # Locate outermost JSON object braces
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start != -1 and end > start:
            try:
                obj = json.loads(cleaned[start : end + 1])
                if isinstance(obj, dict):
                    return obj
            except Exception as e:
                raise OutcomeReasoningError(f"Failed to parse JSON payload: {e}")
        raise OutcomeReasoningError(f"Expected JSON object in model output, got: {cleaned[:160]}")

    def _invoke_provider_json(
        self,
        system_prompt: str,
        user_content: str,
        provider: Optional[str] = None,
        api_key: Optional[str] = None,
        model: Optional[str] = None,
        stage: str = "planning",
    ) -> Tuple[Dict[str, Any], str, str]:
        prov = (provider or config.get("provider", "groq") or "groq").lower()
        key = api_key if api_key is not None else config.get_api_key(prov)
        active_model = model or config.get_active_model()
        prov_display = {
            "gemini": "Gemini",
            "openrouter": "OpenRouter",
            "openai": "OpenAI",
            "groq": "Groq",
            "ollama": "Ollama",
        }.get(prov, prov.capitalize())

        if prov != "ollama" and not key:
            raise OutcomeReasoningError(
                f"{prov_display} API key is not configured for outcome {stage}.",
                stage=stage,
            )

        if prov == "gemini":
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{active_model}:generateContent?key={key}"
            payload = {
                "system_instruction": {"parts": [{"text": system_prompt}]},
                "contents": [{"role": "user", "parts": [{"text": user_content}]}],
                "generationConfig": {
                    "temperature": 0.1,
                    "responseMimeType": "application/json",
                },
            }
            headers = {"Content-Type": "application/json"}
            max_retries = 4
        else:
            endpoint = (
                "http://localhost:11434/v1/chat/completions"
                if prov == "ollama"
                else (
                    "https://api.groq.com/openai/v1/chat/completions"
                    if prov == "groq"
                    else (
                        "https://openrouter.ai/api/v1/chat/completions"
                        if prov == "openrouter"
                        else "https://api.openai.com/v1/chat/completions"
                    )
                )
            )
            url = endpoint
            headers = {"Content-Type": "application/json"}
            if prov != "ollama":
                headers["Authorization"] = f"Bearer {key}"
            if prov == "openrouter":
                headers["HTTP-Referer"] = "https://github.com/jerry-ai"
                headers["X-Title"] = "Jerry 2.0 Desktop Agent"
            payload = {
                "model": active_model,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_content},
                ],
                "temperature": 0.1,
            }
            max_retries = 3

        max_wait_cap = 15.0 if prov == "gemini" else 60.0
        est_tokens = estimate_payload_tokens(payload)

        for attempt in range(max_retries):
            budget = rate_limit_tracker.assess_budget(
                prov,
                active_model,
                est_tokens,
                max_auto_wait_sec=max_wait_cap,
            )
            if budget["oversized"]:
                raise OutcomeReasoningError(
                    f"{prov_display} Request Exceeds Model Token Limit during {stage}: "
                    f"estimated ~{est_tokens} input tokens >= {budget['limit_tokens']} TPM limit.",
                    status_code=413,
                    stage=stage,
                )
            if budget["too_long_cooldown"]:
                raise OutcomeReasoningError(
                    f"{prov_display} Rate/Quota Limit Exceeded during {stage}: "
                    f"TPM budget requires {budget['wait_sec']:.1f}s cooldown (exceeds auto-wait limit).",
                    status_code=429,
                    stage=stage,
                )
            if budget["wait_sec"] > 0:
                time.sleep(budget["wait_sec"])

            try:
                with httpx.Client(timeout=45.0) as client:
                    resp = client.post(url, json=payload, headers=headers)
            except (httpx.TimeoutException, httpx.NetworkError) as e:
                if attempt < max_retries - 1:
                    time.sleep(1.5 * (attempt + 1))
                    continue
                raise OutcomeReasoningError(
                    f"Connection error during outcome {stage}: {redact_secrets(str(e))}",
                    stage=stage,
                )
            except Exception as e:
                raise OutcomeReasoningError(
                    f"Unexpected error during outcome {stage}: {redact_secrets(str(e))}",
                    stage=stage,
                )

            rate_limit_tracker.record_response(prov, active_model, resp)

            if resp.status_code in (401, 403):
                raise OutcomeReasoningError(
                    f"Authentication Error ({resp.status_code}): Invalid or unauthorized {prov_display} API key during {stage}.",
                    status_code=resp.status_code,
                    stage=stage,
                )
            if resp.status_code == 402:
                raise OutcomeReasoningError(
                    f"Payment / Credit Required (402): Insufficient credits on {prov_display} during {stage}.",
                    status_code=402,
                    stage=stage,
                )
            if resp.status_code == 404:
                raise OutcomeReasoningError(
                    f"Model Unavailable (404): Model '{active_model}' unavailable on {prov_display} during {stage}.",
                    status_code=404,
                    stage=stage,
                )
            if resp.status_code == 429:
                info = rate_limit_tracker.analyze_429(
                    prov,
                    active_model,
                    resp,
                    est_tokens,
                    max_retry_wait_sec=max_wait_cap,
                )
                if info["daily_quota"]:
                    raise OutcomeReasoningError(
                        f"{prov_display} Daily Quota Exceeded (429) during {stage}: {redact_secrets(resp.text[:200])}",
                        status_code=429,
                        stage=stage,
                    )
                if info["oversized"]:
                    raise OutcomeReasoningError(
                        f"{prov_display} Request Exceeds Model Token Limit (429) during {stage}: "
                        f"requested {info['requested_tokens']} >= limit {info['limit_tokens']}.",
                        status_code=429,
                        stage=stage,
                    )
                if info["too_long_cooldown"]:
                    raise OutcomeReasoningError(
                        f"{prov_display} Rate/Quota Limit Exceeded (429) during {stage}: "
                        f"provider requires {info['wait_sec']:.1f}s cooldown.",
                        status_code=429,
                        stage=stage,
                    )
                if attempt < max_retries - 1:
                    time.sleep(info["wait_sec"])
                    continue
                raise OutcomeReasoningError(
                    f"{prov_display} Rate/Quota Limit Exceeded (429) during {stage}: {redact_secrets(resp.text[:200])}",
                    status_code=429,
                    stage=stage,
                )
            if resp.status_code == 503:
                if attempt < 1:
                    time.sleep(1.0 if prov != "gemini" else 3.0 + random.uniform(0.3, 1.0))
                    continue
                raise OutcomeReasoningError(
                    f"{prov_display} Provider Unavailable (HTTP 503): Service unavailable during {stage}. Provider failure is distinct from tool rejection.",
                    status_code=503,
                    stage=stage,
                )
            if resp.status_code in (500, 502, 504):
                if attempt < max_retries - 1:
                    time.sleep(1.5 * (2 ** attempt))
                    continue
                raise OutcomeReasoningError(
                    f"{prov_display} API Error ({resp.status_code}) during {stage}: {redact_secrets(resp.text[:200])}",
                    status_code=resp.status_code,
                    stage=stage,
                )
            if resp.status_code != 200:
                raise OutcomeReasoningError(
                    f"{prov_display} API Error ({resp.status_code}) during {stage}: {redact_secrets(resp.text[:200])}",
                    status_code=resp.status_code,
                    stage=stage,
                )

            data = resp.json()
            if prov == "gemini":
                candidates = data.get("candidates", [])
                parts = candidates[0].get("content", {}).get("parts", []) if candidates else []
                texts = [
                    str(p.get("text", ""))
                    for p in parts
                    if isinstance(p, dict) and "text" in p and not bool(p.get("thought", False))
                ]
                raw_text = "\n".join(texts).strip()
            else:
                choices = data.get("choices", [])
                msg = choices[0].get("message", {}) if choices else {}
                raw_text = str(msg.get("content") or "").strip()

            parsed_json = self._extract_json_object(raw_text)
            return parsed_json, prov, active_model

        raise OutcomeReasoningError(f"Outcome {stage} exhausted retries.", stage=stage)

    def formulate_plan(
        self,
        user_prompt: str,
        available_tools: Optional[List[Dict[str, Any]]] = None,
        system_context: Optional[Dict[str, Any]] = None,
        provider: Optional[str] = None,
        api_key: Optional[str] = None,
        model: Optional[str] = None,
        llm_json_fn: Optional[Callable[[str, str], Dict[str, Any]]] = None,
    ) -> OutcomePlan:
        """
        Dynamically plans how to achieve the user's intended outcome using
        live TOOL_DEFINITIONS, minimal OS context, and the reasoning LLM.
        Never falls back to hardcoded task recipes on error.
        """
        prompt = (user_prompt or "").strip()
        catalog = ToolCapabilityCatalog.from_definitions(available_tools)
        ctx = system_context if system_context is not None else SystemContextInspector.inspect()

        if not prompt:
            return OutcomePlan(
                raw_prompt="",
                user_intent="Unspecified empty request.",
                desired_end_state="Clarified task from user.",
                available_tools=catalog.tool_names,
                clarification_policy={
                    "needs_clarification": True,
                    "reason": "Request is empty.",
                    "question": "What task would you like Jerry to help with?",
                    "options": [],
                },
                system_context=ctx,
                completion_status="needs_clarification",
            )

        planner_input = (
            f"USER_REQUEST:\"{prompt}\"\n"
            f"SYSTEM_CONTEXT:{json.dumps(ctx, ensure_ascii=False, separators=(',', ':'))}\n"
            f"TOOL_CATALOG:\n{catalog.render_for_prompt()}"
        )

        if llm_json_fn is not None:
            raw_plan = llm_json_fn(PLANNER_SYSTEM_PROMPT, planner_input)
            prov_used = provider or config.get("provider", "custom")
            model_used = model or config.get_active_model()
        else:
            raw_plan, prov_used, model_used = self._invoke_provider_json(
                PLANNER_SYSTEM_PROMPT,
                planner_input,
                provider=provider,
                api_key=api_key,
                model=model,
                stage="planning",
            )

        return OutcomePlan.from_dict(
            raw_plan,
            raw_prompt=prompt,
            tool_catalog=catalog,
            system_context=ctx,
            provider=prov_used,
            model=model_used,
        )

    @staticmethod
    def build_execution_observations(
        executed_tools: List[str],
        tool_results: List[Dict[str, Any]],
        expected_prompt: Optional[str] = None,
    ) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
        """
        Builds sanitized, evidence-only execution records strictly separated from
        Planner assumptions, plus deterministic evidence and authorization invariants.
        """
        import hashlib
        records: List[Dict[str, Any]] = []
        any_rejected = False
        any_failed = False
        any_blocker = False
        any_unauthorized = False
        unauthorized_ops: List[str] = []
        exit_zero_only_ops: List[str] = []
        verified_non_exit_zero_count = 0
        seen_invocation_ids: set = set()

        expected_prompt_hash = ""
        if isinstance(expected_prompt, str) and expected_prompt.strip():
            expected_prompt_hash = hashlib.sha256(
                expected_prompt.strip().encode("utf-8", errors="replace")
            ).hexdigest()[:12]

        valid_prod_auth_sources = {"plan_subgoal", "user_intent", "safety_boundary"}

        blocker_markers = (
            "access is denied",
            "elevation",
            "administrator",
            "privilege",
            "permission denied",
            "unauthorizedaccess",
            "0x80070005",
            "not been started",
            "timed out",
            "unreachable",
            "offline",
            "group policy",
            "did not resync",
        )

        for idx, res in enumerate(tool_results):
            if not isinstance(res, dict):
                continue
            tool_name = str(res.get("tool") or (executed_tools[idx] if idx < len(executed_tools) else "unknown"))
            verif = res.get("verification") if isinstance(res.get("verification"), dict) else {}
            verif_type = str(verif.get("type") or res.get("verification_type") or "").strip()
            end_state_flag = verif.get("end_state_verified", res.get("end_state_verified"))
            rejected = bool(res.get("rejected_by_intent_guard") or res.get("aborted"))

            stdout = str(res.get("stdout") or "").strip()
            stderr = str(res.get("stderr") or "").strip()
            evidence = str(res.get("evidence") or verif.get("evidence") or "").strip()
            error = str(res.get("error") or verif.get("error") or "").strip()
            command = str(res.get("command") or verif.get("command") or "").strip()
            msg_lower = str(res.get("message") or "").strip().lower()

            is_obs_tool = (
                tool_name in ("get_screen_state", "inspect_window_elements")
                or ("observation_success" in res)
                or ("observation_success" in verif)
            )

            obs_ok: Optional[bool] = None
            ev_observed: Optional[bool] = None
            if is_obs_tool:
                has_obs_err = bool(error or ("could not attach uia" in msg_lower))
                if "observation_success" in res or "observation_success" in verif:
                    obs_ok = bool(
                        not rejected
                        and not has_obs_err
                        and verif.get("observation_success", res.get("observation_success", False))
                    )
                elif "success" in res or "verified" in res or "verified" in verif:
                    obs_ok = bool(
                        not rejected
                        and not has_obs_err
                        and res.get("success", res.get("verified", verif.get("verified", False)))
                    )
                else:
                    # Raw observation payload without explicit success/verified fields
                    obs_ok = bool(
                        not rejected
                        and not has_obs_err
                        and (
                            res.get("window")
                            or res.get("elements")
                            or res.get("active_window")
                            or res.get("system_overview")
                            or res.get("browser_info")
                        )
                    )

                if "evidence_observed" in res or "evidence_observed" in verif:
                    ev_observed = bool(
                        obs_ok and verif.get("evidence_observed", res.get("evidence_observed", False))
                    )
                else:
                    ev_observed = bool(
                        obs_ok
                        and (
                            res.get("elements")
                            or res.get("browser_info")
                            or res.get("active_window")
                            or (isinstance(res.get("window"), dict) and res["window"].get("title"))
                            or res.get("system_overview")
                            or evidence
                        )
                    )

                success = obs_ok
                verified = obs_ok
                is_exit_zero_only = False
                is_failed = bool(not rejected and not obs_ok)
                if "observation_success" in res or "observation_success" in verif or (
                    "success" not in res and "verified" not in res and "verified" not in verif
                ):
                    # Generic read-only observation does not automatically prove end_state_verified=True
                    independently_verified = bool(obs_ok and end_state_flag is True)
                else:
                    # Explicit legacy fixture marking end-state verified
                    independently_verified = bool(obs_ok and not is_failed and end_state_flag is not False)

                if not evidence and obs_ok:
                    ev_bits = []
                    if isinstance(res.get("browser_info"), dict):
                        bi = res["browser_info"]
                        if bi.get("current_url"):
                            ev_bits.append(f"URL: '{bi['current_url']}'")
                        if bi.get("document_title"):
                            ev_bits.append(f"DocumentTitle: '{bi['document_title']}'")
                        if bi.get("primary_heading") or bi.get("heading"):
                            ev_bits.append(f"Heading: '{bi.get('primary_heading') or bi.get('heading')}'")
                        if bi.get("window_title"):
                            ev_bits.append(f"Window: '{bi['window_title']}'")
                    elif res.get("document_title") or res.get("primary_heading"):
                        if res.get("document_title"):
                            ev_bits.append(f"DocumentTitle: '{res['document_title']}'")
                        if res.get("primary_heading"):
                            ev_bits.append(f"Heading: '{res['primary_heading']}'")
                    elif isinstance(res.get("active_window"), dict):
                        aw = res["active_window"]
                        if aw.get("title"):
                            ev_bits.append(f"Active window: '{aw['title']}' (HWND {aw.get('hwnd')})")
                    elif isinstance(res.get("window"), dict) and res["window"].get("title"):
                        w = res["window"]
                        ev_bits.append(f"Window: '{w['title']}' (HWND {w.get('hwnd')})")
                    if ev_bits:
                        evidence = "; ".join(ev_bits)
            else:
                success = bool(res.get("success", res.get("verified", False)))
                verified = bool(res.get("verified", verif.get("verified", False)))

                is_exit_zero_only = bool(
                    not rejected and success and (verif_type == "command_exit_zero" or end_state_flag is False)
                )
                is_failed = bool(
                    not rejected and not is_exit_zero_only and (not success or not verified or verif_type == "command_failed")
                )
                independently_verified = bool(
                    success and verified and not rejected and not is_failed and not is_exit_zero_only
                )

            if rejected:
                any_rejected = True
            if is_failed:
                any_failed = True

            combined_err = f"{error} {stderr} {evidence} {stdout}".lower()
            rec_blocker = any(m in combined_err for m in blocker_markers)
            if rec_blocker:
                any_blocker = True

            # Strictly validate authoritative authorization provenance (missing/forged/replayed = invalid)
            raw_auth = res.get("authorization")
            auth_valid = False
            auth_source = ""
            auth_subgoal_id = None
            has_valid_auth_shape = False
            prov_reason = "missing"
            if isinstance(raw_auth, dict):
                auth_flag = raw_auth.get("authorized")
                auth_source = str(raw_auth.get("authorization_source") or "").strip()
                auth_subgoal_id = raw_auth.get("authorized_subgoal_id")
                auth_tool = str(raw_auth.get("tool_name") or "").strip()
                authority_src = str(raw_auth.get("authority_source") or "").strip()
                auth_hash = str(raw_auth.get("authority_prompt_hash") or "").strip()
                inv_id = str(raw_auth.get("invocation_id") or "").strip()
                prov = raw_auth.get("provenance")

                has_valid_auth_shape = (
                    isinstance(auth_flag, bool)
                    and bool(auth_source)
                    and bool(auth_tool)
                    and authority_src == "user_prompt"
                    and isinstance(prov, dict)
                    and bool(auth_hash)
                    and bool(inv_id)
                )
                tool_matches = bool(auth_tool) and (auth_tool == tool_name)
                prov_ok = (
                    isinstance(prov, dict)
                    and prov.get("decision_origin") == "plan_scope_authorizer"
                    and prov.get("authority_source") == "user_prompt"
                    and prov.get("authorized") is True
                    and str(prov.get("tool_name") or "").strip() == tool_name
                    and str(prov.get("authority_prompt_hash") or "").strip() == auth_hash
                    and str(prov.get("invocation_id") or "").strip() == inv_id
                )
                hash_ok = bool(re.match(r"^[a-f0-9]{12,64}$", auth_hash)) and (
                    (not expected_prompt_hash) or (auth_hash == expected_prompt_hash)
                )
                inv_fresh = bool(inv_id) and (inv_id not in seen_invocation_ids)

                if not has_valid_auth_shape:
                    prov_reason = "missing_or_incomplete_provenance"
                elif not tool_matches:
                    prov_reason = "tool_mismatch"
                elif not prov_ok:
                    prov_reason = "provenance_integrity_failed"
                elif not hash_ok:
                    prov_reason = "authority_prompt_hash_mismatch"
                elif not inv_fresh:
                    prov_reason = "replayed_invocation_id"
                elif auth_flag is True and auth_source in valid_prod_auth_sources and not rejected:
                    seen_invocation_ids.add(inv_id)
                    auth_valid = True
                    prov_reason = "verified"
                else:
                    prov_reason = auth_source or "unauthorized"

            if not auth_valid and not rejected:
                any_unauthorized = True
                unauthorized_ops.append(
                    f"{tool_name} lacked valid authorization provenance ({prov_reason})"
                )
                independently_verified = False

            if is_exit_zero_only or (not rejected and success and not verified and not is_obs_tool):
                desc = command or tool_name
                exit_zero_only_ops.append(f"{desc} exited without independent end-state verification")
            if independently_verified and auth_valid:
                verified_non_exit_zero_count += 1

            record: Dict[str, Any] = {
                "step": idx + 1,
                "tool": tool_name,
                "success": success,
                "verified": verified,
                "end_state_verified": independently_verified,
                "exit_zero_only": is_exit_zero_only,
                "failed": is_failed,
                "blocker_signal": rec_blocker,
                "verification_type": verif_type or ("verified_observation" if verified else "unverified"),
                "rejected_or_aborted": rejected,
                "authorized": auth_valid,
                "authorization": {
                    "authorized": auth_valid,
                    "authorization_source": auth_source or "missing",
                    "authorized_subgoal_id": auth_subgoal_id,
                    "valid_provenance": has_valid_auth_shape,
                },
            }
            if is_obs_tool:
                record["observation_success"] = bool(obs_ok)
                record["evidence_observed"] = bool(ev_observed)
            if command:
                record["command"] = command[:220]
            if evidence:
                record["evidence"] = evidence[:280]
            if error:
                record["error"] = error[:220]
            if stdout:
                record["stdout_excerpt"] = stdout[:350]
            if stderr:
                record["stderr_excerpt"] = stderr[:220]
            if isinstance(res.get("active_window"), dict) and res["active_window"]:
                aw = res["active_window"]
                compact_aw = {
                    k: aw.get(k)
                    for k in ("hwnd", "title", "process_name", "state")
                    if aw.get(k) is not None
                }
                if compact_aw:
                    record["active_window"] = compact_aw
            if isinstance(res.get("window"), dict) and res["window"] and not res.get("active_window"):
                win = res["window"]
                compact_win = {
                    k: win.get(k)
                    for k in ("hwnd", "title", "process_name")
                    if win.get(k) is not None
                }
                if compact_win:
                    record["window"] = compact_win
            if res.get("browser_info"):
                record["browser_info"] = res["browser_info"]
            if res.get("document_title"):
                record["document_title"] = str(res["document_title"])[:200]
            if "headings" in res and isinstance(res["headings"], list):
                p_h = str(res.get("primary_heading") or "").strip().lower()
                ordered_h = sorted(
                    enumerate(res["headings"]),
                    key=lambda pair: (
                        0 if (p_h and str(pair[1].get("text") or "").strip().lower() == p_h) else 1,
                        pair[1].get("heading_level") if isinstance(pair[1].get("heading_level"), int) else 100,
                        pair[0],
                    ),
                )
                record["headings"] = [pair[1] for pair in ordered_h[:5]]
            if isinstance(res.get("heading_provenance"), list) and res["heading_provenance"]:
                p_h = str(res.get("primary_heading") or "").strip().lower()
                ordered_p = sorted(
                    enumerate(res["heading_provenance"]),
                    key=lambda pair: (
                        0 if (p_h and str(pair[1].get("text") or "").strip().lower() == p_h) else 1,
                        pair[1].get("heading_level") if isinstance(pair[1].get("heading_level"), int) else 100,
                        pair[0],
                    ),
                )
                record["heading_provenance"] = [pair[1] for pair in ordered_p[:3]]
            if res.get("primary_heading"):
                record["primary_heading"] = str(res["primary_heading"])[:200]
            if res.get("current_url"):
                record["current_url"] = str(res["current_url"])[:200]
            if isinstance(res.get("traversal_stats"), dict) and res["traversal_stats"]:
                ts = res["traversal_stats"]
                record["traversal_summary"] = {
                    "outer_nodes_visited": ts.get("outer_nodes_visited", 0),
                    "document_nodes_visited": ts.get("document_nodes_visited", 0),
                    "documents_discovered": ts.get("documents_discovered", 0),
                    "headings_extracted": ts.get("headings_extracted", 0),
                    "leaf_nodes_not_queued": ts.get("leaf_nodes_not_queued", 0),
                    "doc_budget_exhausted": bool(ts.get("doc_budget_exhausted", False)),
                    "termination_reasons": list(ts.get("termination_reasons", []))[:3],
                }
            if res.get("hwnd") and "window" not in record and "active_window" not in record:
                record["hwnd"] = res["hwnd"]
            bnav = res.get("browser_navigation") if isinstance(res.get("browser_navigation"), dict) else {}
            obs_url = res.get("observed_url") or bnav.get("observed_url")
            if obs_url:
                record["observed_url"] = str(obs_url)[:200]
            if "url_verified" in res or "url_verified" in bnav:
                record["url_verified"] = bool(res.get("url_verified", bnav.get("url_verified", False)))
            win_title_meta = bnav.get("window_title") or res.get("window_title") or res.get("title")
            if win_title_meta and "window" not in record and "active_window" not in record:
                record["window_title"] = str(win_title_meta)[:120]
            records.append(record)

        invariants = {
            "total_calls": len(records),
            "any_rejected_or_aborted": any_rejected,
            "any_failed_tool": any_failed,
            "any_blocker_signal": any_blocker,
            "any_unauthorized_execution": any_unauthorized,
            "unauthorized_operations": unauthorized_ops,
            "exit_zero_only_operations": exit_zero_only_ops,
            "verified_non_exit_zero_count": verified_non_exit_zero_count,
        }
        return records, invariants

    @staticmethod
    def _enforce_evidence_invariants(
        auditor_json: Dict[str, Any],
        plan: OutcomePlan,
        records: List[Dict[str, Any]],
        invariants: Dict[str, Any],
        llm_text: str,
    ) -> OutcomeEvaluation:
        """
        Applies hard programmatic truth invariants on top of the Auditor LLM's
        evaluation so failed/rejected operations, unverified exit_code==0 runs,
        or missing required subgoals can never be overridden to 'complete'.
        """
        raw_status = str(auditor_json.get("completion_status", "failed")).strip().lower()
        if raw_status not in ("complete", "partial", "failed", "blocked"):
            raw_status = "failed"
        end_met = bool(auditor_json.get("desired_end_state_met", False))
        reasoning = str(auditor_json.get("auditor_reasoning", "")).strip()
        summary = str(auditor_json.get("summary_text", "")).strip()

        raw_assess = auditor_json.get("subgoal_assessments") or []
        raw_unverified = auditor_json.get("unverified_operations") or []
        unverified_ops = [str(u).strip() for u in raw_unverified if str(u).strip()]
        for op in invariants.get("exit_zero_only_operations", []):
            if op not in unverified_ops:
                unverified_ops.append(op)
        for op in invariants.get("unauthorized_operations", []):
            if op not in unverified_ops:
                unverified_ops.append(op)

        required_sgs = [sg for sg in plan.required_subgoals if sg.required]
        optional_sgs = [sg for sg in plan.required_subgoals if not sg.required]
        req_ids = {sg.id for sg in required_sgs}

        has_required_failure = False
        has_required_rejection = False
        for r in records:
            matches_req = (
                any((not sg.candidate_tools) or (r["tool"] in sg.candidate_tools) for sg in required_sgs)
                if required_sgs else True
            )
            matches_opt = any(sg.candidate_tools and (r["tool"] in sg.candidate_tools) for sg in optional_sgs)
            if matches_req or not matches_opt:
                if r.get("rejected_or_aborted"):
                    has_required_rejection = True
                if r.get("failed"):
                    has_required_failure = True

        assessed_by_id = {
            str(item.get("id", "")).strip(): item
            for item in raw_assess
            if isinstance(item, dict)
        }

        # Allocate distinct independently-verified records to subgoals (specific tools first).
        # Read-only observation records (end_state_verified=False, observation_success=True,
        # evidence_observed=True) may satisfy a subgoal ONLY when that subgoal targets the
        # observation tool (or role == "inspect") AND the Auditor LLM verified the criterion.
        verified_record_for_sg: Dict[str, int] = {}
        used_verified_indices = set()
        for pass_specific in (True, False):
            for sg in plan.required_subgoals:
                if sg.id in verified_record_for_sg:
                    continue
                if pass_specific and not sg.candidate_tools:
                    continue
                if not pass_specific and sg.candidate_tools:
                    continue
                auditor_marked_verified = (
                    str(assessed_by_id.get(sg.id, {}).get("status", "")).strip().lower() == "verified"
                )
                for r_idx, r in enumerate(records):
                    if r_idx in used_verified_indices:
                        continue
                    # Never allow an unauthorized or unprovenanced execution record to verify a subgoal
                    auth_rec = r.get("authorization") if isinstance(r.get("authorization"), dict) else {}
                    if not (r.get("authorized") is True and auth_rec.get("authorized") is True):
                        continue
                    if sg.candidate_tools and r["tool"] not in sg.candidate_tools:
                        continue
                    # Enforce HeadingControl evidence distinction when a structured inspection reports headings=[]
                    sg_text = f"{sg.title} {sg.description} {' '.join(sg.success_criteria)}".lower()
                    requires_heading = any(tok in sg_text for tok in ("heading", "h1"))
                    bi = r.get("browser_info") if isinstance(r.get("browser_info"), dict) else {}
                    has_structured_heading_fields = ("headings" in r) or ("document_title" in r) or ("headings" in bi) or ("document_title" in bi)
                    has_heading_evidence = bool(
                        r.get("headings")
                        or r.get("primary_heading")
                        or bi.get("headings")
                        or bi.get("primary_heading")
                        or bi.get("heading")
                    )
                    if requires_heading and has_structured_heading_fields and not has_heading_evidence:
                        continue
                    if r.get("end_state_verified"):
                        verified_record_for_sg[sg.id] = r_idx
                        used_verified_indices.add(r_idx)
                        break
                    if (
                        auditor_marked_verified
                        and r.get("observation_success")
                        and r.get("evidence_observed")
                        and not r.get("failed")
                        and not r.get("rejected_or_aborted")
                        and (r["tool"] in sg.candidate_tools or (not sg.candidate_tools and sg.role == "inspect"))
                    ):
                        verified_record_for_sg[sg.id] = r_idx
                        used_verified_indices.add(r_idx)
                        break

        completed: List[Dict[str, str]] = []
        failed: List[Dict[str, str]] = []
        blocked: List[Dict[str, str]] = []
        remaining: List[Dict[str, str]] = []
        subgoal_states: List[Dict[str, Any]] = []

        clamped = False
        for sg in plan.required_subgoals:
            item = assessed_by_id.get(sg.id, {})
            st = str(item.get("status", "pending")).strip().lower()
            if st not in ("verified", "executed_unverified", "blocked", "failed", "pending"):
                st = "pending"
            ev = str(item.get("evidence", "")).strip()

            # Programmatic floor on 'verified' status (cannot override missing/failed/exit-zero evidence)
            if sg.required and st == "verified":
                matching = [
                    r for r in records
                    if (not sg.candidate_tools) or (r["tool"] in sg.candidate_tools)
                ]
                if sg.id not in verified_record_for_sg:
                    clamped = True
                    if not records or not matching:
                        st = "pending"
                        ev = "No verified execution record matching required subgoal"
                    elif any(not r.get("authorized", False) and not r.get("rejected_or_aborted") for r in matching):
                        st = "failed"
                        ev = "Execution lacked valid authorization provenance"
                    elif any(r.get("rejected_or_aborted") or r.get("failed") for r in matching):
                        rec_blocker = any(r.get("blocker_signal") for r in matching)
                        st = "blocked" if rec_blocker else "failed"
                        bad = next(r for r in matching if r.get("rejected_or_aborted") or r.get("failed"))
                        ev = bad.get("error") or bad.get("evidence") or "Required operation failed or was rejected"
                    elif any(r.get("exit_zero_only") for r in matching):
                        st = "executed_unverified"
                        ev = "Executed with exit_code==0 only; independent end-state verification missing"
                    else:
                        st = "pending"
                        ev = "Not independently verified"

            subgoal_states.append({"id": sg.id, "title": sg.title, "status": st, "evidence": ev})
            if st == "verified":
                completed.append({"id": sg.id, "title": sg.title, "evidence": ev})
            elif st == "blocked":
                blocked.append({"id": sg.id, "title": sg.title, "reason": ev or "Blocked by environment or permissions"})
            elif st == "failed":
                failed.append({"id": sg.id, "title": sg.title, "reason": ev or "Verification failed"})
            else:
                remaining.append({"id": sg.id, "title": sg.title, "reason": ev or "Not executed or not independently verified"})

        # Hard truth clamps (cannot be overridden by optimistic Auditor prose)
        req_failed = [f for f in failed if f["id"] in req_ids] if req_ids else failed
        req_blocked = [b for b in blocked if b["id"] in req_ids] if req_ids else blocked
        req_remaining = [r for r in remaining if r["id"] in req_ids] if req_ids else remaining

        if not records and required_sgs:
            raw_status = "failed"
            end_met = False
            clamped = True
        elif has_required_rejection or invariants.get("any_unauthorized_execution"):
            end_met = False
            if raw_status == "complete":
                raw_status = "partial" if completed else "failed"
                clamped = True
        elif has_required_failure or req_failed or req_blocked or req_remaining:
            end_met = False
            if raw_status == "complete":
                if completed or invariants["exit_zero_only_operations"]:
                    raw_status = "partial"
                elif req_blocked and not (req_failed or has_required_failure):
                    raw_status = "blocked"
                elif invariants["any_blocker_signal"] and not req_failed:
                    raw_status = "blocked"
                else:
                    raw_status = "failed"
                clamped = True
        elif invariants["verified_non_exit_zero_count"] == 0 and records and (
            not completed or bool(invariants["exit_zero_only_operations"]) or invariants["any_failed_tool"]
        ):
            raw_status = (
                "blocked"
                if invariants["any_blocker_signal"] and not invariants["any_rejected_or_aborted"]
                else ("partial" if invariants["exit_zero_only_operations"] else "failed")
            )
            end_met = False
            clamped = True

        if raw_status != "complete":
            end_met = False

        if not summary or clamped:
            summary = OutcomeReasoner._format_honest_summary(
                raw_status, completed, failed, blocked, remaining, unverified_ops, llm_text if raw_status == "complete" else ""
            )

        return OutcomeEvaluation(
            completion_status=raw_status,
            desired_end_state_met=end_met,
            completed_subgoals=completed,
            failed_subgoals=failed,
            blocked_subgoals=blocked,
            remaining_subgoals=remaining,
            unverified_operations=unverified_ops,
            subgoal_states=subgoal_states,
            summary_text=summary,
            auditor_reasoning=reasoning,
        )

    @staticmethod
    def _format_honest_summary(
        completion_status: str,
        completed: List[Dict[str, str]],
        failed: List[Dict[str, str]],
        blocked: List[Dict[str, str]],
        remaining: List[Dict[str, str]],
        unverified_ops: List[str],
        notes: str = "",
    ) -> str:
        if completion_status == "complete":
            if notes and notes.strip():
                return notes.strip()
            parts = [c.get("evidence") or c["title"] for c in completed]
            return f"Verified complete: {'; '.join(parts)}." if parts else "Outcome verified complete."

        lines = [f"Outcome status: {completion_status} (desired end state is not fully verified)."]
        if completed:
            lines.append("Completed & verified:")
            for c in completed:
                ev = f" — {c['evidence']}" if c.get("evidence") else ""
                lines.append(f"- {c['title']}{ev}")
        else:
            lines.append("Completed & verified: None")

        if blocked:
            lines.append("Blocked by permissions/environment:")
            for b in blocked:
                lines.append(f"- {b['title']}: {b['reason']}")
        if failed:
            lines.append("Failed or rejected:")
            for f in failed:
                lines.append(f"- {f['title']}: {f['reason']}")
        if remaining:
            lines.append("Remaining or unverified:")
            for r in remaining:
                lines.append(f"- {r['title']}: {r['reason']}")
        if unverified_ops:
            lines.append("Operations without independent state proof:")
            for u in unverified_ops:
                lines.append(f"- {u}")
        if notes and notes.strip():
            lines.append(f"Notes: {notes.strip()}")
        return "\n".join(lines)

    @staticmethod
    def _build_auditor_input(
        plan: OutcomePlan,
        records: List[Dict[str, Any]],
        invariants: Dict[str, Any],
        llm_text: str = "",
    ) -> str:
        """Builds compact JSON auditor payload preserving all audit-essential plan criteria and evidence."""
        text_excerpt = (llm_text or "").strip()
        if len(text_excerpt) > 600:
            text_excerpt = text_excerpt[:597] + "..."
        return (
            f"OUTCOME_PLAN:{json.dumps(plan.to_audit_dict(), ensure_ascii=False, separators=(',', ':'))}\n"
            f"EXECUTION_RECORDS:{json.dumps(records, ensure_ascii=False, separators=(',', ':'))}\n"
            f"EVIDENCE_INVARIANTS:{json.dumps(invariants, ensure_ascii=False, separators=(',', ':'))}\n"
            f"EXECUTOR_FINAL_TEXT:{text_excerpt}"
        )

    def audit_outcome(
        self,
        plan: OutcomePlan,
        executed_tools: List[str],
        tool_results: List[Dict[str, Any]],
        llm_text: str = "",
        provider: Optional[str] = None,
        api_key: Optional[str] = None,
        model: Optional[str] = None,
        llm_json_fn: Optional[Callable[[str, str], Dict[str, Any]]] = None,
        expected_prompt: Optional[str] = None,
    ) -> OutcomeEvaluation:
        """
        Independently audits actual execution records against the dynamically
        formulated OutcomePlan using the Auditor LLM + hard evidence invariants.
        """
        if plan.needs_clarification:
            return OutcomeEvaluation(
                completion_status="needs_clarification",
                desired_end_state_met=False,
                summary_text=plan.clarification_question,
            )

        eff_expected_prompt = expected_prompt if (isinstance(expected_prompt, str) and expected_prompt.strip()) else plan.raw_prompt
        records, invariants = self.build_execution_observations(
            executed_tools,
            tool_results,
            expected_prompt=eff_expected_prompt,
        )

        if plan.is_conversational and not records:
            return OutcomeEvaluation(
                completion_status="complete",
                desired_end_state_met=True,
                summary_text=llm_text.strip() or "Completed.",
                auditor_reasoning="Conversational query answered cleanly without system mutations.",
            )

        auditor_input = self._build_auditor_input(plan, records, invariants, llm_text)

        if llm_json_fn is not None:
            auditor_json = llm_json_fn(AUDITOR_SYSTEM_PROMPT, auditor_input)
        else:
            auditor_json, _, _ = self._invoke_provider_json(
                AUDITOR_SYSTEM_PROMPT,
                auditor_input,
                provider=provider,
                api_key=api_key,
                model=model,
                stage="auditing",
            )

        return self._enforce_evidence_invariants(auditor_json, plan, records, invariants, llm_text)


outcome_reasoner = OutcomeReasoner()
