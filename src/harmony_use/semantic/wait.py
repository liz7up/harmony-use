"""Auto-wait and retryable assertion engine for semantic locators."""

from __future__ import annotations

import time
from typing import Any, Callable, Optional

from harmony_use.errors import (
    AssertionFailedError,
    CommandExecutionError,
    HarmonyUseError,
    ObservationError,
    TransportError,
)
from harmony_use.perception.a11y import QueryTree, dump_query_tree

from .locator import LocatorSpec, ScopeEvaluation, evaluate_scope_and_match
from .results import (
    Deadline,
    DispatchState,
    ExpectResult,
    FailureCapture,
    SemanticReason,
    WaitResult,
    validate_state_and_value,
    validate_wait_args,
)

_FAST_FAIL_OBSERVATION_REASONS = frozenset(
    {
        SemanticReason.INVALID_LAYOUT.value,
        SemanticReason.SCOPE_MISMATCH.value,
        SemanticReason.TRANSPORT_ERROR.value,
    }
)


def evaluate_condition(
    state: str, value: Any, ev: ScopeEvaluation
) -> tuple[bool, Optional[str], str]:
    """Evaluate a single wait/expect state against a validated ScopeEvaluation.

    Returns ``(matched, failure_reason, phase)``.
    """
    if not ev.ok:
        return False, ev.reason or SemanticReason.SCOPE_NOT_READY.value, "observe"

    count = len(ev.matches)
    if state == "present":
        if count >= 1:
            return True, None, "done"
        return False, SemanticReason.ELEMENT_NOT_FOUND.value, "locate"

    if state == "absent":
        if count == 0:
            return True, None, "done"
        return False, SemanticReason.ASSERTION_FAILED.value, "verify"

    if state == "count":
        if count == value:
            return True, None, "done"
        return False, SemanticReason.ASSERTION_FAILED.value, "verify"

    # Single-element attribute/state assertions: enabled, disabled, checked, focused, text_equals
    if count == 0:
        return False, SemanticReason.ELEMENT_NOT_FOUND.value, "locate"
    if count > 1:
        return False, SemanticReason.AMBIGUOUS.value, "locate"

    node = ev.matches[0]
    if state == "enabled":
        if node.enabled is None:
            return False, SemanticReason.MISSING_ATTRIBUTE.value, "verify"
        return (
            (True, None, "done")
            if node.enabled is True
            else (False, SemanticReason.ASSERTION_FAILED.value, "verify")
        )
    if state == "disabled":
        if node.enabled is None:
            return False, SemanticReason.MISSING_ATTRIBUTE.value, "verify"
        return (
            (True, None, "done")
            if node.enabled is False
            else (False, SemanticReason.ASSERTION_FAILED.value, "verify")
        )
    if state == "checked":
        if node.checked is None:
            return False, SemanticReason.MISSING_ATTRIBUTE.value, "verify"
        return (
            (True, None, "done")
            if node.checked is True
            else (False, SemanticReason.ASSERTION_FAILED.value, "verify")
        )
    if state == "focused":
        if node.focused is None:
            return False, SemanticReason.MISSING_ATTRIBUTE.value, "verify"
        return (
            (True, None, "done")
            if node.focused is True
            else (False, SemanticReason.ASSERTION_FAILED.value, "verify")
        )
    if state == "text_equals":
        if node.text is None:
            return False, SemanticReason.MISSING_ATTRIBUTE.value, "verify"
        return (
            (True, None, "done")
            if node.text == value
            else (False, SemanticReason.ASSERTION_FAILED.value, "verify")
        )

    return False, SemanticReason.INVALID_ARGUMENT.value, "validate"


def observe_locator_once(
    device,
    spec: LocatorSpec,
    *,
    timeout: Optional[float] = None,
    deadline: Optional[Deadline] = None,
    retain_raw: bool = False,
) -> tuple[ScopeEvaluation, Optional[QueryTree]]:
    """Run one bounded observation round using update_refs=False."""
    def _rem(op_name: str) -> float:
        if deadline is None:
            return 30.0 if timeout is None else timeout
        rem = deadline.io_timeout()
        if rem is None:
            raise CommandExecutionError(
                "deadline expired before observation step",
                op_name,
                None,
                timed_out=True,
            )
        return rem

    displays = device.displays(timeout=_rem("displays"))
    windows = (
        device.windows(include_hidden=True, timeout=_rem("windows"))
        if spec.window_id is not None
        else None
    )
    tree = dump_query_tree(
        device.transport,
        display_id=spec.display_id,
        bundle_name=spec.bundle_name,
        window_id=spec.window_id,
        merge_windows=spec.merge_windows,
        timeout=_rem("dumpLayout"),
        deadline=deadline,
        retain_raw=retain_raw,
    )
    ev = evaluate_scope_and_match(spec, tree, displays=displays, windows=windows)
    return ev, tree


def run_wait_or_expect(
    device,
    spec: LocatorSpec,
    *,
    operation: str,
    state: str = "present",
    value: Any = None,
    timeout_s: float = 5.0,
    interval_s: float = 0.4,
    failure: Optional[FailureCapture] = None,
    _clock: Optional[Callable[[], float]] = None,
    _sleep: Optional[Callable[[float], None]] = None,
) -> WaitResult | ExpectResult:
    """Shared polling engine for wait_for and expect."""
    clock = _clock or time.monotonic
    sleep_fn = _sleep or time.sleep

    norm_state, norm_value = validate_state_and_value(state, value)
    norm_timeout, norm_interval = validate_wait_args(timeout_s, interval_s)
    if failure is not None and not isinstance(failure, FailureCapture):
        from harmony_use.errors import ValidationError

        raise ValidationError("failure must be a FailureCapture instance")

    deadline = Deadline(norm_timeout, clock=clock)
    retain_raw = bool(failure is not None and failure.save_layout)
    result_cls = ExpectResult if operation == "expect" else WaitResult
    locator_keys = spec.used_keys()

    attempts = 0
    last_reason: Optional[str] = None
    last_phase = "observe"
    last_match_count: Optional[int] = None
    last_tree: Optional[QueryTree] = None

    while True:
        io_timeout = deadline.io_timeout()
        if io_timeout is None:
            break

        attempts += 1
        try:
            ev, tree = observe_locator_once(
                device, spec, deadline=deadline, retain_raw=retain_raw
            )
            if tree is not None and tree.valid:
                last_tree = tree
        except (TransportError, HarmonyUseError) as exc:
            if (
                not deadline.single_shot
                and (deadline.expired() or getattr(exc, "timed_out", False))
                and not getattr(exc, "pre_dispatch_disconnect", False)
            ):
                last_reason = SemanticReason.TIMEOUT.value
                last_phase = "observe"
                break
            reason = (
                SemanticReason.INVALID_LAYOUT.value
                if getattr(exc, "invalid_wms", False)
                else SemanticReason.TRANSPORT_ERROR.value
            )
            res = result_cls(
                ok=False,
                operation=operation,
                reason=reason,
                phase="observe",
                dispatch=DispatchState.NOT_SENT.value,
                verified=None,
                requires_user_action=False,
                attempts=attempts,
                elapsed_ms=deadline.elapsed_ms(),
                match_count=None,
                locator_keys=locator_keys,
                state=norm_state,
                matched=False,
            )
            _maybe_capture(device, failure, res, last_tree, display_id=spec.display_id)
            raise ObservationError(res) from None

        if not ev.ok and ev.reason in _FAST_FAIL_OBSERVATION_REASONS:
            res = result_cls(
                ok=False,
                operation=operation,
                reason=ev.reason,
                phase="observe",
                dispatch=DispatchState.NOT_SENT.value,
                verified=None,
                requires_user_action=False,
                attempts=attempts,
                elapsed_ms=deadline.elapsed_ms(),
                match_count=None,
                locator_keys=locator_keys,
                state=norm_state,
                matched=False,
            )
            _maybe_capture(device, failure, res, last_tree, display_id=spec.display_id)
            raise ObservationError(res)

        last_match_count = len(ev.matches) if ev.ok else None
        matched, fail_reason, phase = evaluate_condition(norm_state, norm_value, ev)
        if matched:
            if not deadline.single_shot and deadline.expired():
                last_reason = SemanticReason.TIMEOUT.value
                last_phase = "observe"
                break
            return result_cls(
                ok=True,
                operation=operation,
                reason=None,
                phase="done",
                dispatch=DispatchState.NOT_SENT.value,
                verified=True,
                requires_user_action=False,
                attempts=attempts,
                elapsed_ms=deadline.elapsed_ms(),
                match_count=last_match_count,
                locator_keys=locator_keys,
                state=norm_state,
                matched=True,
            )

        last_reason = fail_reason
        last_phase = phase

        if deadline.single_shot or deadline.expired():
            break

        sleep_for = min(norm_interval, deadline.remaining())
        if sleep_for <= 0:
            break
        sleep_fn(sleep_for)
        if deadline.expired():
            break

    final_reason = last_reason or SemanticReason.TIMEOUT.value
    # Preserve scope_not_ready, missing_attribute, ambiguous; map generic unmet wait to timeout for wait_for
    if (
        operation == "wait_for"
        and final_reason
        in (
            SemanticReason.ELEMENT_NOT_FOUND.value,
            SemanticReason.ASSERTION_FAILED.value,
        )
    ):
        final_reason = SemanticReason.TIMEOUT.value

    res = result_cls(
        ok=False,
        operation=operation,
        reason=final_reason,
        phase=last_phase,
        dispatch=DispatchState.NOT_SENT.value,
        verified=False,
        requires_user_action=False,
        attempts=attempts,
        elapsed_ms=deadline.elapsed_ms(),
        match_count=last_match_count,
        locator_keys=locator_keys,
        state=norm_state,
        matched=False,
    )
    _maybe_capture(device, failure, res, last_tree, display_id=spec.display_id)
    if operation == "expect":
        raise AssertionFailedError(res)
    return res


def _maybe_capture(
    device,
    failure: Optional[FailureCapture],
    result: WaitResult | ExpectResult,
    last_tree: Optional[QueryTree],
    *,
    display_id: int = 0,
) -> None:
    if failure is None:
        return
    try:
        from .capture import capture_failure_artifacts

        result.failure_capture = capture_failure_artifacts(
            device, failure, result, last_tree, display_id=display_id
        )
    except Exception:
        pass
