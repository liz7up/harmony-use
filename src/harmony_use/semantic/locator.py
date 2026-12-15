"""Immutable lazy Locator specification and query evaluation."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Optional

from harmony_use.errors import (
    CommandExecutionError,
    HarmonyUseError,
    ObservationError,
    TransportError,
    ValidationError,
)
from harmony_use.models import DisplayInfo, WindowInfo
from harmony_use.perception.a11y import QueryNode, QueryTree, dump_query_tree

from .results import (
    ClickResult,
    Deadline,
    DispatchState,
    ExpectResult,
    FailureCapture,
    FillResult,
    FindResult,
    ScrollResult,
    SemanticReason,
    WaitResult,
)

_ALLOWED_LOCATOR_KEYS = frozenset(
    {
        "text",
        "resource_id",
        "element_type",
        "description",
        "hint",
        "clickable",
        "scrollable",
        "exact",
        "display_id",
        "bundle_name",
        "window_id",
        "merge_windows",
    }
)

_IDENTITY_KEYS = ("text", "resource_id", "element_type", "description", "hint")


def _require_nonempty_str(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValidationError(f"{name} must be a non-empty string")
    return value


def _require_opt_bool(value: Any, name: str) -> Optional[bool]:
    if value is None:
        return None
    if not isinstance(value, bool):
        raise ValidationError(f"{name} must be a boolean")
    return value


def _require_display_id(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValidationError("display_id must be a non-negative integer")
    return value


def _require_window_id(value: Any) -> Optional[int]:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValidationError("window_id must be a positive integer")
    return value


@dataclass(frozen=True)
class LocatorSpec:
    """Validated, immutable, JSON-serializable query specification."""

    text: Optional[str] = None
    resource_id: Optional[str] = None
    element_type: Optional[str] = None
    description: Optional[str] = None
    hint: Optional[str] = None
    clickable: Optional[bool] = None
    scrollable: Optional[bool] = None
    exact: bool = False
    display_id: int = 0
    bundle_name: Optional[str] = None
    window_id: Optional[int] = None
    merge_windows: bool = True

    @classmethod
    def create(
        cls,
        *,
        text: Any = None,
        resource_id: Any = None,
        element_type: Any = None,
        description: Any = None,
        hint: Any = None,
        clickable: Any = None,
        scrollable: Any = None,
        exact: Any = None,
        display_id: Any = 0,
        bundle_name: Any = None,
        window_id: Any = None,
        merge_windows: Any = None,
    ) -> "LocatorSpec":
        norm_text = _require_nonempty_str(text, "text") if text is not None else None
        norm_res = (
            _require_nonempty_str(resource_id, "resource_id")
            if resource_id is not None
            else None
        )
        norm_type = (
            _require_nonempty_str(element_type, "element_type")
            if element_type is not None
            else None
        )
        norm_desc = (
            _require_nonempty_str(description, "description")
            if description is not None
            else None
        )
        norm_hint = _require_nonempty_str(hint, "hint") if hint is not None else None

        if not any((norm_text, norm_res, norm_type, norm_desc, norm_hint)):
            raise ValidationError(
                "locator requires at least one of text, resource_id, "
                "element_type, description, or hint"
            )

        if exact is not None:
            if not isinstance(exact, bool):
                raise ValidationError("exact must be a boolean")
            if norm_text is None:
                raise ValidationError("exact cannot be specified without text")
            norm_exact = exact
        else:
            norm_exact = False

        norm_clickable = _require_opt_bool(clickable, "clickable")
        norm_scrollable = _require_opt_bool(scrollable, "scrollable")
        norm_display = _require_display_id(0 if display_id is None else display_id)
        norm_bundle = (
            _require_nonempty_str(bundle_name, "bundle_name")
            if bundle_name is not None
            else None
        )
        norm_window = _require_window_id(window_id)
        if merge_windows is None:
            norm_merge = not (norm_bundle is not None or norm_window is not None)
        else:
            if not isinstance(merge_windows, bool):
                raise ValidationError("merge_windows must be a boolean")
            norm_merge = merge_windows

        return cls(
            text=norm_text,
            resource_id=norm_res,
            element_type=norm_type,
            description=norm_desc,
            hint=norm_hint,
            clickable=norm_clickable,
            scrollable=norm_scrollable,
            exact=norm_exact,
            display_id=norm_display,
            bundle_name=norm_bundle,
            window_id=norm_window,
            merge_windows=norm_merge,
        )

    @classmethod
    def from_dict(cls, data: Any) -> "LocatorSpec":
        if not isinstance(data, dict):
            raise ValidationError("locator must be an object")
        unknown = sorted(set(data.keys()) - _ALLOWED_LOCATOR_KEYS)
        if unknown:
            raise ValidationError(f"unknown locator field(s): {', '.join(unknown)}")
        return cls.create(**data)

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for key in _IDENTITY_KEYS:
            val = getattr(self, key)
            if val is not None:
                out[key] = val
        if self.text is not None:
            out["exact"] = self.exact
        if self.clickable is not None:
            out["clickable"] = self.clickable
        if self.scrollable is not None:
            out["scrollable"] = self.scrollable
        out["display_id"] = self.display_id
        if self.bundle_name is not None:
            out["bundle_name"] = self.bundle_name
        if self.window_id is not None:
            out["window_id"] = self.window_id
        out["merge_windows"] = self.merge_windows
        return out

    def used_keys(self) -> list[str]:
        """Return whitelisted field names active in this locator (never values)."""
        keys: list[str] = []
        for key in _IDENTITY_KEYS:
            if getattr(self, key) is not None:
                keys.append(key)
        if self.text is not None:
            keys.append("exact")
        if self.clickable is not None:
            keys.append("clickable")
        if self.scrollable is not None:
            keys.append("scrollable")
        keys.append("display_id")
        if self.bundle_name is not None:
            keys.append("bundle_name")
        if self.window_id is not None:
            keys.append("window_id")
        keys.append("merge_windows")
        return keys


def node_matches_identity(spec: LocatorSpec, node: QueryNode) -> bool:
    """Check whether a single QueryNode satisfies the locator's non-scope filters."""
    if spec.text is not None:
        values = (node.display_text, node.description, node.hint)
        if spec.exact:
            if spec.text not in values:
                return False
        else:
            if not any(spec.text in v for v in values):
                return False
    if spec.element_type is not None and node.element_type != spec.element_type:
        return False
    if spec.resource_id is not None and node.resource_id != spec.resource_id:
        return False
    if spec.description is not None and node.description != spec.description:
        return False
    if spec.hint is not None and node.hint != spec.hint:
        return False
    if spec.clickable is not None and node.clickable is not spec.clickable:
        return False
    if spec.scrollable is not None and node.scrollable is not spec.scrollable:
        return False
    return True


def _is_outer_shell_wrapper(node: QueryNode) -> bool:
    return (
        node.parent_index is None
        and node.element_type == ""
        and not node.bounds.is_valid
        and node.bundle_name == ""
        and node.window_id == 0
        and node.display_id is None
    )


@dataclass
class ScopeEvaluation:
    """Result of evaluating a LocatorSpec against a QueryTree and optional DMS/WMS."""

    ok: bool
    reason: Optional[str]
    matches: list[QueryNode]
    scoped_nodes: list[QueryNode]
    has_scope_evidence: bool


def evaluate_scope_and_match(
    spec: LocatorSpec,
    query_tree: QueryTree,
    *,
    displays: Optional[list[DisplayInfo]] = None,
    windows: Optional[list[WindowInfo]] = None,
) -> ScopeEvaluation:
    """Validate query scope and return matching nodes in the current QueryTree."""
    if displays is not None:
        if not any(d.display_id == spec.display_id for d in displays):
            return ScopeEvaluation(
                ok=False,
                reason="scope_mismatch",
                matches=[],
                scoped_nodes=[],
                has_scope_evidence=False,
            )

    if windows is not None and spec.window_id is not None:
        wms_match = next((w for w in windows if w.window_id == spec.window_id), None)
        if wms_match is not None and wms_match.display_id != spec.display_id:
            return ScopeEvaluation(
                ok=False,
                reason="scope_mismatch",
                matches=[],
                scoped_nodes=[],
                has_scope_evidence=False,
            )

    if not query_tree.valid:
        return ScopeEvaluation(
            ok=False,
            reason=query_tree.invalid_reason or "invalid_layout",
            matches=[],
            scoped_nodes=[],
            has_scope_evidence=False,
        )

    if query_tree.shell_only:
        return ScopeEvaluation(
            ok=False,
            reason="scope_not_ready",
            matches=[],
            scoped_nodes=[],
            has_scope_evidence=False,
        )

    content_nodes = [
        n for n in query_tree.nodes if not _is_outer_shell_wrapper(n)
    ]
    if not content_nodes:
        return ScopeEvaluation(
            ok=False,
            reason="scope_not_ready",
            matches=[],
            scoped_nodes=[],
            has_scope_evidence=False,
        )

    # Display validation across nodes that actually carry displayId.
    nodes_with_display = [n for n in content_nodes if n.effective_display_id is not None]
    if nodes_with_display and not any(
        n.effective_display_id == spec.display_id for n in nodes_with_display
    ):
        return ScopeEvaluation(
            ok=False,
            reason="scope_mismatch",
            matches=[],
            scoped_nodes=[],
            has_scope_evidence=False,
        )

    scoped_nodes: list[QueryNode] = []
    has_scope_evidence = False
    ambiguous_ownership = False

    for node in content_nodes:
        if (
            node.effective_display_id is not None
            and node.effective_display_id != spec.display_id
        ):
            continue

        # Joint scope filtering for window_id and bundle_name.
        if (
            spec.window_id is not None
            and node.effective_window_id > 0
            and node.effective_window_id != spec.window_id
        ):
            continue
        if (
            spec.bundle_name is not None
            and node.effective_bundle_name
            and node.effective_bundle_name != spec.bundle_name
        ):
            continue

        win_ok = spec.window_id is None or node.effective_window_id == spec.window_id
        bun_ok = spec.bundle_name is None or node.effective_bundle_name == spec.bundle_name

        if win_ok and bun_ok:
            has_scope_evidence = True
            scoped_nodes.append(node)
        else:
            # Node lacks ownership evidence for requested window/bundle.
            if (
                node.visible is not False
                and node.bounds.is_valid
                and node_matches_identity(spec, node)
            ):
                ambiguous_ownership = True

    if not has_scope_evidence or ambiguous_ownership:
        return ScopeEvaluation(
            ok=False,
            reason="scope_not_ready",
            matches=[],
            scoped_nodes=[],
            has_scope_evidence=has_scope_evidence,
        )

    matches = [
        node
        for node in scoped_nodes
        if node.visible is not False
        and node.bounds.is_valid
        and node_matches_identity(spec, node)
    ]
    return ScopeEvaluation(
        ok=True,
        reason=None,
        matches=matches,
        scoped_nodes=scoped_nodes,
        has_scope_evidence=True,
    )


def summarize_query_node(node: QueryNode) -> dict[str, Any]:
    """Build a bounded summary dict for explicit find results (no v0.3 refs)."""
    return {
        "node_index": node.node_index,
        "element_type": node.element_type,
        "text": node.text,
        "description": node.description,
        "hint": node.hint,
        "resource_id": node.resource_id,
        "bounds": node.bounds.to_dict(),
        "enabled": node.enabled,
        "visible": node.visible,
        "clickable": node.clickable,
        "scrollable": node.scrollable,
        "focused": node.focused,
        "checked": node.checked,
        "bundle_name": node.effective_bundle_name,
        "window_id": node.effective_window_id,
        "display_id": node.effective_display_id,
    }


class Locator:
    """Lazy immutable semantic locator bound to a HarmonyDevice."""

    def __init__(self, device, spec: LocatorSpec):
        self._device = device
        self._spec = spec

    @property
    def device(self):
        return self._device

    @property
    def spec(self) -> LocatorSpec:
        return self._spec

    def to_dict(self) -> dict[str, Any]:
        return self._spec.to_dict()

    def _observe_once(self, *, timeout: float = 30.0, retain_raw: bool = False):
        displays = self._device.displays()
        windows = (
            self._device.windows(include_hidden=True)
            if self._spec.window_id is not None
            else None
        )
        tree = dump_query_tree(
            self._device.transport,
            display_id=self._spec.display_id,
            bundle_name=self._spec.bundle_name,
            window_id=self._spec.window_id,
            merge_windows=self._spec.merge_windows,
            timeout=timeout,
            retain_raw=retain_raw,
        )
        return evaluate_scope_and_match(
            self._spec, tree, displays=displays, windows=windows
        ), tree

    def find(
        self,
        limit: int = 20,
        *,
        timeout_s: float = 30.0,
        failure: Optional[FailureCapture] = None,
    ) -> FindResult:
        """Run a single fresh query observation without mutating caller refs."""
        if isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0:
            raise ValidationError("limit must be a positive integer")
        if failure is not None and not isinstance(failure, FailureCapture):
            raise ValidationError("failure must be a FailureCapture instance")
        deadline = Deadline(timeout_s)
        retain_raw = bool(failure is not None and failure.save_layout)
        tree = None

        def _rem(op_name: str) -> float:
            rem = deadline.io_timeout()
            if rem is None:
                raise CommandExecutionError(
                    "deadline expired before observation step",
                    op_name,
                    None,
                    timed_out=True,
                )
            return rem

        try:
            displays = self._device.displays(timeout=_rem("displays"))
            windows = (
                self._device.windows(include_hidden=True, timeout=_rem("windows"))
                if self._spec.window_id is not None
                else None
            )
            tree = dump_query_tree(
                self._device.transport,
                display_id=self._spec.display_id,
                bundle_name=self._spec.bundle_name,
                window_id=self._spec.window_id,
                merge_windows=self._spec.merge_windows,
                timeout=_rem("dumpLayout"),
                deadline=deadline,
                retain_raw=retain_raw,
            )
            ev = evaluate_scope_and_match(
                self._spec, tree, displays=displays, windows=windows
            )
        except (TransportError, HarmonyUseError) as exc:
            timed_out = (
                not deadline.single_shot
                and (deadline.expired() or getattr(exc, "timed_out", False))
                and not getattr(exc, "pre_dispatch_disconnect", False)
            )
            reason = (
                SemanticReason.TIMEOUT.value
                if timed_out
                else (
                    SemanticReason.INVALID_LAYOUT.value
                    if getattr(exc, "invalid_wms", False)
                    else SemanticReason.TRANSPORT_ERROR.value
                )
            )
            res = FindResult(
                ok=False,
                operation="find",
                reason=reason,
                phase="observe",
                dispatch=DispatchState.NOT_SENT.value,
                verified=False if timed_out else None,
                requires_user_action=False,
                attempts=1,
                elapsed_ms=deadline.elapsed_ms(),
                match_count=None,
                locator_keys=self._spec.used_keys(),
            )
            if failure is not None:
                from .wait import _maybe_capture

                _maybe_capture(self._device, failure, res, tree, display_id=self._spec.display_id)
            raise ObservationError(res) from None

        if not deadline.single_shot and deadline.expired():
            res = FindResult(
                ok=False,
                operation="find",
                reason=SemanticReason.TIMEOUT.value,
                phase="observe",
                dispatch=DispatchState.NOT_SENT.value,
                verified=False,
                requires_user_action=False,
                attempts=1,
                elapsed_ms=deadline.elapsed_ms(),
                match_count=None,
                locator_keys=self._spec.used_keys(),
            )
            if failure is not None:
                from .wait import _maybe_capture

                _maybe_capture(
                    self._device,
                    failure,
                    res,
                    tree if tree and tree.valid else None,
                    display_id=self._spec.display_id,
                )
            raise ObservationError(res)

        if not ev.ok:
            res = FindResult(
                ok=False,
                operation="find",
                reason=ev.reason or SemanticReason.SCOPE_NOT_READY.value,
                phase="observe",
                dispatch=DispatchState.NOT_SENT.value,
                verified=None,
                requires_user_action=False,
                attempts=1,
                elapsed_ms=deadline.elapsed_ms(),
                match_count=None,
                locator_keys=self._spec.used_keys(),
            )
            if failure is not None:
                from .wait import _maybe_capture

                _maybe_capture(
                    self._device,
                    failure,
                    res,
                    tree if tree and tree.valid else None,
                    display_id=self._spec.display_id,
                )
            raise ObservationError(res)

        total = len(ev.matches)
        capped = ev.matches[:limit]
        return FindResult(
            ok=True,
            operation="find",
            reason=None,
            phase="done",
            dispatch=DispatchState.NOT_SENT.value,
            verified=True,
            requires_user_action=False,
            attempts=1,
            elapsed_ms=deadline.elapsed_ms(),
            match_count=total,
            locator_keys=self._spec.used_keys(),
            matches=[summarize_query_node(n) for n in capped],
            total_count=total,
            truncated=total > len(capped),
        )

    def count(self) -> int:
        """Count matching visible/valid-bounds nodes (including disabled) in one fresh layout."""
        return self.find(limit=1).total_count

    @property
    def present(self) -> bool:
        """Return True when at least one matching node exists in a fresh layout."""
        return self.count() > 0

    def wait_for(
        self,
        state: str = "present",
        *,
        value: Any = None,
        timeout_s: float = 5.0,
        interval_s: float = 0.4,
        failure: Optional[FailureCapture] = None,
        _clock: Optional[Callable[[], float]] = None,
        _sleep: Optional[Callable[[float], None]] = None,
    ) -> WaitResult:
        """Poll fresh layouts until the condition is satisfied or timeout expires."""
        from .wait import run_wait_or_expect

        return run_wait_or_expect(
            self._device,
            self._spec,
            operation="wait_for",
            state=state,
            value=value,
            timeout_s=timeout_s,
            interval_s=interval_s,
            failure=failure,
            _clock=_clock,
            _sleep=_sleep,
        )

    def expect(
        self,
        state: str = "present",
        *,
        value: Any = None,
        timeout_s: float = 5.0,
        interval_s: float = 0.4,
        failure: Optional[FailureCapture] = None,
        _clock: Optional[Callable[[], float]] = None,
        _sleep: Optional[Callable[[float], None]] = None,
    ) -> ExpectResult:
        """Assert that the condition becomes satisfied within timeout_s, else raise AssertionFailedError."""
        from .wait import run_wait_or_expect

        return run_wait_or_expect(
            self._device,
            self._spec,
            operation="expect",
            state=state,
            value=value,
            timeout_s=timeout_s,
            interval_s=interval_s,
            failure=failure,
            _clock=_clock,
            _sleep=_sleep,
        )

    def click(
        self,
        *,
        timeout_s: float = 5.0,
        interval_s: float = 0.4,
        failure: Optional[FailureCapture] = None,
        _clock: Optional[Callable[[], float]] = None,
        _sleep: Optional[Callable[[float], None]] = None,
    ) -> ClickResult:
        """Auto-wait for unique actionable target, verify bounds/occlusion, and click once."""
        from .actions import locator_click

        return locator_click(
            self._device,
            self._spec,
            timeout_s=timeout_s,
            interval_s=interval_s,
            failure=failure,
            _clock=_clock,
            _sleep=_sleep,
        )

    def fill(
        self,
        value: str,
        *,
        mode: str = "auto",
        timeout_s: float = 10.0,
        interval_s: float = 0.4,
        failure: Optional[FailureCapture] = None,
        _clock: Optional[Callable[[], float]] = None,
        _sleep: Optional[Callable[[float], None]] = None,
    ) -> FillResult:
        """Fill a single-line plaintext input and verify whole-value echo."""
        from .actions import locator_fill

        return locator_fill(
            self._device,
            self._spec,
            value,
            mode=mode,
            timeout_s=timeout_s,
            interval_s=interval_s,
            failure=failure,
            _clock=_clock,
            _sleep=_sleep,
        )

    def scroll_into_view(
        self,
        *,
        container: "Locator",
        direction: str = "down",
        method: str = "auto",
        max_steps: int = 8,
        timeout_s: float = 45.0,
        wheel_amount: Optional[int] = None,
        swipe_ratio: Optional[float] = None,
        failure: Optional[FailureCapture] = None,
        _clock: Optional[Callable[[], float]] = None,
        _sleep: Optional[Callable[[float], None]] = None,
    ) -> ScrollResult:
        """Scroll a container until this target is centered in its safe viewport."""
        from .actions import locator_scroll_into_view

        return locator_scroll_into_view(
            self._device,
            self._spec,
            container=container,
            direction=direction,
            method=method,
            max_steps=max_steps,
            timeout_s=timeout_s,
            wheel_amount=wheel_amount,
            swipe_ratio=swipe_ratio,
            failure=failure,
            _clock=_clock,
            _sleep=_sleep,
        )
