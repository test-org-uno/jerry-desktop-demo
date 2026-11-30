# Jerry 2.0 — Architecture

Status: recovered from source inspection on 2026-11-28. Every symbol and line number
below was observed in the repository at the time of writing. This file describes **what
the code does today**, not what the project intends to do; intended-but-absent behaviour
is called out explicitly.

Repository root: `C:\Users\paart\OneDrive\Desktop\Jerry v-- 2.0`
Not a git repository. Nothing is committed; the working tree is the only record.

---

## 1. Layout

```
config.py                  provider/model configuration, secret redaction, OpenRouter discovery
jerry.py                   CLI entry point (run_agent_loop, main)
run_jerry.py               GUI entry point: corner HUD + global hotkey + UIA perception banner
launch_jerry.bat           launcher: .venv interpreter, falling back to `py -3.13 jerry.py`
requirements.txt           PySide6-Essentials, uiautomation, pywin32, keyboard, httpx,
                           pydantic, psutil, python-dotenv, rich
core/                      14 .py modules — the engine
ui/                        13 .py modules — PySide6 surfaces
tests/                     36 .py files: 31 test_* + 5 run_* live harnesses
scripts/                   3 benchmark harnesses (live provider calls)
scratch/                   cross_model_benchmark_results.json
```

`.env`, `jerry_config.json`, and `jerry_sessions.db` are gitignored and machine-local.

## 2. The engine, module by module

### `core/tools.py` — capability surface and authorization gate (82,312 B)

- `TOOL_DEFINITIONS` (line 22, lines 26–319): **17 tools** —
  `get_screen_state`, `inspect_window_elements`, `click_element_or_coords`, `type_text`,
  `press_hotkey`, `switch_to_window`, `manage_window`, `run_powershell`,
  `launch_application`, `control_system_setting`, `set_power_timeout`, `set_timezone`,
  `manage_service`, `clipboard_action`, `create_directory`, `write_file`,
  `verify_file_content`.
- `ToolDispatcher` (line 350), with a handler registry around line 238.
- `execute` (line 592), `execute_with_authorization` (line 733).
- `_mint_execution_lease` (line 415), `_require_execution_lease` (line 443).
- An `authorization_context` thread-bound stack (lines 500–525).

Enforcement observed in this module (see `SECURITY_INVARIANTS.md` for the invariants these
implement): single-use lease consumption, argument-digest substitution denial
("Argument substitution detected between authorization and handler execution"),
"Invocation ID replay prohibited", prohibition of `bypass_authorization=True` during a
model turn and outside `test_bypass_scope`, and fail-closed rejection of a missing or
empty `user_prompt` ("Execution lease missing authoritative user_prompt provenance").

### `core/agent.py` — the turn loop (94,173 B)

`JerryAgent` (line 345). Notable members:

- system-prompt tool list, lines 38–69
- `are_all_prompt_goals_satisfied` (line 277)
- `_compact_live_tool_output` (line 421)
- `_select_plan_scoped_tool_definitions` (line 765)
- `_compact_auth_envelope` (line 794)
- `_should_fast_path_complete` (line 874)
- `run_turn` (line 1033), `_run_pipeline` (line 902), `_execute_tool_with_guards` (line 1050)
- `_run_gemini_turn` (line 1181), `_run_openai_compatible_turn` (line 1598)

There is **no** `_run_anthropic_turn`, and no `_run_groq_turn` / `_run_openrouter_turn`
distinct method — those providers are served by the OpenAI-compatible path.

### `core/plan_scope_authorizer.py` — authorization core (127,868 B, largest module)

`PlanScopeAuthorizer` (line 123), `AuthorizationDecision`, `PromptSemanticMap`,
`SafetyBoundary`, and `_are_all_prompt_goals_satisfied` (~line 1487). This is the single
place that decides whether a requested action is authorized by the user's prompt.

### `core/intent_classifier.py` — semantic intent binding (70,424 B)

`SemanticIntentClassifier`: `authorize_powershell_subcommand`,
`_check_powershell_structural_safety`, `extract_positive_clauses`,
`is_readonly_question_or_check`, `classify_intent_mode`, `has_ui_click_intent`.
Multi-clause prompts are bound per clause so goals do not leak across clauses
(`_prompt_matches` domain binding, lines 1295–1304).

### `core/verifier.py` — independent verification (78,898 B)

`ActionVerifier` (line 326). Verification methods, each reading OS state rather than the
model's assertion:

| Method | Line | Verifies |
|---|---|---|
| `verify_app_launch` | 393 | process/window actually appeared |
| `verify_browser_navigation` | 538 | address bar / page identity |
| `verify_window_state` | 739 | window state after `manage_window` / `switch_to_window` |
| `verify_text_input` | 932 | text reached the target |
| `verify_power_scheme` | 1097 | power scheme |
| `verify_power_timeouts` | 1131 | sleep/screen timeouts |
| `verify_system_setting` | 1223 | WiFi / Bluetooth setting |
| `verify_timezone` | 1316 | timezone |
| `verify_service` | 1342 | service state |
| `verify_powershell_command` | 1410 | command outcome |
| `verify_file` | 1580 | written file content |
| `verify_clipboard` | 1703 | clipboard content |

Supporting helpers: `resolve_system_path` (line 56), `is_sensitive_or_escaped_path`
(line 115), `extract_url_argument` (line 218). There is no `_is_safe_url_scheme`
anywhere in the repository; `extract_url_argument` is the only URL-scheme
enforcement surface (see `SECURITY_INVARIANTS.md` §4).

### `core/actions.py` — mouse/keyboard execution (65,918 B)

`WindowsActions` (line 247). **The class name is `WindowsActions`; there is no
`DesktopActionEngine` anywhere in the repository.**

- `run_on_interactive_desktop` (line 89) — switches the thread desktop with
  `OpenInputDesktop` / `SetThreadDesktop`, saves and restores via
  `snapshot_thread_context` / `restore_thread_context`, worker timeout 20.0 s.
- `FORBIDDEN_PROCESS_NAMES` (line 144), `FORBIDDEN_CLASS_NAMES` (line 158)
- `is_forbidden_input_target` (line 215; a second definition at line 738)
- `validate_mouse_target_hwnd` (line 270), `_validate_foreground_ownership` (line 299)
- `verify_uia_element_ownership` (line 521), `_invoke_uia_control` (line 1478)
- `press_hotkey` (line 885), `deliver_text_input` (line 1102)

### `core/shell.py` — PowerShell and process launch (21,513 B)

`PowerShellExecutor` (line 61), `run_powershell` (line 104), `_is_safe_readonly_verify_command`,
`resolve_app_path`, `_validate_app_target`, `_parse_safe_launch_argv`, `launch_app`.

**Architectural caveat:** these helpers execute directly. They do not acquire a
dispatcher execution lease. That is finding `PART2-NONDISP` in
`AUDIT_6B13_FINDINGS.md`.

### `core/perception.py` — UIA-only perception (72,912 B)

`WindowsPerception` (line 23). **No `PerceptionEngine` class exists.** Methods:
`get_active_window` (141), `_classify_heading_control` (262), `_classify_landmark_tier`
(388), `get_ui_elements` (668), `get_system_status` (1511). No screenshot, capture, OCR,
or image path exists in this module.

### `core/outcome_reasoner.py` — planning and honest audit (70,943 B)

`OutcomeReasoner` (550), `OutcomePlan`, `Subgoal`, `ToolCapabilityCatalog`,
`SystemContextInspector`, `formulate_plan`, `build_execution_observations`,
`_enforce_evidence_invariants`, `audit_outcome`, `_format_honest_summary`.

### `core/execution_capability.py` — capability scopes (8,367 B)

`CapabilityGrant`, `dispatcher_capability_scope`, `readonly_verification_scope`,
`require_capability`, `enter_model_turn` / `exit_model_turn`,
`enter_test_bypass` / `exit_test_bypass`. This is the mechanism that makes
`bypass_authorization` unusable during a real model turn.

### `core/memory.py` — session persistence

`SessionMemory` (line 10), SQLite at `jerry_sessions.db`. **There is no `MemoryManager`
class in this repository.**

### `core/gemini_history.py` — provider history repair

History repair and compaction for the Gemini/OpenAI-compatible message list.
**There is no `ConversationHistory` or `HistoryManager` class.**

### `core/rate_limiter.py` — provider budget (365-line module)

`ProviderRateLimitTracker` (line 212) and the module-level `rate_limit_tracker` (line 365).
`assess_budget`, `analyze_429`, `is_daily_quota_exhausted`. **There is no `RateLimiter`
class.**

### `core/commands.py` — slash-command routing

`CommandResult`, `route`.

## 3. Entry points

- `run_jerry.py` — PySide6 corner HUD (`ui/corner_widget.py`), global hotkey listener
  (`ui/hotkey.py::GlobalHotkeyListener`, `Ctrl+Space`), and a UIA perception banner.
- `jerry.py` — CLI banner wiring `config`, `memory`, `agent`, `perception`,
  `tool_dispatcher`, and `route_command`; `run_agent_loop` and `main`.
- `launch_jerry.bat` — prefers the `.venv` interpreter, falls back to `py -3.13 jerry.py`.

## 4. UI surfaces

- `ui/corner_widget.py` — `MinimizedBubble` (54×54, "✦" badge) and `JerryCornerWidget`
  (360×540, default screen index 3).
- `ui/hotkey.py` — `GlobalHotkeyListener`.
- `ui/settings_dialog.py` — `mask_key_preview` (13), `SettingsDialog` (21),
  `load_values` (221), `on_test_openrouter` (281), `on_discover_openrouter_models` (292),
  `on_test_gemini` (299), `on_test_ollama` (311), `on_save` (323).
- `ui/session_drawer.py` — `SessionDialog` (9), `refresh_sessions` (92), `on_new_chat` (103),
  `on_select_session` (109), `on_rename_session` (117), `on_delete_session` (130).
- `ui/screen_4_chat.py` — `AgentWorker` (30), `ChatInputBox` (69), `Screen4Chat` (82),
  `switch_model` (277), `add_tool_card` (386), `on_send` (399).
- `ui/screen_chat.py`, `ui/screen_keys.py`, `ui/screen_nokey.py`, `ui/screen_2_addkey.py`,
  `ui/screen_sessions.py`, `ui/settings_dialog.py` — remaining surfaces.

Known duplication: `ui/screen_chat.py` and `ui/screen_4_chat.py` implement overlapping
chat behaviour. Unification is an open item, recorded in `CURRENT_STATUS.md`.

## 5. Control flow, as implemented

```
prompt
  → commands.route              (slash commands short-circuit)
  → intent_classifier           (semantic intent + per-clause goal binding)
  → outcome_reasoner            (OutcomePlan / Subgoal list)
  → agent._run_pipeline
       → plan_scope_authorizer  (AuthorizationDecision per requested action)
       → agent._select_plan_scoped_tool_definitions   (tool surface narrowed to the plan)
       → agent._execute_tool_with_guards
            → execution_capability (capability grant / model-turn scope)
            → tools.execute_with_authorization (lease minted, consumed, digest checked)
            → actions / shell / perception handler
            → verifier.ActionVerifier          (independent OS-state check)
       → agent._compact_live_tool_output / _compact_auth_envelope (budget control)
  → outcome_reasoner.audit_outcome → _format_honest_summary
```

**Deviation from the documented pipeline:** the "Clarification" stage documented in
`JERRY_HANDOVER.md` has no user-facing clarification turn in `core/agent.py`. What exists
instead is prompt-scope authorization, which can refuse rather than ask.

**Second deviation:** the flow above routes every mutating capability through the
dispatcher. `core/shell.py` helpers are reachable from handlers and from tests without a
lease, which is the gap tracked by `STAGE_6B14_PLAN.md`.

## 6. Configuration

`config.py`: `ConfigManager`, `redact_secrets`, `discover_openrouter_free_models`.
Precedence is **OS environment > `.env` > `jerry_config.json` > defaults**.
Current provider selection is `gemini` / `gemma-4-31b-it`; Gemini, Groq, and OpenRouter keys
are present in local config, OpenAI and Anthropic are empty. `redact_secrets` is the
redaction path used before secrets reach logs or provider payloads.
