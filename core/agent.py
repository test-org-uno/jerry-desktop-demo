import json
import re
import time
import random
import logging
import httpx
from typing import Dict, Any, List, Generator, Optional, Tuple
from config import config, redact_secrets
from core.memory import memory
from core.tools import TOOL_DEFINITIONS, tool_dispatcher
from core.intent_classifier import is_tool_call_aligned
from core.plan_scope_authorizer import plan_scope_authorizer, AuthorizationDecision
from core.outcome_reasoner import (
    outcome_reasoner,
    OutcomePlan,
    OutcomeReasoningError,
    ToolCapabilityCatalog,
)
from core.rate_limiter import rate_limit_tracker, estimate_payload_tokens
from core.gemini_history import (
    reconstruct_gemini_contents_from_history,
    validate_gemini_contents,
    repair_gemini_contents,
    build_openai_history_messages,
    shrink_openai_messages_for_retry,
)

logger = logging.getLogger("jerry.agent")


def extract_retry_delay(resp: httpx.Response) -> Optional[float]:
    """Extracts retry delay in seconds from HTTP headers or response body."""
    retry_header = resp.headers.get("retry-after")
    if retry_header:
        try:
            return float(retry_header)
        except ValueError:
            pass
    try:
        body = resp.json()
        details = body.get("error", {}).get("details", [])
        for d in details:
            if isinstance(d, dict) and "retryDelay" in d:
                raw_delay = str(d["retryDelay"]).rstrip("s")
                return float(raw_delay)
    except Exception:
        pass
    return None

SYSTEM_INSTRUCTION = """You are Jerry 2.0, an autonomous Windows desktop agent. Execute requested tasks using available tools.

SAFETY & SCOPE:
- Execute ONLY actions requested in the current prompt. Prior conversation history is context only; NEVER repeat or continue earlier tasks unless explicitly re-requested.
- Filesystem tasks: use create_directory, write_file, verify_file_content (NEVER launch Notepad/editors).
- Power, timezone, service & settings: use set_power_timeout, set_timezone, manage_service, or control_system_setting. Never use run_powershell for system mutations. Never touch unrelated apps/files.
- GUI/browser tools (launch_application, manage_window, inspect_window_elements, click_element_or_coords, type_text): use ONLY when requested; keep PowerShell output targeted (never dump full logs).
- Outcome Verification: Exit code 0 or process launch alone never proves desired state. Independently inspect OS/UI/file state before finishing; report partial or blocked outcomes honestly."""

def to_gemini_tools(openai_tools: list) -> list:
    """Converts OpenAI format tool definitions to native Gemini function declarations."""
    declarations = []
    for t in openai_tools:
        fn = t.get("function", {})
        params = fn.get("parameters", {})
        
        # Upper-case types for Gemini
        def fix_schema(s):
            if not isinstance(s, dict):
                return s
            new_s = {}
            for k, v in s.items():
                if k == "type" and isinstance(v, str):
                    new_s[k] = v.upper()
                elif k == "properties" and isinstance(v, dict):
                    new_s[k] = {pk: fix_schema(pv) for pk, pv in v.items()}
                elif k == "items" and isinstance(v, dict):
                    new_s[k] = fix_schema(v)
                else:
                    new_s[k] = v
            return new_s

        declarations.append({
            "name": fn.get("name"),
            "description": fn.get("description"),
            "parameters": fix_schema(params)
        })
    return [{"function_declarations": declarations}]


def clean_thinking_from_text(raw_text: str) -> Tuple[str, List[str]]:
    """
    Extracts and strips internal reasoning tags (<thought>, <think>, <reasoning>, <plan>)
    from model text output.
    Returns (cleaned_text, list_of_extracted_thoughts).
    """
    if not raw_text or not isinstance(raw_text, str):
        return "", []

    thoughts = []

    # 1. Strip matched pairs: <tag>...</tag>
    pattern = re.compile(
        r"<(thought|think|reasoning|plan)>([\s\S]*?)</\1>",
        re.IGNORECASE
    )

    def _replace_match(match):
        body = match.group(2).strip()
        if body:
            thoughts.append(body)
        return ""

    cleaned = pattern.sub(_replace_match, raw_text)

    # 2. Check for unclosed opening tag at the start/middle (e.g. streaming or cutoff)
    unclosed_pattern = re.compile(
        r"<(thought|think|reasoning|plan)>([\s\S]*)$",
        re.IGNORECASE
    )
    unclosed_match = unclosed_pattern.search(cleaned)
    if unclosed_match:
        body = unclosed_match.group(2).strip()
        if body:
            thoughts.append(body)
        cleaned = unclosed_pattern.sub("", cleaned)

    return cleaned.strip(), thoughts


def parse_gemini_candidate_parts(parts: List[Dict[str, Any]]) -> Dict[str, Any]:
    """
    Correctly distinguishes and parses:
    - function_calls: list of tool calls to execute
    - function_responses: list of function responses (if present)
    - final_texts: list of user-facing final text responses (non-thought)
    - internal_thoughts: list of internal thoughts/monologues (never displayed)
    """
    function_calls = []
    function_responses = []
    final_texts = []
    internal_thoughts = []

    for p in parts:
        if not isinstance(p, dict):
            continue

        # 1. Function Call
        if "functionCall" in p and isinstance(p["functionCall"], dict):
            fc = p["functionCall"]
            name = fc.get("name", "")
            if ":" in name:
                name = name.split(":")[-1]
            raw_args = fc.get("args") or fc.get("arguments") or {}
            if isinstance(raw_args, str):
                try:
                    args = json.loads(raw_args)
                except Exception:
                    args = {}
            elif isinstance(raw_args, dict):
                args = raw_args
            else:
                args = {}

            call_dict = {"name": name, "args": args}
            if fc.get("id"):
                call_dict["id"] = fc.get("id")
            if p.get("thoughtSignature"):
                call_dict["thoughtSignature"] = p.get("thoughtSignature")
            function_calls.append(call_dict)
            continue

        # 2. Function Response
        if "functionResponse" in p and isinstance(p["functionResponse"], dict):
            function_responses.append(p["functionResponse"])
            continue

        # 3. Text & Thoughts
        if "text" in p and isinstance(p["text"], str):
            text_val = p["text"]
            # Check if explicitly flagged as thought by Gemini API
            if bool(p.get("thought", False)):
                internal_thoughts.append(text_val.strip())
                continue

            # Check for embedded thinking tags (<thought>, <think>, etc.)
            clean_txt, extracted_thoughts = clean_thinking_from_text(text_val)
            if extracted_thoughts:
                internal_thoughts.extend(extracted_thoughts)
            if clean_txt:
                final_texts.append(clean_txt)

    return {
        "function_calls": function_calls,
        "function_responses": function_responses,
        "final_texts": final_texts,
        "internal_thoughts": internal_thoughts
    }


ACTION_VERBS = {
    "open", "launch", "start", "navigate", "browse", "visit", "go",
    "read", "inspect", "check", "verify", "type", "write", "enter", "input",
    "click", "press", "minimize", "maximize", "restore", "close",
    "turn", "toggle", "switch", "focus", "copy", "paste", "set",
    "create", "make", "delete", "remove", "save"
}

def is_single_action_request(
    prompt: str,
    outcome_plan: Optional[OutcomePlan] = None,
) -> bool:
    """
    Determines whether a request can complete in a single verified atomic action.
    When an OutcomePlan is available, defers to its dynamically planned subgoals
    rather than surface syntax alone; otherwise performs purely structural
    sentence/conjunction boundary checks (zero domain heuristics).
    """
    if outcome_plan is not None:
        return bool(
            not outcome_plan.needs_clarification
            and (outcome_plan.is_conversational or (outcome_plan.is_single_atomic and len(outcome_plan.required_subgoals) <= 1))
        )

    if not prompt:
        return True

    p = prompt.strip().lower()

    # 1. Multi-line requests or semicolons indicate multi-step instructions
    if "\n" in p or ";" in p:
        return False

    # 2. Check for numbered steps or bullet lists: "1.", "2.", "step 1", "1)"
    if re.search(r'(\bstep\s*\d+|\b\d+\.|\b\d+\))', p):
        return False

    # 3. Check for sequential conjunctions and connectors
    sequence_markers = [
        " and then ", " then ", " after that ", " next ",
        " afterwards ", " subsequently ", " followed by ",
        " before that ", " also "
    ]
    if any(marker in p for marker in sequence_markers):
        return False

    # 4. Multiple sentences separated by punctuation (. ! ?)
    sentence_chunks = [s.strip() for s in re.split(r'[.!?]+(?:\s+|$)', p) if s.strip()]
    if len(sentence_chunks) > 1:
        action_sentence_count = 0
        for s in sentence_chunks:
            tokens = set(re.findall(r'\b[a-z]+\b', s))
            if tokens.intersection(ACTION_VERBS):
                action_sentence_count += 1
        if action_sentence_count >= 2:
            return False

    # 5. Compound clauses separated by " and ", " to ", " with ", or commas
    clauses = re.split(r'\b(?:and|to|with)\b|,', p)
    if len(clauses) > 1:
        distinct_action_clauses = 0
        for cl in clauses:
            tokens = set(re.findall(r'\b[a-z]+\b', cl.strip()))
            if tokens.intersection(ACTION_VERBS):
                distinct_action_clauses += 1
        if distinct_action_clauses >= 2:
            return False

    # 6. Check total count of distinct action verbs in prompt
    tokens = re.findall(r'\b[a-z]+\b', p)
    found_verbs = {w for w in tokens if w in ACTION_VERBS}
    if len(found_verbs) >= 2:
        return False

    return True


def are_all_prompt_goals_satisfied(
    user_prompt: str,
    executed_tools: List[str],
    tool_results: List[Dict[str, Any]],
    outcome_plan: Optional[OutcomePlan] = None,
) -> bool:
    """
    Generic evidence-based check evaluating whether executed tool observations cover
    the dynamically planned subgoals without task-specific keyword recipes.
    Fast-path termination checks enforce authorization provenance, expected prompt
    hash correspondence, and independent post-execution proof (never bare exit_code==0).
    """
    eff_expected = user_prompt.strip() if isinstance(user_prompt, str) and user_prompt.strip() else None
    records, invariants = outcome_reasoner.build_execution_observations(
        executed_tools,
        tool_results,
        expected_prompt=eff_expected,
    )
    if (
        invariants["any_rejected_or_aborted"]
        or invariants["any_failed_tool"]
        or invariants["any_unauthorized_execution"]
    ):
        return False

    if outcome_plan is None:
        return bool(
            records
            and invariants["verified_non_exit_zero_count"] > 0
            and all(r.get("authorized") is True and r.get("end_state_verified") is True for r in records)
        )

    if outcome_plan.is_conversational and not outcome_plan.required_subgoals:
        return True

    required_sgs = [sg for sg in outcome_plan.required_subgoals if sg.required]
    if not required_sgs:
        return True
    if not records or invariants["verified_non_exit_zero_count"] == 0:
        return False

    # Match required subgoals greedily against distinct authorized & independently verified observations
    verified_indices = [
        idx for idx, rec in enumerate(records)
        if (
            rec.get("authorized") is True
            and rec.get("end_state_verified") is True
            and rec["verified"]
            and rec["verification_type"] != "command_exit_zero"
        )
    ]
    used_indices = set()
    for sg in required_sgs:
        matched_idx = None
        for idx in verified_indices:
            if idx in used_indices:
                continue
            tool_name = records[idx]["tool"]
            if not sg.candidate_tools or tool_name in sg.candidate_tools:
                matched_idx = idx
                break
        if matched_idx is None:
            return False
        used_indices.add(matched_idx)

    return True


class JerryAgent:
    """Autonomous agent engine for Windows execution."""

    def _build_goal_instruction(self, user_prompt: str, outcome_plan: Optional[OutcomePlan] = None) -> str:
        """Builds the structured goal & outcome reasoning block for LLM system instructions."""
        base = f"\n\nCURRENT GOAL: \"{user_prompt}\""
        if outcome_plan is None:
            return base
        return base + "\n" + outcome_plan.to_prompt_context()

    def _build_outcome_feedback_note(
        self,
        outcome_plan: Optional[OutcomePlan],
        executed_tools: List[str],
        tool_results: List[Dict[str, Any]],
    ) -> str:
        """Emits concise correction hint ONLY when unverified exit-0 or failed tools require follow-up."""
        if outcome_plan is None or not outcome_plan.is_multi_subgoal or not executed_tools:
            return ""
        records, invariants = outcome_reasoner.build_execution_observations(executed_tools, tool_results)
        issues = []
        for rec in records:
            if rec["verification_type"] == "command_exit_zero":
                issues.append(f"Step {rec['step']} [{rec['tool']}] exit_code==0 ONLY (not verified)")
            elif not rec["verified"]:
                issues.append(f"Step {rec['step']} [{rec['tool']}] FAILED")
        if not issues and not invariants["exit_zero_only_operations"]:
            return ""
        return "PENDING VERIFICATION/RECOVERY: " + "; ".join(issues) + ". Verify all remaining required subgoals."

    @staticmethod
    def _prioritize_heading_records(
        items: Any,
        primary_heading: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Orders semantic heading or provenance dicts: primary_heading / H1 first, then lowest level."""
        if not isinstance(items, list):
            return []
        norm_primary = str(primary_heading or "").strip().lower()
        indexed: List[Tuple[Tuple[int, int, int], Dict[str, Any]]] = []
        for idx, item in enumerate(items):
            if not isinstance(item, dict):
                continue
            txt = str(item.get("text") or "").strip()
            is_primary = 0 if (norm_primary and txt.lower() == norm_primary) else 1
            lvl = item.get("heading_level")
            lvl_rank = lvl if (isinstance(lvl, int) and not isinstance(lvl, bool) and 1 <= lvl <= 9) else 100
            indexed.append(((is_primary, lvl_rank, idx), item))
        indexed.sort(key=lambda pair: pair[0])
        return [pair[1] for pair in indexed]

    @staticmethod
    def _compact_heading_record(
        item: Dict[str, Any],
        include_aria_props: bool = False,
        include_hwnd_pid: bool = False,
        text_limit: int = 120,
    ) -> Dict[str, Any]:
        """Builds a compact heading/provenance dict preserving level, role, and semantic_source."""
        out: Dict[str, Any] = {}
        txt = str(item.get("text") or "").strip()
        if txt:
            out["text"] = txt[:text_limit]
        for k in ("heading_level", "semantic_source", "aria_role", "source_type", "control_type", "text_source"):
            val = item.get(k)
            if val not in (None, ""):
                out[k] = val
        if include_aria_props and item.get("aria_properties"):
            out["aria_properties"] = str(item["aria_properties"])[:64]
        if include_hwnd_pid:
            for k in ("hwnd", "pid"):
                if item.get(k) is not None:
                    out[k] = item[k]
        return out

    @staticmethod
    def _compact_live_tool_output(tool_name: str, result: Any, max_chars: int = 1600) -> str:
        """
        Compacts live tool results cleanly into valid JSON for active LLM turn context
        while preserving ownership (`window`, `active_window`), `browser_info`,
        essential heading provenance, `verification` booleans, `evidence`, and `error`.
        Never slices serialized JSON mid-string; always returns valid JSON for structured input.
        """
        eff_max = max(64, int(max_chars or 1600))

        def _fit_json(obj: Dict[str, Any]) -> str:
            return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))

        if isinstance(result, str):
            stripped = result.strip()
            if stripped.startswith(("{", "[")):
                try:
                    parsed = json.loads(stripped)
                    if isinstance(parsed, dict):
                        result = parsed
                    else:
                        result = {"tool": tool_name, "data": parsed}
                except Exception:
                    err_obj: Dict[str, Any] = {
                        "tool": tool_name,
                        "success": False,
                        "malformed_output": True,
                        "error": "Malformed JSON tool output; cannot structurally compact.",
                    }
                    preview_budget = max(0, eff_max - len(_fit_json(err_obj)) - 24)
                    if preview_budget > 12:
                        err_obj["raw_preview"] = stripped[:preview_budget]
                    out_err = _fit_json(err_obj)
                    if len(out_err) <= eff_max:
                        return out_err
                    err_obj.pop("raw_preview", None)
                    out_err = _fit_json(err_obj)
                    if len(out_err) <= eff_max:
                        return out_err
                    return _fit_json({"tool": tool_name, "malformed_output": True})
            else:
                return result if len(result) <= eff_max else result[: max(0, eff_max - 15)] + "... [compacted]"

        if not isinstance(result, dict):
            s = str(result or "")
            return s if len(s) <= eff_max else s[: max(0, eff_max - 15)] + "... [compacted]"

        compact = dict(result)
        # Deduplicate repeated nested prose when top-level evidence is already present
        if isinstance(compact.get("verification"), dict):
            v_copy = dict(compact["verification"])
            if compact.get("evidence"):
                v_copy.pop("evidence", None)
            if compact.get("verification_target"):
                v_copy.pop("target", None)
            compact["verification"] = v_copy
        if isinstance(compact.get("browser_navigation"), dict):
            bn_copy = dict(compact["browser_navigation"])
            if compact.get("evidence"):
                bn_copy.pop("evidence", None)
            if compact.get("verification_target"):
                bn_copy.pop("target", None)
            compact["browser_navigation"] = bn_copy

        serialized = _fit_json(compact)
        if len(serialized) <= eff_max:
            return serialized

        # Preserve authoritative authorization provenance metadata during compaction
        if isinstance(compact.get("authorization"), dict):
            compact["authorization"] = JerryAgent._compact_auth_envelope(compact["authorization"])

        # Extract compact traversal_summary from verbose traversal_stats before shedding elements
        raw_stats = compact.pop("traversal_stats", None)
        compact.pop("document_subtrees", None)
        if isinstance(raw_stats, dict) and not compact.get("traversal_summary"):
            compact["traversal_summary"] = {
                "outer_nodes": raw_stats.get("outer_nodes_visited", 0),
                "doc_nodes": raw_stats.get("document_nodes_visited", 0),
                "docs": raw_stats.get("documents_discovered", 0),
                "headings": raw_stats.get("headings_extracted", 0),
                "leaf_skipped": raw_stats.get("leaf_nodes_not_queued", 0),
                "term": list(raw_stats.get("termination_reasons", []))[:3],
            }

        # Prioritize and compact headings / heading_provenance / browser_info.headings
        primary_h = compact.get("primary_heading") or (
            compact["browser_info"].get("primary_heading")
            if isinstance(compact.get("browser_info"), dict)
            else None
        )
        prioritized_headings = JerryAgent._prioritize_heading_records(compact.get("headings"), primary_h)
        prioritized_prov = JerryAgent._prioritize_heading_records(compact.get("heading_provenance"), primary_h)

        if isinstance(compact.get("heading_provenance"), list):
            compact["heading_provenance"] = [
                JerryAgent._compact_heading_record(p, include_aria_props=False, include_hwnd_pid=False)
                for p in prioritized_prov[:3]
            ]

        if isinstance(compact.get("browser_info"), dict):
            bi_copy = dict(compact["browser_info"])
            bi_headings = JerryAgent._prioritize_heading_records(
                bi_copy.get("headings") or prioritized_headings, primary_h
            )
            if bi_headings:
                bi_copy["headings"] = [
                    JerryAgent._compact_heading_record(h, include_aria_props=False, include_hwnd_pid=False)
                    for h in bi_headings[:5]
                ]
            compact["browser_info"] = bi_copy
            # Avoid duplicating the same headings array at top level when browser_info has it
            if bi_headings and "headings" in compact:
                compact.pop("headings", None)
        elif prioritized_headings:
            compact["headings"] = [
                JerryAgent._compact_heading_record(h, include_aria_props=False, include_hwnd_pid=False)
                for h in prioritized_headings[:5]
            ]

        serialized = _fit_json(compact)
        if len(serialized) <= eff_max:
            return serialized

        # Structurally trim UIA elements list while preserving priority controls + browser_info/window
        if isinstance(compact.get("elements"), list) and compact["elements"]:
            priority_types = {"Heading", "Document", "Edit", "Hyperlink", "Text", "Button", "MenuItem", "TabItem", "ListItem"}
            slimmed = []
            for el in compact["elements"]:
                if not isinstance(el, dict):
                    continue
                el_copy = {k: v for k, v in el.items() if not (k == "is_enabled" and v is True) and v != ""}
                slimmed.append(el_copy)
            slimmed.sort(
                key=lambda e: (
                    0 if e.get("type") == "Heading" else (1 if e.get("type") == "Document" else (2 if e.get("type") in priority_types else 3))
                )
            )
            total_orig = len(slimmed)
            while len(slimmed) > 4:
                compact["elements"] = slimmed
                compact["elements_compacted"] = f"{len(slimmed)}/{total_orig}"
                serialized = _fit_json(compact)
                if len(serialized) <= eff_max:
                    return serialized
                slimmed = slimmed[: max(4, int(len(slimmed) * 0.75))]
            compact["elements"] = slimmed
            compact["elements_compacted"] = f"{len(slimmed)}/{total_orig}"
            serialized = _fit_json(compact)
            if len(serialized) <= eff_max:
                return serialized
            # Drop oversized raw element entries completely before sacrificing top-level heading/doc metadata
            compact.pop("elements", None)
            compact["elements_compacted"] = f"0/{total_orig}"
            serialized = _fit_json(compact)
            if len(serialized) <= eff_max:
                return serialized

        # Structurally trim visible_windows list while keeping active_window and system_overview intact
        if isinstance(compact.get("visible_windows"), list) and compact["visible_windows"]:
            wins = [
                {
                    "hwnd": w.get("hwnd"),
                    "title": str(w.get("title") or "")[:60],
                    "proc": w.get("process_name"),
                    "state": w.get("state"),
                }
                for w in compact["visible_windows"]
                if isinstance(w, dict)
            ]
            while len(wins) > 3:
                compact["visible_windows"] = wins
                serialized = _fit_json(compact)
                if len(serialized) <= eff_max:
                    return serialized
                wins = wins[: max(3, len(wins) - 2)]

        # Bound long stdout/stderr/evidence/message fields inside valid JSON envelope
        for text_key in ("stdout", "stderr", "evidence", "message"):
            val = compact.get(text_key)
            if isinstance(val, str) and len(val) > 360:
                compact[text_key] = val[:220] + "...[truncated]..." + val[-100:]

        serialized = _fit_json(compact)
        if len(serialized) <= eff_max:
            return serialized

        # Compact authorization summary so provenance survives all budget levels
        auth_summary = None
        if isinstance(compact.get("authorization"), dict):
            auth_summary = JerryAgent._compact_auth_envelope(compact["authorization"])

        # Last-resort valid summary envelope retaining core status, browser_info, provenance & traversal_summary
        fallback: Dict[str, Any] = {
            "tool": tool_name,
            "success": bool(compact.get("success", True)),
            "verified": compact.get("verified"),
        }
        if auth_summary is not None:
            fallback["authorization"] = auth_summary
        for keep_key in (
            "hwnd", "pid", "window", "browser_info",
            "document_title", "headings", "primary_heading", "current_url",
            "heading_provenance", "traversal_summary", "evidence", "error",
        ):
            if compact.get(keep_key) not in (None, "", [], {}):
                fallback[keep_key] = compact[keep_key]
        out = _fit_json(fallback)
        if len(out) <= eff_max:
            return out

        # Progressive structural shedding (strictly valid JSON at every step)
        if isinstance(fallback.get("window"), dict):
            w = fallback["window"]
            fallback["window"] = {
                k: v for k, v in {
                    "hwnd": w.get("hwnd"),
                    "title": str(w.get("title") or "")[:60],
                    "process_name": w.get("process_name"),
                }.items() if v is not None and v != ""
            }
        if isinstance(fallback.get("browser_info"), dict):
            for dup_k in ("document_title", "headings", "primary_heading", "current_url"):
                fallback.pop(dup_k, None)
            bi = dict(fallback["browser_info"])
            if isinstance(bi.get("headings"), list):
                bi["headings"] = bi["headings"][:3]
            fallback["browser_info"] = bi
        if isinstance(fallback.get("headings"), list):
            fallback["headings"] = fallback["headings"][:3]
        if isinstance(fallback.get("heading_provenance"), list):
            fallback["heading_provenance"] = fallback["heading_provenance"][:1]
        out = _fit_json(fallback)
        if len(out) <= eff_max:
            return out

        # Trim heading list down to 1 (primary/H1) and compact string lengths
        if isinstance(fallback.get("browser_info"), dict):
            bi = dict(fallback["browser_info"])
            if isinstance(bi.get("headings"), list):
                bi["headings"] = bi["headings"][:1]
            bi.pop("window_title", None)
            if isinstance(bi.get("document_title"), str):
                bi["document_title"] = bi["document_title"][:80]
            if isinstance(bi.get("current_url"), str):
                bi["current_url"] = bi["current_url"][:100]
            fallback["browser_info"] = bi
        if isinstance(fallback.get("headings"), list):
            fallback["headings"] = fallback["headings"][:1]
        if isinstance(fallback.get("evidence"), str) and len(fallback["evidence"]) > 160:
            fallback["evidence"] = fallback["evidence"][:157] + "..."
        out = _fit_json(fallback)
        if len(out) <= eff_max:
            return out

        # Tight budget: shed evidence prose & traversal_summary, keep core heading + URL + title
        fallback.pop("evidence", None)
        fallback.pop("traversal_summary", None)
        fallback.pop("heading_provenance", None)
        out = _fit_json(fallback)
        if len(out) <= eff_max:
            return out

        # Ultra-small budget: keep complete authorization provenance first, shedding optional text fields
        minimal: Dict[str, Any] = {
            "tool": tool_name,
            "success": bool(compact.get("success", True)),
        }
        if auth_summary is not None:
            minimal["authorization"] = auth_summary
        ph_val = primary_h or compact.get("primary_heading")
        url_val = compact.get("current_url") or (
            compact["browser_info"].get("current_url") if isinstance(compact.get("browser_info"), dict) else None
        )
        title_val = compact.get("document_title") or (
            compact["browser_info"].get("document_title") if isinstance(compact.get("browser_info"), dict) else None
        )
        if ph_val:
            minimal["primary_heading"] = str(ph_val)[:60]
        if url_val:
            minimal["current_url"] = str(url_val)[:60]
        if title_val:
            minimal["document_title"] = str(title_val)[:60]
        if compact.get("error"):
            minimal["error"] = str(compact["error"])[:60]
        out = _fit_json(minimal)
        if len(out) <= eff_max:
            return out

        # Shed optional descriptive metadata while keeping full auth provenance intact
        for trim_k in ("document_title", "current_url", "error", "primary_heading"):
            if trim_k in minimal:
                minimal[trim_k] = str(minimal[trim_k])[:24]
                if len(_fit_json(minimal)) <= eff_max:
                    return _fit_json(minimal)
        for drop_k in ("document_title", "current_url", "error", "primary_heading"):
            if drop_k in minimal:
                minimal.pop(drop_k, None)
                if len(_fit_json(minimal)) <= eff_max:
                    return _fit_json(minimal)

        # Extreme micro-budget fallback (< ~320 chars): pack maximal provenance fields that physically fit eff_max
        tiny_env: Dict[str, Any] = {"tool": tool_name[:24], "success": bool(compact.get("success", True))}
        if auth_summary is not None:
            auth_full = dict(auth_summary)
            tiny_env["authorization"] = auth_full
            if len(_fit_json(tiny_env)) <= eff_max:
                return _fit_json(tiny_env)
            # Incrementally trim longest secondary provenance keys without dropping core origin/hash/id unless forced by byte limit
            prov_src = dict(auth_full.get("provenance")) if isinstance(auth_full.get("provenance"), dict) else {}
            if prov_src:
                prov_src.pop("args_digest", None)
                auth_full["provenance"] = prov_src
                if len(_fit_json(tiny_env)) <= eff_max:
                    return _fit_json(tiny_env)
            core_auth: Dict[str, Any] = {
                k: v for k, v in auth_summary.items()
                if k in ("authorized", "authorization_source", "authority_source", "authority_prompt_hash", "invocation_id", "tool_name")
            }
            if prov_src:
                # Keep minimal verifiable provenance keys
                min_prov = {
                    k: prov_src[k]
                    for k in ("decision_origin", "authority_source", "authority_prompt_hash", "invocation_id", "tool_name", "authorized")
                    if k in prov_src
                }
                if min_prov:
                    core_auth["provenance"] = min_prov
            tiny_env["authorization"] = core_auth
            if len(_fit_json(tiny_env)) <= eff_max:
                return _fit_json(tiny_env)
            # Drop redundant top-level 'tool' (tool_name is inside authorization/provenance) before shedding provenance
            tiny_no_tool = {"success": tiny_env["success"], "authorization": core_auth}
            if len(_fit_json(tiny_no_tool)) <= eff_max:
                return _fit_json(tiny_no_tool)
            core_auth.pop("provenance", None)
            if len(_fit_json(tiny_env)) <= eff_max:
                return _fit_json(tiny_env)
            tiny_env["authorization"] = {
                k: v for k, v in auth_summary.items()
                if k in ("authorized", "authorization_source", "authority_prompt_hash", "invocation_id")
            }
        return _fit_json(tiny_env)

    @staticmethod
    def _select_plan_scoped_tool_definitions(
        outcome_plan: Optional[OutcomePlan],
        completed_subgoal_ids: Optional[List[str]] = None,
    ) -> List[Dict[str, Any]]:
        """
        Filters TOOL_DEFINITIONS to tools relevant to active/pending subgoals plus
        narrowly scoped observation tools (get_screen_state, inspect_window_elements).
        Runtime authorization in PlanScopeAuthorizer remains the hard security boundary.
        """
        if outcome_plan is None:
            return list(TOOL_DEFINITIONS)
        subgoals = getattr(outcome_plan, "required_subgoals", None)
        if not isinstance(subgoals, list) or not subgoals:
            return list(TOOL_DEFINITIONS)

        allowed_names = {"get_screen_state", "inspect_window_elements"}
        for sg in subgoals:
            sg_done = (completed_subgoal_ids and sg.id in completed_subgoal_ids) or getattr(sg, "status", "") == "completed"
            if not sg_done:
                for t in (getattr(sg, "candidate_tools", None) or []):
                    allowed_names.add(str(t).strip())

        scoped = [
            td for td in TOOL_DEFINITIONS
            if isinstance(td, dict) and td.get("function", {}).get("name") in allowed_names
        ]
        return scoped if scoped else list(TOOL_DEFINITIONS)

    @staticmethod
    def _compact_auth_envelope(raw_a: Dict[str, Any]) -> Dict[str, Any]:
        """Preserves minimal tamper-evident authorization provenance fields across output compaction."""
        compact_a: Dict[str, Any] = {
            "authorized": bool(raw_a.get("authorized")),
            "authorization_source": raw_a.get("authorization_source", ""),
        }
        for ak in (
            "authorized_subgoal_id",
            "tool_name",
            "authority_source",
            "authority_prompt_hash",
            "invocation_id",
        ):
            if raw_a.get(ak):
                compact_a[ak] = raw_a[ak]
        prov = raw_a.get("provenance")
        if isinstance(prov, dict):
            compact_prov = {
                pk: prov[pk]
                for pk in (
                    "decision_origin",
                    "authority_source",
                    "authority_prompt_hash",
                    "invocation_id",
                    "args_digest",
                    "authorized",
                    "tool_name",
                )
                if pk in prov and prov[pk] not in (None, "")
            }
            if compact_prov:
                compact_a["provenance"] = compact_prov
        return compact_a

    @staticmethod
    def _update_completed_subgoals(
        outcome_plan: Optional[OutcomePlan],
        tool_name: str,
        result: Any,
        completed_subgoal_ids: List[str],
    ) -> None:
        """
        Deterministically marks an active subgoal completed using verified execution evidence
        (never trusting model prose), enabling immediate revocation of exclusive tools.
        """
        if outcome_plan is None or not isinstance(result, dict):
            return
        if result.get("rejected_by_intent_guard") or result.get("aborted"):
            return
        auth = result.get("authorization")
        if not isinstance(auth, dict) or auth.get("authorized") is not True:
            return
        sg_id = str(auth.get("authorized_subgoal_id") or "").strip()
        if not sg_id or sg_id in completed_subgoal_ids:
            return

        subgoals = getattr(outcome_plan, "required_subgoals", None) or []
        matched_sg = next((sg for sg in subgoals if getattr(sg, "id", None) == sg_id), None)
        if matched_sg is None:
            return

        verif = result.get("verification") if isinstance(result.get("verification"), dict) else {}
        verif_type = str(verif.get("type") or "").strip().lower()
        is_obs = tool_name in ("get_screen_state", "inspect_window_elements") or (
            getattr(matched_sg, "role", "") == "inspect"
            and not plan_scope_authorizer.is_mutating_tool(tool_name)
        )
        if is_obs:
            done = bool(result.get("observation_success", result.get("success"))) and bool(result.get("verified", True))
        else:
            if verif_type == "command_exit_zero" or verif.get("end_state_verified") is False:
                done = False
            else:
                done = bool(result.get("success")) and bool(
                    result.get("verified") or verif.get("end_state_verified") is True
                )
        if done:
            completed_subgoal_ids.append(sg_id)

    @staticmethod
    def _should_fast_path_complete(
        user_prompt: str,
        outcome_plan: Optional[OutcomePlan],
        executed_tools: List[str],
        tool_results: List[Dict[str, Any]],
        current_step_tool_names: List[str],
        all_deterministic: bool,
        all_verified: bool,
        evidences: List[str],
    ) -> bool:
        """
        Determines whether the execution loop can finish cleanly without another LLM call.
        Never terminates early (even after verify_file_content) if other required subgoals remain
        incomplete or any executed operation failed/aborted.
        """
        if not (all_deterministic and all_verified and evidences):
            return False
        is_single_action = is_single_action_request(user_prompt, outcome_plan=outcome_plan)
        has_verif_step = "verify_file_content" in current_step_tool_names
        if not (is_single_action or has_verif_step):
            return False
        return are_all_prompt_goals_satisfied(
            user_prompt,
            executed_tools,
            tool_results,
            outcome_plan=outcome_plan,
        )

    def _run_pipeline(
        self,
        session_id: str,
        user_prompt: str,
        max_steps: int = 12,
        outcome_plan: Optional[OutcomePlan] = None,
        provider_override: Optional[str] = None,
        api_key_override: Optional[str] = None,
        model_override: Optional[str] = None,
        add_user_message: bool = True,
    ) -> Generator[Dict[str, Any], None, None]:
        if add_user_message:
            memory.add_message(session_id=session_id, role="user", content=user_prompt)
            yield {"type": "user_message", "content": user_prompt}

        provider = (provider_override or config.get("provider", "groq") or "groq").lower()
        api_key = api_key_override if api_key_override is not None else config.get_api_key(provider)
        model = model_override or config.get_active_model()

        # Stage 1: PLAN — dynamic Intent-to-Outcome planning grounded in live tools and minimal context
        if outcome_plan is None:
            yield {"type": "status", "message": "Analyzing user intent, preconditions, and verification criteria..."}
            try:
                outcome_plan = outcome_reasoner.formulate_plan(
                    user_prompt,
                    available_tools=TOOL_DEFINITIONS,
                    provider=provider,
                    api_key=api_key,
                    model=model,
                )
            except OutcomeReasoningError as e:
                yield {"type": "error", "message": e.message}
                return

        yield {"type": "outcome_plan", "plan": outcome_plan.to_dict()}

        # Smart clarification gate: ask ONLY when Planner identifies material/risky ambiguity
        if outcome_plan.needs_clarification:
            question = outcome_plan.clarification_question
            memory.add_message(session_id=session_id, role="assistant", content=question)
            yield {
                "type": "outcome_evaluation",
                "evaluation": {
                    "completion_status": "needs_clarification",
                    "desired_end_state_met": False,
                    "reason": outcome_plan.clarification_policy.get("reason", ""),
                    "clarification_question": question,
                },
            }
            yield {"type": "assistant_message", "content": question}
            return

        # Stage 2: EXECUTE — guarded provider loop
        exec_state: Dict[str, Any] = {
            "completed_cleanly": False,
            "halted_on_error": False,
            "final_llm_text": "",
            "executed_tools": [],
            "tool_results": [],
        }

        if provider == "gemini":
            exec_gen = self._run_gemini_turn(
                session_id, user_prompt, api_key, model, max_steps,
                outcome_plan=outcome_plan,
                emit_final_message=False,
                collect_execution=exec_state,
                executor_only=True,
            )
        else:
            exec_gen = self._run_openai_compatible_turn(
                session_id, user_prompt, provider, api_key, model, max_steps,
                outcome_plan=outcome_plan,
                emit_final_message=False,
                collect_execution=exec_state,
                executor_only=True,
            )

        for ev in exec_gen:
            if ev.get("type") == "error":
                exec_state["halted_on_error"] = True
            yield ev

        if exec_state.get("halted_on_error"):
            return

        # Stage 3: AUDIT — independent comparison of actual observations vs desired end state
        executed_tools = exec_state.get("executed_tools", [])
        tool_results = exec_state.get("tool_results", [])
        final_llm_text = exec_state.get("final_llm_text", "")

        if outcome_plan.is_conversational and not executed_tools:
            eval_dict = {
                "completion_status": "complete",
                "desired_end_state_met": True,
                "completed_subgoals": [],
                "failed_subgoals": [],
                "blocked_subgoals": [],
                "remaining_subgoals": [],
                "unverified_operations": [],
                "subgoal_states": [],
                "summary_text": final_llm_text,
                "auditor_reasoning": "Conversational response required no OS/tool verification.",
            }
            yield {"type": "outcome_evaluation", "evaluation": eval_dict}
            memory.add_message(session_id=session_id, role="assistant", content=final_llm_text)
            yield {"type": "assistant_message", "content": final_llm_text}
            return

        yield {"type": "status", "message": "Auditing outcome evidence against desired end state..."}
        try:
            evaluation = outcome_reasoner.audit_outcome(
                outcome_plan,
                executed_tools,
                tool_results,
                llm_text=final_llm_text,
                provider=provider,
                api_key=api_key,
                model=model,
                expected_prompt=user_prompt,
            )
        except OutcomeReasoningError as e:
            yield {"type": "error", "message": e.message}
            return

        eval_dict = evaluation.to_dict()
        yield {"type": "outcome_evaluation", "evaluation": eval_dict}
        final_msg = evaluation.summary_text
        memory.add_message(session_id=session_id, role="assistant", content=final_msg)
        yield {"type": "assistant_message", "content": final_msg}

    def run_turn(
        self,
        session_id: str,
        user_prompt: str,
        max_steps: int = 12,
        outcome_plan: Optional[OutcomePlan] = None,
    ) -> Generator[Dict[str, Any], None, None]:
        """Production entrypoint enforcing the full Plan -> Execute -> Audit pipeline."""
        yield from self._run_pipeline(
            session_id=session_id,
            user_prompt=user_prompt,
            max_steps=max_steps,
            outcome_plan=outcome_plan,
            add_user_message=True,
        )

    @staticmethod
    def _execute_tool_with_guards(
        tool_name: str,
        args: Dict[str, Any],
        user_prompt: str,
        rejected_sig_counts: Dict[str, int],
        failed_click_sigs: Dict[str, int],
        outcome_plan: Optional[Any] = None,
        completed_subgoal_ids: Optional[List[str]] = None,
        accumulated_tool_names: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """
        Shared guarded tool execution path across Gemini and OpenAI-compatible turns.
        Enforces plan-scope authorization, semantic intent alignment, prevents repeated
        rejected calls, and disables blind retries / repeated mouse clicks after uncertain outcomes.
        """
        try:
            call_sig = f"{tool_name}:{json.dumps(args, sort_keys=True)}"
        except Exception:
            call_sig = f"{tool_name}:{str(args)}"

        decision = plan_scope_authorizer.authorize_tool_call(
            tool_name=tool_name,
            arguments=args,
            user_prompt=user_prompt,
            outcome_plan=outcome_plan,
            completed_subgoal_ids=completed_subgoal_ids,
            executed_tools=accumulated_tool_names,
        )

        if not decision.authorized:
            reject_reason = decision.reason
            prior_count = rejected_sig_counts.get(call_sig, 0)
            rejected_sig_counts[call_sig] = prior_count + 1
            repeated = prior_count >= 1
            if repeated:
                reject_reason = f"Repeated rejected action: {reject_reason}. Do not attempt this action again."
            result = {
                "success": False,
                "verified": False,
                "rejected_by_intent_guard": True,
                "authorization": decision.to_dict(),
                "error": f"Tool call rejected: {reject_reason}. Focus strictly on the user's requested actions."
            }
            return {
                "result": result,
                "rejected": True,
                "repeated_halt": repeated,
                "click_failed": False,
                "verif_event": {
                    "type": "verification",
                    "target": f"Intent validation ({tool_name})",
                    "passed": False,
                    "evidence": f"Rejected unrequested action: {reject_reason}"
                }
            }

        # Disable blind retries / repeated mouse clicks after failed or uncertain outcomes
        if tool_name == "click_element_or_coords" and call_sig in failed_click_sigs:
            err = "Mouse click aborted: identical click previously failed or had an uncertain outcome. Blind click retries are disabled."
            result = {
                "success": False,
                "verified": False,
                "aborted": True,
                "authorization": decision.to_dict(),
                "error": err
            }
            return {
                "result": result,
                "rejected": False,
                "repeated_halt": True,
                "click_failed": True,
                "verif_event": {
                    "type": "verification",
                    "target": f"Click guard ({tool_name})",
                    "passed": False,
                    "evidence": err
                }
            }

        try:
            with tool_dispatcher.authorization_context(
                user_prompt=user_prompt,
                outcome_plan=outcome_plan,
                completed_subgoal_ids=completed_subgoal_ids,
                executed_tools=accumulated_tool_names,
            ):
                result = tool_dispatcher.execute(tool_name, args)
            if isinstance(result, dict):
                # Preserve the dispatcher's lease-consumed authorization decision; only populate
                # from pre-check when dispatcher itself was mocked without provenance output.
                disp_auth = result.get("authorization")
                has_disp_prov = (
                    isinstance(disp_auth, dict)
                    and isinstance(disp_auth.get("provenance"), dict)
                    and disp_auth["provenance"].get("decision_origin") == "plan_scope_authorizer"
                    and bool(disp_auth.get("invocation_id"))
                )
                if not result.get("rejected_by_intent_guard") and not has_disp_prov:
                    result["authorization"] = decision.to_dict()
        except Exception as e:
            result = {
                "success": False,
                "verified": False,
                "authorization": decision.to_dict(),
                "error": f"Tool execution failed with exception: {str(e)}"
            }

        click_failed = False
        if tool_name == "click_element_or_coords":
            ok = isinstance(result, dict) and bool(result.get("success")) and not result.get("aborted") and bool(result.get("verified", True))
            if not ok:
                failed_click_sigs[call_sig] = failed_click_sigs.get(call_sig, 0) + 1
                click_failed = True

        verif_event = None
        if isinstance(result, dict) and "verified" in result:
            verif_event = {
                "type": "verification",
                "target": result.get("verification_target", tool_name),
                "passed": bool(result.get("verified")),
                "evidence": result.get("evidence", result.get("message", ""))
            }

        return {
            "result": result,
            "rejected": False,
            "repeated_halt": False,
            "click_failed": click_failed,
            "verif_event": verif_event
        }

    def _run_gemini_turn(
        self,
        session_id: str,
        user_prompt: str,
        api_key: str,
        model: str,
        max_steps: int,
        outcome_plan: Optional[OutcomePlan] = None,
        emit_final_message: bool = True,
        collect_execution: Optional[Dict[str, Any]] = None,
        executor_only: bool = False,
    ) -> Generator[Dict[str, Any], None, None]:
        if not executor_only:
            yield from self._run_pipeline(
                session_id=session_id,
                user_prompt=user_prompt,
                max_steps=max_steps,
                outcome_plan=outcome_plan,
                provider_override="gemini",
                api_key_override=api_key,
                model_override=model,
                add_user_message=False,
            )
            return

        if not api_key:
            yield {"type": "error", "message": "Gemini API key is not configured."}
            return

        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"

        # Build contents from history adhering to Gemini API invariants with token budgeting
        raw_history = memory.get_messages(session_id=session_id, limit=60)
        contents = reconstruct_gemini_contents_from_history(raw_history, session_id=session_id, max_history_tokens=600)

        if not contents:
            contents = [{"role": "user", "parts": [{"text": user_prompt}]}]
        else:
            is_valid, val_errors = validate_gemini_contents(contents)
            if not is_valid:
                logger.warning(f"[Gemini Agent] History contents failed validation: {val_errors}. Attempting repair...")
                contents, _ = repair_gemini_contents(contents, session_id=session_id)
                is_valid, val_errors = validate_gemini_contents(contents)
                if not is_valid:
                    logger.error(f"[Gemini Agent] Repair failed: {val_errors}. Falling back to clean single user prompt turn.")
                    contents = [{"role": "user", "parts": [{"text": user_prompt}]}]

        last_verified_evidence = None
        accumulated_evidences = []
        accumulated_tool_names = []
        accumulated_tool_results = []
        completed_subgoal_ids: List[str] = []
        cumulative_tokens = 0
        rejected_tool_signature_counts: Dict[str, int] = {}
        failed_click_signatures: Dict[str, int] = {}
        consecutive_rejected_steps = 0
        consecutive_failed_click_steps = 0

        step_count = 0
        while step_count < max_steps:
            step_count += 1
            yield {"type": "status", "message": f"Jerry is thinking (Step {step_count})..."}

            # Enforce Gemini turn invariants before posting to API
            is_valid, val_errors = validate_gemini_contents(contents)
            if not is_valid:
                logger.warning(f"[Gemini Agent] Contents failed invariant check before Step {step_count}: {val_errors}. Repairing...")
                contents, _ = repair_gemini_contents(contents, session_id=session_id)
                is_valid, val_errors = validate_gemini_contents(contents)
                if not is_valid:
                    logger.error(f"[Gemini Agent] Invariant repair failed: {val_errors}. Falling back to clean single user prompt turn.")
                    contents = [{"role": "user", "parts": [{"text": user_prompt}]}]

            current_goal_prompt = self._build_goal_instruction(user_prompt, outcome_plan)
            progress_note = self._build_outcome_feedback_note(
                outcome_plan, accumulated_tool_names, accumulated_tool_results
            )
            if progress_note:
                current_goal_prompt += f"\n\n{progress_note}"
            scoped_tools = self._select_plan_scoped_tool_definitions(
                outcome_plan,
                completed_subgoal_ids=completed_subgoal_ids,
            )
            gemini_tools = to_gemini_tools(scoped_tools)
            payload = {
                "system_instruction": {
                    "parts": [{"text": SYSTEM_INSTRUCTION + current_goal_prompt}]
                },
                "contents": contents,
                "tools": gemini_tools,
                "generationConfig": {
                    "temperature": 0.2
                }
            }

            data = None
            max_retries = 8
            for attempt in range(max_retries):
                try:
                    with httpx.Client(timeout=60.0) as client:
                        resp = client.post(url, json=payload)
                        if resp.status_code in (401, 403):
                            yield {"type": "error", "message": f"Authentication Error ({resp.status_code}): Invalid or unauthorized Gemini API key. Check GEMINI_API_KEY in .env or settings."}
                            return

                        if resp.status_code == 429:
                            resp_text = resp.text.lower()
                            if "per day" in resp_text or "daily" in resp_text or "quotavalue: 20" in resp_text:
                                yield {"type": "error", "message": "Gemini Daily Quota Exceeded: Daily request limit reached. Please switch to Groq or OpenRouter."}
                                return

                            retry_delay = extract_retry_delay(resp)
                            if retry_delay and retry_delay > 15.0:
                                yield {
                                    "type": "error",
                                    "message": f"Gemini Minute Quota Exceeded (16,000 TPM limit). Google requires a cooldown of {retry_delay:.0f}s before next request."
                                }
                                return

                            if attempt < max_retries - 1:
                                wait_time = retry_delay if retry_delay else 12.0
                                yield {"type": "status", "message": f"Gemini rate limit reached. Waiting {wait_time:.1f}s before retry (attempt {attempt+1}/{max_retries})..."}
                                time.sleep(wait_time)
                                continue
                            else:
                                yield {"type": "error", "message": "Gemini Minute Quota Exceeded (16,000 TPM limit). Please wait 30-60 seconds before trying again."}
                                return

                        if resp.status_code == 503:
                            if attempt < 1:
                                base_backoff = 4.0 * (1.8 ** attempt)
                                jitter = random.uniform(0.5, 2.0)
                                backoff = min(20.0, base_backoff + jitter)
                                yield {"type": "status", "message": f"Gemini server busy (503). Retrying once in {backoff:.1f}s..."}
                                time.sleep(backoff)
                                continue
                            yield {
                                "type": "error",
                                "message": "Gemini Provider Unavailable (HTTP 503): Service is temporarily overloaded or unavailable upstream. Provider failure is distinct from tool rejection. Please retry later or switch providers."
                            }
                            return

                        if resp.status_code in (500, 502, 504):
                            if attempt < max_retries - 1:
                                base_backoff = 4.0 * (1.8 ** attempt)
                                jitter = random.uniform(0.5, 2.0)
                                backoff = min(20.0, base_backoff + jitter)
                                yield {"type": "status", "message": f"Gemini server busy/unavailable ({resp.status_code}). Backing off {backoff:.1f}s (attempt {attempt+1}/{max_retries})..."}
                                time.sleep(backoff)
                                continue
                            else:
                                err_text = f"Gemini API Error ({resp.status_code}): {redact_secrets(resp.text)}"
                                yield {"type": "error", "message": err_text}
                                return

                        if resp.status_code != 200:
                            err_text = f"Gemini API Error ({resp.status_code}): {redact_secrets(resp.text)}"
                            yield {"type": "error", "message": err_text}
                            return
                        data = resp.json()
                        rate_limit_tracker.record_response("gemini", model, resp)
                        break
                except Exception as e:
                    if attempt < max_retries - 1:
                        time.sleep(3)
                        continue
                    yield {"type": "error", "message": f"Connection error: {redact_secrets(str(e))}"}
                    return

            if not data:
                return

            # Extract usageMetadata telemetry
            usage = data.get("usageMetadata", {})
            if usage:
                p_toks = usage.get("promptTokenCount", 0)
                c_toks = usage.get("candidatesTokenCount", 0)
                t_toks = usage.get("totalTokenCount", 0)
                cumulative_tokens += t_toks
                logger.info(
                    f"[Gemini Telemetry] Step {step_count}: PromptTokens={p_toks}, CandidatesTokens={c_toks}, TotalTokens={t_toks} | CumulativeTokens={cumulative_tokens}"
                )
                yield {
                    "type": "telemetry",
                    "step": step_count,
                    "prompt_tokens": p_toks,
                    "candidates_tokens": c_toks,
                    "total_tokens": t_toks,
                    "cumulative_tokens": cumulative_tokens
                }

            candidates = data.get("candidates", [])
            if not candidates:
                yield {"type": "error", "message": "No response candidate received from Gemini."}
                return

            candidate = candidates[0]
            parts = candidate.get("content", {}).get("parts", [])

            parsed = parse_gemini_candidate_parts(parts)
            func_calls = parsed["function_calls"]
            final_texts = parsed["final_texts"]
            internal_thoughts = parsed["internal_thoughts"]

            # If no function calls, this turn is the final assistant response
            if not func_calls:
                final_response = "\n\n".join(final_texts).strip()

                # Rule 5: Do not discard legitimate final text responses.
                # If final_texts is empty, check if we have accumulated evidences from tool execution:
                if not final_response:
                    if accumulated_evidences:
                        final_response = "; ".join(accumulated_evidences) + "."
                    elif internal_thoughts:
                        for th in internal_thoughts:
                            m_ans = re.search(r"(?:answer|response|output|result):\s*[\"']?([^\n\"']+)[\"']?", th, re.IGNORECASE)
                            if m_ans:
                                final_response = m_ans.group(1).strip()
                                break
                    if not final_response:
                        final_response = "I have completed your request."

                if collect_execution is not None:
                    collect_execution["executed_tools"] = list(accumulated_tool_names)
                    collect_execution["tool_results"] = list(accumulated_tool_results)
                    collect_execution["final_llm_text"] = final_response
                    collect_execution["completed_cleanly"] = True
                if emit_final_message:
                    memory.add_message(session_id=session_id, role="assistant", content=final_response)
                    yield {"type": "assistant_message", "content": final_response}
                break

            is_single_action = is_single_action_request(user_prompt, outcome_plan=outcome_plan)

            # Store assistant model turn in memory with tool_calls (never store planning text as message)
            stored_tool_calls = [
                {
                    "id": fc.get("id") or f"call_{i}",
                    "type": "function",
                    "function": {
                        "name": fc.get("name", ""),
                        "arguments": json.dumps(fc.get("args", {}), ensure_ascii=False) if isinstance(fc.get("args"), dict) else str(fc.get("args", "{}"))
                    }
                }
                for i, fc in enumerate(func_calls)
            ]
            memory.add_message(
                session_id=session_id,
                role="assistant",
                content="",
                tool_calls=stored_tool_calls
            )

            # Append model turn preserving exact parts (including thoughtSignature)
            # Filter out empty text parts and sanitize functionCall names
            model_parts = []
            for p in candidate.get("content", {}).get("parts", []):
                if isinstance(p, dict):
                    if "text" in p and not str(p["text"]).strip():
                        continue
                    if "functionCall" in p:
                        fc_copy = dict(p["functionCall"])
                        if ":" in fc_copy.get("name", ""):
                            fc_copy["name"] = fc_copy["name"].split(":")[-1]
                        model_parts.append({"functionCall": fc_copy})
                    else:
                        model_parts.append(p)
            if model_parts:
                contents.append({
                    "role": "model",
                    "parts": model_parts
                })

            func_response_parts = []
            all_verified = True
            all_deterministic = True
            evidences = []
            deterministic_tools = {
                "manage_window", "control_system_setting",
                "create_directory", "write_file", "verify_file_content",
                "launch_application"
            }

            step_rejected_count = 0
            step_failed_click_count = 0
            has_repeated_halt = False

            # Execute each function call
            for fc in func_calls:
                tool_name = fc.get("name", "")
                if ":" in tool_name:
                    tool_name = tool_name.split(":")[-1]
                args = fc.get("args", {})
                if tool_name not in deterministic_tools:
                    all_deterministic = False

                yield {"type": "tool_start", "name": tool_name, "args": args}

                with tool_dispatcher.model_turn_scope():
                    guard_out = self._execute_tool_with_guards(
                        tool_name, args, user_prompt,
                        rejected_tool_signature_counts,
                        failed_click_signatures,
                        outcome_plan=outcome_plan,
                        completed_subgoal_ids=list(completed_subgoal_ids),
                        accumulated_tool_names=accumulated_tool_names,
                    )
                result = guard_out["result"]
                if guard_out["rejected"]:
                    step_rejected_count += 1
                if guard_out["click_failed"]:
                    step_failed_click_count += 1
                if guard_out["repeated_halt"]:
                    has_repeated_halt = True

                verif_ev = guard_out["verif_event"]
                if verif_ev:
                    if verif_ev["passed"]:
                        evidences.append(verif_ev["evidence"])
                        accumulated_evidences.append(verif_ev["evidence"])
                        last_verified_evidence = verif_ev["evidence"]
                    else:
                        all_verified = False
                    yield verif_ev
                else:
                    all_verified = False

                accumulated_tool_names.append(tool_name)
                accumulated_tool_results.append(result)
                self._update_completed_subgoals(outcome_plan, tool_name, result, completed_subgoal_ids)
                yield {"type": "tool_result", "name": tool_name, "result": result}

                # Feed function response back (compact oversized UIA/screen dumps in memory only)
                raw_result_str = json.dumps(result, ensure_ascii=False)
                if len(raw_result_str) > 2200:
                    try:
                        compact_resp = json.loads(self._compact_live_tool_output(tool_name, result, max_chars=2000))
                    except Exception:
                        compact_resp = result
                else:
                    compact_resp = result

                fn_resp_dict = {
                    "name": tool_name,
                    "response": {"output": compact_resp}
                }
                if fc.get("id"):
                    fn_resp_dict["id"] = fc.get("id")

                func_response_parts.append({
                    "functionResponse": fn_resp_dict
                })
                memory.add_message(
                    session_id=session_id,
                    role="tool",
                    content=raw_result_str,
                    name=tool_name,
                    tool_call_id=fc.get("id")
                )

            contents.append({
                "role": "user",
                "parts": func_response_parts
            })

            if step_rejected_count == len(func_calls):
                consecutive_rejected_steps += 1
            else:
                consecutive_rejected_steps = 0

            if step_failed_click_count > 0 and step_failed_click_count == len(func_calls):
                consecutive_failed_click_steps += 1
            else:
                consecutive_failed_click_steps = 0

            if has_repeated_halt or consecutive_rejected_steps >= 2 or consecutive_failed_click_steps >= 2:
                logger.warning(
                    f"[Agent] Halting turn after repeated rejections or failed clicks "
                    f"(repeated={has_repeated_halt}, rejected_steps={consecutive_rejected_steps}, failed_clicks={consecutive_failed_click_steps})"
                )
                halt_msg = (
                    "Execution halted by intent safety guard: The attempted actions were repeatedly rejected "
                    "or aborted to prevent unintended desktop clicks."
                )
                yield {"type": "error", "message": halt_msg}
                break

            if collect_execution is not None:
                collect_execution["executed_tools"] = list(accumulated_tool_names)
                collect_execution["tool_results"] = list(accumulated_tool_results)

            # Fast-path zero-LLM completion only when ALL planned required subgoals are verified:
            step_tool_names = [
                (fc.get("name", "").split(":")[-1] if ":" in fc.get("name", "") else fc.get("name", ""))
                for fc in func_calls
            ]
            if self._should_fast_path_complete(
                user_prompt,
                outcome_plan,
                accumulated_tool_names,
                accumulated_tool_results,
                step_tool_names,
                all_deterministic,
                all_verified,
                evidences,
            ):
                confirmation = "; ".join(evidences) + "."
                if collect_execution is not None:
                    collect_execution["executed_tools"] = list(accumulated_tool_names)
                    collect_execution["tool_results"] = list(accumulated_tool_results)
                    collect_execution["final_llm_text"] = confirmation
                    collect_execution["completed_cleanly"] = True
                if emit_final_message:
                    memory.add_message(session_id=session_id, role="assistant", content=confirmation)
                    yield {"type": "assistant_message", "content": confirmation}
                break

    def _run_openai_compatible_turn(
        self,
        session_id: str,
        user_prompt: str,
        provider: str,
        api_key: str,
        model: str,
        max_steps: int,
        outcome_plan: Optional[OutcomePlan] = None,
        emit_final_message: bool = True,
        collect_execution: Optional[Dict[str, Any]] = None,
        executor_only: bool = False,
    ) -> Generator[Dict[str, Any], None, None]:
        if not executor_only:
            yield from self._run_pipeline(
                session_id=session_id,
                user_prompt=user_prompt,
                max_steps=max_steps,
                outcome_plan=outcome_plan,
                provider_override=provider,
                api_key_override=api_key,
                model_override=model,
                add_user_message=False,
            )
            return

        prov_display = "OpenRouter" if provider == "openrouter" else (
            "OpenAI" if provider == "openai" else (
                "Groq" if provider == "groq" else provider.capitalize()
            )
        )
        if provider != "ollama" and not api_key:
            yield {"type": "error", "message": f"{prov_display} API key is not configured. Please set {provider.upper()}_API_KEY in .env or the Settings dialog."}
            return

        # Fallback for Ollama, Groq, OpenRouter, OpenAI
        endpoint = "http://localhost:11434/v1/chat/completions" if provider == "ollama" else (
            "https://api.groq.com/openai/v1/chat/completions" if provider == "groq" else (
                "https://openrouter.ai/api/v1/chat/completions" if provider == "openrouter" else "https://api.openai.com/v1/chat/completions"
            )
        )
        headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
        if provider == "ollama":
            headers = {"Content-Type": "application/json"}
        elif provider == "openrouter":
            headers["HTTP-Referer"] = "https://github.com/jerry-ai"
            headers["X-Title"] = "Jerry 2.0 Desktop Agent"

        raw_history = memory.get_messages(session_id=session_id, limit=40)
        current_goal_prompt = self._build_goal_instruction(user_prompt, outcome_plan)
        base_system_prompt = SYSTEM_INSTRUCTION + current_goal_prompt
        hist_msgs = build_openai_history_messages(
            raw_history,
            max_history_messages=40,
            max_history_tokens=600,
            max_past_exchanges=3,
        )
        if not hist_msgs or hist_msgs[-1].get("role") != "user" or hist_msgs[-1].get("content") != user_prompt:
            if not (hist_msgs and any(m.get("role") == "user" and m.get("content") == user_prompt for m in hist_msgs)):
                hist_msgs.append({"role": "user", "content": user_prompt})
        messages = [{"role": "system", "content": base_system_prompt}] + hist_msgs

        step_count = 0
        accumulated_evidences = []
        accumulated_tool_names = []
        accumulated_tool_results = []
        completed_subgoal_ids: List[str] = []
        rejected_tool_signature_counts: Dict[str, int] = {}
        failed_click_signatures: Dict[str, int] = {}
        consecutive_rejected_steps = 0
        consecutive_failed_click_steps = 0
        while step_count < max_steps:
            step_count += 1
            yield {"type": "status", "message": f"Thinking (Step {step_count})..."}

            progress_note = self._build_outcome_feedback_note(
                outcome_plan, accumulated_tool_names, accumulated_tool_results
            )
            messages[0]["content"] = (
                f"{base_system_prompt}\n\n{progress_note}" if progress_note else base_system_prompt
            )

            working_messages = list(messages)
            scoped_tools = self._select_plan_scoped_tool_definitions(
                outcome_plan,
                completed_subgoal_ids=completed_subgoal_ids,
            )
            payload = {
                "model": model,
                "messages": working_messages,
                "tools": scoped_tools,
                "tool_choice": "auto",
                "temperature": 0.2
            }

            max_retries = 4
            msg = None
            for attempt in range(max_retries):
                est_tokens = estimate_payload_tokens(payload)
                budget = rate_limit_tracker.assess_budget(provider, model, est_tokens, max_auto_wait_sec=60.0)
                if budget["oversized"]:
                    shrunk = shrink_openai_messages_for_retry(working_messages, aggressive=True)
                    shrunk_payload = {**payload, "messages": shrunk}
                    shrunk_tokens = estimate_payload_tokens(shrunk_payload)
                    if shrunk_tokens >= int(budget["limit_tokens"]):
                        yield {
                            "type": "error",
                            "message": (
                                f"{prov_display} Request Exceeds Model Token Limit: "
                                f"estimated ~{shrunk_tokens} tokens exceeds {budget['limit_tokens']} TPM limit even after compaction."
                            ),
                            "completed_evidences": list(accumulated_evidences),
                        }
                        return
                    working_messages = shrunk
                    payload = shrunk_payload
                    est_tokens = shrunk_tokens
                    budget = rate_limit_tracker.assess_budget(provider, model, est_tokens, max_auto_wait_sec=60.0)

                if budget["too_long_cooldown"]:
                    yield {
                        "type": "error",
                        "message": f"{prov_display} Rate limit cooldown ({budget['wait_sec']:.1f}s) exceeds wait budget.",
                        "completed_evidences": list(accumulated_evidences),
                    }
                    return
                if budget["wait_sec"] > 0:
                    yield {
                        "type": "status",
                        "message": f"Waiting {budget['wait_sec']:.1f}s for {prov_display} TPM budget reset...",
                    }
                    time.sleep(budget["wait_sec"])

                try:
                    with httpx.Client(timeout=35.0) as client:
                        resp = client.post(endpoint, json=payload, headers=headers)
                        rate_limit_tracker.record_response(provider, model, resp)

                        # 1. Authentication failures (401)
                        if resp.status_code == 401:
                            yield {
                                "type": "error",
                                "message": f"Authentication Error (401): Invalid or unauthorized {prov_display} API key. Please check {provider.upper()}_API_KEY in .env or settings."
                            }
                            return

                        # 2. Payment / Credit failures (402)
                        if resp.status_code == 402:
                            yield {
                                "type": "error",
                                "message": f"Payment / Credit Required (402): Insufficient credits or payment required on {prov_display}. Please check your account balance."
                            }
                            return

                        # 3. Access or permission denied (403)
                        if resp.status_code == 403:
                            yield {
                                "type": "error",
                                "message": f"Access Denied (403): Unauthorized or access restricted for {prov_display} model '{model}'."
                            }
                            return

                        # 4. Model unavailable (404)
                        if resp.status_code == 404:
                            yield {
                                "type": "error",
                                "message": f"Model Unavailable (404): The selected model '{model}' was not found or is unavailable on {prov_display}."
                            }
                            return

                        # 5. Rate limit / Quota failures (429)
                        if resp.status_code == 429:
                            info = rate_limit_tracker.analyze_429(
                                provider,
                                model,
                                resp,
                                est_tokens,
                                max_retry_wait_sec=60.0,
                            )

                            if info["daily_quota"]:
                                completed_summary = "; ".join(accumulated_evidences) if accumulated_evidences else "None"
                                yield {
                                    "type": "error",
                                    "message": (
                                        f"{prov_display} Daily Quota Exceeded (429): Your daily request or token quota has been exhausted. "
                                        f"Preserved verified operations: [{completed_summary}]. "
                                        f"Task halted without false completion."
                                    ),
                                    "completed_evidences": list(accumulated_evidences)
                                }
                                return

                            if info["oversized"]:
                                lim = info.get("limit_tokens")
                                shrunk = shrink_openai_messages_for_retry(working_messages, aggressive=True)
                                shrunk_payload = {**payload, "messages": shrunk}
                                shrunk_tokens = estimate_payload_tokens(shrunk_payload)
                                can_retry_compacted = (
                                    attempt == 0
                                    and shrunk != working_messages
                                    and (lim is None or shrunk_tokens < int(lim))
                                )
                                if not can_retry_compacted:
                                    yield {
                                        "type": "error",
                                        "message": (
                                            f"{prov_display} Request Too Large (429): requested {info.get('requested_tokens') or est_tokens} "
                                            f"tokens exceeds model TPM limit ({lim or 'unknown'}). Not retrying oversized request."
                                        ),
                                        "completed_evidences": list(accumulated_evidences),
                                    }
                                    return
                                working_messages = shrunk
                                payload = shrunk_payload

                            if info["too_long_cooldown"]:
                                yield {
                                    "type": "error",
                                    "message": (
                                        f"{prov_display} Rate limit exceeded (429): required cooldown "
                                        f"{info['wait_sec']:.1f}s exceeds maximum retry wait."
                                    ),
                                    "completed_evidences": list(accumulated_evidences),
                                }
                                return

                            wait_sec = info["wait_sec"]
                            if attempt < max_retries - 1:
                                # Progressively compact older history/tool messages on retry
                                working_messages = shrink_openai_messages_for_retry(
                                    working_messages,
                                    aggressive=(attempt >= 1),
                                )
                                payload = {**payload, "messages": working_messages}
                                yield {
                                    "type": "status",
                                    "message": f"Rate limit reached (TPM). Retrying in {wait_sec:.1f}s (attempt {attempt+1}/{max_retries})..."
                                }
                                time.sleep(wait_sec)
                                continue
                            else:
                                yield {
                                    "type": "error",
                                    "message": f"Rate limit exceeded after {max_retries} attempts: {redact_secrets(resp.text)}"
                                }
                                return

                        # 6. Server errors (500, 502, 503, 504)
                        if resp.status_code == 503:
                            if attempt < 1:
                                yield {
                                    "type": "status",
                                    "message": f"{prov_display} server temporarily unavailable (503). Retrying once..."
                                }
                                time.sleep(1.0)
                                continue
                            yield {
                                "type": "error",
                                "message": f"{prov_display} Provider Unavailable (HTTP 503): Service is temporarily overloaded or unavailable upstream. Provider failure is distinct from tool rejection. Please retry later or switch providers."
                            }
                            return

                        if resp.status_code in (500, 502, 504):
                            if attempt < max_retries - 1:
                                backoff = 1.5 * (2 ** attempt)
                                yield {
                                    "type": "status",
                                    "message": f"{prov_display} server error ({resp.status_code}). Retrying in {backoff:.1f}s (attempt {attempt+1}/{max_retries})..."
                                }
                                time.sleep(backoff)
                                continue
                            else:
                                yield {
                                    "type": "error",
                                    "message": f"{prov_display} server error ({resp.status_code}): {redact_secrets(resp.text)}"
                                }
                                return

                        # 7. Other non-200 responses
                        if resp.status_code != 200:
                            yield {"type": "error", "message": f"API Error ({resp.status_code}): {redact_secrets(resp.text)}"}
                            return

                        res_data = resp.json()
                        choices = res_data.get("choices", [])
                        if not choices:
                            yield {"type": "error", "message": f"No completion choice returned by {prov_display}."}
                            return
                        msg = choices[0].get("message", {})
                        usage = res_data.get("usage", {})
                        if usage:
                            yield {
                                "type": "telemetry",
                                "step": step_count,
                                "prompt_tokens": usage.get("prompt_tokens", 0),
                                "candidates_tokens": usage.get("completion_tokens", 0),
                                "total_tokens": usage.get("total_tokens", 0)
                            }
                        break

                except (httpx.TimeoutException, httpx.NetworkError) as e:
                    if attempt < max_retries - 1:
                        backoff = 2.0 * (attempt + 1)
                        yield {
                            "type": "status",
                            "message": f"Network timeout/error connecting to {prov_display}. Retrying in {backoff:.1f}s..."
                        }
                        time.sleep(backoff)
                        continue
                    yield {"type": "error", "message": f"Network connection failed: {redact_secrets(str(e))}"}
                    return
                except Exception as e:
                    yield {"type": "error", "message": f"Unexpected client error: {redact_secrets(str(e))}"}
                    return

            if not msg:
                return

            content = msg.get("content") or ""
            tool_calls = msg.get("tool_calls") or []

            clean_content, _ = clean_thinking_from_text(content)

            if not tool_calls:
                final_resp = clean_content.strip() or content.strip()
                if collect_execution is not None:
                    collect_execution["executed_tools"] = list(accumulated_tool_names)
                    collect_execution["tool_results"] = list(accumulated_tool_results)
                    collect_execution["final_llm_text"] = final_resp
                    collect_execution["completed_cleanly"] = True
                if emit_final_message:
                    memory.add_message(session_id=session_id, role="assistant", content=final_resp)
                    yield {"type": "assistant_message", "content": final_resp}
                break

            is_single_action = is_single_action_request(user_prompt, outcome_plan=outcome_plan)

            memory.add_message(
                session_id=session_id,
                role="assistant",
                content="",
                tool_calls=tool_calls
            )
            messages.append(msg)

            all_verified = True
            all_deterministic = True
            evidences = []
            deterministic_tools = {
                "manage_window", "control_system_setting",
                "create_directory", "write_file", "verify_file_content",
                "launch_application"
            }

            step_rejected_count = 0
            step_failed_click_count = 0
            has_repeated_halt = False

            for tc in tool_calls:
                fn = tc.get("function", {})
                tool_name = fn.get("name", "")
                args = json.loads(fn.get("arguments", "{}")) if isinstance(fn.get("arguments"), str) else fn.get("arguments", {})
                if tool_name not in deterministic_tools:
                    all_deterministic = False

                yield {"type": "tool_start", "name": tool_name, "args": args}

                with tool_dispatcher.model_turn_scope():
                    guard_out = self._execute_tool_with_guards(
                        tool_name, args, user_prompt,
                        rejected_tool_signature_counts,
                        failed_click_signatures,
                        outcome_plan=outcome_plan,
                        completed_subgoal_ids=list(completed_subgoal_ids),
                        accumulated_tool_names=accumulated_tool_names,
                    )
                result = guard_out["result"]
                if guard_out["rejected"]:
                    step_rejected_count += 1
                if guard_out["click_failed"]:
                    step_failed_click_count += 1
                if guard_out["repeated_halt"]:
                    has_repeated_halt = True

                verif_ev = guard_out["verif_event"]
                if verif_ev:
                    if verif_ev["passed"]:
                        evidences.append(verif_ev["evidence"])
                        accumulated_evidences.append(verif_ev["evidence"])
                        last_verified_evidence = verif_ev["evidence"]
                    else:
                        all_verified = False
                    yield verif_ev
                else:
                    all_verified = False

                accumulated_tool_names.append(tool_name)
                accumulated_tool_results.append(result)
                self._update_completed_subgoals(outcome_plan, tool_name, result, completed_subgoal_ids)
                yield {"type": "tool_result", "name": tool_name, "result": result}
                res_content = json.dumps(result, ensure_ascii=False)
                payload_content = self._compact_live_tool_output(tool_name, result, max_chars=1600)
                messages.append({
                    "role": "tool",
                    "tool_call_id": tc.get("id", "call_1"),
                    "name": tool_name,
                    "content": payload_content
                })
                memory.add_message(
                    session_id=session_id,
                    role="tool",
                    content=res_content,
                    tool_call_id=tc.get("id"),
                    name=tool_name
                )

            if step_rejected_count == len(tool_calls):
                consecutive_rejected_steps += 1
            else:
                consecutive_rejected_steps = 0

            if step_failed_click_count > 0 and step_failed_click_count == len(tool_calls):
                consecutive_failed_click_steps += 1
            else:
                consecutive_failed_click_steps = 0

            if has_repeated_halt or consecutive_rejected_steps >= 2 or consecutive_failed_click_steps >= 2:
                logger.warning(
                    f"[Agent] Halting turn after repeated rejections or failed clicks "
                    f"(repeated={has_repeated_halt}, rejected_steps={consecutive_rejected_steps}, failed_clicks={consecutive_failed_click_steps})"
                )
                halt_msg = (
                    "Execution halted by intent safety guard: The attempted actions were repeatedly rejected "
                    "or aborted to prevent unintended desktop clicks."
                )
                yield {"type": "error", "message": halt_msg}
                break

            if collect_execution is not None:
                collect_execution["executed_tools"] = list(accumulated_tool_names)
                collect_execution["tool_results"] = list(accumulated_tool_results)

            # Fast-path zero-LLM completion only when ALL planned required subgoals are verified:
            step_tool_names = [
                tc.get("function", {}).get("name", "")
                for tc in tool_calls
            ]
            if self._should_fast_path_complete(
                user_prompt,
                outcome_plan,
                accumulated_tool_names,
                accumulated_tool_results,
                step_tool_names,
                all_deterministic,
                all_verified,
                evidences,
            ):
                confirmation = "; ".join(evidences) + "."
                if collect_execution is not None:
                    collect_execution["executed_tools"] = list(accumulated_tool_names)
                    collect_execution["tool_results"] = list(accumulated_tool_results)
                    collect_execution["final_llm_text"] = confirmation
                    collect_execution["completed_cleanly"] = True
                if emit_final_message:
                    memory.add_message(session_id=session_id, role="assistant", content=confirmation)
                    yield {"type": "assistant_message", "content": confirmation}
                break

agent = JerryAgent()
