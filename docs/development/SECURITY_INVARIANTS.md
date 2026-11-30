# Jerry 2.0 — Security Invariants

Status: recovered from source inspection on 2026-11-28. Each invariant below is either
**enforced** (an observable enforcement point exists in source today) or
**open gap** (a recorded audit finding says enforcement is incomplete). Line numbers
were observed in the repository at the time of writing.

There is no `SECURITY.md` in this repository. This file is the security reference;
it is authored, not reconciled from an existing document.

---

## 1. Perception invariants

| Invariant | State | Enforcement point |
|---|---|---|
| No screenshots, ever | Enforced | `core/perception.py` contains no capture, bitmap, OCR, or image-capture code. `WindowsPerception` (line 23) documents itself as "Perception engine that inspects the Windows desktop without taking any screenshots" (line 25). No image/capture library appears in `requirements.txt`. |
| No OCR / DOM injection / JS injection | Enforced | No OCR, browser-runtime, or script-injection dependency or import exists in `core/` or `ui/`. |
| Perception is UIA/accessibility-based only | Enforced | `WindowsPerception.get_active_window` (141), `get_ui_elements` (668), `get_system_status` (1511) read Windows accessibility state, not pixels. |
| No MCP servers / connectors required | Enforced | No MCP client code or dependency exists; provider calls are direct HTTP via `httpx`. |

## 2. Authorization invariants

| Invariant | State | Enforcement point |
|---|---|---|
| Every dispatcher tool call is authorized against the user's prompt | Enforced inside the dispatcher | `core/tools.py::ToolDispatcher.execute` (592) / `execute_with_authorization` (733) require an execution lease; `core/plan_scope_authorizer.py::PlanScopeAuthorizer` (123) is the single authorization core. |
| Authorization provenance is mandatory (fail-closed) | Enforced | A missing or empty `user_prompt` on a lease is rejected: "Execution lease missing authoritative user_prompt provenance" (`core/tools.py`). |
| Authorization cannot be bypassed during a model turn | Enforced | `bypass_authorization=True` is prohibited during a model turn and outside `test_bypass_scope`; `core/execution_capability.py` provides `enter_model_turn` / `exit_model_turn` and `enter_test_bypass` / `exit_test_bypass` as the scope mechanism. |
| One authorization decision per invocation, no replay | Enforced | Single-use lease consumption (`_mint_execution_lease` 415, `_require_execution_lease` 443) and "Invocation ID replay prohibited" (`core/tools.py`). |
| No argument substitution after authorization | Enforced | Argument-digest check: "Argument substitution detected between authorization and handler execution" (`core/tools.py`). |
| Capability scope narrowed to the plan | Enforced | `agent._select_plan_scoped_tool_definitions` (765) narrows the tool surface to the authorized plan; `execution_capability.dispatcher_capability_scope` / `readonly_verification_scope` / `require_capability` constrain what a turn may do. |
| **All execution methods share one authorization gate** | **Open gap** | Finding `PART2-NONDISP` (**HISTORICAL / unverified** — recorded in conversation history only; no matching identifier exists in repository source, tests, or reports) claims direct helpers such as `PowerShellExecutor.run_powershell` (`core/shell.py` line 104) and `PowerShellExecutor.launch_app` can reach execution without passing through the dispatcher lease. This conflicts with current source (see `AUDIT_6B13_FINDINGS.md` §3): `run_powershell` gates on capability scope and a readonly subcommand check (104–138), and `core/tools.py::_tool_run_powershell` (1181) requires an execution lease before calling it (1205). The conflict is **recorded, not resolved**. Tracked in `STAGE_6B14_PLAN.md`. |
| **Authorization invariants survive compaction/fast-path** | **Open gap** | Findings `PART2-CROSS` (multi-clause authorization leakage) and `PART2-FASTPATH` (`are_all_prompt_goals_satisfied` does not enforce authorization/verification invariants) — both **HISTORICAL / unverified**; no matching identifier exists in the repository. |

## 3. Execution-target invariants

| Invariant | State | Enforcement point |
|---|---|---|
| Input goes only to the interactive desktop | Enforced | `core/actions.py::run_on_interactive_desktop` (89) switches the thread desktop via `OpenInputDesktop` / `SetThreadDesktop`, snapshot/restore thread context, 20.0 s worker timeout. |
| Forbidden input targets are denied | Enforced | `FORBIDDEN_PROCESS_NAMES` (144) and `FORBIDDEN_CLASS_NAMES` (158), enforced by `is_forbidden_input_target` (215, second definition 738). Denied process names include editor/terminal hosts (`antigravity.exe`, `code.exe`, `cursor.exe`, `windsurf.exe`, `electron.exe`, `windowsterminal.exe`, `cmd.exe`, `powershell.exe`, `pwsh.exe`, `conhost.exe`, `devenv.exe`, `idea64.exe`, `pycharm64.exe`); denied classes include `shell_traywnd`, `progman`, `workerw`, `windows.ui.core.corewindow`, `dv2controlhost`. |
| Mouse input targets a validated, owned window | Enforced | `validate_mouse_target_hwnd` (270), `_validate_foreground_ownership` (299), `verify_uia_element_ownership` (521). |
| UIA invocation goes through ownership checks | Enforced | `verify_uia_element_ownership` (521) gates `_invoke_uia_control` (1478). |
| **Executable-path authorization** | **Open gap** | Finding `AUD-6B12-02` (**VERIFIED** repo evidence: enumerated in `tests/test_stage_6b13_remediation.py` and covered by `test_02_executable_path_negation_traversal_unc_and_case_variations` (107–134)). Current source also rejects UNC paths, `..` traversal, control characters and shell metacharacters in `core/shell.py::_validate_app_target` (206–236). |
| **Hypothetical/deferred instruction handling** | **Open gap** | Finding `AUD-6B12-01` (**VERIFIED** repo evidence: `test_01_interrogative_and_hypothetical_conjunctions_never_authorize` (74–102)). |
| **Contractions and quoted literals in authorization** | **Open gap** | Finding `AUD-6B12-03` (**VERIFIED** repo evidence: `test_03_contractions_and_negated_quoted_literals` (139–162)). |
| **Prompt exclusion handling** | **Open gap** | Finding `AUD-6B12-04` (**VERIFIED** repo evidence: `test_04_exclusion_constructions_never_authorize_excluded_values` (167–187)). |
| **Hotkey-vs-click intent confusion** | **Open gap** | Finding `AUD-6B12-05` (**VERIFIED** repo evidence: `test_05_click_semantic_matching_and_enter_authorization` (192–217)), which also requires explicit permission for `press_enter_after=True`. |
| **Direct execution helpers outside the dispatcher** | **Open gap** | Finding `AUD-6B12-07` (**VERIFIED** repo evidence: `test_07_direct_shell_launch_blocks_interpreters_and_bad_uri_schemes` (245–273)) covers direct `PowerShellExecutor.launch_app` calls; `core/shell.py::DISALLOWED_SCRIPT_LAUNCH_EXTS` (188–193) and `DISALLOWED_LAUNCH_EXECUTABLES` (195–203) are the enforcement today. See also `PART2-NONDISP` in §2. |

## 4. Verification and honesty invariants

| Invariant | State | Enforcement point |
|---|---|---|
| Success claims require independent OS-state verification | Enforced | `core/verifier.py::ActionVerifier` (326) — `verify_app_launch` (393), `verify_browser_navigation` (538), `verify_window_state` (739), `verify_text_input` (932), `verify_power_scheme` (1097), `verify_power_timeouts` (1131), `verify_system_setting` (1223), `verify_timezone` (1316), `verify_service` (1342), `verify_powershell_command` (1410), `verify_file` (1580), `verify_clipboard` (1703). |
| Claims are bounded by observed evidence | Enforced | `core/outcome_reasoner.py::_enforce_evidence_invariants`, `audit_outcome`, `_format_honest_summary` (module 70,943 B, `OutcomeReasoner` line 550). |
| Path handling rejects sensitive/escaped paths | Enforced | `verifier.resolve_system_path`, `is_sensitive_or_escaped_path`. |
| URL schemes are constrained | Enforced (partial) | `core/verifier.py::extract_url_argument` (218, used at 420) is the only URL-scheme enforcement surface present in current source; it is also used by `core/plan_scope_authorizer.py` (643–644) and `core/tools.py` (1277, 1294). A method named `verifier._is_safe_url_scheme` does **not** exist in current source. Finding `AUD-6B12-06` is **VERIFIED** repo evidence via `test_06_url_scheme_downgrade_and_subpath_query_blocked` (222–240), which rejects HTTPS→HTTP downgrade, root subpath expansion, extra query strings, and userinfo-style URLs. |
| **Verification in the fast-path** | **Open gap** | Finding `PART2-FASTPATH` (**HISTORICAL / unverified** — identifier exists only in conversation history, not in repo source or tests). |
| **Compaction provenance and UIA state evidence** | **Open gap** | Finding `AUD-6B12-08` (**VERIFIED** repo evidence: `test_08_compaction_provenance_and_uia_state_evidence_integrity` (278–345)) requires provenance to survive compaction tiers and unknown/contradictory UIA states to never verify. |

## 5. Secrets and local-state invariants

| Invariant | State | Enforcement point |
|---|---|---|
| Secrets are redacted before logging/provider payloads | Enforced | `config.py::redact_secrets`. |
| Secrets stay in machine-local files | Enforced | `.gitignore` ignores `.env`; `jerry_config.json` and `jerry_sessions.db` are machine-local. |
| Provider keys are user-supplied (BYOK) | Enforced | `config.py::ConfigManager`; precedence **OS env > `.env` > `jerry_config.json` > defaults**. |
| Session state stays local | Enforced | `core/memory.py::SessionMemory` (10), SQLite at `jerry_sessions.db`; no cloud memory service exists. |
| Provider budget is tracked locally | Enforced | `core/rate_limiter.py::ProviderRateLimitTracker` (212) and module-level `rate_limit_tracker` (365); `assess_budget`, `analyze_429`, `is_daily_quota_exhausted`. |
| **Context-budget bounds** | **Open gap** | Finding `PART5-JSON` (**HISTORICAL / unverified** — identifier exists only in conversation history, not in repository source, tests, or reports) claims micro-budget compaction can exceed the character budget. The compaction helpers that would be affected do exist in current source (`core/agent.py::_compact_live_tool_output` 421, `_compact_auth_envelope` 794), but no test or report in the repository asserts the budget-exceeding behaviour. |

## 6. Protected-file invariants

`jerry_sessions.db`, `jerry_config.json`, and `.env` must never be mutated by
documentation work, authorization tests, or remediation tests. All three Stage 6B test
modules (`tests/test_stage_6b_plan_scope_authorization.py`,
`tests/test_stage_6b12_remediation.py`, `tests/test_stage_6b13_remediation.py`) assert
zero writes to these files and zero live mutations/provider calls.

Baseline SHA-256 values, re-verified on 2026-11-28 with
`certutil -hashfile <file> SHA256` — **all match, no discrepancy, no restoration performed**:

| File | SHA-256 |
|---|---|
| `.env` | `94683ad75949929416db73dae8cfcc49f3cf28c881fc24f2e67bd257f5bb601a` |
| `jerry_config.json` | `7da362464a62f6f4da387443eabccd9e98559885c18eeea870fb0e1fb975b40c` |
| `jerry_sessions.db` | `4389956123515f2ec501fa7330794facab8cad412fe2e5a18ac7324bfe57f65d` |

Policy: hash discrepancies are **reported only**; no automatic restoration is performed.

## 7. Process invariants

- Stage 6C is prohibited until Stage 6B receives **independent approval**. Implementation
  tests passing is not approval (see `CURRENT_STATUS.md` and `STAGE_HISTORY.md`).
- Implementation and independent audit are separate activities; the audit must be run
  by someone other than the implementer.
- Tests must not mutate the real `jerry_sessions.db`; live-desktop and live-provider
  harnesses (`tests/run_*.py`, `scripts/*.py`) are run only with explicit human intent.
