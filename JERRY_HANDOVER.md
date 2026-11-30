# Jerry 2.0 — Development Handover Report

**Document Date:** November 25, 2026  
**Project:** Jerry 2.0 (Autonomous On-Screen Windows Desktop Agent)  
**Location:** `c:\Users\paart\OneDrive\Desktop\Jerry v-- 2.0`  
**Target File:** `JERRY_HANDOVER.md`

---

## Executive Summary

Jerry 2.0 is an autonomous, on-screen Windows desktop agent that executes operating system tasks directly on a user's PC using native Win32 APIs, Windows UI Automation (UIA), and PowerShell. Unlike conventional vision-based desktop agents, **Jerry captures zero screenshots**, achieving near-instant perception, low latency, low token consumption, and complete user privacy.

This handover report establishes the concrete state of the codebase following migration to a new laptop, detailing system architecture, provider integrations, tool catalogs, automation safety boundaries, test coverage, and environment requirements.

---

## 1. Current Architecture and Execution Flow

Jerry 2.0 supports two runtime interfaces that share an identical underlying agentic core:

```
+-----------------------------------------------------------------------------------+
|                                  USER INTERFACE                                   |
|                                                                                   |
|  [GUI HUD Mode]                                        [Terminal Autopilot Mode]  |
|  run_jerry.py -> ui/corner_widget.py                   jerry.py                   |
|  - PySide6 Frameless HUD in screen corner              - Rich console banner      |
|  - Ctrl+Space global toggle (ui/hotkey.py)             - Live turn event stream   |
|  - 4-step onboarding wizard (ui/screen_*.py)           - Paste & multiline inputs |
|  - Floating minimized bubble (MinimizedBubble)         - Command loop (/new, etc) |
+------------------------------------------+----------------------------------------+
                                           |
                                           v
+-----------------------------------------------------------------------------------+
|                         AGENT ORCHESTRATOR (core/agent.py)                        |
|                                                                                   |
|  agent.run_turn(session_id, user_prompt, max_steps=12)                            |
|                                                                                   |
|  1. Persist User Prompt -> memory.add_message()                                   |
|  2. Deterministic Pipeline Intercept: parse_explicit_file_task()                   |
|     - Fast-paths directory/file creation directly with 0 LLM API calls            |
|  3. Dynamic LLM Routing:                                                         |
|     - provider == "gemini" -> _run_gemini_turn()                                  |
|     - provider in ("groq", "openrouter", "openai", "ollama", "anthropic")         |
|       -> _run_openai_compatible_turn()                                            |
+------------------------------------------+----------------------------------------+
                                           |
                                           v
+-----------------------------------------------------------------------------------+
|                   SEMANTIC INTENT BOUNDARY (core/intent_classifier.py)            |
|                                                                                   |
|  is_tool_call_aligned(tool_name, args, user_prompt)                               |
|  - Blocks unrequested application launches (e.g. Notepad on filesystem/power task)|
|  - Blocks unrequested typing into foreign windows                                 |
|  - Inspects compound PowerShell commands (powercfg, brightness, file deletion)    |
|  - Rejects destructive disk commands (format, diskpart, clear-disk)               |
+------------------------------------------+----------------------------------------+
                                           |
                                           v
+-----------------------------------------------------------------------------------+
|                      TOOL EXECUTION & TARGET TRACKING                             |
|                                                                                   |
|  tool_dispatcher.execute(tool_name, args) (core/tools.py)                         |
|  - Idempotent launch: Reuses running/session instances                            |
|  - Active target tracking: _active_target_hwnd, _active_target_pid                |
|  - WinSta0\Default dispatch: run_on_interactive_desktop()                         |
|  - Hybrid text input: UIA ValuePattern -> chunked SendInput fallback              |
+------------------------------------------+----------------------------------------+
                                           |
                                           v
+-----------------------------------------------------------------------------------+
|                   COMPULSORY VERIFICATION ENGINE (core/verifier.py)               |
|                                                                                   |
|  ActionVerifier inspects real OS state without LLM subjectivity:                  |
|  - verify_app_launch: Distinguishes new window from pre-existing instance         |
|  - verify_browser_navigation: Address bar ValuePattern & Document heading check   |
|  - verify_window_state: Win32 IsIconic, IsZoomed, IsWindow                        |
|  - verify_text_input: UIA ValuePattern/TextPattern & prior text preservation      |
|  - verify_file: Parent dir existence, byte length, exact line-by-line readback    |
|  - verify_power_scheme & verify_power_timeouts: powercfg /getactivescheme, /q     |
+-----------------------------------------------------------------------------------+
```

### Execution Lifecycles

1. **Deterministic Fast-Path**:
   When the prompt matches regex patterns like `"Create Desktop/Jerry_Test/verification.txt containing exactly: ..."` or `"Create a folder named X on my Desktop. Inside it, create a text file..."`, `parse_explicit_file_task()` bypasses cloud LLM calls entirely. It executes `create_directory` -> `write_file` -> `verify_file_content` deterministically, verifying each step with zero token consumption and zero latency.

2. **Model-Driven ReAct Loop**:
   When general instructions are provided, the agent loads token-budgeted conversational context, attaches `SYSTEM_INSTRUCTION` + current goal scoping, formats tool declarations, and streams requests to the active provider. For every proposed tool call, the Semantic Intent Classifier validates that the tool aligns with the user's explicit prompt before execution. Verified results are fed back into history, and completion is evaluated against `are_all_prompt_goals_satisfied()`.

---

## 2. All Available LLM Providers and Model Integrations

Configuration is managed centrally in [config.py](file:///c:/Users/paart/OneDrive/Desktop/Jerry v-- 2.0/config.py) through `ConfigManager`, following strict precedence:
1. **Process Environment** (`os.environ`)
2. **Project Root `.env`** (`c:\Users\paart\OneDrive\Desktop\Jerry v-- 2.0\.env`), with sibling clone fallback (`../Jerry/.env`)
3. **Configuration File** (`jerry_config.json`)

Whitespace is automatically stripped, empty values never shadow lower levels, and stale dummy test keys (`abcdef0123456789`) are ignored.

### Provider Matrix

| Provider | Default Model | Config Keys | Endpoint / Protocol | Native Tools |
| :--- | :--- | :--- | :--- | :--- |
| **Groq** *(Primary / Default)* | `openai/gpt-oss-120b` | `GROQ_API_KEY` | `https://api.groq.com/openai/v1/chat/completions` | Yes (OpenAI schema) |
| **Google Gemini** | `gemma-4-31b-it` | `GEMINI_API_KEY`, `GOOGLE_API_KEY` | `https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent` | Yes (`to_gemini_tools`) |
| **OpenRouter** | `nvidia/nemotron-3.5-lightning:free` | `OPENROUTER_API_KEY` | `https://openrouter.ai/api/v1/chat/completions` | Yes (OpenAI schema) |
| **OpenAI** | `gpt-4o-mini` | `OPENAI_API_KEY` | `https://api.openai.com/v1/chat/completions` | Yes (OpenAI schema) |
| **Ollama** | `llama3.2` | `OLLAMA_BASE_URL` (default `http://localhost:11434`) | `http://localhost:11434/v1/chat/completions` | Yes (OpenAI schema) |
| **Anthropic** | `claude-3-5-sonnet-20241022` | `ANTHROPIC_API_KEY` | Available in config / UI; routed via OpenRouter or proxy | Yes |

### Specific Model Integrations

- **GPT-OSS 120B on Groq (`openai/gpt-oss-120b`)**:
  - Extremely fast tool calling and reasoning via Groq's LPU infrastructure.
  - Implements TPM rate-limit header parsing (`retry-after`, `x-ratelimit-reset-tokens`).
  - Detects daily quota exhaustion (`x-ratelimit-remaining-requests == "0"`), preserves accumulated verified operations, and halts without false completion.
  - Verified benchmark performance: Completed full Chrome navigation and heading verification in 12.75 seconds.

- **Gemma 4 31B on Google Gemini (`gemma-4-31b-it`)**:
  - Open-weight dense multimodal model with tool-calling capabilities hosted directly via the Google Gemini API.
  - Gemini function declaration converter `to_gemini_tools()` handles uppercase schema types (`OBJECT`, `STRING`, `INTEGER`, `ARRAY`).
  - Strict turn alternation enforcement: `user` -> `model` -> `user (functionResponse)` -> `model`.
  - Rate limit handling: Detects daily quota limits ("quotavalue: 20"), minute quota cooldowns (16,000 TPM limit), extracts `retryDelay` from error details, and applies exponential backoff with jitter on 500/502/503/504 status codes.

- **OpenRouter Free Tier Integration**:
  - `discover_openrouter_free_models()` dynamically queries `https://openrouter.ai/api/v1/models` and filters for free, tool-supporting models (`:free` or zero pricing).
  - Curated fallback list includes `nvidia/nemotron-3.5-lightning:free`, `google/gemma-4-31b-it:free`, `google/gemma-4-26b-a4b-it:free`, `meta-llama/llama-3.3-70b-instruct:free`, and `openrouter/free`.

---

## 3. Tool Registry and Execution Architecture

The tool catalog is defined in [core/tools.py](file:///c:/Users/paart/OneDrive/Desktop/Jerry v-- 2.0/core/tools.py) as `TOOL_DEFINITIONS` and dispatched by `ToolDispatcher`:

| Tool Name | Parameters | Responsibility | Verification Hook |
| :--- | :--- | :--- | :--- |
| `get_screen_state` | `include_all_windows: bool` | Returns active window and visible desktop window metadata. | Win32 window query |
| `inspect_window_elements` | `hwnd: int, max_elements: int` | Inspects accessible UI controls (buttons, inputs, menus) via UIA. | UIA Control Tree walk |
| `click_element_or_coords` | `x: int, y: int, element_name: str, button: str, double_click: bool` | Clicks by element name or screen coordinates. | UIA InvokePattern / mouse_event |
| `type_text` | `text: str, press_enter_after: bool, hwnd: int` | Closed-loop text delivery into focused input or target HWND. | `verifier.verify_text_input` |
| `press_hotkey` | `keys: list[str], hwnd: int` | Presses keyboard combination with target focus validation. | Keystroke dispatch record |
| `switch_to_window` | `title_query: str, hwnd: int` | Brings target window to foreground by HWND or title substring. | `verifier.verify_window_state(..., "restore")` |
| `manage_window` | `action: str, title_query: str, hwnd: int` | Minimizes, maximizes, restores, or closes window. | `verifier.verify_window_state` (Win32 APIs) |
| `run_powershell` | `command: str, timeout: int` | Executes PowerShell with UTF-8 encoding; blocks destructive actions. | `verifier.verify_powershell_command` |
| `launch_application` | `app_name: str, args: str, force_new: bool` | Idempotent app launching targeting `WinSta0\Default`. | `verifier.verify_app_launch` |
| `control_system_setting` | `setting: str, action: str` | Toggles volume (mute/up/down), Bluetooth, and Wi-Fi. | `verifier.verify_system_setting` |
| `clipboard_action` | `action: str, text: str` | Reads or writes text from/to Windows clipboard. | `verifier.verify_clipboard` |
| `create_directory` | `path: str` | Creates filesystem directories, auto-resolving Desktop paths. | `Path.exists()` & `Path.is_dir()` |
| `write_file` | `path: str, content: str, overwrite: bool` | Writes exact UTF-8 file content and creates parent dirs. | `verifier.verify_file` |
| `verify_file_content` | `path: str, expected_content: str, expected_lines: list` | Reads back file from disk; checks byte and line match. | `verifier.verify_file` |

---

## 4. Desktop Automation, Windows UI Automation, Win32 and Focus Management

Located in [core/actions.py](file:///c:/Users/paart/OneDrive/Desktop/Jerry v-- 2.0/core/actions.py), [core/perception.py](file:///c:/Users/paart/OneDrive/Desktop/Jerry v-- 2.0/core/perception.py), and [core/shell.py](file:///c:/Users/paart/OneDrive/Desktop/Jerry v-- 2.0/core/shell.py):

### 1. Zero Screenshots Perception
- Jerry never captures screen images.
- System state is perceived via Win32 `EnumWindows`, `GetWindowText`, `GetWindowRect`, `IsIconic`, `IsZoomed`, and UI Automation (`auto.ControlFromHandle`, `auto.WalkControl`).
- Per-monitor DPI awareness is initialized: `ctypes.windll.shcore.SetProcessDpiAwareness(2)`.

### 2. Dedicated Interactive Desktop Worker Thread
- Background threads cannot reliably interact with Windows UI Automation without proper desktop attachment and COM initialization.
- `run_on_interactive_desktop(func, *args, **kwargs)` runs callables on a fresh dedicated thread attached to `WinSta0\Default` via `OpenInputDesktop` and `SetThreadDesktop`.
- Wrapped with `auto.UIAutomationInitializerInThread()`, eliminating COM `CoInitialize` errors (`[WinError -2147221008] CoInitialize has not been called`).

### 3. Forbidden Input Targets (`is_forbidden_input_target`)
To prevent accidental keystroke injection into developer environments, Jerry enforces an unconditional blocklist:
- **Protected Processes**: `antigravity.exe`, `code.exe`, `cursor.exe`, `electron.exe`, `windowsterminal.exe`, `cmd.exe`, `powershell.exe`, `pwsh.exe`, `conhost.exe`, `devenv.exe`, `idea64.exe`, `pycharm64.exe`.
- **Protected Window Classes**: `Shell_TrayWnd`, `Progman`, `WorkerW`, `Windows.UI.Core.CoreWindow`, `DV2ControlHost`.
- **Validation**: Checks target HWND, root ancestor (`GetAncestor(hwnd, GA_ROOT)`), process executable name, command line, and window title.

### 4. Controlled Window Activation & Recovery Sequence
- `activate_and_focus_window(hwnd)`:
  1. Restores window if minimized (`SW_RESTORE`).
  2. Brings window to top and calls `SetForegroundWindow(hwnd)`.
  3. If foreground is not established, walks UIA tree to find target control (DocumentControl or EditControl) and clicks within its bounding rectangle.
  4. Confirms foreground window matches target HWND or target PID.
- `recover_window_focus(hwnd)`: If focus is shifted during multi-step work, attempts controlled recovery before failing safely.

### 5. Explicit Target HWND Input Delivery & Focus Verification
- `deliver_text_input(text, press_enter_after, target_hwnd)`:
  - **Strategy A (Direct UIA ValuePattern)**: For supported controls (e.g. Notepad DocumentControl), writes via `ValuePattern.SetValue` with newline normalization (`\r\n`). Provides 100% character fidelity with zero dropped keystrokes.
  - **Strategy B (Chunk-Verified SendInput Fallback)**: For standard inputs, dispatches Unicode keystrokes in 5-character chunks with 25ms pacing. Checks foreground ownership before each chunk; if focus shifts to an unverified or forbidden window, typing aborts immediately.
  - **Enter Key Suppression**: Re-verifies foreground focus *immediately before* dispatching `VK_RETURN`. If focus was lost, shifted, or belongs to a protected application, Enter is suppressed.

---

## 5. Application Launch Idempotency and Active Target Tracking

To resolve issues where models repeatedly spawn multiple instances of the same application (e.g. 3 Notepad windows), [core/tools.py](file:///c:/Users/paart/OneDrive/Desktop/Jerry v-- 2.0/core/tools.py) implements launch idempotency:

1. **Session Registry Lookup**:
   Checks `_launched_instances` in `ToolDispatcher`. If the requested app (e.g. `notepad.exe`) was already launched in the active session and its HWND remains valid, Jerry activates the existing window, sets active target HWND, and returns `{"success": True, "reused": True, "is_new_instance": False}`.

2. **Desktop Window Scanning**:
   Scans `perception.list_visible_windows()` for running windows matching common application aliases (e.g. `notepad` -> `["notepad", "untitled"]`, `chrome` -> `["chrome", "google chrome"]`). If found, reuses and focuses the window without spawning a duplicate.

3. **Thread-Locked Atomic Spawning**:
   If no instance exists, acquires `_launch_lock`, double-checks inside the lock, records pre-existing HWNDs, and executes `shell.launch_app`.

4. **Desktop-Targeted Process Creation**:
   `shell.launch_app` calls `kernel32.CreateProcessW` with `STARTUPINFO.lpDesktop = "WinSta0\\Default"`. Explicitly handles access denied (error 5) and falls back to PowerShell `Start-Process` when needed.

5. **Active Target Tracking**:
   The spawned or reused window handle is set in `tool_dispatcher._active_target_hwnd`. Subsequent tools (`type_text`, `press_hotkey`, `manage_window`) default to this active target HWND.

---

## 6. Intent Classification and Safety Guards

Located in [core/intent_classifier.py](file:///c:/Users/paart/OneDrive/Desktop/Jerry v-- 2.0/core/intent_classifier.py), `SemanticIntentClassifier` serves as an authorization boundary executing before every tool call in both Gemini and OpenAI loops:

- **Unrequested GUI Launches**: Creating a file or folder on the Desktop does **NOT** authorize launching GUI Notepad. Rejects `launch_application` unless Notepad keywords appear in the prompt.
- **Unrequested Typing**: Rejects `type_text` unless typing or navigation keywords appear in the prompt.
- **Compound PowerShell Inspection**: Splits scripts by `;`, `\r\n`, `&&`, `||`, and pipelines (`|`):
  - `powercfg` commands rejected unless power keywords appear in the prompt.
  - WMI brightness commands rejected unless brightness keywords appear in the prompt.
  - `Remove-Item` / `del` / `rmdir` rejected unless deletion keywords appear in the prompt.
  - `Stop-Process` / `taskkill` rejected unless process termination keywords appear in the prompt.
  - `New-Item` / `mkdir` / `Out-File` rejected unless creation keywords appear in the prompt.
- **Destructive Operations Block**: Unconditionally blocks `format-volume`, `format-partition`, `clear-disk`, `initialize-disk`, and `diskpart`.

---

## 7. Multi-Step Orchestration and Task Completion Verification

Located in [core/agent.py](file:///c:/Users/paart/OneDrive/Desktop/Jerry v-- 2.0/core/agent.py) and [core/verifier.py](file:///c:/Users/paart/OneDrive/Desktop/Jerry v-- 2.0/core/verifier.py):

### 1. Accurate Single vs Multi-Action Classification (`is_single_action_request`)
Analyzes prompt structure to differentiate atomic operations from multi-step workflows:
- Semicolons and multi-line text blocks indicate multi-step instructions.
- Numbered lists (`1.`, `Step 1`) indicate multi-step workflows.
- Sequential conjunctions (`and then`, `then`, `after that`, `next`, `also`) indicate multi-step workflows.
- Punctuation-delimited sentences (`.`, `!`, `?`) containing action verbs indicate multi-step workflows.

### 2. Goal Satisfaction Enforcement (`are_all_prompt_goals_satisfied`)
Prevents premature completion when only an initial step (such as launching an app) has been executed:
- Browser navigation requests require verified navigation or element inspection.
- Page reading requests require verified heading or document reading.
- Typing requests require `type_text` execution.
- File save requests require file creation or verification.
- Window management requests require `manage_window`.

### 3. Closed-Loop Browser Navigation & Heading Verification (`verify_browser_navigation`)
Deterministic closed-loop browser verification:
- Inspects the active browser window via UI Automation.
- Reads the Address Bar EditControl via `ValuePattern` to verify the actual navigated URL.
- Walks the UIA DocumentControl to verify page heading text (`HeadingControl`, `TextControl`).
- Does not use direct HTTP requests, ensuring real on-screen browser rendering.

---

## 8. Conversation History and Gemini Tool-Call Serialization

Located in [core/gemini_history.py](file:///c:/Users/paart/OneDrive/Desktop/Jerry v-- 2.0/core/gemini_history.py):

### 1. Token-Budgeted Conversational History
- `group_messages_into_exchanges()`: Groups flat SQLite messages into complete conversational units beginning with `user`.
- `compress_historical_tool_output()`: Compresses past tool execution outputs into concise summaries ($\le 50$ tokens, retaining success, verified status, and evidence). Active task turns retain full output.
- `select_clean_history_window()`: Never slices in the middle of a tool-call cycle. Enforces a history budget ($\approx 600$ tokens), guaranteeing that the total payload remains under 2,500 tokens.

### 2. Strict Gemini Turn Invariants (`validate_gemini_contents`)
Enforces the 10 structural rules of the Google Gemini API:
1. `contents[0]['role'] == 'user'`.
2. Turn 0 contains no `functionResponse`.
3. Strict role alternation (`user` <-> `model`).
4. `functionCall` appears only in `model` turns.
5. `functionResponse` appears only in `user` turns.
6. `functionResponse` immediately follows corresponding `functionCall`.
7. 1:1 matching of names and IDs between calls and responses.
8. User turns containing `functionResponse` do not mix plain text.
9. No empty text parts.
10. Slices at conversational boundaries.

### 3. Automatic History Repair (`repair_gemini_contents`)
- Drops orphan responses and merges consecutive same-role messages.
- Synthesizes failure responses for interrupted tool calls caused by application restarts, preventing broken history from bricking sessions.

### 4. Reasoning and Thought Filtering
- `clean_thinking_from_text()`: Strips `<thought>`, `<think>`, `<reasoning>`, `<plan>` tags.
- `parse_gemini_candidate_parts()`: Correctly routes Gemini `thought: True` parts into internal logs while filtering them out of user-facing messages.

---

## 9. Existing Tests, Current Results and Failures

The test suite consists of 13 comprehensive test modules:

| Test File | Primary Scope | Test Cases / Key Invariants |
| :--- | :--- | :--- |
| `tests/test_config_precedence.py` | Configuration precedence, `.env` loading, dummy key discard | 11 test cases |
| `tests/test_gemini_history_invariants.py` | Gemini 10-turn invariants, history repair, token budgeting | 15+ test cases |
| `tests/test_gemini_response_parsing.py` | Thought tag stripping, candidate part distinction | 5 test cases |
| `tests/test_gemma_integration.py` | Gemma 4 31B Gemini integration, tool schema, rate-limit backoff | 13 test cases |
| `tests/test_groq_integration.py` | Groq GPT-OSS 120B integration, tool execution, secret redaction | 8 test cases |
| `tests/test_p0_launch_and_input_targeting.py` | Duplicate launch prevention, target tracking, Enter suppression | 10 regression cases |
| `tests/test_multistep_orchestration_and_verification.py` | Sentence segmentation, browser navigation & heading verification | 10 regression cases |
| `tests/test_intent_enforcement.py` | Semantic intent boundary, PowerShell command inspection | 12 regression cases |
| `tests/test_gui_automation_architecture.py` | Desktop worker sync, UIA ValuePattern delivery, recovery | 7 test cases |
| `tests/test_verifier.py` | Deterministic Win32 window verification (`IsIconic`, `IsZoomed`, `IsWindow`) | 6 test cases |
| `tests/test_intent_and_verification.py` | Intent boundary, typing verification, power scheme separation | 5 test cases |
| `tests/test_multi_step_regression.py` | Multi-step vs single-action fast-path regression | 5 test cases |
| `tests/test_openrouter_integration.py` | OpenRouter auth, free model discovery, rate limit handling | 10 test cases |

### Acceptance & Benchmark Scripts

- `tests/run_p0_acceptance_test.py`: Live desktop validation of Notepad idempotency, focus guarding, and hybrid typing.
- `tests/run_cross_model_benchmark.py`: Live benchmark comparing Gemma 4 31B and GPT-OSS 120B across Chrome navigation and heading verification.
- `scripts/run_live_benchmark.py`: Live OpenRouter filesystem verification benchmark.

### Current Test Execution Status on New Laptop

- **Status**: **Blocked by host environment**
- **Root Cause**: Python is not installed in the Windows environment on this new laptop.
- **Evidence**:
  - Executing `python -m unittest ...` or `python --version` returns:
    ```
    Program 'python.exe' failed to run: The file cannot be accessed by the system
    CategoryInfo: ResourceUnavailable: (:) [], ApplicationFailedException
    ```
  - `python.exe` resolves to `C:\Users\paart\AppData\Local\Microsoft\WindowsApps\python.exe`, which is an unconfigured Windows Store application execution alias stub.
  - Registry queries under `HKLM:\Software\Python` and `HKCU:\Software\Python` return empty.
  - Project directory contains compiled bytecode `*.cpython-313.pyc`, confirming the code was compiled and executed under **Python 3.13** on the original laptop.

---

## 10. Known Limitations, Inconsistencies and Unfinished Implementations

1. **Host Environment Missing Python Runtime**:
   Python 3.10+ (specifically Python 3.13 recommended) and the dependencies in `requirements.txt` (`PySide6-Essentials`, `uiautomation`, `pywin32`, `keyboard`, `httpx`, `pydantic`, `psutil`, `python-dotenv`) must be installed on this new machine before Jerry can run.

2. **Native Anthropic Messages API**:
   `anthropic` is selectable in `config.py` and `SettingsDialog`, but `agent.py` only routes to `_run_gemini_turn` or `_run_openai_compatible_turn`. Anthropic endpoints require an OpenAI-compatible translation proxy (or routing through OpenRouter). A dedicated `_run_anthropic_turn` implementation is pending.

3. **Multi-Monitor DPI Coordinate Offsets**:
   While `SetProcessDpiAwareness(2)` is configured, click actions relying on absolute coordinate offsets can experience minor alignment drift on multi-monitor setups with mismatched scaling factors. UIA element invocation (`invoke_element_by_name` / `ValuePattern`) is immune to this drift.

4. **UI Duplication between `ScreenChat` and `Screen4Chat`**:
   `ui/screen_chat.py` and `ui/screen_4_chat.py` contain duplicate chat HUD implementations. `Screen4Chat` was built for the 4-step onboarding wizard, while `ScreenChat` was developed for general sessions. These should be unified into a single chat widget.

5. **Gemma 4 31B 503 Spike Tolerance**:
   As recorded in `scratch/cross_model_benchmark_results.json`, Google's `gemma-4-31b-it` endpoint occasionally returns HTTP 503 "High Demand" errors. While exponential backoff is implemented, an automatic fallback to Groq (`openai/gpt-oss-120b`) or OpenRouter during sustained 503 spikes would improve reliability.

6. **Active API Keys Present in Local Configuration**:
   `jerry_config.json` currently holds configured keys for `gemini` and `groq`. These keys are loaded correctly via `ConfigManager` and masked in logs/UI displays.

---

## Handover Checklist for Incoming Developer

- [ ] **Step 1**: Install Python 3.13 on the new laptop (via python.org installer or `winget install Python.Python.3.13`). Ensure "Add python.exe to PATH" is checked.
- [ ] **Step 2**: Open a terminal in this directory and install dependencies:
  ```powershell
  pip install -r requirements.txt
  ```
- [ ] **Step 3**: Verify unit test suite execution:
  ```powershell
  python -m unittest discover tests
  ```
- [ ] **Step 4**: Launch Jerry 2.0:
  - GUI HUD: `python run_jerry.py`
  - CLI Autopilot: `python jerry.py`
- [ ] **Step 5**: Test global hotkey (`Ctrl+Space`) to verify corner docking and desktop attachment.

---
*Report generated and validated autonomously against codebase source files.*
