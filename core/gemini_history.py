import json
import logging
from typing import List, Dict, Any, Tuple, Optional

logger = logging.getLogger("jerry.gemini_history")


def validate_gemini_contents(contents: List[Dict[str, Any]]) -> Tuple[bool, List[str]]:
    """
    Strictly validates that Gemini contents adheres to all Google Gemini API invariants:
    1. contents is a non-empty list of content dicts with 'role' and 'parts'.
    2. contents[0]['role'] == 'user'.
    3. contents[0] has NO functionResponse parts.
    4. Roles strictly alternate: contents[i]['role'] != contents[i+1]['role'].
    5. Every functionCall is in a 'model' turn.
    6. Every functionResponse is in a 'user' turn.
    7. A 'model' turn with functionCall must be immediately followed by a 'user' turn with functionResponse.
    8. The number of calls and responses must match 1:1 by name and ID.
    9. A 'user' turn containing functionResponse must not mix plain text parts.
    10. No part has empty text or missing required function attributes.
    """
    errors: List[str] = []
    if not contents or not isinstance(contents, list):
        return False, ["Contents is empty or not a list"]

    if contents[0].get("role") != "user":
        errors.append(f"Turn 0 must have role 'user', got '{contents[0].get('role')}'")

    for i, turn in enumerate(contents):
        role = turn.get("role")
        parts = turn.get("parts", [])

        if role not in ("user", "model"):
            errors.append(f"Turn {i}: Invalid role '{role}' (must be 'user' or 'model')")

        if not parts or not isinstance(parts, list):
            errors.append(f"Turn {i} ({role}): 'parts' is empty or not a list")
            continue

        has_fc = any("functionCall" in p for p in parts if isinstance(p, dict))
        has_fr = any("functionResponse" in p for p in parts if isinstance(p, dict))
        has_text = any("text" in p for p in parts if isinstance(p, dict))

        # Turn 0 cannot be a functionResponse
        if i == 0 and has_fr:
            errors.append("Turn 0 is role 'user' but contains orphan functionResponse without preceding model call")

        # Invariant: functionCall only in 'model', functionResponse only in 'user'
        if role == "user" and has_fc:
            errors.append(f"Turn {i}: functionCall found in 'user' turn (functionCall must be role 'model')")
        if role == "model" and has_fr:
            errors.append(f"Turn {i}: functionResponse found in 'model' turn (functionResponse must be role 'user')")

        # Invariant: Strict turn alternation
        if i > 0:
            prev_role = contents[i - 1].get("role")
            if role == prev_role:
                errors.append(f"Turn {i}: Consecutive turns with identical role '{role}' (turn {i-1} and {i})")

        # Invariant: functionResponse turn cannot mix plain text
        if role == "user" and has_fr and has_text:
            text_snippets = [p.get("text", "")[:30] for p in parts if isinstance(p, dict) and "text" in p]
            errors.append(f"Turn {i}: 'user' turn mixes functionResponse and plain conversation text {text_snippets}")

        # Invariant: functionResponse must immediately follow corresponding model functionCall
        if has_fr:
            if i == 0:
                pass  # Already reported above
            else:
                prev_turn = contents[i - 1]
                prev_parts = prev_turn.get("parts", [])
                prev_fcs = [p["functionCall"] for p in prev_parts if isinstance(p, dict) and "functionCall" in p]
                if not prev_fcs:
                    fr_names = [p["functionResponse"].get("name") for p in parts if isinstance(p, dict) and "functionResponse" in p]
                    errors.append(f"Turn {i}: functionResponse for {fr_names} has no preceding functionCall in turn {i-1}")
                else:
                    curr_frs = [p["functionResponse"] for p in parts if isinstance(p, dict) and "functionResponse" in p]
                    # Verify 1:1 count and name matching
                    fc_names = [c.get("name") for c in prev_fcs]
                    fr_names = [r.get("name") for r in curr_frs]
                    if sorted(fc_names) != sorted(fr_names):
                        errors.append(
                            f"Turn {i} functionResponses {fr_names} do not match turn {i-1} functionCalls {fc_names}"
                        )
                    # Verify call IDs if present
                    for fc in prev_fcs:
                        fc_id = fc.get("id")
                        if fc_id:
                            matching_fr = [r for r in curr_frs if r.get("id") == fc_id]
                            if not matching_fr:
                                errors.append(f"Turn {i}: Missing functionResponse matching functionCall ID '{fc_id}'")

        # Invariant: model functionCall must be answered by next user turn (unless it's the very last turn during active pending execution)
        if has_fc and i < len(contents) - 1:
            next_turn = contents[i + 1]
            if next_turn.get("role") != "user":
                errors.append(f"Turn {i}: model functionCall must be followed by user turn, got '{next_turn.get('role')}'")
            next_parts = next_turn.get("parts", [])
            next_has_fr = any("functionResponse" in p for p in next_parts if isinstance(p, dict))
            if not next_has_fr:
                errors.append(f"Turn {i}: model functionCall followed by user turn {i+1} without functionResponse (unfinished cycle)")

        # Verify individual parts
        for p_idx, p in enumerate(parts):
            if not isinstance(p, dict):
                errors.append(f"Turn {i} part {p_idx}: part is not a dict")
                continue
            if "text" in p and not str(p["text"]).strip():
                errors.append(f"Turn {i} part {p_idx}: empty text part")
            if "functionCall" in p:
                fc = p["functionCall"]
                if not isinstance(fc, dict) or not fc.get("name"):
                    errors.append(f"Turn {i} part {p_idx}: functionCall missing name")
            if "functionResponse" in p:
                fr = p["functionResponse"]
                if not isinstance(fr, dict) or not fr.get("name") or "response" not in fr:
                    errors.append(f"Turn {i} part {p_idx}: functionResponse missing name or response struct")

    return len(errors) == 0, errors


def compress_historical_tool_output(tool_res: Any) -> Dict[str, Any]:
    """
    Compresses historical tool outputs to a concise summary (target <= 50 tokens),
    retaining success/failure, verified status, and a short summary.
    Never alters SQLite storage.
    """
    if isinstance(tool_res, dict) and "output" in tool_res and isinstance(tool_res["output"], dict):
        tool_res = tool_res["output"]

    if not isinstance(tool_res, dict):
        summary_str = str(tool_res)[:150].strip()
        return {"output": {"summary": summary_str}}

    success = bool(tool_res.get("success", True))
    verified = bool(tool_res.get("verified", False))

    compressed: Dict[str, Any] = {
        "success": success,
        "verified": verified
    }

    if "evidence" in tool_res and tool_res["evidence"]:
        compressed["summary"] = str(tool_res["evidence"])[:160].strip()
    elif "error" in tool_res and tool_res["error"]:
        compressed["error"] = str(tool_res["error"])[:160].strip()
    elif "message" in tool_res and tool_res["message"]:
        compressed["summary"] = str(tool_res["message"])[:160].strip()
    elif "stdout" in tool_res and tool_res["stdout"]:
        lines = [l.strip() for l in str(tool_res["stdout"]).splitlines() if l.strip()]
        snippet = " | ".join(lines[:2])[:140]
        compressed["summary"] = snippet or "Command executed successfully."
    elif "action" in tool_res:
        compressed["summary"] = f"Action '{tool_res.get('action')}' completed."
    else:
        compressed["summary"] = "Action completed."

    return {"output": compressed}


def group_messages_into_exchanges(messages: List[Dict[str, Any]]) -> List[List[Dict[str, Any]]]:
    """
    Groups a flat list of messages into conversational exchanges.
    Each exchange begins with a 'user' message and includes all subsequent
    assistant and tool messages up until the next 'user' message.
    """
    exchanges: List[List[Dict[str, Any]]] = []
    curr: List[Dict[str, Any]] = []

    for m in messages:
        if m.get("role") == "user" and curr:
            exchanges.append(curr)
            curr = [m]
        else:
            curr.append(m)
    if curr:
        exchanges.append(curr)

    # Discard any leading orphan messages before the first user prompt
    while exchanges and exchanges[0] and exchanges[0][0].get("role") != "user":
        exchanges.pop(0)

    return exchanges


def select_clean_history_window(
    messages: List[Dict[str, Any]],
    max_messages: int = 40,
    max_history_tokens: int = 600,
    max_past_exchanges: int = 3
) -> List[Dict[str, Any]]:
    """
    Token-budgeted history selection:
    - Never slices in the middle of a function-call cycle.
    - Always starts at the beginning of a complete user task (role == 'user').
    - Retains the active task exchange in full.
    - Selects recent completed exchanges within a strict token budget (~600 tokens),
      ensuring overall payload stays under the 2,500 token target.
    - Discards distant/unrelated tasks while keeping recent context.
    """
    if not messages:
        return []

    exchanges = group_messages_into_exchanges(messages)
    if not exchanges:
        return []

    # Active exchange is always the last exchange
    active_exchange = exchanges[-1]
    past_candidates = exchanges[:-1]
    if max_past_exchanges and len(past_candidates) > max_past_exchanges:
        past_candidates = past_candidates[-max_past_exchanges:]

    selected_past: List[List[Dict[str, Any]]] = []
    accum_tokens = 0

    for ex in reversed(past_candidates):
        # Estimate exchange tokens with compression for tool messages
        ex_chars = 0
        for m in ex:
            c = m.get("content") or ""
            if m.get("role") == "tool":
                ex_chars += min(len(c), 150)
            else:
                ex_chars += len(c)
        ex_tokens = max(1, ex_chars // 3)

        if accum_tokens + ex_tokens <= max_history_tokens:
            selected_past.insert(0, ex)
            accum_tokens += ex_tokens
        else:
            break

    result: List[Dict[str, Any]] = []
    for ex in selected_past:
        result.extend(ex)
    result.extend(active_exchange)

    return result


def reconstruct_gemini_contents_from_history(
    messages: List[Dict[str, Any]],
    session_id: str = "",
    max_history_messages: int = 40,
    max_history_tokens: int = 600
) -> List[Dict[str, Any]]:
    """
    Reconstructs Gemini contents from SQLite messages adhering to Gemini turn invariants:
    - Slices at a complete conversational boundary (never starting on an orphan tool response).
    - Pairs assistant tool_calls with subsequent tool responses.
    - Groups multi-tool calls into single model turns.
    - Groups multi-tool responses into single user turns.
    - Compresses historical tool responses to concise summaries (<= 50 tokens).
    - Preserves full tool outputs for active task turns.
    - Merges consecutive user messages into a single user turn with combined text.
    - Merges consecutive model text messages into a single model turn.
    - Closes or repairs interrupted tool executions.
    """
    sanitized = select_clean_history_window(
        messages,
        max_messages=max_history_messages,
        max_history_tokens=max_history_tokens
    )
    if not sanitized:
        return []

    # Find the boundary of the active task exchange (last user message)
    user_indices = [idx for idx, m in enumerate(sanitized) if m.get("role") == "user"]
    last_user_idx = user_indices[-1] if user_indices else 0

    contents: List[Dict[str, Any]] = []
    i = 0
    n = len(sanitized)

    while i < n:
        msg = sanitized[i]
        role = msg.get("role")
        content = (msg.get("content") or "").strip()
        name = msg.get("name")
        tool_call_id = msg.get("tool_call_id")
        tool_calls = msg.get("tool_calls")
        is_historical = (i < last_user_idx)

        # 1. User Message
        if role == "user":
            if not content:
                i += 1
                continue

            # If previous turn in contents is already user:
            if contents and contents[-1]["role"] == "user":
                prev_parts = contents[-1]["parts"]
                # If this is the final message in sanitized (the active user prompt),
                # isolate it with a model acknowledgment rather than concatenating,
                # preventing task contamination from uncompleted previous turns.
                if i == n - 1:
                    contents.append({"role": "model", "parts": [{"text": "Understood."}]})
                    contents.append({"role": "user", "parts": [{"text": content}]})
                elif all("text" in p for p in prev_parts):
                    prev_text = prev_parts[0]["text"]
                    prev_parts[0]["text"] = f"{prev_text}\n\n{content}"
                else:
                    # Previous user turn was functionResponse: model reply was omitted.
                    contents.append({"role": "model", "parts": [{"text": "Understood."}]})
                    contents.append({"role": "user", "parts": [{"text": content}]})
            else:
                contents.append({"role": "user", "parts": [{"text": content}]})
            i += 1
            continue

        # 2. Assistant Message with Tool Calls
        if role == "assistant" and tool_calls:
            model_parts = []
            expected_calls = []

            for tc in tool_calls:
                fn = tc.get("function", {})
                fn_name = fn.get("name") or "tool"
                # Strip foreign namespace prefixes like 'default_api:'
                if ":" in fn_name:
                    fn_name = fn_name.split(":")[-1]
                raw_args = fn.get("arguments", {})
                args = json.loads(raw_args) if isinstance(raw_args, str) else (raw_args or {})
                cid = tc.get("id") or f"call_{len(expected_calls)}"
                call_dict = {"name": fn_name, "args": args, "id": cid}
                expected_calls.append(call_dict)
                model_parts.append({"functionCall": call_dict})

            # Append model turn
            contents.append({"role": "model", "parts": model_parts})
            i += 1

            # Next, look for matching tool messages
            user_fr_parts = []
            while i < n and sanitized[i].get("role") == "tool":
                t_msg = sanitized[i]
                t_name = t_msg.get("name") or ""
                if ":" in t_name:
                    t_name = t_name.split(":")[-1]
                t_cid = t_msg.get("tool_call_id")
                raw_t_content = t_msg.get("content") or "{}"
                try:
                    t_res = json.loads(raw_t_content)
                except Exception:
                    t_res = {"output": raw_t_content}

                # Find matching expected call by ID or Name
                matching_call = None
                if t_cid:
                    matching_call = next((c for c in expected_calls if c.get("id") == t_cid), None)
                if not matching_call and t_name:
                    matching_call = next((c for c in expected_calls if c.get("name") == t_name), None)

                resolved_name = matching_call["name"] if matching_call else (t_name or "tool")
                resolved_id = matching_call["id"] if matching_call else t_cid

                # If historical, compress output to concise summary (<= 50 tokens)
                # If active task, preserve full output
                if is_historical:
                    final_res = compress_historical_tool_output(t_res)
                else:
                    final_res = {"output": t_res}

                fr_dict = {
                    "name": resolved_name,
                    "response": final_res
                }
                if resolved_id:
                    fr_dict["id"] = resolved_id
                user_fr_parts.append({"functionResponse": fr_dict})
                i += 1

            # Check if any expected call was missed (interrupted tool execution)
            responded_names = [p["functionResponse"]["name"] for p in user_fr_parts]
            for exp_call in expected_calls:
                if exp_call["name"] not in responded_names:
                    fr_dict = {
                        "name": exp_call["name"],
                        "response": {
                            "output": {
                                "success": False,
                                "error": "Tool execution was interrupted by session exit or restart.",
                                "verified": False
                            }
                        }
                    }
                    if exp_call.get("id"):
                        fr_dict["id"] = exp_call["id"]
                    user_fr_parts.append({"functionResponse": fr_dict})

            if user_fr_parts:
                contents.append({"role": "user", "parts": user_fr_parts})
            continue

        # 3. Assistant Plain Message (Final Text)
        if role == "assistant" and not tool_calls:
            if not content:
                i += 1
                continue

            if contents and contents[-1]["role"] == "model":
                # Merge into existing model text turn
                prev_text = contents[-1]["parts"][0]["text"]
                contents[-1]["parts"][0]["text"] = f"{prev_text}\n\n{content}"
            else:
                contents.append({"role": "model", "parts": [{"text": content}]})
            i += 1
            continue

        # 4. Tool Message without preceding assistant turn (Orphan tool message)
        if role == "tool":
            logger.warning(
                f"[Gemini History] Dropping orphan tool message id={msg.get('id')} name='{name}' in session '{session_id}'"
            )
            i += 1
            continue

        i += 1

    return contents


def repair_gemini_contents(
    contents: List[Dict[str, Any]],
    session_id: str = ""
) -> Tuple[List[Dict[str, Any]], bool]:
    """
    Repairs history defects (orphan responses, consecutive same-role turns, interrupted calls)
    and verifies that the repaired contents pass validate_gemini_contents.
    """
    if not contents:
        return [], False

    repaired = list(contents)

    # 1. Drop any leading non-user or functionResponse turns
    while repaired:
        first = repaired[0]
        if first.get("role") != "user":
            repaired.pop(0)
            continue
        first_parts = first.get("parts", [])
        if any("functionResponse" in p for p in first_parts if isinstance(p, dict)):
            repaired.pop(0)
            continue
        break

    if not repaired:
        return [], False

    # 2. Merge consecutive turns with identical roles
    merged: List[Dict[str, Any]] = []
    for turn in repaired:
        if not merged:
            merged.append(turn)
            continue

        prev = merged[-1]
        if prev.get("role") == turn.get("role"):
            role = turn.get("role")
            prev_parts = prev.get("parts", [])
            curr_parts = turn.get("parts", [])

            prev_has_text = any("text" in p for p in prev_parts if isinstance(p, dict))
            curr_has_text = any("text" in p for p in curr_parts if isinstance(p, dict))
            prev_has_fr = any("functionResponse" in p for p in prev_parts if isinstance(p, dict))
            curr_has_fr = any("functionResponse" in p for p in curr_parts if isinstance(p, dict))

            if prev_has_fr and curr_has_fr:
                prev_parts.extend(curr_parts)
            elif prev_has_text and curr_has_text:
                prev_text = prev_parts[0]["text"]
                curr_text = curr_parts[0]["text"]
                prev_parts[0]["text"] = f"{prev_text}\n\n{curr_text}"
            else:
                bridge_role = "model" if role == "user" else "user"
                bridge_text = "Understood." if bridge_role == "model" else "Proceed."
                merged.append({"role": bridge_role, "parts": [{"text": bridge_text}]})
                merged.append(turn)
        else:
            merged.append(turn)

    # 3. Fix unfulfilled model function calls before next user prompt
    fixed: List[Dict[str, Any]] = []
    idx = 0
    m_len = len(merged)
    while idx < m_len:
        turn = merged[idx]
        role = turn.get("role")
        parts = turn.get("parts", [])
        has_fc = any("functionCall" in p for p in parts if isinstance(p, dict))

        if role == "model" and has_fc:
            fcs = [p["functionCall"] for p in parts if isinstance(p, dict) and "functionCall" in p]
            fixed.append(turn)

            if idx + 1 < m_len:
                next_turn = merged[idx + 1]
                next_role = next_turn.get("role")
                next_parts = next_turn.get("parts", [])
                next_has_fr = any("functionResponse" in p for p in next_parts if isinstance(p, dict))

                if next_role == "user" and next_has_fr:
                    fixed.append(next_turn)
                    idx += 2
                    continue
                else:
                    syn_responses = []
                    for c in fcs:
                        r = {
                            "name": c.get("name", "tool"),
                            "response": {
                                "output": {
                                    "success": False,
                                    "error": "Tool execution was interrupted by session exit or restart.",
                                    "verified": False
                                }
                            }
                        }
                        if c.get("id"):
                            r["id"] = c.get("id")
                        syn_responses.append({"functionResponse": r})
                    fixed.append({"role": "user", "parts": syn_responses})
                    fixed.append({"role": "model", "parts": [{"text": "The previous tool execution was interrupted."}]})
                    idx += 1
                    continue
            else:
                syn_responses = []
                for c in fcs:
                    r = {
                        "name": c.get("name", "tool"),
                        "response": {
                            "output": {
                                "success": False,
                                "error": "Tool execution was interrupted.",
                                "verified": False
                            }
                        }
                    }
                    if c.get("id"):
                        r["id"] = c.get("id")
                    syn_responses.append({"functionResponse": r})
                fixed.append({"role": "user", "parts": syn_responses})
                idx += 1
                continue

        fixed.append(turn)
        idx += 1

    is_valid, errors = validate_gemini_contents(fixed)
    if is_valid:
        return fixed, True

    logger.warning(f"[Gemini History] Repair could not resolve all errors in session '{session_id}': {errors}")
    return fixed, False


def _compact_historical_tool_calls(tool_calls: Any) -> Any:
    """Compacts stored historical tool_calls arguments so past turns stay under token budget."""
    if not isinstance(tool_calls, list):
        return tool_calls
    compacted = []
    for tc in tool_calls:
        if not isinstance(tc, dict):
            continue
        fn = tc.get("function", {}) if isinstance(tc.get("function"), dict) else {}
        fn_name = fn.get("name", "")
        raw_args = fn.get("arguments", "{}")
        if isinstance(raw_args, str) and len(raw_args) > 160:
            raw_args = raw_args[:157] + "..."
        compacted.append({
            "id": tc.get("id", "call_1"),
            "type": tc.get("type", "function"),
            "function": {"name": fn_name, "arguments": raw_args},
        })
    return compacted


def build_openai_history_messages(
    messages: List[Dict[str, Any]],
    max_history_messages: int = 40,
    max_history_tokens: int = 600,
    max_past_exchanges: int = 3,
) -> List[Dict[str, Any]]:
    """
    Constructs token-budgeted OpenAI-compatible chat history consistent with
    reconstruct_gemini_contents_from_history:
    - Slices cleanly at user-exchange boundaries (never starting on orphan tool outputs).
    - Retains up to `max_past_exchanges` past exchanges within `max_history_tokens`.
    - Compresses historical tool outputs (<= 50 tokens) and oversized arguments.
    - Preserves active task exchange intact and ensures assistant->tool call pairing.
    """
    sanitized = select_clean_history_window(
        messages,
        max_messages=max_history_messages,
        max_history_tokens=max_history_tokens,
        max_past_exchanges=max_past_exchanges,
    )
    if not sanitized:
        return []

    user_indices = [idx for idx, m in enumerate(sanitized) if m.get("role") == "user"]
    last_user_idx = user_indices[-1] if user_indices else 0

    out: List[Dict[str, Any]] = []
    i = 0
    n = len(sanitized)

    while i < n:
        msg = sanitized[i]
        role = msg.get("role")
        content = msg.get("content") or ""
        tool_calls = msg.get("tool_calls")
        is_historical = i < last_user_idx

        if role == "user":
            if not content.strip():
                i += 1
                continue
            out.append({"role": "user", "content": content})
            i += 1
            continue

        if role == "assistant" and tool_calls:
            kept_tcs = _compact_historical_tool_calls(tool_calls) if is_historical else tool_calls
            out.append({"role": "assistant", "content": "", "tool_calls": kept_tcs})
            expected_ids = [tc.get("id") for tc in kept_tcs if isinstance(tc, dict) and tc.get("id")]
            i += 1

            matched_tools = 0
            while i < n and sanitized[i].get("role") == "tool":
                t_msg = sanitized[i]
                raw_t_content = t_msg.get("content") or "{}"
                if is_historical:
                    try:
                        parsed_t = json.loads(raw_t_content)
                    except Exception:
                        parsed_t = {"output": raw_t_content}
                    t_str = json.dumps(
                        compress_historical_tool_output(parsed_t)["output"],
                        ensure_ascii=False,
                        separators=(",", ":"),
                    )
                else:
                    t_str = raw_t_content
                t_entry: Dict[str, Any] = {
                    "role": "tool",
                    "tool_call_id": t_msg.get("tool_call_id") or (expected_ids[matched_tools] if matched_tools < len(expected_ids) else f"call_{matched_tools + 1}"),
                    "content": t_str,
                }
                if t_msg.get("name"):
                    t_entry["name"] = t_msg["name"]
                out.append(t_entry)
                matched_tools += 1
                i += 1

            # Repair interrupted historical tool calls so OpenAI API invariants hold
            if matched_tools == 0 and expected_ids:
                for idx_tc, cid in enumerate(expected_ids):
                    tc_fn = kept_tcs[idx_tc].get("function", {}).get("name", "tool") if idx_tc < len(kept_tcs) else "tool"
                    out.append({
                        "role": "tool",
                        "tool_call_id": cid,
                        "name": tc_fn,
                        "content": '{"success":false,"verified":false,"error":"Interrupted"}',
                    })
            continue

        if role == "assistant":
            text = content.strip()
            if text:
                if is_historical and len(text) > 360:
                    text = text[:357] + "..."
                out.append({"role": "assistant", "content": text})
            i += 1
            continue

        # Skip orphan tool messages with no preceding assistant tool_calls
        i += 1

    return out


def shrink_openai_messages_for_retry(messages: List[Dict[str, Any]], aggressive: bool = False) -> List[Dict[str, Any]]:
    """
    Progressively reduces message payload size before retrying rate-limited requests:
    - Always keeps system prompt (`messages[0]`) and the active user turn boundary intact.
    - First drops completed historical exchanges before the current active user message.
    - When `aggressive=True`, also compresses older live tool outputs inside the active turn.
    """
    if len(messages) <= 2:
        return list(messages)

    sys_msg = messages[0]
    tail = list(messages[1:])
    user_positions = [idx for idx, m in enumerate(tail) if m.get("role") == "user"]
    if len(user_positions) > 1:
        # Drop earlier completed user exchanges first
        tail = tail[user_positions[-1]:]
    elif aggressive:
        # Keep system + active user prompt intact; compress all but the latest tool output
        tool_indices = [idx for idx, m in enumerate(tail) if m.get("role") == "tool"]
        for t_idx in tool_indices[:-1]:
            raw_c = tail[t_idx].get("content") or "{}"
            try:
                parsed = json.loads(raw_c)
            except Exception:
                parsed = {"output": raw_c}
            comp_str = json.dumps(
                compress_historical_tool_output(parsed)["output"],
                ensure_ascii=False,
                separators=(",", ":"),
            )
            tail[t_idx] = {**tail[t_idx], "content": comp_str}
        # Also trim the latest tool message slightly if still huge
        if tool_indices:
            last_idx = tool_indices[-1]
            c = str(tail[last_idx].get("content") or "")
            if len(c) > 900:
                try:
                    parsed = json.loads(c)
                    comp_str = json.dumps(
                        compress_historical_tool_output(parsed)["output"],
                        ensure_ascii=False,
                        separators=(",", ":"),
                    )
                    tail[last_idx] = {**tail[last_idx], "content": comp_str}
                except Exception:
                    tail[last_idx] = {**tail[last_idx], "content": c[:700] + "... [compacted]"}

    return [sys_msg] + tail
