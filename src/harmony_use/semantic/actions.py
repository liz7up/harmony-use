"""Semantic action executors for click, fill, and scroll_into_view."""

from __future__ import annotations

import inspect
import time
from functools import partial
from typing import Any, Callable, Optional

from harmony_use.actions import input as input_actions
from harmony_use.actions.keycodes import parse_key_combo
from harmony_use.clipboard import discover_clipboard, get_clipboard_info
from harmony_use.clipboard.base import (
    DEFAULT_ABILITY as DEFAULT_CLIPBOARD_ABILITY,
    DEFAULT_BUNDLE as DEFAULT_CLIPBOARD_BUNDLE,
    ClipboardError,
    HelperAbilityClipboard,
)
from harmony_use.clipboard.preserve import (
    MANUAL,
    PreservePendingError,
    check_paste_restore_preconditions,
    fill_paste_restore,
)
from harmony_use.errors import (
    ActionError,
    BlockedActionError,
    CommandExecutionError,
    HarmonyUseError,
    HumanInterventionError,
    ObservationError,
    TransportError,
    ValidationError,
)
from harmony_use.models import ClipboardInfo, DeviceType, DisplayInfo, Rect, WindowInfo
from harmony_use.perception.a11y import QueryNode, QueryTree, dump_query_tree
from harmony_use.perception.windows import occluding_window
from harmony_use.transport.base import CommandResult, is_disconnect_failure

from .locator import LocatorSpec, ScopeEvaluation, evaluate_scope_and_match
from .results import (
    ClickResult,
    Deadline,
    DispatchState,
    FailureCapture,
    FillResult,
    ScrollResult,
    SemanticReason,
    validate_finite_number,
    validate_wait_args,
)

_FAST_FAIL_OBS = frozenset(
    {
        SemanticReason.INVALID_LAYOUT.value,
        SemanticReason.SCOPE_MISMATCH.value,
        SemanticReason.TRANSPORT_ERROR.value,
    }
)


def intersect_rects(a: Rect, b: Rect) -> Optional[Rect]:
    x1 = max(a.x, b.x)
    y1 = max(a.y, b.y)
    x2 = min(a.x2, b.x2)
    y2 = min(a.y2, b.y2)
    if x2 <= x1 or y2 <= y1:
        return None
    return Rect(x1, y1, x2 - x1, y2 - y1)


def point_in_rect(x: int, y: int, rect: Rect) -> bool:
    return rect.x <= x < rect.x2 and rect.y <= y < rect.y2


def _node_visible_and_opaque(node: QueryNode) -> tuple[bool, Optional[str]]:
    if node.visible is False:
        return False, SemanticReason.NOT_ACTIONABLE.value
    if node.opacity is not None and node.opacity <= 0.0:
        return False, SemanticReason.NOT_ACTIONABLE.value
    return True, None


def _node_and_ancestors_visible_and_opaque(
    tree: QueryTree, node: QueryNode
) -> tuple[bool, Optional[str]]:
    ok_vis, vis_reason = _node_visible_and_opaque(node)
    if not ok_vis:
        return False, vis_reason
    for anc in tree.ancestors(node.node_index):
        if anc.parent_index is None and anc.element_type == "" and not anc.bounds.is_valid:
            continue
        anc_ok, anc_reason = _node_visible_and_opaque(anc)
        if not anc_ok:
            return False, anc_reason
    return True, None


def _stable_non_text_identity(node: QueryNode) -> Optional[tuple]:
    anchor = node.resource_id or node.accessibility_id or node.hashcode or node.hierarchy
    if not anchor:
        return None
    return (
        node.effective_display_id,
        node.effective_window_id,
        node.effective_bundle_name,
        node.element_type,
        anchor,
    )


def _resolve_clickable_action_node(
    tree: QueryTree, matched: QueryNode
) -> tuple[Optional[QueryNode], Optional[str], bool]:
    """Return (action_node, failure_reason, retryable)."""
    ok_vis, vis_reason = _node_and_ancestors_visible_and_opaque(tree, matched)
    if not ok_vis:
        return None, vis_reason, False
    if matched.enabled is None:
        return None, SemanticReason.MISSING_ATTRIBUTE.value, False
    if matched.enabled is False:
        return None, SemanticReason.NOT_ACTIONABLE.value, True

    if matched.clickable is True:
        return matched, None, False

    for anc in tree.ancestors(matched.node_index):
        if matched.effective_window_id > 0 and anc.effective_window_id not in (
            0,
            matched.effective_window_id,
        ):
            break
        if matched.effective_bundle_name and anc.effective_bundle_name not in (
            "",
            matched.effective_bundle_name,
        ):
            break
        anc_vis_ok, anc_vis_reason = _node_visible_and_opaque(anc)
        if not anc_vis_ok:
            return None, anc_vis_reason, False
        if anc.enabled is False:
            return None, SemanticReason.NOT_ACTIONABLE.value, True
        if anc.enabled is None and anc.clickable is True:
            return None, SemanticReason.MISSING_ATTRIBUTE.value, False
        if anc.clickable is True and anc.enabled is True:
            return anc, None, False

    return None, SemanticReason.NOT_ACTIONABLE.value, False


def _compute_clipped_hit_rect(
    tree: QueryTree,
    node: QueryNode,
    base_rect: Rect,
    displays: list[DisplayInfo],
    windows: list[WindowInfo],
    display_id: int,
) -> tuple[Optional[Rect], Optional[WindowInfo], Optional[str]]:
    if not base_rect.is_valid:
        return None, None, SemanticReason.OUT_OF_BOUNDS.value
    rect: Optional[Rect] = base_rect

    for anc in tree.ancestors(node.node_index):
        if (anc.clip is True or anc.element_type == "root") and anc.bounds.is_valid:
            rect = intersect_rects(rect, anc.bounds)
            if rect is None:
                return None, None, SemanticReason.OUT_OF_BOUNDS.value

    disp = next((d for d in displays if d.display_id == display_id), None)
    if disp is None:
        return None, None, SemanticReason.SCOPE_MISMATCH.value
    rect = intersect_rects(rect, Rect(0, 0, disp.width, disp.height))
    if rect is None:
        return None, None, SemanticReason.OUT_OF_BOUNDS.value

    wms_win: Optional[WindowInfo] = None
    if node.effective_window_id > 0:
        wms_win = next(
            (
                w
                for w in windows
                if w.display_id == display_id and w.window_id == node.effective_window_id
            ),
            None,
        )
        if wms_win is not None:
            if not wms_win.visible:
                return None, wms_win, SemanticReason.OCCLUDED.value
            rect = intersect_rects(rect, wms_win.rect)
            if rect is None:
                return None, wms_win, SemanticReason.OUT_OF_BOUNDS.value

    return rect, wms_win, None


def _check_point_accessible(
    tree: QueryTree,
    matched: QueryNode,
    action_node: QueryNode,
    displays: list[DisplayInfo],
    windows: list[WindowInfo],
    display_id: int,
) -> tuple[Optional[tuple[int, int]], Optional[str]]:
    rect, wms_win, reason = _compute_clipped_hit_rect(
        tree, matched, action_node.bounds, displays, windows, display_id
    )
    if reason is not None or rect is None:
        return None, reason
    cx, cy = matched.bounds.center
    if not point_in_rect(cx, cy, rect):
        return None, SemanticReason.OUT_OF_BOUNDS.value
    if matched.visible is None and matched.effective_window_id <= 0 and wms_win is None:
        return None, SemanticReason.MISSING_ATTRIBUTE.value
    if wms_win is not None:
        visible_windows = [w for w in windows if w.visible]
        if occluding_window(visible_windows, wms_win, cx, cy) is not None:
            return None, SemanticReason.OCCLUDED.value
    return (cx, cy), None


def _capture_on_fail(
    device,
    failure: Optional[FailureCapture],
    result,
    last_tree: Optional[QueryTree],
    *,
    display_id: int,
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


def locator_click(
    device,
    spec: LocatorSpec,
    *,
    timeout_s: float = 5.0,
    interval_s: float = 0.4,
    failure: Optional[FailureCapture] = None,
    _clock: Optional[Callable[[], float]] = None,
    _sleep: Optional[Callable[[float], None]] = None,
) -> ClickResult:
    """Wait until unique target is actionable, verify hit & occlusion, and click at most once."""
    clock = _clock or time.monotonic
    sleep_fn = _sleep or time.sleep

    norm_timeout, norm_interval = validate_wait_args(timeout_s, interval_s)
    if failure is not None and not isinstance(failure, FailureCapture):
        raise ValidationError("failure must be a FailureCapture instance")

    deadline = Deadline(norm_timeout, clock=clock)
    retain_raw = bool(failure is not None and failure.save_layout)
    locator_keys = spec.used_keys()
    last_tree: Optional[QueryTree] = None
    attempts = 0
    first_identity: Optional[tuple] = None
    last_reason: Optional[str] = None
    last_phase = "observe"
    last_match_count: Optional[int] = None

    io_timeout = deadline.io_timeout()
    if io_timeout is None:
        res = ClickResult(
            ok=False,
            operation="click",
            reason=SemanticReason.TIMEOUT.value,
            phase="observe",
            dispatch=DispatchState.NOT_SENT.value,
            verified=False,
            attempts=0,
            elapsed_ms=deadline.elapsed_ms(),
            match_count=None,
            locator_keys=locator_keys,
        )
        _capture_on_fail(device, failure, res, None, display_id=spec.display_id)
        raise ActionError(res)

    try:
        dev_info = device.info(timeout=io_timeout)
        is_mouse = dev_info.device_type == DeviceType.PC
    except (TransportError, HarmonyUseError) as exc:
        timed_out = (
            not deadline.single_shot
            and (deadline.expired() or getattr(exc, "timed_out", False))
            and not getattr(exc, "pre_dispatch_disconnect", False)
        )
        res = ClickResult(
            ok=False,
            operation="click",
            reason=(
                SemanticReason.TIMEOUT.value
                if timed_out
                else SemanticReason.TRANSPORT_ERROR.value
            ),
            phase="observe",
            dispatch=DispatchState.NOT_SENT.value,
            verified=False,
            attempts=0,
            elapsed_ms=deadline.elapsed_ms(),
            match_count=None,
            locator_keys=locator_keys,
        )
        _capture_on_fail(device, failure, res, None, display_id=spec.display_id)
        if timed_out:
            raise ActionError(res) from None
        raise ObservationError(res) from None

    hit_point: Optional[tuple[int, int]] = None
    while True:
        io_timeout = deadline.io_timeout()
        if io_timeout is None:
            break
        attempts += 1
        try:
            t_disp = deadline.io_timeout()
            if t_disp is None:
                raise CommandExecutionError("deadline expired", "displays", None, timed_out=True)
            displays = device.displays(timeout=t_disp)
            t_win = deadline.io_timeout()
            if t_win is None:
                raise CommandExecutionError("deadline expired", "windows", None, timed_out=True)
            windows = device.windows(include_hidden=True, timeout=t_win)
            t_tree = deadline.io_timeout()
            if t_tree is None:
                raise CommandExecutionError("deadline expired", "dumpLayout", None, timed_out=True)
            tree = dump_query_tree(
                device.transport,
                display_id=spec.display_id,
                bundle_name=spec.bundle_name,
                window_id=spec.window_id,
                merge_windows=spec.merge_windows,
                timeout=t_tree,
                deadline=deadline,
                retain_raw=retain_raw,
            )
            if tree.valid:
                last_tree = tree
            ev: ScopeEvaluation = evaluate_scope_and_match(
                spec, tree, displays=displays, windows=windows
            )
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
            res = ClickResult(
                ok=False,
                operation="click",
                reason=reason,
                phase="observe",
                dispatch=DispatchState.NOT_SENT.value,
                verified=False,
                attempts=attempts,
                elapsed_ms=deadline.elapsed_ms(),
                match_count=None,
                locator_keys=locator_keys,
            )
            _capture_on_fail(device, failure, res, last_tree, display_id=spec.display_id)
            raise ObservationError(res) from None

        if not ev.ok:
            if ev.reason in _FAST_FAIL_OBS:
                res = ClickResult(
                    ok=False,
                    operation="click",
                    reason=ev.reason,
                    phase="observe",
                    dispatch=DispatchState.NOT_SENT.value,
                    verified=False,
                    attempts=attempts,
                    elapsed_ms=deadline.elapsed_ms(),
                    match_count=None,
                    locator_keys=locator_keys,
                )
                _capture_on_fail(device, failure, res, last_tree, display_id=spec.display_id)
                raise ObservationError(res)
            last_reason = ev.reason or SemanticReason.SCOPE_NOT_READY.value
            last_phase = "observe"
            last_match_count = None
        else:
            last_match_count = len(ev.matches)
            if last_match_count > 1:
                res = ClickResult(
                    ok=False,
                    operation="click",
                    reason=SemanticReason.AMBIGUOUS.value,
                    phase="locate",
                    dispatch=DispatchState.NOT_SENT.value,
                    verified=False,
                    attempts=attempts,
                    elapsed_ms=deadline.elapsed_ms(),
                    match_count=last_match_count,
                    locator_keys=locator_keys,
                )
                _capture_on_fail(device, failure, res, last_tree, display_id=spec.display_id)
                raise ActionError(res)
            if last_match_count == 0:
                last_reason = SemanticReason.ELEMENT_NOT_FOUND.value
                last_phase = "locate"
            else:
                matched = ev.matches[0]
                cur_id = _stable_non_text_identity(matched)
                if first_identity is None:
                    first_identity = cur_id
                elif cur_id is not None and cur_id != first_identity:
                    res = ClickResult(
                        ok=False,
                        operation="click",
                        reason=SemanticReason.TARGET_REPLACED.value,
                        phase="precheck",
                        dispatch=DispatchState.NOT_SENT.value,
                        verified=False,
                        attempts=attempts,
                        elapsed_ms=deadline.elapsed_ms(),
                        match_count=1,
                        locator_keys=locator_keys,
                    )
                    _capture_on_fail(device, failure, res, last_tree, display_id=spec.display_id)
                    raise ActionError(res)

                action_node, act_reason, retryable = _resolve_clickable_action_node(
                    tree, matched
                )
                if action_node is None:
                    if not retryable:
                        res = ClickResult(
                            ok=False,
                            operation="click",
                            reason=act_reason or SemanticReason.NOT_ACTIONABLE.value,
                            phase="precheck",
                            dispatch=DispatchState.NOT_SENT.value,
                            verified=False,
                            attempts=attempts,
                            elapsed_ms=deadline.elapsed_ms(),
                            match_count=1,
                            locator_keys=locator_keys,
                        )
                        _capture_on_fail(device, failure, res, last_tree, display_id=spec.display_id)
                        raise ActionError(res)
                    last_reason = act_reason
                    last_phase = "precheck"
                else:
                    pt, pt_reason = _check_point_accessible(
                        tree, matched, action_node, displays, windows, spec.display_id
                    )
                    if pt is None:
                        res = ClickResult(
                            ok=False,
                            operation="click",
                            reason=pt_reason or SemanticReason.OUT_OF_BOUNDS.value,
                            phase="precheck",
                            dispatch=DispatchState.NOT_SENT.value,
                            verified=False,
                            attempts=attempts,
                            elapsed_ms=deadline.elapsed_ms(),
                            match_count=1,
                            locator_keys=locator_keys,
                        )
                        _capture_on_fail(device, failure, res, last_tree, display_id=spec.display_id)
                        raise ActionError(res)
                    if not deadline.single_shot and deadline.expired():
                        last_reason = SemanticReason.TIMEOUT.value
                        last_phase = "precheck"
                        break
                    hit_point = pt
                    break

        if deadline.single_shot or deadline.expired():
            break
        sleep_for = min(norm_interval, deadline.remaining())
        if sleep_for <= 0:
            break
        sleep_fn(sleep_for)
        if deadline.expired():
            break

    if hit_point is None:
        final_reason = last_reason or SemanticReason.TIMEOUT.value
        if final_reason == SemanticReason.ELEMENT_NOT_FOUND.value:
            final_reason = SemanticReason.TIMEOUT.value
        res = ClickResult(
            ok=False,
            operation="click",
            reason=final_reason,
            phase=last_phase,
            dispatch=DispatchState.NOT_SENT.value,
            verified=False,
            attempts=attempts,
            elapsed_ms=deadline.elapsed_ms(),
            match_count=last_match_count,
            locator_keys=locator_keys,
        )
        _capture_on_fail(device, failure, res, last_tree, display_id=spec.display_id)
        raise ActionError(res)

    cx, cy = hit_point
    point_payload = {"x": cx, "y": cy, "display_id": spec.display_id}

    try:
        device.guard.before_action(spec.display_id, deadline=deadline)
    except HumanInterventionError:
        res = ClickResult(
            ok=False,
            operation="click",
            reason=SemanticReason.HUMAN_INTERVENTION.value,
            phase="precheck",
            dispatch=DispatchState.NOT_SENT.value,
            verified=False,
            requires_user_action=True,
            attempts=attempts,
            elapsed_ms=deadline.elapsed_ms(),
            match_count=1,
            locator_keys=locator_keys,
            point=point_payload,
        )
        _capture_on_fail(device, failure, res, last_tree, display_id=spec.display_id)
        raise ActionError(res) from None
    except BlockedActionError:
        res = ClickResult(
            ok=False,
            operation="click",
            reason=SemanticReason.BLOCKED_ACTION.value,
            phase="precheck",
            dispatch=DispatchState.NOT_SENT.value,
            verified=False,
            attempts=attempts,
            elapsed_ms=deadline.elapsed_ms(),
            match_count=1,
            locator_keys=locator_keys,
            point=point_payload,
        )
        _capture_on_fail(device, failure, res, last_tree, display_id=spec.display_id)
        raise ActionError(res) from None
    except HarmonyUseError as exc:
        res = ClickResult(
            ok=False,
            operation="click",
            reason=(
                SemanticReason.TIMEOUT.value
                if getattr(exc, "timed_out", False) or deadline.expired()
                else SemanticReason.TRANSPORT_ERROR.value
            ),
            phase="precheck",
            dispatch=DispatchState.NOT_SENT.value,
            verified=False,
            attempts=attempts,
            elapsed_ms=deadline.elapsed_ms(),
            match_count=1,
            locator_keys=locator_keys,
            point=point_payload,
        )
        _capture_on_fail(device, failure, res, last_tree, display_id=spec.display_id)
        raise ActionError(res) from None

    if deadline.expired():
        res = ClickResult(
            ok=False,
            operation="click",
            reason=SemanticReason.TIMEOUT.value,
            phase="precheck",
            dispatch=DispatchState.NOT_SENT.value,
            verified=False,
            attempts=attempts,
            elapsed_ms=deadline.elapsed_ms(),
            match_count=1,
            locator_keys=locator_keys,
            point=point_payload,
        )
        _capture_on_fail(device, failure, res, last_tree, display_id=spec.display_id)
        raise ActionError(res)

    if device.guard.is_dry_run:
        return ClickResult(
            ok=True,
            operation="click",
            reason=None,
            phase="precheck",
            dispatch=DispatchState.DRY_RUN.value,
            verified=False,
            attempts=attempts,
            elapsed_ms=deadline.elapsed_ms(),
            match_count=1,
            locator_keys=locator_keys,
            point=point_payload,
            next_action={
                "action": "click" if is_mouse else "tap",
                **point_payload,
            },
        )

    try:
        if is_mouse:
            input_actions.click(device.transport, cx, cy, 0, spec.display_id)
        else:
            input_actions.tap(device.transport, cx, cy, spec.display_id)
    except CommandExecutionError as exc:
        pre_only = getattr(exc, "pre_dispatch_disconnect", False) or is_disconnect_failure(
            CommandResult(exc.returncode or 1, exc.stdout or "", exc.stderr or ""),
            pre_dispatch_only=True,
        )
        res = ClickResult(
            ok=False,
            operation="click",
            reason=(
                SemanticReason.TRANSPORT_ERROR.value
                if pre_only
                else SemanticReason.DISPATCH_UNKNOWN.value
            ),
            phase="dispatch",
            dispatch=(
                DispatchState.NOT_SENT.value
                if pre_only
                else DispatchState.DISPATCH_UNKNOWN.value
            ),
            verified=False,
            attempts=attempts,
            elapsed_ms=deadline.elapsed_ms(),
            match_count=1,
            locator_keys=locator_keys,
            point=point_payload,
        )
        _capture_on_fail(device, failure, res, last_tree, display_id=spec.display_id)
        raise ActionError(res) from None
    except HarmonyUseError:
        res = ClickResult(
            ok=False,
            operation="click",
            reason=SemanticReason.DISPATCH_UNKNOWN.value,
            phase="dispatch",
            dispatch=DispatchState.DISPATCH_UNKNOWN.value,
            verified=False,
            attempts=attempts,
            elapsed_ms=deadline.elapsed_ms(),
            match_count=1,
            locator_keys=locator_keys,
            point=point_payload,
        )
        _capture_on_fail(device, failure, res, last_tree, display_id=spec.display_id)
        raise ActionError(res) from None

    try:
        device.guard.after_action(spec.display_id, deadline=deadline)
    except Exception:
        res = ClickResult(
            ok=False,
            operation="click",
            reason=SemanticReason.POST_GUARD_FAILED.value,
            phase="post_guard",
            dispatch=DispatchState.DISPATCHED.value,
            verified=False,
            attempts=attempts,
            elapsed_ms=deadline.elapsed_ms(),
            match_count=1,
            locator_keys=locator_keys,
            point=point_payload,
            post_guard_failed=True,
        )
        _capture_on_fail(device, failure, res, last_tree, display_id=spec.display_id)
        raise ActionError(res) from None

    return ClickResult(
        ok=True,
        operation="click",
        reason=None,
        phase="done",
        dispatch=DispatchState.DISPATCHED.value,
        verified=False,
        attempts=attempts,
        elapsed_ms=deadline.elapsed_ms(),
        match_count=1,
        locator_keys=locator_keys,
        point=point_payload,
    )


_FILLABLE_TYPES = frozenset({"TextInput", "SearchField"})


def _ancestor_type_path(tree: QueryTree, node: QueryNode) -> tuple[str, ...]:
    return tuple(a.element_type for a in tree.ancestors(node.node_index))


def _build_field_anchor(
    tree: QueryTree, node: QueryNode, scoped_nodes: list[QueryNode]
) -> Optional[callable]:
    """Build a text-independent matcher that uniquely identifies this field across layouts."""
    disp = node.effective_display_id
    win = node.effective_window_id
    bun = node.effective_bundle_name
    etype = node.element_type

    if node.resource_id:
        rid = node.resource_id
        def match(t: QueryTree) -> Optional[QueryNode]:
            hits = [
                n for n in t.nodes
                if n.effective_display_id == disp
                and n.effective_window_id == win
                and n.effective_bundle_name == bun
                and n.element_type == etype
                and n.resource_id == rid
            ]
            return hits[0] if len(hits) == 1 else None
        return match if match(tree) is node else None

    if node.accessibility_id:
        aid = node.accessibility_id
        def match(t: QueryTree) -> Optional[QueryNode]:
            hits = [
                n for n in t.nodes
                if n.effective_display_id == disp
                and n.effective_window_id == win
                and n.effective_bundle_name == bun
                and n.element_type == etype
                and n.accessibility_id == aid
            ]
            return hits[0] if len(hits) == 1 else None
        return match if match(tree) is node else None

    if node.hashcode:
        hc = node.hashcode
        def match(t: QueryTree) -> Optional[QueryNode]:
            hits = [
                n for n in t.nodes
                if n.effective_display_id == disp
                and n.effective_window_id == win
                and n.effective_bundle_name == bun
                and n.element_type == etype
                and n.hashcode == hc
            ]
            return hits[0] if len(hits) == 1 else None
        return match if match(tree) is node else None

    if node.hierarchy:
        hier = node.hierarchy
        def match(t: QueryTree) -> Optional[QueryNode]:
            hits = [
                n for n in t.nodes
                if n.effective_display_id == disp
                and n.effective_window_id == win
                and n.effective_bundle_name == bun
                and n.element_type == etype
                and n.hierarchy == hier
            ]
            return hits[0] if len(hits) == 1 else None
        return match if match(tree) is node else None

    # Fallback: unique (element_type, ancestor_type_path) in the same window/bundle
    path = _ancestor_type_path(tree, node)
    same_path = [
        n for n in scoped_nodes
        if n.element_type == etype
        and n.effective_display_id == disp
        and n.effective_window_id == win
        and n.effective_bundle_name == bun
        and _ancestor_type_path(tree, n) == path
    ]
    if len(same_path) != 1:
        return None

    def match(t: QueryTree) -> Optional[QueryNode]:
        hits = [
            n for n in t.nodes
            if n.effective_display_id == disp
            and n.effective_window_id == win
            and n.effective_bundle_name == bun
            and n.element_type == etype
            and _ancestor_type_path(t, n) == path
        ]
        return hits[0] if len(hits) == 1 else None

    return match


def _check_fillable_control(
    tree: QueryTree,
    node: QueryNode,
    displays: list[DisplayInfo],
    windows: list[WindowInfo],
    display_id: int,
) -> tuple[Optional[tuple[int, int]], Optional[str], bool]:
    """Return (hit_point, failure_reason, retryable)."""
    if node.element_type not in _FILLABLE_TYPES:
        return None, SemanticReason.UNSUPPORTED_CONTROL.value, False
    if (
        node.password is True
        or node.read_only is True
        or node.editable is False
        or node.multiline is True
    ):
        return None, SemanticReason.UNSUPPORTED_CONTROL.value, False
    if "text" not in node.present_attrs or node.text is None:
        return None, SemanticReason.MISSING_ATTRIBUTE.value, False

    ok_vis, vis_reason = _node_and_ancestors_visible_and_opaque(tree, node)
    if not ok_vis:
        return None, vis_reason, False
    if node.enabled is None:
        return None, SemanticReason.MISSING_ATTRIBUTE.value, False
    if node.enabled is False:
        return None, SemanticReason.NOT_ACTIONABLE.value, True

    pt, pt_reason = _check_point_accessible(
        tree, node, node, displays, windows, display_id
    )
    if pt is None:
        return None, pt_reason, False
    return pt, None, False


def _prepare_clipboard_write(backend, value, deadline, clock, sleep_fn):
    """Bind an SDK writer before clearing. Never probe compatibility by writing twice."""
    writer = getattr(backend, "set_text", None)
    if not callable(writer):
        raise ClipboardError("invalid clipboard writer", reason="invalid_argument")
    kwargs = {}
    try:
        signature = inspect.signature(writer)
    except (TypeError, ValueError):
        # Opaque native callables still have the one-argument ClipboardBackend API.
        return partial(writer, value)
    if isinstance(backend, HelperAbilityClipboard):
        # A subclass may override only the original set_text(text) protocol.
        options = {"deadline": deadline, "_clock": clock, "_sleep": sleep_fn}
        kwargs = {k: v for k, v in options.items() if k in signature.parameters}
    try:
        signature.bind(value, **kwargs)
    except TypeError:
        raise ClipboardError("incompatible clipboard writer", reason="invalid_argument") from None
    return partial(writer, value, **kwargs)


def locator_fill(
    device,
    spec: LocatorSpec,
    value: str,
    *,
    mode: str = "auto",
    timeout_s: float = 10.0,
    interval_s: float = 0.4,
    failure: Optional[FailureCapture] = None,
    _clock: Optional[Callable[[], float]] = None,
    _sleep: Optional[Callable[[float], None]] = None,
) -> FillResult:
    """Fill a single-line plaintext input and verify whole-value echo on the same field."""
    clock = _clock or time.monotonic
    sleep_fn = _sleep or time.sleep

    if not isinstance(value, str):
        raise ValidationError("fill value must be a string")
    if "\n" in value or "\r" in value:
        raise ValidationError("fill does not support multiline values (CR/LF)")
    if mode not in {"auto", "uitest", "paste", "paste_restore"}:
        raise ValidationError("mode must be auto, uitest, paste, or paste_restore")
    norm_timeout, norm_interval = validate_wait_args(timeout_s, interval_s)
    if failure is not None and not isinstance(failure, FailureCapture):
        raise ValidationError("failure must be a FailureCapture instance")

    deadline = Deadline(norm_timeout, clock=clock)
    retain_raw = bool(failure is not None and failure.save_layout)
    locator_keys = spec.used_keys()
    last_tree: Optional[QueryTree] = None
    attempts = 0
    clipboard_state = "unchanged"
    dispatch_state = DispatchState.NOT_SENT.value
    last_reason: Optional[str] = None
    last_phase = "observe"
    last_match_count: Optional[int] = None

    def _fail(
        reason: str,
        phase: str,
        *,
        dispatch: Optional[str] = None,
        verified: Optional[bool] = False,
        changed: Optional[bool] = None,
        requires_user_action: bool = False,
        eff_mode: Optional[str] = None,
        guidance: Optional[str] = None,
        obs_error: bool = False,
    ):
        res = FillResult(
            ok=False,
            operation="fill",
            reason=reason,
            phase=phase,
            dispatch=dispatch_state if dispatch is None else dispatch,
            verified=verified,
            requires_user_action=requires_user_action,
            attempts=attempts,
            elapsed_ms=deadline.elapsed_ms(),
            match_count=last_match_count,
            locator_keys=locator_keys,
            changed=changed,
            mode=mode,
            effective_mode=eff_mode,
            clipboard=clipboard_state,
            submitted=False,
            guidance=guidance,
        )
        _capture_on_fail(device, failure, res, last_tree, display_id=spec.display_id)
        raise (ObservationError(res) if obs_error else ActionError(res)) from None

    io_timeout = deadline.io_timeout()
    if io_timeout is None:
        _fail(SemanticReason.TIMEOUT.value, "observe")

    try:
        dev_info = device.info(timeout=io_timeout)
        is_mouse = dev_info.device_type == DeviceType.PC
    except (TransportError, HarmonyUseError) as exc:
        if (
            not deadline.single_shot
            and (deadline.expired() or getattr(exc, "timed_out", False))
            and not getattr(exc, "pre_dispatch_disconnect", False)
        ):
            _fail(SemanticReason.TIMEOUT.value, "observe")
        _fail(SemanticReason.TRANSPORT_ERROR.value, "observe", obs_error=True)

    target_node: Optional[QueryNode] = None
    hit_point: Optional[tuple[int, int]] = None
    anchor_fn = None
    last_displays: list[DisplayInfo] = []
    last_windows: list[WindowInfo] = []

    while True:
        io_timeout = deadline.io_timeout()
        if io_timeout is None:
            break
        attempts += 1
        try:
            t_disp = deadline.io_timeout()
            if t_disp is None:
                raise CommandExecutionError("deadline expired", "displays", None, timed_out=True)
            displays = device.displays(timeout=t_disp)
            t_win = deadline.io_timeout()
            if t_win is None:
                raise CommandExecutionError("deadline expired", "windows", None, timed_out=True)
            windows = device.windows(include_hidden=True, timeout=t_win)
            t_tree = deadline.io_timeout()
            if t_tree is None:
                raise CommandExecutionError("deadline expired", "dumpLayout", None, timed_out=True)
            tree = dump_query_tree(
                device.transport,
                display_id=spec.display_id,
                bundle_name=spec.bundle_name,
                window_id=spec.window_id,
                merge_windows=spec.merge_windows,
                timeout=t_tree,
                deadline=deadline,
                retain_raw=retain_raw,
            )
            if tree.valid:
                last_tree = tree
            ev = evaluate_scope_and_match(spec, tree, displays=displays, windows=windows)
        except (TransportError, HarmonyUseError) as exc:
            if (
                not deadline.single_shot
                and (deadline.expired() or getattr(exc, "timed_out", False))
                and not getattr(exc, "pre_dispatch_disconnect", False)
            ):
                last_reason = SemanticReason.TIMEOUT.value
                last_phase = "observe"
                break
            if getattr(exc, "invalid_wms", False):
                _fail(SemanticReason.INVALID_LAYOUT.value, "observe", obs_error=True)
            _fail(SemanticReason.TRANSPORT_ERROR.value, "observe", obs_error=True)

        if not ev.ok:
            if ev.reason in _FAST_FAIL_OBS:
                _fail(ev.reason, "observe", obs_error=True)
            last_reason = ev.reason or SemanticReason.SCOPE_NOT_READY.value
            last_phase = "observe"
            last_match_count = None
        else:
            last_match_count = len(ev.matches)
            if last_match_count > 1:
                _fail(SemanticReason.AMBIGUOUS.value, "locate")
            if last_match_count == 0:
                last_reason = SemanticReason.ELEMENT_NOT_FOUND.value
                last_phase = "locate"
            else:
                cand = ev.matches[0]
                pt, ctrl_reason, retryable = _check_fillable_control(
                    tree, cand, displays, windows, spec.display_id
                )
                if pt is None:
                    if not retryable:
                        _fail(ctrl_reason or SemanticReason.UNSUPPORTED_CONTROL.value, "precheck")
                    last_reason = ctrl_reason
                    last_phase = "precheck"
                else:
                    anchor_fn = _build_field_anchor(tree, cand, ev.scoped_nodes)
                    if anchor_fn is None:
                        _fail(SemanticReason.UNSUPPORTED_CONTROL.value, "precheck")
                    if not deadline.single_shot and deadline.expired():
                        last_reason = SemanticReason.TIMEOUT.value
                        last_phase = "precheck"
                        break
                    target_node = cand
                    hit_point = pt
                    last_displays = displays
                    last_windows = windows
                    break

        if deadline.single_shot or deadline.expired():
            break
        sleep_for = min(norm_interval, deadline.remaining())
        if sleep_for <= 0:
            break
        sleep_fn(sleep_for)
        if deadline.expired():
            break

    if target_node is None or hit_point is None or anchor_fn is None:
        final_reason = last_reason or SemanticReason.TIMEOUT.value
        if final_reason == SemanticReason.ELEMENT_NOT_FOUND.value:
            final_reason = SemanticReason.TIMEOUT.value
        _fail(final_reason, last_phase)

    effective_mode = (
        ("paste" if (device.clipboard is not None and bool(value)) else "uitest")
        if mode == "auto"
        else mode
    )

    if target_node.text == value:
        return FillResult(
            ok=True,
            operation="fill",
            reason=SemanticReason.ALREADY_MATCHED.value,
            phase="precheck",
            dispatch=DispatchState.NOT_SENT.value,
            verified=True,
            requires_user_action=False,
            attempts=attempts,
            elapsed_ms=deadline.elapsed_ms(),
            match_count=1,
            locator_keys=locator_keys,
            changed=False,
            mode=mode,
            effective_mode=effective_mode,
            clipboard="unchanged",
            submitted=False,
        )

    if effective_mode in {"paste", "paste_restore"} and device.clipboard is None and getattr(
        device, "_clipboard_disabled", False
    ):
        _fail(SemanticReason.CLIPBOARD_DISABLED.value, "precheck", eff_mode=effective_mode)

    if device.guard.is_dry_run:
        return FillResult(
            ok=True,
            operation="fill",
            reason=None,
            phase="precheck",
            dispatch=DispatchState.DRY_RUN.value,
            verified=False,
            requires_user_action=False,
            attempts=attempts,
            elapsed_ms=deadline.elapsed_ms(),
            match_count=1,
            locator_keys=locator_keys,
            changed=False,
            mode=mode,
            effective_mode=effective_mode,
            clipboard="unchanged",
            submitted=False,
        )

    # Lock initial target window, PID, and bundle before any key/clipboard mutation.
    locked_window_id = target_node.effective_window_id
    locked_bundle_name = target_node.effective_bundle_name
    locked_wms_row = next(
        (
            w
            for w in last_windows
            if w.display_id == spec.display_id
            and locked_window_id > 0
            and w.window_id == locked_window_id
        ),
        None,
    )
    locked_pid = locked_wms_row.pid if locked_wms_row is not None else None

    # Precheck all required keys and mode/helper/clipboard preconditions BEFORE clearing.
    need_clear = target_node.text != ""
    if need_clear:
        try:
            device.guard.check_keys(parse_key_combo(["ctrl", "a"]))
            device.guard.check_keys(parse_key_combo(["backspace"]))
        except BlockedActionError:
            _fail(SemanticReason.BLOCKED_ACTION.value, "precheck", eff_mode=effective_mode)

    paste_keys = (
        ["ctrl", "shift", "v"]
        if (locked_bundle_name or spec.bundle_name) == "com.huawei.hmos.hishell"
        else ["ctrl", "v"]
    )
    if effective_mode in {"paste", "paste_restore"} and value != "":
        try:
            device.guard.check_keys(parse_key_combo(paste_keys))
        except BlockedActionError:
            _fail(SemanticReason.BLOCKED_ACTION.value, "precheck", eff_mode=effective_mode)

    write_clipboard = None
    if effective_mode == "paste" and value != "":
        if device.clipboard is not None:
            paste_backend = device.clipboard
        else:
            rem_disc = deadline.io_timeout()
            if rem_disc is None:
                _fail(SemanticReason.TIMEOUT.value, "precheck", eff_mode=effective_mode)
            try:
                paste_backend = discover_clipboard(device.transport, timeout=rem_disc)
            except ClipboardError as exc:
                if (
                    not deadline.single_shot
                    and (deadline.expired() or exc.reason == SemanticReason.TIMEOUT.value)
                ):
                    _fail(SemanticReason.TIMEOUT.value, "precheck", eff_mode=effective_mode)
                _fail(exc.reason, "precheck", eff_mode=effective_mode)
            except (TransportError, HarmonyUseError) as exc:
                if (
                    not deadline.single_shot
                    and (deadline.expired() or getattr(exc, "timed_out", False))
                    and not getattr(exc, "pre_dispatch_disconnect", False)
                ):
                    _fail(SemanticReason.TIMEOUT.value, "precheck", eff_mode=effective_mode)
                _fail(SemanticReason.HELPER_MISSING.value, "precheck", eff_mode=effective_mode)
        if not deadline.single_shot and deadline.expired():
            _fail(SemanticReason.TIMEOUT.value, "precheck", eff_mode=effective_mode)
        rem_pre_clip = deadline.io_timeout()
        if rem_pre_clip is None:
            _fail(SemanticReason.TIMEOUT.value, "precheck", eff_mode=effective_mode)
        try:
            pre_clip_meta = get_clipboard_info(device.transport, timeout=min(2.0, rem_pre_clip))
        except ClipboardError as exc:
            _fail(exc.reason, "precheck", eff_mode=effective_mode)
        except Exception as exc:
            if (
                not deadline.single_shot
                and (deadline.expired() or getattr(exc, "timed_out", False))
                and not getattr(exc, "pre_dispatch_disconnect", False)
            ):
                _fail(SemanticReason.TIMEOUT.value, "precheck", eff_mode=effective_mode)
            _fail(SemanticReason.CLIPBOARD_UNKNOWN.value, "precheck", eff_mode=effective_mode)
        if (
            isinstance(paste_backend, HelperAbilityClipboard)
            and (
                paste_backend.bundle_name != DEFAULT_CLIPBOARD_BUNDLE
                or paste_backend.ability_name != DEFAULT_CLIPBOARD_ABILITY
            )
            and not pre_clip_meta.timestamp
        ):
            _fail(SemanticReason.CLIPBOARD_UNKNOWN.value, "precheck", eff_mode=effective_mode)

        try:
            write_clipboard = _prepare_clipboard_write(
                paste_backend, value, deadline, clock, sleep_fn
            )
        except ClipboardError as exc:
            _fail(exc.reason, "precheck", eff_mode=effective_mode)

    if effective_mode == "paste_restore" and value != "":
        rem_pre = deadline.io_timeout()
        if rem_pre is None:
            _fail(SemanticReason.TIMEOUT.value, "precheck", eff_mode=effective_mode)
        try:
            check_paste_restore_preconditions(
                device, display_id=spec.display_id, timeout=rem_pre, deadline=deadline
            )
        except ClipboardError as exc:
            if (
                not deadline.single_shot
                and (deadline.expired() or exc.reason == SemanticReason.TIMEOUT.value)
            ):
                _fail(SemanticReason.TIMEOUT.value, "precheck", eff_mode=effective_mode)
            _fail(exc.reason, "precheck", eff_mode=effective_mode)
        except ValidationError:
            _fail(SemanticReason.INVALID_ARGUMENT.value, "precheck", eff_mode=effective_mode)
        except (TransportError, HarmonyUseError) as exc:
            if (
                not deadline.single_shot
                and (deadline.expired() or getattr(exc, "timed_out", False))
                and not getattr(exc, "pre_dispatch_disconnect", False)
            ):
                _fail(SemanticReason.TIMEOUT.value, "precheck", eff_mode=effective_mode)
            _fail(SemanticReason.TRANSPORT_ERROR.value, "precheck", eff_mode=effective_mode, obs_error=True)

    if not deadline.single_shot and deadline.expired():
        _fail(SemanticReason.TIMEOUT.value, "precheck", eff_mode=effective_mode)

    def _is_locked_window_focused(windows: list[WindowInfo], node: QueryNode) -> bool:
        expected_wid = locked_window_id if locked_window_id > 0 else node.effective_window_id
        if expected_wid <= 0:
            return False
        focused_wins = [
            w
            for w in windows
            if w.display_id == spec.display_id and w.visible and w.focused
        ]
        if len(focused_wins) != 1:
            return False
        fw = focused_wins[0]
        if fw.window_id != expected_wid:
            return False
        if locked_pid is not None and fw.pid != locked_pid:
            return False
        return True

    def _verify_live_wms_focus(node: QueryNode, phase: str) -> None:
        rem_f = deadline.io_timeout()
        if rem_f is None:
            _fail(SemanticReason.TIMEOUT.value, phase, eff_mode=effective_mode)
        try:
            wins = device.windows(include_hidden=True, timeout=rem_f)
        except (TransportError, HarmonyUseError) as exc:
            if (
                not deadline.single_shot
                and (deadline.expired() or getattr(exc, "timed_out", False))
                and not getattr(exc, "pre_dispatch_disconnect", False)
            ):
                _fail(SemanticReason.TIMEOUT.value, phase, eff_mode=effective_mode)
            if getattr(exc, "invalid_wms", False):
                _fail(
                    SemanticReason.INVALID_LAYOUT.value,
                    phase,
                    eff_mode=effective_mode,
                    obs_error=(dispatch_state == DispatchState.NOT_SENT.value),
                )
            _fail(
                SemanticReason.TRANSPORT_ERROR.value,
                phase,
                eff_mode=effective_mode,
                obs_error=(dispatch_state == DispatchState.NOT_SENT.value),
            )
        if not _is_locked_window_focused(wins, node):
            _fail(SemanticReason.FOCUS_LOST.value, phase, eff_mode=effective_mode)
        if deadline.expired():
            _fail(SemanticReason.TIMEOUT.value, phase, eff_mode=effective_mode)

    def _read_anchored_field(
        expected_text: Optional[str] = None,
        *,
        phase: str = "focus",
        check_editable: bool = False,
        require_wms_focus: bool = False,
    ) -> tuple[QueryNode, list[DisplayInfo], list[WindowInfo]]:
        nonlocal last_tree
        try:
            t_disp = deadline.io_timeout()
            if t_disp is None:
                raise CommandExecutionError("deadline expired", "displays", None, timed_out=True)
            disps = device.displays(timeout=t_disp)
            t_win = deadline.io_timeout()
            if t_win is None:
                raise CommandExecutionError("deadline expired", "windows", None, timed_out=True)
            wins = device.windows(include_hidden=True, timeout=t_win)
            t_tree = deadline.io_timeout()
            if t_tree is None:
                raise CommandExecutionError("deadline expired", "dumpLayout", None, timed_out=True)
            t = dump_query_tree(
                device.transport,
                display_id=spec.display_id,
                bundle_name=spec.bundle_name,
                window_id=spec.window_id,
                merge_windows=spec.merge_windows,
                timeout=t_tree,
                deadline=deadline,
                retain_raw=retain_raw,
            )
        except (TransportError, HarmonyUseError) as exc:
            if (
                not deadline.single_shot
                and (deadline.expired() or getattr(exc, "timed_out", False))
                and not getattr(exc, "pre_dispatch_disconnect", False)
            ):
                _fail(SemanticReason.TIMEOUT.value, phase, eff_mode=effective_mode)
            if getattr(exc, "invalid_wms", False):
                _fail(
                    SemanticReason.INVALID_LAYOUT.value,
                    phase,
                    eff_mode=effective_mode,
                    obs_error=(dispatch_state == DispatchState.NOT_SENT.value),
                )
            _fail(
                SemanticReason.TRANSPORT_ERROR.value,
                phase,
                eff_mode=effective_mode,
                obs_error=(dispatch_state == DispatchState.NOT_SENT.value),
            )

        if t.valid:
            last_tree = t
        node = anchor_fn(t)
        if node is None:
            _fail(SemanticReason.TARGET_REPLACED.value, phase, eff_mode=effective_mode)
        if locked_window_id > 0 and node.effective_window_id != locked_window_id:
            _fail(SemanticReason.TARGET_REPLACED.value, phase, eff_mode=effective_mode)
        if locked_pid is not None and locked_window_id > 0:
            cur_wms = next(
                (
                    w
                    for w in wins
                    if w.display_id == spec.display_id and w.window_id == locked_window_id
                ),
                None,
            )
            if cur_wms is None or cur_wms.pid != locked_pid:
                _fail(SemanticReason.TARGET_REPLACED.value, phase, eff_mode=effective_mode)
        if locked_bundle_name and node.effective_bundle_name != locked_bundle_name:
            _fail(SemanticReason.TARGET_REPLACED.value, phase, eff_mode=effective_mode)
        if expected_text is not None and node.text != expected_text:
            _fail(SemanticReason.TARGET_REPLACED.value, phase, eff_mode=effective_mode)
        if check_editable:
            pt_chk, ctrl_reason, _retry = _check_fillable_control(
                t, node, disps, wins, spec.display_id
            )
            if pt_chk is None:
                _fail(
                    ctrl_reason or SemanticReason.UNSUPPORTED_CONTROL.value,
                    phase,
                    eff_mode=effective_mode,
                )
        if require_wms_focus and not _is_locked_window_focused(wins, node):
            _fail(SemanticReason.FOCUS_LOST.value, phase, eff_mode=effective_mode)
        return node, disps, wins

    def _guard(phase: str, *, after: bool = False) -> None:
        # A failed read of the input clock says nothing about key delivery.
        # Keep the dispatch state established by the actual input command.
        query = device.guard.after_action if after else device.guard.before_action
        try:
            query(spec.display_id, deadline=deadline)
        except HumanInterventionError:
            _fail(
                SemanticReason.HUMAN_INTERVENTION.value,
                phase,
                requires_user_action=True,
                eff_mode=effective_mode,
            )
        except BlockedActionError:
            _fail(SemanticReason.BLOCKED_ACTION.value, phase, eff_mode=effective_mode)
        except (HarmonyUseError, OSError, RuntimeError) as exc:
            if getattr(exc, "timed_out", False) or deadline.expired():
                _fail(SemanticReason.TIMEOUT.value, phase, eff_mode=effective_mode)
            if after:
                _fail(SemanticReason.POST_GUARD_FAILED.value, "post_guard", eff_mode=effective_mode)
            _fail(SemanticReason.TRANSPORT_ERROR.value, phase, eff_mode=effective_mode)
        if deadline.expired():
            _fail(SemanticReason.TIMEOUT.value, phase, eff_mode=effective_mode)

    def _before_keys(expected_text: str, phase: str) -> None:
        _guard(phase)
        # An enabled guard performs a blocking device read. The same window
        # can still own focus while a different field now receives input.
        if device.guard.config.hitl_guard:
            fresh, _, _ = _read_anchored_field(
                expected_text, phase=phase, check_editable=True, require_wms_focus=True
            )
            if fresh.focused is not True:
                _fail(SemanticReason.FOCUS_LOST.value, phase, eff_mode=effective_mode)

    def _ensure_focused(
        node: QueryNode,
        displays: list[DisplayInfo],
        windows: list[WindowInfo],
        *,
        expected_text: Optional[str] = None,
        phase: str = "focus",
    ) -> tuple[QueryNode, list[DisplayInfo], list[WindowInfo]]:
        nonlocal dispatch_state
        if locked_window_id <= 0 and node.effective_window_id <= 0:
            _fail(SemanticReason.FOCUS_LOST.value, phase, eff_mode=effective_mode)
        if node.focused is True and _is_locked_window_focused(windows, node):
            return node, displays, windows
        if not deadline.single_shot and deadline.expired():
            _fail(SemanticReason.TIMEOUT.value, phase, eff_mode=effective_mode)
        _guard(phase)
        cx, cy = node.bounds.center
        try:
            if is_mouse:
                input_actions.click(device.transport, cx, cy, 0, spec.display_id)
            else:
                input_actions.tap(device.transport, cx, cy, spec.display_id)
            dispatch_state = DispatchState.DISPATCHED.value
        except CommandExecutionError as exc:
            pre_only = getattr(exc, "pre_dispatch_disconnect", False) or is_disconnect_failure(
                CommandResult(exc.returncode or 1, exc.stdout or "", exc.stderr or ""),
                pre_dispatch_only=True,
            )
            _fail(
                SemanticReason.TRANSPORT_ERROR.value if pre_only else SemanticReason.DISPATCH_UNKNOWN.value,
                phase,
                dispatch=(
                    dispatch_state
                    if pre_only and dispatch_state == DispatchState.DISPATCHED.value
                    else (DispatchState.NOT_SENT.value if pre_only else DispatchState.DISPATCH_UNKNOWN.value)
                ),
                eff_mode=effective_mode,
            )
        except Exception:
            _fail(
                SemanticReason.POST_GUARD_FAILED.value,
                phase,
                dispatch=DispatchState.DISPATCHED.value,
                eff_mode=effective_mode,
            )

        _guard(phase, after=True)
        re_node, re_disps, re_wins = _read_anchored_field(
            expected_text=expected_text,
            phase=phase,
            check_editable=True,
            require_wms_focus=True,
        )
        if re_node.focused is not True:
            _fail(SemanticReason.FOCUS_LOST.value, phase, eff_mode=effective_mode)
        return re_node, re_disps, re_wins

    def _poll_anchored_value(expected_val: str, phase: str, budget_s: float = 3.0) -> bool:
        end_at = min(clock() + budget_s, deadline._end_at)
        while True:
            node, _d, _w = _read_anchored_field(phase=phase)
            if not deadline.single_shot and deadline.expired():
                _fail(
                    SemanticReason.TIMEOUT.value,
                    phase,
                    dispatch=DispatchState.DISPATCHED.value,
                    verified=False,
                    eff_mode=effective_mode,
                )
            if node.text == expected_val:
                return True
            if clock() >= end_at:
                return False
            sleep_for = min(0.2, max(0.0, end_at - clock()))
            if sleep_for > 0:
                sleep_fn(sleep_for)

    current_node = target_node
    cur_displays = last_displays
    cur_windows = last_windows

    # Clear non-empty field once if needed
    if current_node.text != "":
        current_node, cur_displays, cur_windows = _ensure_focused(
            current_node,
            cur_displays,
            cur_windows,
            expected_text=current_node.text,
            phase="clear",
        )
        if not deadline.single_shot and deadline.expired():
            _fail(SemanticReason.TIMEOUT.value, "clear", eff_mode=effective_mode)
        try:
            _before_keys(current_node.text, "clear")
            _verify_live_wms_focus(current_node, "clear")
            input_actions.press_keys(device.transport, ["ctrl", "a"], spec.display_id)
            dispatch_state = DispatchState.DISPATCHED.value
            if not deadline.single_shot and deadline.expired():
                _fail(SemanticReason.TIMEOUT.value, "clear", eff_mode=effective_mode)
            _verify_live_wms_focus(current_node, "clear")
            input_actions.press_keys(device.transport, ["backspace"], spec.display_id)
            _guard("clear", after=True)
        except (ActionError, ObservationError):
            raise
        except HumanInterventionError:
            _fail(
                SemanticReason.HUMAN_INTERVENTION.value,
                "clear",
                requires_user_action=True,
                eff_mode=effective_mode,
            )
        except BlockedActionError:
            _fail(SemanticReason.BLOCKED_ACTION.value, "clear", eff_mode=effective_mode)
        except CommandExecutionError as exc:
            pre_only = getattr(exc, "pre_dispatch_disconnect", False) or is_disconnect_failure(
                CommandResult(exc.returncode or 1, exc.stdout or "", exc.stderr or ""),
                pre_dispatch_only=True,
            )
            _fail(
                SemanticReason.TRANSPORT_ERROR.value if pre_only else SemanticReason.DISPATCH_UNKNOWN.value,
                "clear",
                dispatch=(
                    dispatch_state
                    if pre_only and dispatch_state == DispatchState.DISPATCHED.value
                    else (DispatchState.NOT_SENT.value if pre_only else DispatchState.DISPATCH_UNKNOWN.value)
                ),
                eff_mode=effective_mode,
            )
        except Exception:
            _fail(
                SemanticReason.POST_GUARD_FAILED.value,
                "clear",
                dispatch=DispatchState.DISPATCHED.value,
                eff_mode=effective_mode,
            )

        if not _poll_anchored_value("", "clear"):
            _fail(
                SemanticReason.ECHO_MISMATCH.value,
                "clear",
                dispatch=DispatchState.DISPATCHED.value,
                verified=False,
                eff_mode=effective_mode,
            )
        if value == "":
            return FillResult(
                ok=True,
                operation="fill",
                reason=None,
                phase="done",
                dispatch=DispatchState.DISPATCHED.value,
                verified=True,
                requires_user_action=False,
                attempts=attempts,
                elapsed_ms=deadline.elapsed_ms(),
                match_count=1,
                locator_keys=locator_keys,
                changed=True,
                mode=mode,
                effective_mode=effective_mode,
                clipboard="unchanged",
                submitted=False,
            )
        current_node, cur_displays, cur_windows = _read_anchored_field(
            expected_text="", phase="clear", check_editable=True
        )

    expected_before = current_node.text

    if effective_mode == "uitest":
        current_node, cur_displays, cur_windows = _ensure_focused(
            current_node,
            cur_displays,
            cur_windows,
            expected_text=expected_before,
            phase="focus",
        )
        pre_clip = None
        rem_clip = deadline.io_timeout()
        if rem_clip is None:
            _fail(SemanticReason.TIMEOUT.value, "precheck", eff_mode=effective_mode)
        try:
            pre_clip = get_clipboard_info(device.transport, timeout=min(2.0, rem_clip))
        except Exception:
            pre_clip = None

        if not deadline.single_shot and deadline.expired():
            _fail(SemanticReason.TIMEOUT.value, "precheck", eff_mode=effective_mode)

        try:
            _before_keys(expected_before, "dispatch")
            _verify_live_wms_focus(current_node, "dispatch")
            input_actions.type_text(device.transport, value, None, None, spec.display_id)
            dispatch_state = DispatchState.DISPATCHED.value
            _guard("dispatch", after=True)
        except (ActionError, ObservationError):
            raise
        except HumanInterventionError:
            _fail(
                SemanticReason.HUMAN_INTERVENTION.value,
                "dispatch",
                requires_user_action=True,
                eff_mode=effective_mode,
            )
        except BlockedActionError:
            _fail(SemanticReason.BLOCKED_ACTION.value, "dispatch", eff_mode=effective_mode)
        except CommandExecutionError as exc:
            pre_only = getattr(exc, "pre_dispatch_disconnect", False) or is_disconnect_failure(
                CommandResult(exc.returncode or 1, exc.stdout or "", exc.stderr or ""),
                pre_dispatch_only=True,
            )
            _fail(
                SemanticReason.TRANSPORT_ERROR.value if pre_only else SemanticReason.DISPATCH_UNKNOWN.value,
                "dispatch",
                dispatch=(
                    dispatch_state
                    if pre_only and dispatch_state == DispatchState.DISPATCHED.value
                    else (DispatchState.NOT_SENT.value if pre_only else DispatchState.DISPATCH_UNKNOWN.value)
                ),
                eff_mode=effective_mode,
            )
        except Exception:
            _fail(
                SemanticReason.POST_GUARD_FAILED.value,
                "post_guard",
                dispatch=DispatchState.DISPATCHED.value,
                eff_mode=effective_mode,
            )

        if not _poll_anchored_value(value, "verify"):
            _fail(
                SemanticReason.ECHO_MISMATCH.value,
                "verify",
                dispatch=DispatchState.DISPATCHED.value,
                verified=False,
                eff_mode=effective_mode,
            )

        if pre_clip is None:
            clipboard_state = "unknown"
        else:
            try:
                rem_post_clip = deadline.io_timeout() or 0.5
                post_clip = get_clipboard_info(
                    device.transport, timeout=min(2.0, rem_post_clip)
                )
                clipboard_state = "written" if post_clip != pre_clip else "unchanged"
            except Exception:
                clipboard_state = "unknown"

        return FillResult(
            ok=True,
            operation="fill",
            reason=None,
            phase="done",
            dispatch=DispatchState.DISPATCHED.value,
            verified=True,
            requires_user_action=False,
            attempts=attempts,
            elapsed_ms=deadline.elapsed_ms(),
            match_count=1,
            locator_keys=locator_keys,
            changed=True,
            mode=mode,
            effective_mode=effective_mode,
            clipboard=clipboard_state,
            submitted=False,
        )

    if effective_mode == "paste":
        # Empty values already returned from the clear / already-matched paths.
        if write_clipboard is None:
            _fail(SemanticReason.INVALID_ARGUMENT.value, "precheck", eff_mode=effective_mode)
        _guard("clipboard_write")
        try:
            written = write_clipboard()
            if not isinstance(written, ClipboardInfo) or not written.timestamp:
                clipboard_state = "unknown"
                _fail(SemanticReason.RECEIPT_MISMATCH.value, "clipboard_write", eff_mode=effective_mode)
            clipboard_state = "written"
            _guard("clipboard_write", after=True)
        except (ActionError, ObservationError):
            raise
        except HumanInterventionError:
            _fail(
                SemanticReason.HUMAN_INTERVENTION.value,
                "clipboard_write",
                requires_user_action=True,
                eff_mode=effective_mode,
            )
        except BlockedActionError:
            _fail(SemanticReason.BLOCKED_ACTION.value, "clipboard_write", eff_mode=effective_mode)
        except TypeError:
            # A backend can fail inside set_text after performing a write.
            clipboard_state = "unknown"
            _fail(SemanticReason.CLIPBOARD_UNKNOWN.value, "clipboard_write", eff_mode=effective_mode)
        except ClipboardError as exc:
            if getattr(exc, "clipboard_state", None):
                clipboard_state = exc.clipboard_state
            _fail(exc.reason, "clipboard_write", eff_mode=effective_mode)
        except (TransportError, HarmonyUseError) as exc:
            clipboard_state = "unknown"
            if (
                not deadline.single_shot
                and (deadline.expired() or getattr(exc, "timed_out", False))
                and not getattr(exc, "pre_dispatch_disconnect", False)
            ):
                _fail(SemanticReason.TIMEOUT.value, "clipboard_write", eff_mode=effective_mode)
            _fail(SemanticReason.RECEIPT_MISMATCH.value, "clipboard_write", eff_mode=effective_mode)

        # Wait briefly for ClipboardAbility to exit and ONLY the locked window to regain focus
        wait_win_end = min(clock() + 3.0, deadline._end_at)
        while clock() < wait_win_end:
            rem_w = deadline.io_timeout()
            if rem_w is None:
                break
            try:
                wins = device.windows(include_hidden=True, timeout=rem_w)
            except (TransportError, HarmonyUseError) as exc:
                if (
                    not deadline.single_shot
                    and (deadline.expired() or getattr(exc, "timed_out", False))
                    and not getattr(exc, "pre_dispatch_disconnect", False)
                ):
                    _fail(SemanticReason.TIMEOUT.value, "focus", eff_mode=effective_mode)
                _fail(SemanticReason.TRANSPORT_ERROR.value, "focus", eff_mode=effective_mode)
            if _is_locked_window_focused(wins, current_node):
                break
            sleep_for = min(0.15, max(0.0, wait_win_end - clock()))
            if sleep_for > 0:
                sleep_fn(sleep_for)

        current_node, cur_displays, cur_windows = _read_anchored_field(
            expected_text=expected_before, phase="focus", check_editable=True
        )
        current_node, cur_displays, cur_windows = _ensure_focused(
            current_node,
            cur_displays,
            cur_windows,
            expected_text=expected_before,
            phase="focus",
        )

        _before_keys(expected_before, "dispatch")
        rem_c = deadline.io_timeout()
        if rem_c is None:
            _fail(SemanticReason.TIMEOUT.value, "precheck", eff_mode=effective_mode)
        try:
            cur_clip = get_clipboard_info(device.transport, timeout=min(2.0, rem_c))
        except (HarmonyUseError, OSError) as exc:
            if deadline.expired() or getattr(exc, "timed_out", False):
                _fail(SemanticReason.TIMEOUT.value, "precheck", eff_mode=effective_mode)
            _fail(SemanticReason.CLIPBOARD_UNKNOWN.value, "precheck", eff_mode=effective_mode)
        if cur_clip != written:
            _fail(SemanticReason.CLIPBOARD_CHANGED.value, "precheck", eff_mode=effective_mode)
        # Make the live WMS check the last device read before the keystroke.
        _verify_live_wms_focus(current_node, "focus")
        try:
            input_actions.press_keys(device.transport, paste_keys, spec.display_id)
        except CommandExecutionError as exc:
            pre_only = getattr(exc, "pre_dispatch_disconnect", False) or is_disconnect_failure(
                CommandResult(exc.returncode or 1, exc.stdout or "", exc.stderr or ""),
                pre_dispatch_only=True,
            )
            _fail(
                SemanticReason.TRANSPORT_ERROR.value if pre_only else SemanticReason.DISPATCH_UNKNOWN.value,
                "dispatch",
                dispatch=dispatch_state if pre_only else DispatchState.DISPATCH_UNKNOWN.value,
                eff_mode=effective_mode,
            )
        except (TransportError, OSError, RuntimeError):
            _fail(
                SemanticReason.DISPATCH_UNKNOWN.value,
                "dispatch",
                dispatch=DispatchState.DISPATCH_UNKNOWN.value,
                eff_mode=effective_mode,
            )
        dispatch_state = DispatchState.DISPATCHED.value
        _guard("dispatch", after=True)

        if not _poll_anchored_value(value, "verify"):
            _fail(
                SemanticReason.ECHO_MISMATCH.value,
                "verify",
                dispatch=DispatchState.DISPATCHED.value,
                verified=False,
                eff_mode=effective_mode,
            )

        return FillResult(
            ok=True,
            operation="fill",
            reason=None,
            phase="done",
            dispatch=DispatchState.DISPATCHED.value,
            verified=True,
            requires_user_action=False,
            attempts=attempts,
            elapsed_ms=deadline.elapsed_ms(),
            match_count=1,
            locator_keys=locator_keys,
            changed=True,
            mode=mode,
            effective_mode=effective_mode,
            clipboard=clipboard_state,
            submitted=False,
        )

    # paste_restore
    if locked_window_id <= 0:
        _fail(SemanticReason.FOCUS_LOST.value, "paste", eff_mode=effective_mode)
    try:
        pr = fill_paste_restore(
            device,
            value,
            anchor_fn,
            bundle_name=spec.bundle_name,
            window_id=spec.window_id,
            merge_windows=spec.merge_windows,
            expected_before_text=expected_before,
            expected_window_id=locked_window_id,
            expected_pid=locked_pid,
            expected_bundle=locked_bundle_name or spec.bundle_name,
            deadline=deadline,
            echo_timeout_s=min(3.0, max(0.5, deadline.remaining())),
            validate_field_fn=lambda t, n, d, w: _check_fillable_control(
                t, n, d, w, spec.display_id
            ),
            _clock=clock,
            _sleep=sleep_fn,
        )
    except PreservePendingError as exc:
        clipboard_state = exc.clipboard
        if dispatch_state != DispatchState.DISPATCHED.value and exc.dispatch != DispatchState.NOT_SENT.value:
            dispatch_state = exc.dispatch
        _fail(
            exc.reason,
            exc.phase,
            dispatch=dispatch_state,
            verified=exc.paste_verified,
            requires_user_action=exc.requires_user_action,
            eff_mode=effective_mode,
            guidance=exc.guidance,
        )
    except HumanInterventionError:
        _fail(
            SemanticReason.HUMAN_INTERVENTION.value,
            "dispatch",
            requires_user_action=True,
            eff_mode=effective_mode,
        )
    except BlockedActionError:
        _fail(SemanticReason.BLOCKED_ACTION.value, "dispatch", eff_mode=effective_mode)
    except ClipboardError as exc:
        if exc.reason == SemanticReason.TIMEOUT.value:
            _fail(SemanticReason.TIMEOUT.value, "clipboard_write", eff_mode=effective_mode)
        _fail(exc.reason, "clipboard_write", eff_mode=effective_mode)
    except (TransportError, HarmonyUseError) as exc:
        if (
            not deadline.single_shot
            and (deadline.expired() or getattr(exc, "timed_out", False))
            and not getattr(exc, "pre_dispatch_disconnect", False)
        ):
            _fail(SemanticReason.TIMEOUT.value, "precheck", eff_mode=effective_mode)
        if getattr(exc, "invalid_wms", False):
            _fail(
                SemanticReason.INVALID_LAYOUT.value,
                "precheck",
                eff_mode=effective_mode,
                obs_error=True,
            )
        if isinstance(exc, TransportError):
            _fail(
                SemanticReason.TRANSPORT_ERROR.value,
                "precheck",
                eff_mode=effective_mode,
                obs_error=True,
            )
        _fail(
            getattr(exc, "reason", SemanticReason.CLIPBOARD_UNKNOWN.value),
            "clipboard_write",
            eff_mode=effective_mode,
        )

    clipboard_state = pr.get("clipboard", "restored")
    if pr.get("dispatched"):
        dispatch_state = DispatchState.DISPATCHED.value
    if pr.get("requires_user_action"):
        _fail(
            SemanticReason.RESTORE_PENDING.value,
            "restore",
            dispatch=dispatch_state,
            verified=bool(pr.get("paste_verified", False)),
            requires_user_action=True,
            eff_mode=effective_mode,
            guidance=pr.get("message", MANUAL),
        )

    return FillResult(
        ok=True,
        operation="fill",
        reason=None,
        phase="done",
        dispatch=DispatchState.DISPATCHED.value,
        verified=True,
        requires_user_action=False,
        attempts=attempts,
        elapsed_ms=deadline.elapsed_ms(),
        match_count=1,
        locator_keys=locator_keys,
        changed=True,
        mode=mode,
        effective_mode=effective_mode,
        clipboard=clipboard_state,
        submitted=False,
    )


def _nearest_scrollable_ancestor_index(
    tree: QueryTree, node: QueryNode
) -> Optional[int]:
    for anc in tree.ancestors(node.node_index):
        if anc.scrollable is True:
            return anc.node_index
    return None


def _row_fingerprint(tree: QueryTree, container: QueryNode) -> list[tuple[tuple, int]]:
    rows: list[tuple[tuple, int]] = []
    for n in tree.nodes:
        if n.node_index == container.node_index:
            continue
        if n.visible is False or not n.bounds.is_valid:
            continue
        if _nearest_scrollable_ancestor_index(tree, n) != container.node_index:
            continue
        if n.parent_index == container.node_index or n.element_type == "ListItem":
            ident = (
                n.resource_id
                or n.accessibility_id
                or n.hashcode
                or n.display_text
                or n.hint
                or n.hierarchy
            )
            if ident:
                rows.append(((n.element_type, ident), n.bounds.y))
    return rows


def _fingerprints_stable(
    a: list[tuple[tuple, int]], b: list[tuple[tuple, int]], tol_px: int = 2
) -> bool:
    if len(a) != len(b):
        return False
    for (ka, ya), (kb, yb) in zip(a, b):
        if ka != kb or abs(ya - yb) > tol_px:
            return False
    return True


def _safe_vertical_swipe_span(
    safe_rect: Rect,
    visible_wins: list[WindowInfo],
    wms_win: Optional[WindowInfo],
    cx: int,
    margin: int,
) -> Optional[tuple[int, int]]:
    """Find the longest unobstructed vertical interval along x=cx inside safe_rect."""
    y_min = safe_rect.y + margin
    y_max = safe_rect.y2 - margin
    if y_max - y_min < 20:
        return None
    intervals: list[tuple[int, int]] = [(y_min, y_max)]
    if wms_win is not None:
        blockers = [
            other
            for other in visible_wins
            if other.display_id == wms_win.display_id
            and other.z_order > wms_win.z_order
            and (other.window_type == 1 or other.focused)
            and other.rect.x <= cx < other.rect.x2
        ]
        for b in blockers:
            by1, by2 = b.rect.y, b.rect.y2
            next_intervals: list[tuple[int, int]] = []
            for s, e in intervals:
                if by2 <= s or by1 >= e:
                    next_intervals.append((s, e))
                else:
                    if by1 > s:
                        next_intervals.append((s, by1))
                    if by2 < e:
                        next_intervals.append((by2, e))
            intervals = next_intervals
    best: Optional[tuple[int, int]] = None
    best_len = 0
    for s, e in intervals:
        length = e - s
        if length >= 20 and length > best_len:
            best = (s, e)
            best_len = length
    return best


def locator_scroll_into_view(
    device,
    spec: LocatorSpec,
    *,
    container,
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
    """Scroll a validated container until target is centered inside safe viewport."""
    from .locator import Locator

    clock = _clock or time.monotonic
    sleep_fn = _sleep or time.sleep

    if not isinstance(container, Locator):
        raise ValidationError("container must be a Locator")
    if container.device is not device:
        raise ValidationError("container must belong to the same device as target")
    cspec = container.spec
    if (
        cspec.display_id != spec.display_id
        or cspec.bundle_name != spec.bundle_name
        or cspec.window_id != spec.window_id
        or cspec.merge_windows != spec.merge_windows
    ):
        raise ValidationError("container and target must share the same scope")
    if direction not in {"up", "down"}:
        raise ValidationError("direction must be 'up' or 'down'")
    if method not in {"auto", "wheel", "swipe"}:
        raise ValidationError("method must be 'auto', 'wheel', or 'swipe'")
    if isinstance(max_steps, bool) or not isinstance(max_steps, int) or not (1 <= max_steps <= 50):
        raise ValidationError("max_steps must be an integer between 1 and 50")
    norm_timeout = validate_finite_number(
        timeout_s, "timeout_s", minimum=0.0, maximum=120.0, allow_zero=False
    )
    if wheel_amount is not None and swipe_ratio is not None:
        raise ValidationError("wheel_amount and swipe_ratio are mutually exclusive")
    if wheel_amount is not None:
        if isinstance(wheel_amount, bool) or not isinstance(wheel_amount, int) or wheel_amount <= 0:
            raise ValidationError("wheel_amount must be a positive integer")
        if method == "swipe":
            raise ValidationError("wheel_amount cannot be used with method='swipe'")
    if swipe_ratio is not None:
        validate_finite_number(
            swipe_ratio, "swipe_ratio", minimum=0.0, maximum=1.0, allow_zero=False
        )
        if swipe_ratio >= 1.0:
            raise ValidationError("swipe_ratio must be strictly less than 1.0")
        if method == "wheel":
            raise ValidationError("swipe_ratio cannot be used with method='wheel'")
    if failure is not None and not isinstance(failure, FailureCapture):
        raise ValidationError("failure must be a FailureCapture instance")

    deadline = Deadline(norm_timeout, clock=clock)
    retain_raw = bool(failure is not None and failure.save_layout)
    locator_keys = spec.used_keys()
    last_tree: Optional[QueryTree] = None
    attempts = 0
    steps_dispatched = 0

    def _result(
        *,
        ok: bool,
        found: bool,
        reason: Optional[str],
        phase: str,
        dispatch: str,
        verified: Optional[bool],
        eff_method: str,
        match_count: Optional[int] = None,
        requires_user_action: bool = False,
        next_action: Optional[dict] = None,
    ) -> ScrollResult:
        return ScrollResult(
            ok=ok,
            operation="scroll_into_view",
            reason=reason,
            phase=phase,
            dispatch=dispatch,
            verified=verified,
            requires_user_action=requires_user_action,
            attempts=attempts,
            elapsed_ms=deadline.elapsed_ms(),
            match_count=match_count,
            locator_keys=locator_keys,
            found=found,
            steps=steps_dispatched,
            method=eff_method,
            direction=direction,
            next_action=next_action,
        )

    def _cur_dispatch() -> str:
        return (
            DispatchState.DISPATCHED.value
            if steps_dispatched > 0
            else DispatchState.NOT_SENT.value
        )

    def _raise_err(res: ScrollResult, *, obs: bool = False):
        _capture_on_fail(device, failure, res, last_tree, display_id=spec.display_id)
        raise (ObservationError(res) if obs else ActionError(res)) from None

    io_timeout = deadline.io_timeout() or 0.001
    try:
        dev_info = device.info(timeout=io_timeout)
        is_mouse = dev_info.device_type == DeviceType.PC
    except (TransportError, HarmonyUseError):
        _raise_err(
            _result(
                ok=False,
                found=False,
                reason=SemanticReason.TRANSPORT_ERROR.value,
                phase="observe",
                dispatch=DispatchState.NOT_SENT.value,
                verified=None,
                eff_method=method,
            ),
            obs=True,
        )

    if method == "wheel" and not is_mouse:
        raise ValidationError("method='wheel' is not supported on touch devices")

    if method == "auto":
        if is_mouse and swipe_ratio is None:
            eff_method = "wheel"
        else:
            eff_method = "swipe"
    else:
        eff_method = method

    eff_wheel = wheel_amount if wheel_amount is not None else 60
    eff_ratio = float(swipe_ratio) if swipe_ratio is not None else 0.6

    locked_container_key: Optional[tuple] = None

    def _read_state():
        nonlocal attempts, last_tree
        rem = deadline.io_timeout()
        if rem is None:
            return None, None, None
        attempts += 1
        try:
            t_disp = deadline.io_timeout()
            if t_disp is None:
                raise CommandExecutionError("deadline expired", "displays", None, timed_out=True)
            displays = device.displays(timeout=t_disp)
            t_win = deadline.io_timeout()
            if t_win is None:
                raise CommandExecutionError("deadline expired", "windows", None, timed_out=True)
            windows = device.windows(include_hidden=True, timeout=t_win)
            t_tree = deadline.io_timeout()
            if t_tree is None:
                raise CommandExecutionError("deadline expired", "dumpLayout", None, timed_out=True)
            tree = dump_query_tree(
                device.transport,
                display_id=spec.display_id,
                bundle_name=spec.bundle_name,
                window_id=spec.window_id,
                merge_windows=spec.merge_windows,
                timeout=t_tree,
                deadline=deadline,
                retain_raw=retain_raw,
            )
            if tree.valid:
                last_tree = tree
            return displays, windows, tree
        except (TransportError, HarmonyUseError) as exc:
            if (
                not deadline.single_shot
                and (deadline.expired() or getattr(exc, "timed_out", False))
                and not getattr(exc, "pre_dispatch_disconnect", False)
            ):
                return None, None, None
            reason = (
                SemanticReason.INVALID_LAYOUT.value
                if getattr(exc, "invalid_wms", False)
                else SemanticReason.TRANSPORT_ERROR.value
            )
            _raise_err(
                _result(
                    ok=False,
                    found=False,
                    reason=reason,
                    phase="observe",
                    dispatch=_cur_dispatch(),
                    verified=False if steps_dispatched > 0 else None,
                    eff_method=eff_method,
                ),
                obs=(steps_dispatched == 0),
            )

    def _inspect(displays, windows, tree):
        nonlocal locked_container_key
        cev = evaluate_scope_and_match(cspec, tree, displays=displays, windows=windows)
        if not cev.ok:
            if cev.reason in _FAST_FAIL_OBS:
                _raise_err(
                    _result(
                        ok=False,
                        found=False,
                        reason=cev.reason,
                        phase="observe",
                        dispatch=_cur_dispatch(),
                        verified=False if steps_dispatched > 0 else None,
                        eff_method=eff_method,
                    ),
                    obs=(steps_dispatched == 0),
                )
            _raise_err(
                _result(
                    ok=False,
                    found=False,
                    reason=SemanticReason.CONTAINER_LOST.value
                    if steps_dispatched > 0
                    else (cev.reason or SemanticReason.SCOPE_NOT_READY.value),
                    phase="observe",
                    dispatch=_cur_dispatch(),
                    verified=False,
                    eff_method=eff_method,
                ),
                obs=(steps_dispatched == 0 and cev.reason == SemanticReason.SCOPE_NOT_READY.value),
            )
        if len(cev.matches) == 0:
            _raise_err(
                _result(
                    ok=False,
                    found=False,
                    reason=SemanticReason.CONTAINER_LOST.value,
                    phase="locate",
                    dispatch=_cur_dispatch(),
                    verified=False,
                    eff_method=eff_method,
                    match_count=0,
                )
            )
        if len(cev.matches) > 1:
            _raise_err(
                _result(
                    ok=False,
                    found=False,
                    reason=SemanticReason.AMBIGUOUS.value,
                    phase="locate",
                    dispatch=_cur_dispatch(),
                    verified=False,
                    eff_method=eff_method,
                    match_count=len(cev.matches),
                )
            )
        cnode = cev.matches[0]
        c_wms = (
            next(
                (
                    w
                    for w in windows
                    if w.display_id == spec.display_id and w.window_id == cnode.effective_window_id
                ),
                None,
            )
            if cnode.effective_window_id > 0
            else None
        )
        cur_c_key = (
            cnode.effective_display_id,
            cnode.effective_window_id,
            c_wms.pid if c_wms is not None else None,
            cnode.effective_bundle_name,
            _stable_non_text_identity(cnode),
        )
        if locked_container_key is None:
            locked_container_key = cur_c_key
        elif cur_c_key != locked_container_key:
            _raise_err(
                _result(
                    ok=False,
                    found=False,
                    reason=SemanticReason.CONTAINER_LOST.value,
                    phase="locate",
                    dispatch=_cur_dispatch(),
                    verified=False,
                    eff_method=eff_method,
                )
            )

        c_vis_ok, c_vis_reason = _node_and_ancestors_visible_and_opaque(tree, cnode)
        if not c_vis_ok or cnode.enabled is not True or cnode.scrollable is not True:
            _raise_err(
                _result(
                    ok=False,
                    found=False,
                    reason=c_vis_reason or SemanticReason.NOT_ACTIONABLE.value,
                    phase="precheck",
                    dispatch=_cur_dispatch(),
                    verified=False,
                    eff_method=eff_method,
                )
            )
        safe_rect, wms_win, rect_reason = _compute_clipped_hit_rect(
            tree, cnode, cnode.bounds, displays, windows, spec.display_id
        )
        if safe_rect is None:
            _raise_err(
                _result(
                    ok=False,
                    found=False,
                    reason=rect_reason or SemanticReason.OUT_OF_BOUNDS.value,
                    phase="precheck",
                    dispatch=_cur_dispatch(),
                    verified=False,
                    eff_method=eff_method,
                )
            )

        tev = evaluate_scope_and_match(spec, tree, displays=displays, windows=windows)
        visible_wins = [w for w in windows if w.visible]
        found_nodes = []
        if tev.ok:
            for cand in tev.matches:
                if _nearest_scrollable_ancestor_index(tree, cand) != cnode.node_index:
                    continue
                if locked_container_key[1] > 0 and cand.effective_window_id != locked_container_key[1]:
                    continue
                if locked_container_key[3] and cand.effective_bundle_name != locked_container_key[3]:
                    continue
                cand_vis_ok, _ = _node_and_ancestors_visible_and_opaque(tree, cand)
                if not cand_vis_ok:
                    continue
                cand_rect, _cand_wms, _cand_r = _compute_clipped_hit_rect(
                    tree, cand, cand.bounds, displays, windows, spec.display_id
                )
                if cand_rect is None:
                    continue
                cx, cy = cand.bounds.center
                if not point_in_rect(cx, cy, safe_rect) or not point_in_rect(cx, cy, cand_rect):
                    continue
                if wms_win is not None and occluding_window(visible_wins, wms_win, cx, cy) is not None:
                    continue
                found_nodes.append(cand)
        return cnode, safe_rect, wms_win, found_nodes

    seen_states: list[tuple] = []
    consecutive_no_progress = 0

    displays, windows, tree = _read_state()
    if tree is None:
        res = _result(
            ok=False,
            found=False,
            reason=SemanticReason.TIMEOUT.value,
            phase="observe",
            dispatch=DispatchState.NOT_SENT.value,
            verified=False,
            eff_method=eff_method,
        )
        _capture_on_fail(device, failure, res, last_tree, display_id=spec.display_id)
        return res

    while True:
        cnode, safe_rect, wms_win, found_nodes = _inspect(displays, windows, tree)
        if found_nodes:
            return _result(
                ok=True,
                found=True,
                reason=None,
                phase="done",
                dispatch=_cur_dispatch(),
                verified=True,
                eff_method=eff_method,
                match_count=len(found_nodes),
            )

        if steps_dispatched >= max_steps:
            res = _result(
                ok=False,
                found=False,
                reason=SemanticReason.MAX_STEPS_EXHAUSTED.value,
                phase="scroll",
                dispatch=_cur_dispatch(),
                verified=False,
                eff_method=eff_method,
                match_count=0,
            )
            _capture_on_fail(device, failure, res, last_tree, display_id=spec.display_id)
            return res

        if deadline.expired():
            res = _result(
                ok=False,
                found=False,
                reason=SemanticReason.TIMEOUT.value,
                phase="scroll",
                dispatch=_cur_dispatch(),
                verified=False,
                eff_method=eff_method,
                match_count=0,
            )
            _capture_on_fail(device, failure, res, last_tree, display_id=spec.display_id)
            return res

        # Plan next scroll action inside safe_rect
        cx, cy = safe_rect.center
        visible_wins = [w for w in windows if w.visible]
        if eff_method == "swipe":
            margin = max(10, int(safe_rect.height * 0.1))
            usable_h = safe_rect.height - 2 * margin
            desired_stroke = int(safe_rect.height * eff_ratio)
            if usable_h < 20 or desired_stroke < 20:
                _raise_err(
                    _result(
                        ok=False,
                        found=False,
                        reason=SemanticReason.OUT_OF_BOUNDS.value,
                        phase="precheck",
                        dispatch=_cur_dispatch(),
                        verified=False,
                        eff_method=eff_method,
                    )
                )
            span = _safe_vertical_swipe_span(safe_rect, visible_wins, wms_win, cx, margin)
            if span is None:
                _raise_err(
                    _result(
                        ok=False,
                        found=False,
                        reason=SemanticReason.OCCLUDED.value,
                        phase="precheck",
                        dispatch=_cur_dispatch(),
                        verified=False,
                        eff_method=eff_method,
                    )
                )
            span_start, span_end = span
            max_y_incl = span_end - 1
            avail = max_y_incl - span_start
            stroke = min(desired_stroke, avail)
            if stroke < 20:
                _raise_err(
                    _result(
                        ok=False,
                        found=False,
                        reason=SemanticReason.OCCLUDED.value,
                        phase="precheck",
                        dispatch=_cur_dispatch(),
                        verified=False,
                        eff_method=eff_method,
                    )
                )
            mid_y = (span_start + max_y_incl) // 2
            half = stroke // 2
            if direction == "down":
                y1, y2 = mid_y + half, mid_y - half
            else:
                y1, y2 = mid_y - half, mid_y + half
            y_lo, y_hi = min(y1, y2), max(y1, y2)
            sample_ys = {y1, y2}
            for step in range(9):
                sample_ys.add(y_lo + ((y_hi - y_lo) * step) // 8)
            if wms_win is not None and any(
                occluding_window(visible_wins, wms_win, cx, py) is not None
                for py in sample_ys
            ):
                _raise_err(
                    _result(
                        ok=False,
                        found=False,
                        reason=SemanticReason.OCCLUDED.value,
                        phase="precheck",
                        dispatch=_cur_dispatch(),
                        verified=False,
                        eff_method=eff_method,
                    )
                )
            next_plan = {
                "action": "swipe",
                "x1": cx,
                "y1": y1,
                "x2": cx,
                "y2": y2,
                "display_id": spec.display_id,
            }
        else:
            if wms_win is not None and occluding_window(visible_wins, wms_win, cx, cy) is not None:
                _raise_err(
                    _result(
                        ok=False,
                        found=False,
                        reason=SemanticReason.OCCLUDED.value,
                        phase="precheck",
                        dispatch=_cur_dispatch(),
                        verified=False,
                        eff_method=eff_method,
                    )
                )
            next_plan = {
                "action": "wheel",
                "x": cx,
                "y": cy,
                "direction": direction,
                "amount": eff_wheel,
                "display_id": spec.display_id,
            }

        if device.guard.is_dry_run:
            return _result(
                ok=True,
                found=False,
                reason=None,
                phase="precheck",
                dispatch=DispatchState.DRY_RUN.value,
                verified=False,
                eff_method=eff_method,
                match_count=0,
                next_action=next_plan,
            )

        if deadline.expired():
            res = _result(
                ok=False,
                found=False,
                reason=SemanticReason.TIMEOUT.value,
                phase="scroll",
                dispatch=_cur_dispatch(),
                verified=False,
                eff_method=eff_method,
                match_count=0,
            )
            _capture_on_fail(device, failure, res, last_tree, display_id=spec.display_id)
            return res

        pre_fp = _row_fingerprint(tree, cnode)
        if not seen_states:
            seen_states.append(tuple(pre_fp))

        try:
            device.guard.before_action(spec.display_id, deadline=deadline)
        except (ActionError, ObservationError):
            raise
        except HumanInterventionError:
            _raise_err(
                _result(
                    ok=False,
                    found=False,
                    reason=SemanticReason.HUMAN_INTERVENTION.value,
                    phase="precheck",
                    dispatch=DispatchState.DISPATCHED.value if steps_dispatched else DispatchState.NOT_SENT.value,
                    verified=False,
                    eff_method=eff_method,
                    requires_user_action=True,
                )
            )
        except BlockedActionError:
            _raise_err(
                _result(
                    ok=False,
                    found=False,
                    reason=SemanticReason.BLOCKED_ACTION.value,
                    phase="precheck",
                    dispatch=DispatchState.DISPATCHED.value if steps_dispatched else DispatchState.NOT_SENT.value,
                    verified=False,
                    eff_method=eff_method,
                )
            )
        except HarmonyUseError as exc:
            _raise_err(
                _result(
                    ok=False,
                    found=False,
                    reason=(
                        SemanticReason.TIMEOUT.value
                        if getattr(exc, "timed_out", False) or deadline.expired()
                        else SemanticReason.TRANSPORT_ERROR.value
                    ),
                    phase="precheck",
                    dispatch=_cur_dispatch(),
                    verified=False,
                    eff_method=eff_method,
                )
            )

        if deadline.expired():
            res = _result(
                ok=False,
                found=False,
                reason=SemanticReason.TIMEOUT.value,
                phase="precheck",
                dispatch=_cur_dispatch(),
                verified=False,
                eff_method=eff_method,
                match_count=0,
            )
            _capture_on_fail(device, failure, res, last_tree, display_id=spec.display_id)
            return res

        try:
            if eff_method == "swipe":
                input_actions.swipe(
                    device.transport,
                    next_plan["x1"],
                    next_plan["y1"],
                    next_plan["x2"],
                    next_plan["y2"],
                    600,
                    spec.display_id,
                )
            else:
                input_actions.scroll(
                    device.transport,
                    cx,
                    cy,
                    direction,
                    eff_wheel,
                    spec.display_id,
                )
        except CommandExecutionError as exc:
            pre_only = getattr(exc, "pre_dispatch_disconnect", False) or is_disconnect_failure(
                CommandResult(exc.returncode or 1, exc.stdout or "", exc.stderr or ""),
                pre_dispatch_only=True,
            )
            _raise_err(
                _result(
                    ok=False,
                    found=False,
                    reason=SemanticReason.TRANSPORT_ERROR.value if pre_only else SemanticReason.DISPATCH_UNKNOWN.value,
                    phase="dispatch",
                    dispatch=(_cur_dispatch() if pre_only else DispatchState.DISPATCH_UNKNOWN.value),
                    verified=False,
                    eff_method=eff_method,
                )
            )

        steps_dispatched += 1
        try:
            device.guard.after_action(spec.display_id, deadline=deadline)
        except Exception:
            _raise_err(
                _result(
                    ok=False,
                    found=False,
                    reason=SemanticReason.POST_GUARD_FAILED.value,
                    phase="post_guard",
                    dispatch=DispatchState.DISPATCHED.value,
                    verified=False,
                    eff_method=eff_method,
                )
            )

        # Wait for layout stabilization (bounded by min(6.0, deadline.remaining()))
        stab_end = min(clock() + 6.0, deadline._end_at)
        settle = min(0.3, max(0.0, stab_end - clock()))
        if settle > 0:
            sleep_fn(settle)

        d1, w1, t1 = _read_state()
        if t1 is None:
            res = _result(
                ok=False,
                found=False,
                reason=SemanticReason.TIMEOUT.value,
                phase="scroll",
                dispatch=DispatchState.DISPATCHED.value,
                verified=False,
                eff_method=eff_method,
            )
            _capture_on_fail(device, failure, res, last_tree, display_id=spec.display_id)
            return res
        c1, _sr1, _ww1, _fn1 = _inspect(d1, w1, t1)
        fp1 = _row_fingerprint(t1, c1)

        stabilized = False
        while True:
            if clock() >= stab_end or deadline.expired():
                break
            d2, w2, t2 = _read_state()
            if t2 is None:
                break
            c2, _sr2, _ww2, _fn2 = _inspect(d2, w2, t2)
            fp2 = _row_fingerprint(t2, c2)
            if _fingerprints_stable(fp1, fp2, tol_px=2):
                displays, windows, tree = d2, w2, t2
                cnode, post_fp = c2, fp2
                stabilized = True
                break
            fp1 = fp2
            sleep_for = min(0.15, max(0.0, stab_end - clock()))
            if sleep_for > 0:
                sleep_fn(sleep_for)

        if not stabilized:
            res = _result(
                ok=False,
                found=False,
                reason=SemanticReason.UNSTABLE_LAYOUT.value,
                phase="scroll",
                dispatch=DispatchState.DISPATCHED.value,
                verified=False,
                eff_method=eff_method,
            )
            _capture_on_fail(device, failure, res, last_tree, display_id=spec.display_id)
            return res

        # Check target first on stabilized layout before declaring skip/no_progress
        cnode, safe_rect, wms_win, found_nodes = _inspect(displays, windows, tree)
        if found_nodes:
            return _result(
                ok=True,
                found=True,
                reason=None,
                phase="done",
                dispatch=DispatchState.DISPATCHED.value,
                verified=True,
                eff_method=eff_method,
                match_count=len(found_nodes),
            )

        pre_keys = {k for k, _ in pre_fp}
        post_keys = {k for k, _ in post_fp}
        if pre_keys and post_keys and pre_keys.isdisjoint(post_keys):
            res = _result(
                ok=False,
                found=False,
                reason=SemanticReason.COVERAGE_UNKNOWN.value,
                phase="scroll",
                dispatch=DispatchState.DISPATCHED.value,
                verified=False,
                eff_method=eff_method,
                match_count=0,
            )
            _capture_on_fail(device, failure, res, last_tree, display_id=spec.display_id)
            return res

        if _fingerprints_stable(pre_fp, post_fp, tol_px=2):
            consecutive_no_progress += 1
            if consecutive_no_progress >= 2:
                res = _result(
                    ok=False,
                    found=False,
                    reason=SemanticReason.NO_PROGRESS.value,
                    phase="scroll",
                    dispatch=DispatchState.DISPATCHED.value,
                    verified=False,
                    eff_method=eff_method,
                    match_count=0,
                )
                _capture_on_fail(device, failure, res, last_tree, display_id=spec.display_id)
                return res
        else:
            consecutive_no_progress = 0
            fp_state = tuple(post_fp)
            if fp_state in seen_states[:-1]:
                res = _result(
                    ok=False,
                    found=False,
                    reason=SemanticReason.CYCLE_DETECTED.value,
                    phase="scroll",
                    dispatch=DispatchState.DISPATCHED.value,
                    verified=False,
                    eff_method=eff_method,
                    match_count=0,
                )
                _capture_on_fail(device, failure, res, last_tree, display_id=spec.display_id)
                return res
            seen_states.append(fp_state)

