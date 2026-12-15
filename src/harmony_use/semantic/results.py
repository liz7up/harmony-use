"""Frozen result models, stable reason codes, deadlines, and failure capture config."""

from __future__ import annotations

import math
import time
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Optional


class SemanticReason(str, Enum):
    """Stable machine-readable failure/outcome reasons across SDK, CLI, and MCP."""

    # Parameters & observation
    INVALID_ARGUMENT = "invalid_argument"
    TRANSPORT_ERROR = "transport_error"
    INVALID_LAYOUT = "invalid_layout"
    SCOPE_MISMATCH = "scope_mismatch"
    SCOPE_NOT_READY = "scope_not_ready"
    MISSING_ATTRIBUTE = "missing_attribute"
    INCONSISTENT_OBSERVATION = "inconsistent_observation"

    # Match & state
    ELEMENT_NOT_FOUND = "element_not_found"
    AMBIGUOUS = "ambiguous"
    NOT_ACTIONABLE = "not_actionable"
    OUT_OF_BOUNDS = "out_of_bounds"
    OCCLUDED = "occluded"
    TARGET_REPLACED = "target_replaced"
    TIMEOUT = "timeout"
    ASSERTION_FAILED = "assertion_failed"

    # Dispatch & safety guard
    BLOCKED_ACTION = "blocked_action"
    HUMAN_INTERVENTION = "human_intervention"
    DISPATCH_UNKNOWN = "dispatch_unknown"
    POST_GUARD_FAILED = "post_guard_failed"

    # Fill
    ALREADY_MATCHED = "already_matched"
    UNSUPPORTED_CONTROL = "unsupported_control"
    REPLACE_UNSUPPORTED = "replace_unsupported"
    FOCUS_LOST = "focus_lost"
    ECHO_MISMATCH = "echo_mismatch"
    UNVERIFIED = "unverified"

    # Clipboard
    CLIPBOARD_UNCONFIGURED = "clipboard_unconfigured"
    CLIPBOARD_DISABLED = "clipboard_disabled"
    HELPER_MISSING = "helper_missing"
    RECEIPT_MISMATCH = "receipt_mismatch"
    CLIPBOARD_CHANGED = "clipboard_changed"
    CLIPBOARD_UNKNOWN = "clipboard_unknown"
    RESTORE_PENDING = "restore_pending"

    # Scroll / list
    NO_PROGRESS = "no_progress"
    CYCLE_DETECTED = "cycle_detected"
    COVERAGE_UNKNOWN = "coverage_unknown"
    MAX_STEPS_EXHAUSTED = "max_steps_exhausted"
    CONTAINER_LOST = "container_lost"
    UNSTABLE_LAYOUT = "unstable_layout"


class DispatchState(str, Enum):
    NOT_SENT = "not_sent"
    DRY_RUN = "dry_run"
    DISPATCHED = "dispatched"
    DISPATCH_UNKNOWN = "dispatch_unknown"


VALID_WAIT_STATES = frozenset(
    {
        "present",
        "absent",
        "enabled",
        "disabled",
        "checked",
        "focused",
        "count",
        "text_equals",
    }
)


def validate_finite_number(
    value: Any, name: str, *, minimum: Optional[float] = None, maximum: Optional[float] = None, allow_zero: bool = True
) -> float:
    from harmony_use.errors import ValidationError

    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValidationError(f"{name} must be a finite number")
    num = float(value)
    if not math.isfinite(num):
        raise ValidationError(f"{name} must be finite")
    if allow_zero:
        if minimum is not None and num < minimum:
            raise ValidationError(f"{name} must be >= {minimum}")
    else:
        if minimum is not None and num <= minimum:
            raise ValidationError(f"{name} must be > {minimum}")
    if maximum is not None and num > maximum:
        raise ValidationError(f"{name} must be <= {maximum}")
    return num


def validate_wait_args(
    timeout_s: Any, interval_s: Any, *, max_timeout: float = 120.0
) -> tuple[float, float]:
    timeout = validate_finite_number(
        timeout_s, "timeout_s", minimum=0.0, maximum=max_timeout, allow_zero=True
    )
    interval = validate_finite_number(
        interval_s, "interval_s", minimum=0.0, maximum=max_timeout, allow_zero=False
    )
    return timeout, interval


def validate_state_and_value(state: Any, value: Any) -> tuple[str, Any]:
    from harmony_use.errors import ValidationError

    if not isinstance(state, str) or state not in VALID_WAIT_STATES:
        raise ValidationError(
            f"state must be one of: {', '.join(sorted(VALID_WAIT_STATES))}"
        )
    if state == "count":
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValidationError("count state requires a non-negative integer value")
        return state, value
    if state == "text_equals":
        if not isinstance(value, str):
            raise ValidationError("text_equals state requires a string value")
        return state, value
    if value is not None:
        raise ValidationError(f"state {state!r} does not accept a value")
    return state, None


@dataclass(frozen=True)
class FailureCapture:
    """Explicit opt-in configuration for local failure artifact capture."""

    directory: str
    save_layout: bool = False
    save_screenshot: bool = False
    timeout_s: float = 5.0

    def __post_init__(self) -> None:
        from harmony_use.errors import ValidationError

        if isinstance(self.directory, Path):
            object.__setattr__(self, "directory", str(self.directory))
        if not isinstance(self.directory, str) or not self.directory.strip():
            raise ValidationError("FailureCapture directory must be a non-empty path")
        if not isinstance(self.save_layout, bool):
            raise ValidationError("FailureCapture save_layout must be a boolean")
        if not isinstance(self.save_screenshot, bool):
            raise ValidationError("FailureCapture save_screenshot must be a boolean")
        validated_timeout = validate_finite_number(
            self.timeout_s, "FailureCapture.timeout_s", minimum=0.0, maximum=30.0, allow_zero=False
        )
        object.__setattr__(self, "timeout_s", validated_timeout)


class Deadline:
    """Shared monotonic deadline budget across observation, reconnect, and polling."""

    def __init__(
        self,
        timeout_s: float,
        *,
        clock: Callable[[], float] = time.monotonic,
        single_shot_cap: float = 5.0,
        max_timeout: float = 120.0,
    ):
        validated = validate_finite_number(
            timeout_s, "timeout_s", minimum=0.0, maximum=max_timeout, allow_zero=True
        )
        self._clock = clock
        self.requested_timeout_s = validated
        self.single_shot = validated == 0.0
        self.budget_s = single_shot_cap if self.single_shot else validated
        self.started_at = clock()
        self._end_at = self.started_at + self.budget_s

    def remaining(self) -> float:
        return max(0.0, self._end_at - self._clock())

    def expired(self) -> bool:
        return self.remaining() < 0.001

    def elapsed_ms(self) -> int:
        return max(0, int(round((self._clock() - self.started_at) * 1000.0)))

    def io_timeout(self) -> Optional[float]:
        rem = self.remaining()
        if rem < 0.001:
            return None
        return rem


@dataclass
class SemanticResult:
    """Common redacted result envelope for all semantic operations."""

    ok: bool
    operation: str
    reason: Optional[str]
    phase: str
    dispatch: str = DispatchState.NOT_SENT.value
    verified: Optional[bool] = None
    requires_user_action: bool = False
    attempts: Optional[int] = None
    elapsed_ms: Optional[int] = None
    match_count: Optional[int] = None
    locator_keys: list[str] = field(default_factory=list)
    failure_capture: Optional[dict[str, Any]] = None

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "ok": self.ok,
            "operation": self.operation,
            "reason": self.reason,
            "phase": self.phase,
            "dispatch": self.dispatch,
            "verified": self.verified,
            "requires_user_action": self.requires_user_action,
            "attempts": self.attempts,
            "elapsed_ms": self.elapsed_ms,
            "match_count": self.match_count,
            "locator_keys": list(self.locator_keys),
        }
        if self.failure_capture is not None:
            data["failure_capture"] = dict(self.failure_capture)
        return data


@dataclass
class FindResult(SemanticResult):
    matches: list[dict[str, Any]] = field(default_factory=list)
    total_count: int = 0
    truncated: bool = False

    def to_dict(self) -> dict[str, Any]:
        data = super().to_dict()
        data.update(
            {
                "total_count": self.total_count,
                "truncated": self.truncated,
                "matches": list(self.matches),
            }
        )
        return data


@dataclass
class WaitResult(SemanticResult):
    state: str = "present"
    matched: bool = False

    def to_dict(self) -> dict[str, Any]:
        data = super().to_dict()
        data.update({"state": self.state, "matched": self.matched})
        return data


@dataclass
class ExpectResult(WaitResult):
    pass


@dataclass
class ClickResult(SemanticResult):
    point: Optional[dict[str, Any]] = None
    post_guard_failed: bool = False
    next_action: Optional[dict[str, Any]] = None

    def to_dict(self) -> dict[str, Any]:
        data = super().to_dict()
        data.update(
            {
                "point": dict(self.point) if self.point is not None else None,
                "post_guard_failed": self.post_guard_failed,
                "next_action": dict(self.next_action) if self.next_action is not None else None,
            }
        )
        return data


@dataclass
class FillResult(SemanticResult):
    changed: Optional[bool] = None
    mode: str = "auto"
    effective_mode: Optional[str] = None
    clipboard: Optional[str] = None
    submitted: bool = False
    guidance: Optional[str] = None

    def to_dict(self) -> dict[str, Any]:
        data = super().to_dict()
        data.update(
            {
                "changed": self.changed,
                "mode": self.mode,
                "effective_mode": self.effective_mode,
                "clipboard": self.clipboard,
                "submitted": self.submitted,
                "guidance": self.guidance,
            }
        )
        return data


@dataclass
class ScrollResult(SemanticResult):
    found: bool = False
    steps: int = 0
    method: str = "auto"
    direction: str = "down"
    next_action: Optional[dict[str, Any]] = None

    def to_dict(self) -> dict[str, Any]:
        data = super().to_dict()
        data.update(
            {
                "found": self.found,
                "steps": self.steps,
                "method": self.method,
                "direction": self.direction,
                "next_action": dict(self.next_action) if self.next_action is not None else None,
            }
        )
        return data
