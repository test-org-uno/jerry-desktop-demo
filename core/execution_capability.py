"""
Internal Execution Capability Boundary for lower-level system/desktop execution helpers.

Prevents unauthorized direct invocation of mutating or privileged helpers in
core.shell and core.actions without a process-unforgeable internal capability grant
or explicit isolated test harness scope (prohibited during model-driven turns).
"""

import hmac
import hashlib
import secrets
import threading
from collections.abc import Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, FrozenSet, List, Optional, Tuple


_PROCESS_CAP_SECRET: bytes = secrets.token_bytes(32)
_CAP_LOCAL = threading.local()


@dataclass(frozen=True)
class CapabilityGrant:
    grant_id: str
    origin: str  # "dispatcher_lease" | "verifier_readonly" | "test_bypass"
    allowed_ops: FrozenSet[str]
    tool_name: str
    invocation_id: str
    hmac_tag: str


@dataclass(frozen=True)
class CapabilityCheckResult:
    authorized: bool
    reason: str
    origin: str = ""
    is_readonly_only: bool = False


def _sign_grant(
    grant_id: str,
    origin: str,
    allowed_ops: FrozenSet[str],
    tool_name: str,
    invocation_id: str,
) -> str:
    payload = "|".join([
        grant_id,
        origin,
        ",".join(sorted(allowed_ops)),
        tool_name,
        invocation_id,
    ]).encode("utf-8", errors="replace")
    return hmac.new(_PROCESS_CAP_SECRET, payload, hashlib.sha256).hexdigest()


def _verify_grant_signature(grant: Any) -> bool:
    if not isinstance(grant, CapabilityGrant):
        return False
    expected = _sign_grant(
        grant.grant_id,
        grant.origin,
        grant.allowed_ops,
        grant.tool_name,
        grant.invocation_id,
    )
    return hmac.compare_digest(grant.hmac_tag, expected)


def _get_grants_stack() -> List[CapabilityGrant]:
    stack = getattr(_CAP_LOCAL, "grants", None)
    if stack is None:
        stack = []
        _CAP_LOCAL.grants = stack
    return stack


def enter_model_turn() -> None:
    _CAP_LOCAL.model_turn_depth = getattr(_CAP_LOCAL, "model_turn_depth", 0) + 1


def exit_model_turn() -> None:
    _CAP_LOCAL.model_turn_depth = max(0, getattr(_CAP_LOCAL, "model_turn_depth", 1) - 1)


def is_in_model_turn() -> bool:
    return getattr(_CAP_LOCAL, "model_turn_depth", 0) > 0


def enter_test_bypass() -> None:
    if is_in_model_turn():
        raise RuntimeError("test_bypass_scope is prohibited during model-driven execution")
    _CAP_LOCAL.test_bypass_depth = getattr(_CAP_LOCAL, "test_bypass_depth", 0) + 1


def exit_test_bypass() -> None:
    _CAP_LOCAL.test_bypass_depth = max(0, getattr(_CAP_LOCAL, "test_bypass_depth", 1) - 1)


def is_in_test_bypass() -> bool:
    return (getattr(_CAP_LOCAL, "test_bypass_depth", 0) > 0) and (not is_in_model_turn())


def _make_grant(
    origin: str,
    allowed_ops: FrozenSet[str],
    tool_name: str = "",
    invocation_id: str = "",
) -> CapabilityGrant:
    gid = secrets.token_hex(12)
    tag = _sign_grant(gid, origin, allowed_ops, tool_name, invocation_id)
    return CapabilityGrant(
        grant_id=gid,
        origin=origin,
        allowed_ops=allowed_ops,
        tool_name=tool_name,
        invocation_id=invocation_id,
        hmac_tag=tag,
    )


@contextmanager
def dispatcher_capability_scope(
    lease: Any,
    allowed_ops: FrozenSet[str],
):
    """
    Grants narrow execution capabilities strictly backed by an already-verified,
    consumed ToolDispatcher _ExecutionLease on the current thread.
    """
    from core.tools import ToolDispatcher, _ExecutionLease
    from core.plan_scope_authorizer import AuthorizationDecision

    if type(lease) is not _ExecutionLease:
        raise PermissionError(
            "Cannot mint internal execution capability without a genuine ToolDispatcher _ExecutionLease"
        )

    active_lease = getattr(ToolDispatcher._auth_state, "active_lease", None)
    if active_lease is not lease:
        raise PermissionError(
            "Cannot mint internal execution capability: lease is not the active ToolDispatcher execution lease"
        )

    inv_id = str(getattr(lease, "invocation_id", "") or "").strip()
    tool_name = str(getattr(lease, "tool_name", "") or "").strip()
    dec = getattr(lease, "decision", None)
    if (
        not getattr(lease, "consumed", False)
        or not inv_id
        or not tool_name
        or not isinstance(dec, AuthorizationDecision)
        or not getattr(dec, "authorized", False)
        or getattr(dec, "tool_name", "") != tool_name
        or getattr(dec, "invocation_id", "") != inv_id
    ):
        raise PermissionError("Cannot mint internal execution capability without a valid consumed dispatcher lease")

    with ToolDispatcher._lease_lock:
        is_consumed_recorded = inv_id in ToolDispatcher._consumed_invocation_ids
    if not is_consumed_recorded:
        raise PermissionError(
            "Cannot mint internal execution capability: lease invocation_id was not consumed by ToolDispatcher"
        )

    if getattr(dec, "authorization_source", "") == "bypass":
        if ToolDispatcher.is_in_model_turn() or not ToolDispatcher.is_in_test_bypass_scope():
            raise PermissionError(
                "Cannot mint internal execution capability from bypass lease outside explicit test harness"
            )
    else:
        prov = getattr(dec, "provenance", None)
        if (
            getattr(dec, "authority_source", "") != "user_prompt"
            or not getattr(dec, "authority_prompt_hash", "")
            or getattr(lease, "authority_prompt_hash", "") != getattr(dec, "authority_prompt_hash", "")
            or not isinstance(prov, Mapping)
            or prov.get("decision_origin") != "plan_scope_authorizer"
            or prov.get("invocation_id") != inv_id
        ):
            raise PermissionError(
                "Cannot mint internal execution capability: lease authorization provenance check failed"
            )

    origin = "test_bypass" if getattr(dec, "authorization_source", "") == "bypass" else "dispatcher_lease"
    grant = _make_grant(
        origin=origin,
        allowed_ops=frozenset(allowed_ops),
        tool_name=tool_name,
        invocation_id=inv_id,
    )
    stack = _get_grants_stack()
    stack.append(grant)
    try:
        yield grant
    finally:
        if stack and stack[-1] is grant:
            stack.pop()
        else:
            try:
                stack.remove(grant)
            except ValueError:
                pass


@contextmanager
def readonly_verification_scope(op: str = "shell.run_powershell.readonly"):
    """
    Grants a strictly read-only capability for ActionVerifier probe helpers
    (never authorizes mutating desktop/shell actions).
    """
    if op != "shell.run_powershell.readonly":
        raise PermissionError(f"Unsupported read-only verification capability '{op}'")
    grant = _make_grant(
        origin="verifier_readonly",
        allowed_ops=frozenset({op}),
        tool_name="verifier_readonly",
        invocation_id="readonly",
    )
    stack = _get_grants_stack()
    stack.append(grant)
    try:
        yield grant
    finally:
        if stack and stack[-1] is grant:
            stack.pop()
        else:
            try:
                stack.remove(grant)
            except ValueError:
                pass


def require_capability(
    required_op: str,
    allow_readonly_op: Optional[str] = None,
) -> CapabilityCheckResult:
    """
    Verifies whether the current execution thread holds a valid unforgeable capability
    for `required_op` (or `allow_readonly_op`), or is explicitly inside an active
    isolated test_bypass_scope outside any model turn.
    """
    stack = _get_grants_stack()
    for grant in reversed(stack):
        if not _verify_grant_signature(grant):
            return CapabilityCheckResult(
                authorized=False,
                reason="Invalid or forged internal execution capability signature",
            )
        if grant.origin == "test_bypass" and (is_in_model_turn() or not is_in_test_bypass()):
            continue
        if required_op in grant.allowed_ops:
            return CapabilityCheckResult(
                authorized=True,
                reason=f"Authorized via {grant.origin}",
                origin=grant.origin,
                is_readonly_only=False,
            )
        if allow_readonly_op and allow_readonly_op in grant.allowed_ops:
            return CapabilityCheckResult(
                authorized=True,
                reason=f"Authorized read-only via {grant.origin}",
                origin=grant.origin,
                is_readonly_only=True,
            )

    if is_in_test_bypass():
        return CapabilityCheckResult(
            authorized=True,
            reason="Authorized inside isolated test_bypass_scope",
            origin="test_bypass",
            is_readonly_only=False,
        )

    return CapabilityCheckResult(
        authorized=False,
        reason=(
            f"Direct execution rejected: missing internal capability for '{required_op}'. "
            "Use ToolDispatcher.execute with valid authorization context."
        ),
    )


def snapshot_thread_context() -> Tuple[Tuple[CapabilityGrant, ...], int, int]:
    """Snapshots capability stack and scope depths for safe handoff to _InteractiveDesktopWorker."""
    valid_grants = tuple(g for g in _get_grants_stack() if _verify_grant_signature(g))
    return (
        valid_grants,
        getattr(_CAP_LOCAL, "model_turn_depth", 0),
        getattr(_CAP_LOCAL, "test_bypass_depth", 0),
    )


@contextmanager
def restore_thread_context(snapshot: Tuple[Tuple[CapabilityGrant, ...], int, int]):
    """Restores a caller thread's verified capability context onto a worker thread cleanly."""
    grants, model_d, bypass_d = snapshot
    prev_grants = list(_get_grants_stack())
    prev_model = getattr(_CAP_LOCAL, "model_turn_depth", 0)
    prev_bypass = getattr(_CAP_LOCAL, "test_bypass_depth", 0)
    _CAP_LOCAL.grants = [g for g in grants if _verify_grant_signature(g)]
    _CAP_LOCAL.model_turn_depth = int(model_d)
    _CAP_LOCAL.test_bypass_depth = 0 if int(model_d) > 0 else int(bypass_d)
    try:
        yield
    finally:
        _CAP_LOCAL.grants = prev_grants
        _CAP_LOCAL.model_turn_depth = prev_model
        _CAP_LOCAL.test_bypass_depth = prev_bypass
