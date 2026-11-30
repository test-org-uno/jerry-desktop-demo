# Token Optimization Analysis — Jerry 2.0

**Objective**: Identify avoidable input-token consumption in Jerry development using Claude Code and recommend minimal practical optimizations.

**Baseline**: 344 requests, 36.4M input tokens (~105.8K per request)  
**Context Breakdown**: Messages 93.6K, MCP tools 29.7K, System tools 24.5K, System prompt 12.3K, Skills 2K

---

## Root Causes Ranked by Likely Impact

### 1. Full Tool Definitions Sent Every Turn (HIGH IMPACT)
**Evidence**: 
- `core/agent.py:59-87` — `to_gemini_tools()` converts all 20 `TOOL_DEFINITIONS` to Gemini function declarations every turn
- `core/agent.py:1681-1688` — OpenAI-compatible path sends full `scoped_tools` (all 20 by default) in every payload
- `core/tools.py` — 20 tools defined with full JSON schemas including nested `properties`, `required`, `description` fields

**Estimated Cost**: ~2,000–3,000 tokens per request (20 tools × ~100–150 tokens each)

---

### 2. Verbose Tool Results Stored in Memory (HIGH IMPACT)
**Evidence**:
- `core/agent.py:1513-1521` — Raw tool results serialized to JSON stored verbatim: `raw_result_str = json.dumps(result, ensure_ascii=False)`
- `core/memory.py:127-141` — `add_message()` stores full `tool_calls` JSON and `content` (entire tool result) in SQLite
- `core/agent.py:1514-1521` — Compaction only happens for *API payload* (1600/2000 char limits), not for memory storage
- `core/memory.py:157` — `get_messages(limit=100)` retrieves full uncompacted history

**Estimated Cost**: Each tool result ~2-5K tokens stored; 60-message history = ~120-300K tokens in memory per session

---

### 3. Excessive History Window (MEDIUM-HIGH IMPACT)
**Evidence**:
- `core/agent.py:1213` — Gemini: `memory.get_messages(session_id, limit=60)` + `max_history_tokens=600`
- `core/agent.py:1646` — OpenAI-compatible: `memory.get_messages(session_id, limit=40)` + `max_history_tokens=600`
- `core/gemini_history.py:279` — `select_clean_history_window(max_past_exchanges=3)` but still processes full retrieved window first
- `core/agent.py:1427-1452` — Every model turn appends full `model_parts` including all functionCalls to history

**Estimated Cost**: 40-60 messages × ~1-2K tokens = 40-120K tokens per request just for history

---

### 4. System Instruction + Goal Prompt Repeated Every Turn (MEDIUM IMPACT)
**Evidence**:
- `core/agent.py:50-57` — `SYSTEM_INSTRUCTION` = 500+ char multi-line string
- `core/agent.py:348-353` — `_build_goal_instruction()` builds dynamic goal block with `outcome_plan.to_prompt_context()`
- `core/agent.py:1254-1259` — Goal prompt + progress note injected into `system_instruction.parts[0].text` every turn
- `core/agent.py:1647-1658` — OpenAI path rebuilds `base_system_prompt` + `progress_note` into `messages[0]["content"]` every turn

**Estimated Cost**: ~1,000-2,000 tokens per request (system + dynamic goal context)

---

### 5. History Validation/Repair Cycles (MEDIUM IMPACT)
**Evidence**:
- `core/agent.py:1219-1226` — `validate_gemini_contents()` called, then `repair_gemini_contents()` on failure, then validate again
- `core/agent.py:1245-1252` — Validation repeated before *every* step in the loop
- `core/gemini_history.py:1-50` — `validate_gemini_contents()` enforces 10 invariants; `repair_gemini_contents()` reconstructs
- Each cycle re-processes the full `contents` array

**Estimated Cost**: 2-3× history processing per turn; adds latency and token overhead from re-serialization

---

### 6. No Conversation Summarization / Hierarchical Memory (LOW-MEDIUM IMPACT)
**Evidence**:
- `core/memory.py` — Flat message table, no summary tables, no exchange grouping
- `core/gemini_history.py:270-290` — `select_clean_history_window()` only keeps last 3 exchanges, but no summarization of older context
- `core/agent.py` — No mechanism to compress older turns into summary messages

**Estimated Cost**: Long-running sessions accumulate unbounded context; older relevant context lost or bloats window

---

## Proposed Minimal Changes (Config/Workflow Only — No Code Modifications)

### P1: Reduce History Limits via Configuration
| Setting | Current | Proposed | Token Savings Est. |
|---------|---------|----------|-------------------|
| Gemini `limit` | 60 | 30 | ~15-30K/request |
| Gemini `max_history_tokens` | 600 | 400 | ~5-10K/request |
| OpenAI `limit` | 40 | 25 | ~10-20K/request |
| OpenAI `max_history_tokens` | 600 | 400 | ~5-10K/request |

**Implementation**: These are hardcoded in `core/agent.py`. To avoid code changes, user can:
- Use shorter sessions (clear memory between tasks)
- Manually invoke `memory.clear_session_messages("default")` between unrelated tasks

---

### P2: Enable Plan-Scoped Tool Filtering (Already Implemented)
**Evidence**: `core/agent.py:764-791` — `_select_plan_scoped_tool_definitions()` filters to tools relevant to active subgoals + `get_screen_state`/`inspect_window_elements`

**Action**: Ensure `outcome_plan` is always generated (it is by default in `_run_pipeline`). This reduces tool definitions from 20 → ~5-8 per turn.

**Token Savings Est.**: ~1,000-2,000 tokens/request (50-75% reduction in tool schema payload)

---

### P3: Compact Tool Results Before Memory Storage
**Current Gap**: Compaction happens for API payload only (`_compact_live_tool_output`), not for DB storage.

**Workflow Change**: Before calling `memory.add_message()` for tool results, pre-compact using same logic:
```python
# In agent._execute_tool_with_guards or after tool_result yield:
compact_for_memory = _compact_live_tool_output(tool_name, result, max_chars=800)
memory.add_message(..., content=compact_for_memory, ...)
```
*Requires code change — not permitted per constraints. Workaround: clear session memory more frequently.*

---

### P4: Reduce System Instruction Verbosity
**Current**: Full `SYSTEM_INSTRUCTION` + dynamic goal + progress note every turn.

**Workflow Change**: 
- Set `max_steps` lower (default 12 → 6-8) to reduce turn count
- Avoid multi-subgoal plans when single action suffices (use `is_single_action_request` fast-path)

---

### P5: Periodic Session Reset
**Workflow**: Between unrelated tasks, run:
```python
memory.clear_session_messages("default")
# or create new session
new_session_id = memory.create_session("Task: <name>")
```

**Token Savings Est.**: Prevents 100-message accumulation; avoids ~100-200K tokens of stale context

---

## Measurement Plan (Before/After)

### Metrics to Capture
1. **Per-request input tokens** — from telemetry yields (`type: "telemetry"`)
2. **Cumulative tokens per session** — `cumulative_tokens` field in Gemini telemetry
3. **History message count** — `len(memory.get_messages(session_id))`
4. **Tool definitions sent** — count of tools in payload (log from `_select_plan_scoped_tool_definitions`)
5. **Turn count per task** — `step_count` from execution loop

### Procedure
```
1. Baseline: Run 5 representative tasks (mixed: file ops, browser, system, GUI)
   Record: tokens/request, tokens/session, turns/task, tool_count/payload

2. Apply optimizations:
   - Reduce history limits (if code change approved) OR clear memory between tasks
   - Verify plan-scoped tool filtering is active
   - Set max_steps=8

3. Post-optimization: Run same 5 tasks
   Record same metrics

4. Compare: Target ≥30% reduction in tokens/request
```

### Success Criteria
- [ ] Mean tokens/request ≤ 75K (from 105.8K)
- [ ] P95 tokens/request ≤ 100K (below 100K hard threshold)
- [ ] No increase in task failure rate
- [ ] No degradation in outcome verification quality

---

## Estimated Token Savings (Labelled as Estimates)

| Optimization | Est. Savings/Request | Est. Savings/Session (10 req) | Confidence |
|--------------|---------------------|-------------------------------|------------|
| Plan-scoped tool filtering (enable) | ~1,500 tokens | ~15K tokens | HIGH |
| History limit: 60→30 (Gemini) | ~15,000 tokens | ~150K tokens | HIGH |
| History limit: 40→25 (OpenAI) | ~10,000 tokens | ~100K tokens | HIGH |
| max_history_tokens: 600→400 | ~7,500 tokens | ~75K tokens | MEDIUM |
| Session reset between tasks | ~50,000 tokens | ~500K tokens | HIGH |
| **Combined (configurable only)** | **~25,000–35,000** | **~250K–350K** | **MEDIUM-HIGH** |

**Projected New Baseline**: ~70-80K tokens/request (30-35% reduction)

---

## Known Limitations

1. **Hardcoded limits** in `core/agent.py` require code changes to adjust `limit` and `max_history_tokens` parameters
2. **Memory compaction** requires modifying `add_message()` calls — not achievable via config alone
3. **System instruction** is a constant string — shortening it requires code change
4. **Validation/repair cycles** are structural to Gemini API compliance — cannot disable without risking API errors
5. **Telemetry granularity** — current telemetry yields per-step but not per-payload breakdown

---

## Approval Required

**Ready to implement** (config/workflow changes only):
- [ ] Verify plan-scoped tool filtering active (already in code)
- [ ] Document session reset workflow for users
- [ ] Add `max_steps=8` default recommendation

**Requires code changes** (not permitted without approval):
- [ ] Reduce `limit` and `max_history_tokens` constants
- [ ] Compact tool results before DB storage
- [ ] Shorten `SYSTEM_INSTRUCTION`
- [ ] Add conversation summarization tier

---

**Status**: ANALYSIS COMPLETE — Awaiting approval for configurable optimizations; code changes require separate review.