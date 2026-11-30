# Jerry 2.0 — Stage 6B.13 Audit Findings

Status: **verdict FAIL, preserved verbatim.** The independent Stage 6B.13 security audit
returned **FAIL** even though the Stage 6B.13 implementation test suite reported passing.
That verdict is retained as-is; it is **not** softened, re-scored, or reinterpreted here.

Two evidence classes are separated throughout:

- **VERIFIED** — visible in the repository today (a test module or report file exists).
- **HISTORICAL / UNVERIFIED** — recorded in conversation history only; no matching
  identifier exists in repository source, tests, or reports.

There is **no audit-report file in the repository** (`*AUDIT*` / `*audit*` glob returns
nothing). The verdict text below comes from the audit handover, so the verdict itself is
**HISTORICAL** while the findings it refers to are **VERIFIED** where noted.

---

## 1. Stage 6B.12 findings — VERIFIED repository evidence

All eight Stage 6B.12 findings are enumerated in the docstrings of
`tests/test_stage_6b13_remediation.py`, one test per finding. That module exists in the
repository and is the primary evidence for every `AUD-6B12-*` identifier below.

| ID | Finding | Verification evidence |
|---|---|---|
| `AUD-6B12-01` | Interrogative and hypothetical instructions ("how do I…", "what if…", "imagine…") could reach executable tools instead of staying read-only. | `tests/test_stage_6b13_remediation.py::test_01_question_or_hypothetical_conjunction_stays_read_only` (lines 74–102). |
| `AUD-6B12-02` | Executable-path authorization bypass: negated phrasing, parent-directory traversal (`..`), and UNC paths were accepted. | `test_02_executable_path_negation_traversal_and_unc_denied` (lines 107–134); corroborated by `core/shell.py::_validate_app_target` (206–236), which rejects UNC paths, `..` traversal, control characters, shell metacharacters, parentheses, and python/shell interpreters. |
| `AUD-6B12-03` | Contractions ("don't", "don't run…") were mis-scoped against quoted literals. | `test_03_contractions_do_not_override_quoted_literals` (lines 139–162). |
| `AUD-6B12-04` | Exclusion phrases ("without launching…", "except…") did not suppress executable intents. | `test_04_exclusion_phrases_suppress_executable_intent` (lines 167–187). |
| `AUD-6B12-05` | Click intent was bound ambiguously against keyboard intent; `press_enter_after` semantics were not bound to the verified target. | `test_05_click_semantic_binding_and_press_enter_after` (lines 192–217). |
| `AUD-6B12-06` | URL scheme, path, and query were bound loosely; scheme substitution could change the target. | `test_06_url_scheme_path_and_query_binding` (lines 222–240); corroborated by `core/verifier.py::extract_url_argument` (line 218), the only URL-scheme enforcement surface present in current source. No `_is_safe_url_scheme` symbol exists anywhere in the repository. |
| `AUD-6B12-07` | Direct `PowerShellExecutor.launch_app` calls bypassed the dispatcher and accepted python/shell interpreters and dangerous URI schemes. | `test_07_direct_launch_app_blocks_python_shells_and_dangerous_schemes` (lines 245–273); corroborated by `core/shell.py::DISALLOWED_SCRIPT_LAUNCH_EXTS` (188–193), `DISALLOWED_LAUNCH_EXECUTABLES` (195–203), `_validate_app_target` (206–236). `PowerShellExecutor` is imported by the test module at line 29. |
| `AUD-6B12-08` | Compaction destroyed authorization provenance; UIA `unknown` / contradictory verification states were treated as success. | `test_08_compaction_preserves_provenance_and_uia_unknown_is_not_success` (lines 278–345); corroborated by `core/agent.py::_compact_live_tool_output` (421) and `_compact_auth_envelope` (794). `ActionVerifier` is imported by the test module at line 31. |

`tests/test_stage_6b13_remediation.py::test_09` (lines 350–359) additionally asserts that
the pre-existing protections still hold: execution-lease requirement, replay rejection,
and the `bypass_authorization` restriction. See `SECURITY_INVARIANTS.md` §2.

**Note on what "verified" means here.** The repository contains remediation tests that
assert the corrected behaviour. Tests are evidence that a behaviour is asserted, **not**
evidence that an independent audit accepted it. The Stage 6B.13 audit verdict remains
**FAIL**.

---

## 2. Findings recorded only in conversation history — HISTORICAL / UNVERIFIED

These identifiers appear **nowhere** in repository source, tests, or reports. They are
preserved because they are part of the Stage 6B audit record, and are marked
historical/unverified so they cannot be mistaken for repository evidence.

| ID | Claim as recorded | Repository check |
|---|---|---|
| `PART2-NONDISP` | `PowerShellExecutor.run_powershell` bypasses dispatcher authorization (direct-executor bypass). | **Conflicts with current source — see §3.** |
| `PART2-CROSS` | Cross-provider history invariants violated in at least one provider path. | Unverified. `tests/test_gemini_history_invariants.py` exists and asserts history invariants for the Gemini path; no equivalent module exists for Anthropic, Groq, or OpenRouter. |
| `PART2-FASTPATH` | Verification skipped in the fast-path completion route. | Unverified. `core/agent.py::_should_fast_path_complete` (874) exists; no repository evidence confirms or refutes the claim. |
| `PART5-JSON` | Malformed JSON tool arguments could reach an executor. | Unverified. `ToolDispatcher.execute` (592) validates arguments and argument digests; no repository evidence confirms or refutes the claim. |

---

## 3. Recorded conflict — do not silently resolve

`PART2-NONDISP` claims that `PowerShellExecutor.run_powershell` bypasses dispatcher
authorization. The repository as inspected today shows three gates on that call:

- `core/shell.py::PowerShellExecutor.run_powershell` (line 104) requires the capability
  scope `shell.run_powershell` and rejects read-only subcommands (126–127).
- `core/tools.py::_tool_run_powershell` (1181) requires the execution lease
  (`_require_execution_lease`, 443) before calling `shell.run_powershell` (1205).
- `core/verifier.py` (1507–1508) verifies through
  `core/execution_capability.py::readonly_verification_scope` (166, 171).

This is a genuine evidence conflict between the historical audit claim and current source.
It is **recorded, not resolved**. Re-testing the direct-executor path against today's
`core/shell.py` is a Stage 6B.14/6C audit activity, not a documentation activity.

Related, equally unresolved: Stage 6B.12 implementation tests are reported as **405/405**
passing and Stage 6B.13 implementation tests as **9/9 new remediation tests + 336/336
isolated regression tests** passing, with protected files unchanged. Those counts are
**HISTORICAL / UNVERIFIED** — no test report file exists in the repository, and this
documentation pass did not execute any suite. The static inventory today is **31 test
modules / 391 test methods** (`tests/test_*.py`), which does not match either reported
total.

---

## 4. Verdict

| Item | State |
|---|---|
| Stage 6B.13 independent audit verdict | **FAIL** — preserved verbatim |
| Stage 6B.12 findings `AUD-6B12-01…08` | VERIFIED (test docstrings enumerate all eight) |
| `PART2-*` / `PART5-JSON` findings | HISTORICAL / UNVERIFIED (absent from repository) |
| `PART2-NONDISP` | Conflict with current source recorded (§3); unresolved |
| Independent Stage 6B approval | **Not achieved.** Stage 6C remains prohibited until it exists |
