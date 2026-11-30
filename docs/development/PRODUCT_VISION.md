# Jerry 2.0 — Product Vision

Status: authoritative product requirements, recovered from repository inspection
(`README.md`, `JERRY_HANDOVER.md`, source inspection) on 2026-11-28.

Where a requirement is stated in documentation or conversation history but not
observable in source, it is marked below as **intended, not implemented**. Nothing
in this file should be read as a claim that a capability exists today.

---

## 1. What Jerry is

Jerry 2.0 is a **Windows-first desktop assistant that operates the machine directly**.
It is not a chatbot with tool plugins, and it is not a browser automation agent. The
product thesis is:

> A device-first assistant that can see the desktop through accessibility APIs, act on
> it through Windows APIs and UIA, verify what actually happened, and tell the user the
> truth when it cannot.

The assistant is meant to be usable from a corner HUD summoned with a global hotkey
(`Ctrl+Space`, `ui/hotkey.py::GlobalHotkeyListener`) and from chat surfaces
(`ui/screen_4_chat.py`, `ui/screen_chat.py`, `ui/screen_keys.py`, `ui/screen_nokey.py`,
`ui/screen_2_addkey.py`), with the CLI entry point (`jerry.py`) as the development path.

## 2. Non-negotiable product requirements

These are the invariants the product is designed around. They are enforced in code where
noted; the enforcement points are listed in `SECURITY_INVARIANTS.md`.

| Requirement | Current state | Evidence |
|---|---|---|
| **Zero screenshots, ever** | Implemented | `core/perception.py` contains no screenshot, capture, OCR, or bitmap path. `WindowsPerception` (line 23) is described in its own docstring as "Perception engine that inspects the Windows desktop without taking any screenshots." No image library appears in `requirements.txt`. |
| **No OCR, no DOM injection, no pixel-based vision** | Implemented | `requirements.txt` has no Pillow, `mss`, `pyautogui`, or browser-runtime dependency. No `pyautogui`/OCR import appears anywhere in `core/`. |
| **No mandatory MCP servers or connectors** | Implemented | No MCP dependency or MCP client code in `core/` or `ui/`. Provider access is direct HTTP via `httpx`. |
| **Bring-your-own-key cloud models + local models** | Implemented | `config.py::ConfigManager` resolves keys from `.env` / OS environment / `jerry_config.json`; `config.py::discover_openrouter_free_models` lists free OpenRouter models. `ui/settings_dialog.py` exposes provider tests for OpenRouter, Gemini, and Ollama (local). |
| **Device-first, not app-specific** | Implemented in structure | `core/tools.py::TOOL_DEFINITIONS` (line 22) defines generic capability tools (`click_element_or_coords`, `type_text`, `manage_window`, …), not per-app recipes. No per-application workflow table exists in `core/`. |
| **Model-driven reasoning** | Implemented, with guardrails | `core/outcome_reasoner.py::OutcomeReasoner` (line 550) and `core/intent_classifier.py::SemanticIntentClassifier` reason semantically; `outcome_reasoner.py` module docstring states "Zero task-specific workflows, phrase tables, keyword buckets, or domain branches." |
| **Unified authorization across all execution methods** | Partially implemented | One authorization core exists (`core/plan_scope_authorizer.py::PlanScopeAuthorizer`, line 123) and one dispatcher (`core/tools.py::ToolDispatcher`, line 350). `PART2-NONDISP` in `AUDIT_6B13_FINDINGS.md` records that direct helpers such as `PowerShellExecutor.run_powershell` (`core/shell.py` line 104) can reach execution without passing through dispatcher authorization. |
| **Independent verification of every action** | Implemented for the verified surface | `core/verifier.py::ActionVerifier` (line 326) verifies outcomes independently of the model's claim — see the verification method list in `ARCHITECTURE.md`. |
| **Honest reporting when unsupported** | Implemented | `core/outcome_reasoner.py` exposes `audit_outcome` and `_format_honest_summary`, and `_enforce_evidence_invariants` bounds claims to observed evidence. |
| **Wake phrase "Hey Jerry"** | **Intended, not implemented** | No wake-word, speech-recognition, or audio-capture code exists in the repository. Activation today is the global hotkey (`ui/hotkey.py`) and the chat surfaces. |
| **No hardcoded per-app workflows** | Implemented | Deny-lists exist for *forbidden targets* (`core/actions.py` lines 144, 158), which are safety deny-lists, not app recipes. No allow-list of "how to operate app X" exists. |

## 3. The pipeline the product promises

Documented as **Plan → Clarification → Execute → Audit** in `JERRY_HANDOVER.md`.

Implemented shape in source:

- **Plan** — `OutcomeReasoner.formulate_plan` produces an `OutcomePlan` of `Subgoal` items.
- **Clarification** — clarification is *partial*: the plan-scope authorizer
  (`core/plan_scope_authorizer.py`) decides whether a prompt authorizes a requested
  action, and `core/agent.py::JerryAgent.are_all_prompt_goals_satisfied` (line 277) checks
  whether the prompt's goals are satisfied. There is no observed conversational
  "ask the user a clarifying question" turn in `core/agent.py`. **Clarification as a user
  dialogue step is intended, not implemented.**
- **Execute** — `ToolDispatcher.execute` (line 592) / `execute_with_authorization` (line 733),
  guarded by execution leases and capability scopes.
- **Audit** — `OutcomeReasoner.audit_outcome` plus `ActionVerifier` produce an
  evidence-bound summary.

## 4. Provider posture

`JERRY_HANDOVER.md` §10 records the limitations carried forward from the 2026-11-25
handover, and they still hold in source today:

- `anthropic` is selectable in `config.py` and `ui/settings_dialog.py`, but
  `core/agent.py` only routes `_run_gemini_turn` (line 1181) and
  `_run_openai_compatible_turn` (line 1598). **No `_run_anthropic_turn` exists.** Anthropic
  selection is therefore a UI/config affordance without a working turn path.
- No fallback to Groq/OpenRouter on a provider `503` is implemented for the local model path.
- Multi-monitor DPI coordinate drift is a known limitation; UIA *element invocation* is
  immune to it, coordinate-based input is not.
- `ui/screen_chat.py` and `ui/screen_4_chat.py` duplicate chat-surface behaviour and need
  unification.

## 5. Explicit non-goals

Jerry 2.0 is not intended to:

- capture or transmit screen images,
- depend on a browser extension or DOM injection,
- require third-party MCP connectors or cloud memory,
- store per-application automation recipes,
- present an action as successful without independent verification.

## 6. Reading order

`PRODUCT_VISION.md` → `ARCHITECTURE.md` → `SECURITY_INVARIANTS.md` →
`CURRENT_STATUS.md` → `STAGE_HISTORY.md` → `AUDIT_6B13_FINDINGS.md` →
`STAGE_6B14_PLAN.md`.
