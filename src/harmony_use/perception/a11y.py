"""Accessibility-layout capture and pruning."""

from __future__ import annotations

import json
import os
import tempfile
import time
import uuid
from dataclasses import dataclass
from typing import Optional

from harmony_use.errors import CommandExecutionError, ElementNotFoundError
from harmony_use.models import Rect, UIElement, UITree
from harmony_use.transport.base import shell_readonly

INTERACTIVE_TYPES = {
    "Button",
    "TextInput",
    "TextArea",
    "Search",
    "Toggle",
    "Checkbox",
    "Radio",
    "Slider",
    "TabBar",
    "MenuItem",
    "ListItem",
    "Select",
    "Link",
    "Switch",
    "Web",
    "Menu",
    "Navigation",
}
WRAPPER_TYPES = {"root", "ContainerModal"}


def _element_identity(element):
    # Ref numbers and bounds both change when a layout is rebuilt.
    return (
        element.bundle_name,
        element.window_id,
        element.element_type,
        element.resource_id,
        element.text,
        element.description,
        element.hint,
        element.clickable,
    )


def resolve_element(tree, *, source=None, ref=None, text=None, exact=False):
    """Resolve a single target in the current layout, never using old bounds."""
    if ref is None:
        matches = tree.find(text=text, exact=exact, clickable=True) or tree.find(
            text=text, exact=exact
        )
    else:
        source = source or tree
        try:
            old = source.get(ref)
        except KeyError:
            raise ElementNotFoundError(
                f"element ref {ref} missing from source tree"
            ) from None
        if not any((old.resource_id, old.text, old.description, old.hint)):
            raise ElementNotFoundError(
                f"cannot identify unlabeled element ref {ref} safely"
            )
        identity = _element_identity(old)
        if sum(_element_identity(e) == identity for e in source.elements) != 1:
            raise ElementNotFoundError(f"ambiguous element ref {ref} in source tree")
        matches = [e for e in tree.elements if _element_identity(e) == identity]

    if not matches:
        raise ElementNotFoundError("element not found or changed. Refresh the UI tree.")
    if len(matches) > 1:
        raise ElementNotFoundError(
            f"ambiguous element ({len(matches)} matches). Narrow the search or refresh the UI tree."
        )
    return matches[0]


def parse_bounds(value):
    """Parse HarmonyOS bounds in the form ``[x1,y1][x2,y2]``."""
    if not isinstance(value, str):
        return Rect(0, 0, 0, 0)
    try:
        first, second = value.split("][")
        x1, y1 = [int(part) for part in first.strip("[]").split(",")]
        x2, y2 = [int(part) for part in second.strip("[]").split(",")]
        return Rect(x1, y1, x2 - x1, y2 - y1)
    except (TypeError, ValueError):
        return Rect(0, 0, 0, 0)


def _truth(value) -> bool:
    return str(value).lower() == "true"


def _safe_int(value, default=0) -> int:
    try:
        if value in (None, ""):
            return default
        return int(value)
    except (TypeError, ValueError):
        return default


def _prune_layout_meta(
    raw,
    max_elements=200,
    include_disabled=False,
    *,
    scope_display_id=None,
    scope_bundle_name=None,
    scope_window_id=None,
):
    """Prune a raw accessibility tree and return bundle metadata."""
    elements = []
    raw_node_count = 0
    first_bundle = ""
    scoped_active = any(
        val is not None
        for val in (scope_display_id, scope_bundle_name, scope_window_id)
    )
    scoped_bundles = set()

    def walk(node, bundle="", window_id=0, display_id=None, depth=0, ancestor=None):
        nonlocal raw_node_count, first_bundle
        if not isinstance(node, dict):
            return
        raw_node_count += 1
        attrs = node.get("attributes") or {}
        if not isinstance(attrs, dict):
            attrs = {}

        node_bundle = str(attrs.get("bundleName") or bundle or "")
        if node_bundle and not first_bundle:
            first_bundle = node_bundle
        node_window = _safe_int(
            attrs.get("hostWindowId") or attrs.get("windowId") or window_id,
            window_id,
        )
        raw_disp = attrs.get("displayId")
        node_display = (
            _safe_int(raw_disp, None) if raw_disp not in (None, "") else display_id
        )

        scope_match = (
            (scope_display_id is None or node_display in (None, scope_display_id))
            and (scope_bundle_name is None or node_bundle == scope_bundle_name)
            and (scope_window_id is None or node_window == scope_window_id)
        )
        if scoped_active and scope_match and node_bundle:
            scoped_bundles.add(node_bundle)

        rect = parse_bounds(attrs.get("bounds", ""))
        visible = True if "visible" not in attrs else _truth(attrs.get("visible"))
        enabled = True if "enabled" not in attrs else _truth(attrs.get("enabled"))
        element_type = str(attrs.get("type") or attrs.get("className") or "node")
        text = str(attrs.get("text") or attrs.get("content") or "")
        description = str(
            attrs.get("description") or attrs.get("accessibilityText") or ""
        )
        hint = str(attrs.get("hint") or "")
        resource_id = str(
            attrs.get("id") or attrs.get("resourceId") or attrs.get("key") or ""
        )
        clickable = _truth(attrs.get("clickable"))
        long_clickable = _truth(attrs.get("longClickable"))
        scrollable = _truth(attrs.get("scrollable"))
        checkable = _truth(attrs.get("checkable"))
        focused = _truth(attrs.get("focused"))
        selected = _truth(attrs.get("selected"))
        children = node.get("children") or []
        has_children = bool(children)
        # Focus propagates through a focused window's container chain on HarmonyOS.
        # It is only a useful standalone signal on leaf nodes; actionable flags on
        # containers remain meaningful. Likewise, resource-only container chains are
        # redundant when their descendants carry the actual semantics or actions.
        focus_is_interactive = focused and not has_children
        actionable = any(
            (
                clickable,
                long_clickable,
                scrollable,
                checkable,
                focus_is_interactive,
                selected,
            )
        )
        semantic = bool(text or description or hint)
        # Region-like ArkUI types (ListItem/Navigation/TabBar/...) are useful as
        # leaves or actionable containers, but empty wrapper instances only duplicate
        # the actionable child they contain.
        typed_interactive = element_type in INTERACTIVE_TYPES and (
            not has_children or actionable or semantic or bool(resource_id)
        )
        interactive = actionable or typed_interactive
        resourceful = (
            bool(resource_id)
            and element_type not in WRAPPER_TYPES
            and (not has_children or actionable)
        )
        keep = (
            visible
            and rect.is_valid
            and (include_disabled or enabled)
            and (interactive or semantic or resourceful)
        )

        signature = None
        if keep:
            signature = (
                rect.key(),
                text,
                description,
                element_type,
                interactive,
            )
            duplicate = False
            if not interactive and ancestor == signature[:4]:
                duplicate = True
            if not interactive and elements:
                previous = elements[-1]
                previous_signature = (
                    previous.bounds.key(),
                    previous.text,
                    previous.description,
                    previous.element_type,
                )
                previous_actionable = any(
                    (
                        previous.clickable,
                        previous.long_clickable,
                        previous.scrollable,
                        previous.checkable,
                        previous.focused,
                        previous.selected,
                    )
                )
                if signature[:4] == previous_signature and not previous_actionable:
                    duplicate = True
                current_actionable = any(
                    (
                        clickable,
                        long_clickable,
                        scrollable,
                        checkable,
                        focused,
                        selected,
                    )
                )
                same_action_region = (
                    rect.key() == previous.bounds.key()
                    and not semantic
                    and not (previous.text or previous.description or previous.hint)
                    and current_actionable
                    and previous_actionable
                )
                if same_action_region:
                    duplicate = True
            if scope_match and not duplicate:
                elements.append(
                    UIElement(
                        ref=len(elements) + 1,
                        element_type=element_type,
                        text=text,
                        description=description,
                        hint=hint,
                        resource_id=resource_id,
                        bounds=rect,
                        clickable=clickable,
                        long_clickable=long_clickable,
                        scrollable=scrollable,
                        checkable=checkable,
                        checked=_truth(attrs.get("checked")),
                        enabled=enabled,
                        focused=focused,
                        selected=selected,
                        bundle_name=node_bundle,
                        window_id=node_window,
                    )
                )

        child_ancestor = signature[:4] if signature and not interactive else ancestor
        for child in children:
            walk(child, node_bundle, node_window, node_display, depth + 1, child_ancestor)

    walk(raw)

    def element_actionable(element):
        return any(
            (
                element.clickable,
                element.long_clickable,
                element.scrollable,
                element.checkable,
                element.focused,
                element.selected,
            )
        )

    compacted = []
    for element in elements:
        duplicate_action_region = False
        if compacted:
            previous = compacted[-1]
            same_region = element.bounds.key() == previous.bounds.key()
            both_unlabeled = not (
                element.text or element.description or element.hint
            ) and not (previous.text or previous.description or previous.hint)
            duplicate_action_region = (
                same_region
                and both_unlabeled
                and element_actionable(element)
                and element_actionable(previous)
            )
        if duplicate_action_region:
            if element.resource_id and not compacted[-1].resource_id:
                compacted[-1] = element
            continue
        compacted.append(element)

    total_compacted = len(compacted)
    elements[:] = compacted if max_elements is None else compacted[:max_elements]
    for index, element in enumerate(elements, start=1):
        element.ref = index
    if scoped_active:
        effective_bundle = next(iter(scoped_bundles)) if len(scoped_bundles) == 1 else ""
    else:
        effective_bundle = first_bundle
    return elements, raw_node_count, effective_bundle, total_compacted


def prune_layout(raw, max_elements=200, include_disabled=False):
    """Prune a raw accessibility tree to meaningful interactive/semantic nodes.

    Returns ``(elements, raw_node_count)`` for compatibility with the public V0.1
    helper contract. Bundle propagation is retained internally by dump_ui_tree.
    """
    elements, count, _bundle, _total = _prune_layout_meta(
        raw, max_elements, include_disabled
    )
    return elements, count


def _cleanup_remote_layout(transport, remote: str, *, timed_out: bool = False) -> None:
    """Remove only this request's remote layout file, reaping late writes after timeouts."""
    try:
        if not timed_out:
            transport.shell(["rm", "-f", remote], timeout=1.0, check=False)
            return
        reaper = (
            'p="$1"; rm -f -- "$p"; '
            '(i=0; while [ "$i" -lt 15 ]; do '
            'if [ -e "$p" ]; then rm -f -- "$p"; break; fi; '
            'sleep 0.2 2>/dev/null || sleep 1; '
            'i=$((i+1)); '
            'done; '
            'rm -f -- "$p") </dev/null >/dev/null 2>&1 &'
        )
        transport.shell(["sh", "-c", reaper, "_", remote], timeout=1.0, check=False)
    except Exception:
        pass


def _capture_raw_layout(
    transport,
    *,
    display_id: int = 0,
    bundle_name: Optional[str] = None,
    window_id: Optional[int] = None,
    merge_windows: bool = True,
    timeout: float = 30.0,
    deadline=None,
    save_raw_path: Optional[str] = None,
) -> tuple[dict, float]:
    remote = f"/data/local/tmp/hu_layout_{uuid.uuid4().hex}.json"
    argv = ["uitest", "dumpLayout", "-p", remote]
    if bundle_name:
        argv += ["-b", bundle_name]
    if window_id is not None:
        argv += ["-w", str(window_id)]
    argv += ["-d", str(display_id), "-m", "true" if merge_windows else "false"]
    local = None
    dump_timed_out = False
    try:
        t_dump = deadline.io_timeout() if deadline is not None else timeout
        if t_dump is None:
            raise CommandExecutionError(
                "layout capture timed out before dumpLayout",
                "uitest dumpLayout",
                None,
                timed_out=True,
            )
        try:
            shell_readonly(transport, argv, timeout=t_dump)
        except CommandExecutionError as exc:
            if getattr(exc, "timed_out", False) or exc.returncode is None:
                dump_timed_out = True
            raise

        t_recv = deadline.io_timeout() if deadline is not None else timeout
        if t_recv is None:
            dump_timed_out = True
            raise CommandExecutionError(
                "layout capture timed out before recv_file",
                "file recv",
                None,
                timed_out=True,
            )
        fd, local = tempfile.mkstemp(prefix="hu_layout_", suffix=".json")
        os.close(fd)
        transport.recv_file(remote, local, timeout=t_recv)
        captured_at = time.time()
        with open(local, encoding="utf-8") as file:
            raw = json.load(file)
        if save_raw_path:
            with open(save_raw_path, "w", encoding="utf-8") as file:
                json.dump(raw, file, ensure_ascii=False, indent=2)
        return raw, captured_at
    finally:
        _cleanup_remote_layout(transport, remote, timed_out=dump_timed_out)
        if local:
            try:
                os.unlink(local)
            except OSError:
                pass


def dump_ui_tree(
    transport,
    display_id=0,
    bundle_name=None,
    window_id=None,
    merge_windows=True,
    max_elements=200,
    save_raw_path=None,
    timeout=30.0,
    deadline=None,
):
    """Capture, parse, prune, and return the accessibility UI tree."""
    try:
        raw, _captured_at = _capture_raw_layout(
            transport,
            display_id=display_id,
            bundle_name=bundle_name,
            window_id=window_id,
            merge_windows=merge_windows,
            timeout=timeout,
            deadline=deadline,
            save_raw_path=save_raw_path,
        )
        elements, count, first_bundle, total_compacted = _prune_layout_meta(
            raw, max_elements=max_elements
        )
        return UITree(
            elements=elements,
            window_bundle=bundle_name or first_bundle,
            display_id=display_id,
            raw_node_count=count,
            total_elements=total_compacted,
        )
    except json.JSONDecodeError as exc:
        raise CommandExecutionError(f"invalid uitest layout JSON: {exc}") from exc


@dataclass(frozen=True)
class QueryNode:
    """Raw accessibility node preserved for semantic queries without display pruning."""

    node_index: int
    parent_index: Optional[int]
    element_type: str
    text: Optional[str]
    content: Optional[str]
    display_text: str
    description: str
    hint: str
    resource_id: str
    bounds: Rect
    orig_bounds: Optional[Rect]
    visible: Optional[bool]
    enabled: Optional[bool]
    clickable: Optional[bool]
    long_clickable: Optional[bool]
    scrollable: Optional[bool]
    checkable: Optional[bool]
    checked: Optional[bool]
    focused: Optional[bool]
    selected: Optional[bool]
    clip: Optional[bool]
    opacity: Optional[float]
    bundle_name: str
    window_id: int
    display_id: Optional[int]
    effective_bundle_name: str
    effective_window_id: int
    effective_display_id: Optional[int]
    accessibility_id: str
    hashcode: str
    hierarchy: str
    editable: Optional[bool]
    read_only: Optional[bool]
    password: Optional[bool]
    multiline: Optional[bool]
    input_type: Optional[str]
    present_attrs: frozenset[str]


@dataclass
class QueryTree:
    """Unpruned semantic query tree from a single dumpLayout capture."""

    nodes: list[QueryNode]
    raw_node_count: int
    valid: bool = True
    invalid_reason: Optional[str] = None
    shell_only: bool = False
    raw_payload: Optional[dict] = None
    captured_at: Optional[float] = None

    def node(self, node_index: int) -> QueryNode:
        return self.nodes[node_index]

    def ancestors(self, node_index: int) -> list[QueryNode]:
        """Return ancestors from nearest parent up to root."""
        chain: list[QueryNode] = []
        current = self.nodes[node_index].parent_index
        while current is not None:
            parent = self.nodes[current]
            chain.append(parent)
            current = parent.parent_index
        return chain


def _opt_bool(attrs: dict, key: str) -> Optional[bool]:
    if key not in attrs:
        return None
    val = attrs[key]
    if isinstance(val, bool):
        return val
    if val in (None, ""):
        return None
    low = str(val).strip().lower()
    if low == "true":
        return True
    if low == "false":
        return False
    return None


def _opt_int(attrs: dict, key: str) -> Optional[int]:
    if key not in attrs:
        return None
    val = attrs[key]
    if isinstance(val, bool) or val in (None, ""):
        return None
    try:
        return int(val)
    except (TypeError, ValueError):
        return None


def _opt_float(attrs: dict, key: str) -> Optional[float]:
    if key not in attrs:
        return None
    val = attrs[key]
    if isinstance(val, bool) or val in (None, ""):
        return None
    try:
        parsed = float(val)
    except (TypeError, ValueError):
        return None
    if parsed != parsed or parsed in (float("inf"), float("-inf")):
        return None
    return parsed


def _opt_str(attrs: dict, key: str) -> Optional[str]:
    if key not in attrs:
        return None
    val = attrs[key]
    if val is None:
        return None
    return str(val)


def _is_empty_shell_node(node: QueryNode, has_children: bool) -> bool:
    return (
        not has_children
        and node.element_type == ""
        and not node.bounds.is_valid
        and node.bundle_name == ""
        and node.window_id == 0
        and node.display_id is None
        and node.text in (None, "")
        and node.resource_id == ""
    )


def parse_query_tree(
    raw, *, retain_raw: bool = False, captured_at: Optional[float] = None
) -> QueryTree:
    """Parse raw dumpLayout JSON into an unpruned QueryTree with structural links."""
    if not isinstance(raw, dict):
        return QueryTree(
            nodes=[],
            raw_node_count=0,
            valid=False,
            invalid_reason="invalid_layout",
            captured_at=captured_at,
        )
    root_attrs = raw.get("attributes")
    if not isinstance(root_attrs, dict):
        return QueryTree(
            nodes=[],
            raw_node_count=0,
            valid=False,
            invalid_reason="invalid_layout",
            captured_at=captured_at,
        )

    nodes: list[QueryNode] = []

    def walk(
        node_dict: dict,
        parent_index: Optional[int],
        parent_bundle: str,
        parent_window_id: int,
        parent_display_id: Optional[int],
    ) -> Optional[str]:
        if not isinstance(node_dict, dict):
            return "invalid_layout"
        attrs = node_dict.get("attributes")
        if not isinstance(attrs, dict):
            return "invalid_layout"
        children = node_dict.get("children", [])
        if children is None:
            children = []
        if not isinstance(children, list):
            return "invalid_layout"

        raw_window = _safe_int(
            attrs.get("hostWindowId") or attrs.get("windowId") or 0, 0
        )
        eff_window = raw_window if raw_window > 0 else parent_window_id

        raw_bundle = str(attrs.get("bundleName") or "")
        # Crossing into a new non-zero window boundary must not inherit an unrelated bundle.
        if raw_window > 0 and parent_window_id > 0 and raw_window != parent_window_id:
            inherited_bundle = ""
        else:
            inherited_bundle = parent_bundle
        eff_bundle = raw_bundle or inherited_bundle

        raw_display = _opt_int(attrs, "displayId")
        eff_display = raw_display if raw_display is not None else parent_display_id

        text_val = _opt_str(attrs, "text")
        content_val = _opt_str(attrs, "content")
        if text_val:
            display_text = text_val
        elif content_val:
            display_text = content_val
        else:
            display_text = ""

        orig_bounds_str = attrs.get("origBounds")
        orig_bounds = parse_bounds(orig_bounds_str) if isinstance(orig_bounds_str, str) else None

        input_type = _opt_str(attrs, "inputType")
        if input_type == "":
            input_type = None

        node_idx = len(nodes)
        qnode = QueryNode(
            node_index=node_idx,
            parent_index=parent_index,
            element_type=str(attrs.get("type") or attrs.get("className") or ""),
            text=text_val,
            content=content_val,
            display_text=display_text,
            description=str(attrs.get("description") or attrs.get("accessibilityText") or ""),
            hint=str(attrs.get("hint") or ""),
            resource_id=str(attrs.get("id") or attrs.get("resourceId") or attrs.get("key") or ""),
            bounds=parse_bounds(attrs.get("bounds", "")),
            orig_bounds=orig_bounds,
            visible=_opt_bool(attrs, "visible"),
            enabled=_opt_bool(attrs, "enabled"),
            clickable=_opt_bool(attrs, "clickable"),
            long_clickable=_opt_bool(attrs, "longClickable"),
            scrollable=_opt_bool(attrs, "scrollable"),
            checkable=_opt_bool(attrs, "checkable"),
            checked=_opt_bool(attrs, "checked"),
            focused=_opt_bool(attrs, "focused"),
            selected=_opt_bool(attrs, "selected"),
            clip=_opt_bool(attrs, "clip"),
            opacity=_opt_float(attrs, "opacity"),
            bundle_name=raw_bundle,
            window_id=raw_window,
            display_id=raw_display,
            effective_bundle_name=eff_bundle,
            effective_window_id=eff_window,
            effective_display_id=eff_display,
            accessibility_id=str(attrs.get("accessibilityId") or ""),
            hashcode=str(attrs.get("hashcode") or ""),
            hierarchy=str(attrs.get("hierarchy") or ""),
            editable=_opt_bool(attrs, "editable"),
            read_only=_opt_bool(attrs, "readOnly"),
            password=_opt_bool(attrs, "password"),
            multiline=_opt_bool(attrs, "multiline"),
            input_type=input_type,
            present_attrs=frozenset(str(k) for k in attrs.keys()),
        )
        nodes.append(qnode)
        for child in children:
            err = walk(child, node_idx, eff_bundle, eff_window, eff_display)
            if err:
                return err
        return None

    err = walk(raw, None, "", 0, None)
    if err or not nodes:
        return QueryTree(
            nodes=[],
            raw_node_count=len(nodes),
            valid=False,
            invalid_reason=err or "invalid_layout",
            captured_at=captured_at,
        )

    root_children = raw.get("children") or []
    shell_only = len(nodes) == 1 and _is_empty_shell_node(nodes[0], bool(root_children))
    return QueryTree(
        nodes=nodes,
        raw_node_count=len(nodes),
        valid=True,
        invalid_reason=None,
        shell_only=shell_only,
        raw_payload=raw if retain_raw else None,
        captured_at=captured_at,
    )


def dump_query_tree(
    transport,
    *,
    display_id: int = 0,
    bundle_name: Optional[str] = None,
    window_id: Optional[int] = None,
    merge_windows: bool = True,
    timeout: float = 30.0,
    deadline=None,
    retain_raw: bool = False,
) -> QueryTree:
    """Capture and parse an unpruned QueryTree without modifying caller refs."""
    try:
        raw, captured_at = _capture_raw_layout(
            transport,
            display_id=display_id,
            bundle_name=bundle_name,
            window_id=window_id,
            merge_windows=merge_windows,
            timeout=timeout,
            deadline=deadline,
        )
        return parse_query_tree(raw, retain_raw=retain_raw, captured_at=captured_at)
    except json.JSONDecodeError:
        return QueryTree(
            nodes=[],
            raw_node_count=0,
            valid=False,
            invalid_reason="invalid_layout",
            captured_at=time.time(),
        )


def dump_ui_and_query_tree(
    transport,
    *,
    display_id: int = 0,
    bundle_name: Optional[str] = None,
    window_id: Optional[int] = None,
    merge_windows: bool = True,
    max_elements: int = 200,
    timeout: float = 30.0,
    deadline=None,
    retain_raw: bool = False,
) -> tuple[UITree, QueryTree]:
    """Capture a single layout and parse both pruned UITree and unpruned QueryTree."""
    try:
        raw, captured_at = _capture_raw_layout(
            transport,
            display_id=display_id,
            bundle_name=bundle_name,
            window_id=window_id,
            merge_windows=merge_windows,
            timeout=timeout,
            deadline=deadline,
        )
        elements, count, first_bundle, total_compacted = _prune_layout_meta(
            raw,
            max_elements=max_elements,
            scope_display_id=display_id,
            scope_bundle_name=bundle_name,
            scope_window_id=window_id,
        )
        ui_tree = UITree(
            elements=elements,
            window_bundle=bundle_name or first_bundle,
            display_id=display_id,
            raw_node_count=count,
            total_elements=total_compacted,
        )
        query_tree = parse_query_tree(
            raw, retain_raw=retain_raw, captured_at=captured_at
        )
        return ui_tree, query_tree
    except json.JSONDecodeError as exc:
        raise CommandExecutionError(f"invalid uitest layout JSON: {exc}") from exc
