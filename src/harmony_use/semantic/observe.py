"""Combined same-display observation with atomic ref, scope, and mapper publishing."""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from harmony_use.errors import (
    CommandExecutionError,
    HarmonyUseError,
    ObservationError,
    TransportError,
    ValidationError,
)
from harmony_use.models import Screenshot, UITree, WindowInfo
from harmony_use.perception.a11y import dump_ui_and_query_tree

from .locator import _is_outer_shell_wrapper

from .results import (
    Deadline,
    DispatchState,
    SemanticReason,
    SemanticResult,
    validate_finite_number,
)


@dataclass
class ObserveResult(SemanticResult):
    """Combined same-display observation result."""

    observation_id: str = ""
    display_id: int = 0
    scope: dict[str, Any] = field(default_factory=dict)
    windows: list[dict[str, Any]] = field(default_factory=list)
    focused_window_ids: list[int] = field(default_factory=list)
    ambiguous_focus: bool = False
    element_count: int = 0
    total_elements: int = 0
    truncated: bool = False
    compact_text: str = ""
    ui_tree: Optional[UITree] = None
    screenshot_meta: Optional[dict[str, Any]] = None
    screenshot: Optional[Screenshot] = None
    timings_ms: dict[str, int] = field(default_factory=dict)
    consistency: dict[str, Any] = field(default_factory=dict)

    def to_dict(self, *, include_elements: bool = False) -> dict[str, Any]:
        data = super().to_dict()
        data.update(
            {
                "observation_id": self.observation_id,
                "display_id": self.display_id,
                "scope": dict(self.scope),
                "windows": list(self.windows),
                "focused_window_ids": list(self.focused_window_ids),
                "ambiguous_focus": self.ambiguous_focus,
                "element_count": self.element_count,
                "total_elements": self.total_elements,
                "truncated": self.truncated,
                "compact_text": self.compact_text,
                "screenshot": dict(self.screenshot_meta) if self.screenshot_meta is not None else None,
                "timings_ms": dict(self.timings_ms),
                "consistency": dict(self.consistency),
            }
        )
        if include_elements and self.ui_tree is not None:
            data["elements"] = [e.to_dict() for e in self.ui_tree.elements]
        return data


def _pos_int(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValidationError(f"{name} must be a positive integer")
    return value


def _non_neg_int(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValidationError(f"{name} must be a non-negative integer")
    return value


def _window_summary(w: WindowInfo) -> dict[str, Any]:
    return {
        "window_id": w.window_id,
        "name": w.name,
        "pid": w.pid,
        "display_id": w.display_id,
        "window_type": w.window_type,
        "z_order": w.z_order,
        "visible": w.visible,
        "focused": w.focused,
        "rect": w.rect.to_dict(),
    }


def device_observe(
    device,
    *,
    display_id: int = 0,
    bundle_name: Optional[str] = None,
    window_id: Optional[int] = None,
    merge_windows: Optional[bool] = None,
    max_elements: int = 150,
    include_screenshot: bool = False,
    max_width: int = 1280,
    timeout_s: float = 15.0,
    _clock: Optional[Callable[[], float]] = None,
) -> ObserveResult:
    """Capture same-display windows, UI tree, and optional screenshot consistently."""
    clock = _clock or time.monotonic

    norm_display = _non_neg_int(display_id, "display_id")
    norm_window: Optional[int] = None
    if window_id is not None:
        norm_window = _pos_int(window_id, "window_id")
    if bundle_name is not None and (
        not isinstance(bundle_name, str) or not bundle_name.strip()
    ):
        raise ValidationError("bundle_name must be a non-empty string")
    if merge_windows is not None and not isinstance(merge_windows, bool):
        raise ValidationError("merge_windows must be a boolean")
    norm_max_elements = _pos_int(max_elements, "max_elements")
    if not isinstance(include_screenshot, bool):
        raise ValidationError("include_screenshot must be a boolean")
    norm_max_width = _pos_int(max_width, "max_width")
    norm_timeout = validate_finite_number(
        timeout_s, "timeout_s", minimum=0.0, maximum=120.0, allow_zero=False
    )

    resolved_merge = (
        (not (bundle_name is not None or norm_window is not None))
        if merge_windows is None
        else merge_windows
    )
    scope_dict = {
        "bundle_name": bundle_name,
        "window_id": norm_window,
        "merge_windows": resolved_merge,
    }
    obs_id = uuid.uuid4().hex[:12]
    deadline = Deadline(norm_timeout, clock=clock)
    timings: dict[str, int] = {}

    def _fail(reason: str, phase: str, *, notes: Optional[list[str]] = None):
        res = ObserveResult(
            ok=False,
            operation="observe",
            reason=reason,
            phase=phase,
            dispatch=DispatchState.NOT_SENT.value,
            verified=False,
            requires_user_action=False,
            attempts=1,
            elapsed_ms=deadline.elapsed_ms(),
            match_count=None,
            locator_keys=[],
            observation_id=obs_id,
            display_id=norm_display,
            scope=scope_dict,
            timings_ms=timings,
            consistency={"verified": False, "notes": notes or []},
        )
        raise ObservationError(res) from None

    def _rem(op_name: str) -> float:
        rem = deadline.io_timeout()
        if rem is None:
            _fail(SemanticReason.TIMEOUT.value, "observe", notes=[f"deadline expired before {op_name}"])
        return rem

    def _handle_io_exc(exc: Exception) -> None:
        if (
            (deadline.expired() or getattr(exc, "timed_out", False))
            and not getattr(exc, "pre_dispatch_disconnect", False)
        ):
            _fail(SemanticReason.TIMEOUT.value, "observe")
        if getattr(exc, "invalid_wms", False):
            _fail(SemanticReason.INVALID_LAYOUT.value, "observe")
        _fail(SemanticReason.TRANSPORT_ERROR.value, "observe")

    try:
        t0 = clock()
        displays = device.displays(timeout=_rem("displays"))
        if not any(d.display_id == norm_display for d in displays):
            _fail(SemanticReason.SCOPE_MISMATCH.value, "observe")

        pre_all = device.windows(include_hidden=True, timeout=_rem("pre_wms"))
        timings["pre_wms_ms"] = max(0, int(round((clock() - t0) * 1000.0)))
    except ObservationError:
        raise
    except (TransportError, HarmonyUseError) as exc:
        _handle_io_exc(exc)

    pre_visible = [
        w for w in pre_all if w.display_id == norm_display and w.visible
    ]
    pre_focus = {(w.window_id, w.pid) for w in pre_visible if w.focused}
    pre_target = (
        next(
            (
                w
                for w in pre_all
                if w.display_id == norm_display and w.window_id == norm_window
            ),
            None,
        )
        if norm_window is not None
        else None
    )

    try:
        t1 = clock()
        tree, query_tree = dump_ui_and_query_tree(
            device.transport,
            display_id=norm_display,
            bundle_name=bundle_name,
            window_id=norm_window,
            merge_windows=resolved_merge,
            max_elements=norm_max_elements,
            timeout=_rem("dumpLayout"),
            deadline=deadline,
        )
        timings["ui_tree_ms"] = max(0, int(round((clock() - t1) * 1000.0)))
    except ObservationError:
        raise
    except (TransportError, HarmonyUseError) as exc:
        _handle_io_exc(exc)

    shot: Optional[Screenshot] = None
    shot_meta: Optional[dict[str, Any]] = None
    if include_screenshot:
        try:
            t2 = clock()
            shot = device.screenshot(
                display_id=norm_display,
                max_width=norm_max_width,
                update_mapper=False,
                timeout=_rem("screenshot"),
            )
            timings["screenshot_ms"] = max(0, int(round((clock() - t2) * 1000.0)))
            shot_meta = {
                "width": shot.width,
                "height": shot.height,
                "physical_width": shot.physical_width,
                "physical_height": shot.physical_height,
                "display_id": shot.display_id,
                "media_type": shot.media_type,
                "bytes": len(shot.data),
                "mapper": shot.mapper.to_dict(),
            }
        except ObservationError:
            raise
        except (TransportError, HarmonyUseError) as exc:
            _handle_io_exc(exc)

    try:
        t3 = clock()
        post_all = device.windows(include_hidden=True, timeout=_rem("post_wms"))
        timings["post_wms_ms"] = max(0, int(round((clock() - t3) * 1000.0)))
    except ObservationError:
        raise
    except (TransportError, HarmonyUseError) as exc:
        _handle_io_exc(exc)

    post_visible = [
        w for w in post_all if w.display_id == norm_display and w.visible
    ]
    post_focus = {(w.window_id, w.pid) for w in post_visible if w.focused}
    post_target = (
        next(
            (
                w
                for w in post_all
                if w.display_id == norm_display and w.window_id == norm_window
            ),
            None,
        )
        if norm_window is not None
        else None
    )

    notes: list[str] = [
        "non-atomic best-effort window+layout observation; subsequent actions re-resolve targets"
    ]
    if pre_focus != post_focus:
        _fail(
            SemanticReason.INCONSISTENT_OBSERVATION.value,
            "verify",
            notes=["same-display focused window set changed during observation"],
        )

    if norm_window is not None:
        if any(
            w.window_id == norm_window and w.display_id != norm_display
            for w in (*pre_all, *post_all)
        ):
            _fail(
                SemanticReason.SCOPE_MISMATCH.value,
                "observe",
                notes=["requested window_id belongs to a different display"],
            )
        if (pre_target is None) != (post_target is None):
            _fail(
                SemanticReason.INCONSISTENT_OBSERVATION.value,
                "verify",
                notes=["target window presence changed during observation"],
            )
        if pre_target is not None and post_target is not None:
            if (
                pre_target.visible,
                pre_target.rect.key(),
                pre_target.pid,
            ) != (
                post_target.visible,
                post_target.rect.key(),
                post_target.pid,
            ):
                _fail(
                    SemanticReason.INCONSISTENT_OBSERVATION.value,
                    "verify",
                    notes=["target window geometry or visibility changed during observation"],
                )

    if not query_tree.valid:
        _fail(
            query_tree.invalid_reason or SemanticReason.INVALID_LAYOUT.value,
            "observe",
        )
    content_nodes = [
        n for n in query_tree.nodes if not _is_outer_shell_wrapper(n)
    ]
    if query_tree.shell_only or not content_nodes:
        _fail(SemanticReason.SCOPE_NOT_READY.value, "observe")

    nodes_with_display = [
        n for n in content_nodes if n.effective_display_id is not None
    ]
    if nodes_with_display and not any(
        n.effective_display_id == norm_display for n in nodes_with_display
    ):
        _fail(SemanticReason.SCOPE_MISMATCH.value, "observe")

    if bundle_name is not None or norm_window is not None:
        on_disp = [
            n
            for n in content_nodes
            if n.effective_display_id in (None, norm_display)
        ]
        matched_scope = [
            n
            for n in on_disp
            if (norm_window is None or n.effective_window_id == norm_window)
            and (bundle_name is None or n.effective_bundle_name == bundle_name)
        ]
        ambiguous_nodes = any(
            not (
                n.parent_index is None
                and n.element_type == ""
                and not n.effective_bundle_name
                and n.effective_window_id <= 0
                and n.effective_display_id is None
            )
            and n.visible is not False
            and n.bounds.is_valid
            and (
                (norm_window is not None and n.effective_window_id <= 0)
                or (bundle_name is not None and not n.effective_bundle_name)
            )
            for n in on_disp
        )
        if ambiguous_nodes:
            _fail(
                SemanticReason.SCOPE_NOT_READY.value,
                "observe",
                notes=["layout contains visible nodes with ambiguous scope ownership"],
            )
        if not matched_scope:
            has_conflict = any(
                (
                    bundle_name is not None
                    and n.effective_bundle_name
                    and n.effective_bundle_name != bundle_name
                )
                or (
                    norm_window is not None
                    and n.effective_window_id > 0
                    and n.effective_window_id != norm_window
                )
                for n in on_disp
            )
            _fail(
                SemanticReason.SCOPE_MISMATCH.value
                if has_conflict
                else SemanticReason.SCOPE_NOT_READY.value,
                "observe",
                notes=["layout lacks evidence for requested scope"],
            )

        if any(
            (norm_window is not None and e.window_id != norm_window)
            or (bundle_name is not None and e.bundle_name != bundle_name)
            for e in tree.elements
        ):
            _fail(
                SemanticReason.SCOPE_MISMATCH.value,
                "observe",
                notes=["pruned elements exceeded requested scope"],
            )

    if norm_window is not None and post_target is None:
        notes.append("target window_id has no WMS row (possible floating window)")

    if deadline.expired():
        _fail(SemanticReason.TIMEOUT.value, "observe")

    focused_ids = sorted(w.window_id for w in post_visible if w.focused)
    total_el = (
        tree.total_elements if tree.total_elements is not None else len(tree.elements)
    )
    compact_text = tree.to_compact_text(norm_max_elements)
    timings["total_ms"] = deadline.elapsed_ms()

    res = ObserveResult(
        ok=True,
        operation="observe",
        reason=None,
        phase="done",
        dispatch=DispatchState.NOT_SENT.value,
        verified=True,
        requires_user_action=False,
        attempts=1,
        elapsed_ms=timings["total_ms"],
        match_count=len(tree.elements),
        locator_keys=[],
        observation_id=obs_id,
        display_id=norm_display,
        scope=scope_dict,
        windows=[_window_summary(w) for w in post_visible],
        focused_window_ids=focused_ids,
        ambiguous_focus=len(focused_ids) > 1,
        element_count=len(tree.elements),
        total_elements=total_el,
        truncated=tree.truncated,
        compact_text=compact_text,
        ui_tree=tree,
        screenshot_meta=shot_meta,
        screenshot=shot,
        timings_ms=timings,
        consistency={"verified": True, "notes": notes},
    )

    # Atomic commit point: publish tree, scope, and (when captured) display mapper together.
    device._last_ui_tree = tree
    device._last_ui_scope = dict(scope_dict)
    if include_screenshot and shot is not None:
        device._last_mappers[norm_display] = shot.mapper
    return res
