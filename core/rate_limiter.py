"""
Shared provider-agnostic token-budget and rate-limit tracker for Jerry 2.0.

Tracks remaining TPM/RPM, reset windows, retry-after delays, and daily quota
signals across Stage 1 (Planner), Stage 2 (Executor), and Stage 3 (Auditor).
"""

from __future__ import annotations

import json
import re
import threading
import time
from typing import Any, Dict, Optional


def parse_duration_seconds(raw_val: Any) -> Optional[float]:
    """Parses durations such as '450ms', '12.5s', '1m5s', or numeric strings into seconds."""
    if raw_val is None or isinstance(raw_val, bool):
        return None
    if isinstance(raw_val, (int, float)):
        return max(0.0, float(raw_val))
    if not isinstance(raw_val, str):
        return None

    s = raw_val.strip().lower()
    if not s:
        return None
    try:
        return max(0.0, float(s))
    except ValueError:
        pass

    total = 0.0
    matched = False
    for num_str, unit in re.findall(r"(\d+(?:\.\d+)?)\s*(ms|h|m|s)\b", s):
        matched = True
        val = float(num_str)
        if unit == "ms":
            total += val / 1000.0
        elif unit == "s":
            total += val
        elif unit == "m":
            total += val * 60.0
        elif unit == "h":
            total += val * 3600.0
    if matched:
        return total

    # Handle glued segments like "1m23.4s" or "12s" without word boundary after digits
    total = 0.0
    matched = False
    for num_str, unit in re.findall(r"(\d+(?:\.\d+)?)(ms|h|m|s)", s):
        matched = True
        val = float(num_str)
        if unit == "ms":
            total += val / 1000.0
        elif unit == "s":
            total += val
        elif unit == "m":
            total += val * 60.0
        elif unit == "h":
            total += val * 3600.0
    return total if matched else None


def safe_headers_dict(resp: Any) -> Dict[str, str]:
    """Safely extracts lower-cased header key/value strings, ignoring Mock attributes."""
    raw_headers = getattr(resp, "headers", None)
    if raw_headers is None:
        return {}
    try:
        if not isinstance(raw_headers, dict) and not hasattr(raw_headers, "keys"):
            return {}
        items = raw_headers.items()
    except Exception:
        return {}

    out: Dict[str, str] = {}
    try:
        for k, v in items:
            if isinstance(k, str) and isinstance(v, (str, int, float)):
                out[k.strip().lower()] = str(v).strip()
    except Exception:
        return {}
    return out


def _safe_int(val: Optional[str]) -> Optional[int]:
    if val is None:
        return None
    try:
        return int(float(str(val).strip()))
    except (TypeError, ValueError):
        return None


def estimate_payload_tokens(payload: Any) -> int:
    """Estimates token footprint conservatively (~4 chars/token) from compact serialized payload."""
    if payload is None:
        return 0
    if isinstance(payload, str):
        return max(1, (len(payload) + 3) // 4)
    try:
        serialized = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    except Exception:
        serialized = str(payload)
    return max(1, (len(serialized) + 3) // 4)


def extract_rate_limit_info(resp: Any) -> Dict[str, Any]:
    """Extracts standardized rate-limit headers and 429 error-body details."""
    headers = safe_headers_dict(resp)
    retry_after_sec = parse_duration_seconds(headers.get("retry-after"))
    limit_tokens = _safe_int(headers.get("x-ratelimit-limit-tokens"))
    remaining_tokens = _safe_int(headers.get("x-ratelimit-remaining-tokens"))
    reset_tokens_sec = parse_duration_seconds(headers.get("x-ratelimit-reset-tokens"))
    limit_requests = _safe_int(headers.get("x-ratelimit-limit-requests"))
    remaining_requests = _safe_int(headers.get("x-ratelimit-remaining-requests"))
    reset_requests_raw = headers.get("x-ratelimit-reset-requests", "")
    reset_requests_sec = parse_duration_seconds(reset_requests_raw)

    err_msg = ""
    raw_text = ""
    body_delay_sec: Optional[float] = None
    body_limit_tokens: Optional[int] = None
    body_used_tokens: Optional[int] = None
    body_requested_tokens: Optional[int] = None

    status_code = getattr(resp, "status_code", 200)
    if status_code == 429:
        try:
            raw_t = getattr(resp, "text", "")
            if isinstance(raw_t, str):
                raw_text = raw_t
        except Exception:
            pass
        try:
            body = resp.json()
            if isinstance(body, dict):
                err_obj = body.get("error", {}) if isinstance(body.get("error"), dict) else {}
                msg_val = err_obj.get("message", "")
                if isinstance(msg_val, str):
                    err_msg = msg_val
                details = err_obj.get("details", [])
                if isinstance(details, list):
                    for d in details:
                        if isinstance(d, dict) and "retryDelay" in d:
                            parsed = parse_duration_seconds(d.get("retryDelay"))
                            if parsed is not None:
                                body_delay_sec = parsed
                                break
        except Exception:
            pass

        msg_source = err_msg or raw_text
        if msg_source:
            m_wait = re.search(r"try again in\s+(\d+(?:\.\d+)?\s*(?:ms|s|m|h))", msg_source, re.IGNORECASE)
            if m_wait and body_delay_sec is None:
                body_delay_sec = parse_duration_seconds(m_wait.group(1))
            m_lim = re.search(r"\blimit\s+(\d+)\b", msg_source, re.IGNORECASE)
            if m_lim:
                body_limit_tokens = int(m_lim.group(1))
            m_used = re.search(r"\bused\s+(\d+)\b", msg_source, re.IGNORECASE)
            if m_used:
                body_used_tokens = int(m_used.group(1))
            m_req = re.search(r"\brequested\s+(\d+)\b", msg_source, re.IGNORECASE)
            if m_req:
                body_requested_tokens = int(m_req.group(1))

    return {
        "limit_tokens": limit_tokens if limit_tokens is not None else body_limit_tokens,
        "remaining_tokens": remaining_tokens,
        "reset_tokens_sec": reset_tokens_sec,
        "limit_requests": limit_requests,
        "remaining_requests": remaining_requests,
        "reset_requests_raw": reset_requests_raw,
        "reset_requests_sec": reset_requests_sec,
        "retry_after_sec": retry_after_sec,
        "body_delay_sec": body_delay_sec,
        "body_used_tokens": body_used_tokens,
        "body_requested_tokens": body_requested_tokens,
        "error_message": err_msg,
        "raw_text": raw_text,
    }


def is_daily_quota_exhausted(info: Dict[str, Any]) -> bool:
    """Detects daily request/token quota limits that cannot recover via short TPM wait."""
    combined = f"{info.get('error_message', '')} {info.get('raw_text', '')}".lower()
    if any(
        kw in combined
        for kw in (
            "daily",
            "per day",
            "exceeded your current quota",
            "rpd",
            "tpd",
            "day limit",
            "quota exceeded",
            "quotavalue: 20",
        )
    ):
        return True
    rem_req = info.get("remaining_requests")
    reset_req_raw = str(info.get("reset_requests_raw") or "").lower()
    if rem_req == 0 and ("h" in reset_req_raw or "d" in reset_req_raw):
        return True
    return False


class ProviderRateLimitTracker:
    """Thread-safe shared rate-limit state across Planner, Executor, and Auditor stages."""

    def __init__(self):
        self._lock = threading.Lock()
        self._buckets: Dict[tuple, Dict[str, Any]] = {}

    @staticmethod
    def _key(provider: str, model: str) -> tuple:
        return ((provider or "").strip().lower(), (model or "").strip())

    def reset(self):
        """Clears all recorded rate-limit buckets (used for test isolation)."""
        with self._lock:
            self._buckets.clear()

    def get_bucket(self, provider: str, model: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            b = self._buckets.get(self._key(provider, model))
            return dict(b) if b is not None else None

    def record_response(self, provider: str, model: str, resp: Any) -> Dict[str, Any]:
        """Updates tracked token/request budget from HTTP 200 or 429 headers/body."""
        info = extract_rate_limit_info(resp)
        has_token_signal = any(
            info.get(k) is not None
            for k in ("limit_tokens", "remaining_tokens", "reset_tokens_sec", "retry_after_sec", "body_delay_sec")
        )
        if not has_token_signal:
            return info

        now = time.monotonic()
        key = self._key(provider, model)
        with self._lock:
            bucket = self._buckets.get(key, {})
            if info["limit_tokens"] is not None:
                bucket["limit_tokens"] = info["limit_tokens"]
            if info["remaining_tokens"] is not None:
                bucket["remaining_tokens"] = info["remaining_tokens"]
            elif info.get("body_used_tokens") is not None and bucket.get("limit_tokens") is not None:
                bucket["remaining_tokens"] = max(0, int(bucket["limit_tokens"]) - int(info["body_used_tokens"]))

            wait_hint = info.get("reset_tokens_sec") or info.get("retry_after_sec") or info.get("body_delay_sec")
            if wait_hint is not None:
                bucket["reset_at"] = now + max(0.0, float(wait_hint))
            elif "reset_at" not in bucket:
                bucket["reset_at"] = now + 5.0

            if info["limit_requests"] is not None:
                bucket["limit_requests"] = info["limit_requests"]
            if info["remaining_requests"] is not None:
                bucket["remaining_requests"] = info["remaining_requests"]
            bucket["updated_at"] = now
            self._buckets[key] = bucket
        return info

    def assess_budget(
        self,
        provider: str,
        model: str,
        estimated_tokens: int,
        completion_reserve: int = 200,
        max_auto_wait_sec: float = 60.0,
    ) -> Dict[str, Any]:
        """
        Pre-flight check against known provider/model limits.
        - Flags requests whose prompt size alone exceeds `limit_tokens` as oversized.
        - Computes wait duration when `remaining_tokens` cannot cover `estimated_tokens`
          inside an active reset window.
        """
        key = self._key(provider, model)
        now = time.monotonic()
        with self._lock:
            bucket = dict(self._buckets.get(key) or {})

        limit_tokens = bucket.get("limit_tokens")
        remaining_tokens = bucket.get("remaining_tokens")
        reset_at = float(bucket.get("reset_at") or 0.0)

        oversized = bool(limit_tokens is not None and estimated_tokens >= int(limit_tokens))
        if oversized:
            return {
                "can_send": False,
                "oversized": True,
                "wait_sec": 0.0,
                "too_long_cooldown": False,
                "limit_tokens": limit_tokens,
                "remaining_tokens": remaining_tokens,
                "estimated_tokens": estimated_tokens,
            }

        wait_sec = 0.0
        needed = estimated_tokens + completion_reserve
        if remaining_tokens is not None and reset_at > now and int(remaining_tokens) < needed:
            wait_sec = max(0.5, (reset_at - now) + 0.5)

        too_long = bool(wait_sec > max_auto_wait_sec)
        return {
            "can_send": not too_long,
            "oversized": False,
            "wait_sec": wait_sec,
            "too_long_cooldown": too_long,
            "limit_tokens": limit_tokens,
            "remaining_tokens": remaining_tokens,
            "estimated_tokens": estimated_tokens,
        }

    def analyze_429(
        self,
        provider: str,
        model: str,
        resp: Any,
        estimated_tokens: int,
        max_retry_wait_sec: float = 60.0,
    ) -> Dict[str, Any]:
        """Classifies an HTTP 429 response into daily-quota, oversized, cooldown, or retryable wait."""
        info = self.record_response(provider, model, resp)
        bucket = self.get_bucket(provider, model) or {}

        daily_quota = is_daily_quota_exhausted(info)
        limit_tokens = info.get("limit_tokens") or bucket.get("limit_tokens")
        req_tokens = info.get("body_requested_tokens") or estimated_tokens

        combined_err = f"{info.get('error_message', '')} {info.get('raw_text', '')}".lower()
        oversized = bool(
            (limit_tokens is not None and req_tokens is not None and int(req_tokens) >= int(limit_tokens))
            or ("request too large" in combined_err)
            or ("context_length_exceeded" in combined_err)
        )

        raw_wait = (
            info.get("retry_after_sec")
            or info.get("body_delay_sec")
            or info.get("reset_tokens_sec")
        )
        wait_sec = max(1.0, float(raw_wait) + 0.5) if raw_wait is not None else 2.5
        too_long = bool(wait_sec > max_retry_wait_sec)

        return {
            "daily_quota": daily_quota,
            "oversized": oversized,
            "wait_sec": wait_sec,
            "too_long_cooldown": too_long,
            "limit_tokens": limit_tokens,
            "requested_tokens": req_tokens,
            "remaining_tokens": info.get("remaining_tokens"),
            "used_tokens": info.get("body_used_tokens"),
            "retry_after_sec": info.get("retry_after_sec"),
            "body_delay_sec": info.get("body_delay_sec"),
            "error_message": info.get("error_message") or info.get("raw_text", ""),
        }


rate_limit_tracker = ProviderRateLimitTracker()
