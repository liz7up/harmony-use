"""Accessibility-layout capture and pruning."""

from __future__ import annotations

import json
import os
import tempfile
import uuid

from harmony_use.errors import CommandExecutionError, ElementNotFoundError
from harmony_use.models import Rect, UIElement, UITree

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


def _prune_layout_meta(raw, max_elements=200, include_disabled=False):
    """Prune a raw accessibility tree and return bundle metadata."""
    elements = []
    raw_node_count = 0
    first_bundle = ""

    def walk(node, bundle="", window_id=0, depth=0, ancestor=None):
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
            if not duplicate:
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
            walk(child, node_bundle, node_window, depth + 1, child_ancestor)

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

    elements[:] = compacted[:max_elements]
    for index, element in enumerate(elements, start=1):
        element.ref = index
    return elements, raw_node_count, first_bundle


def prune_layout(raw, max_elements=200, include_disabled=False):
    """Prune a raw accessibility tree to meaningful interactive/semantic nodes.

    Returns ``(elements, raw_node_count)`` for compatibility with the public V0.1
    helper contract. Bundle propagation is retained internally by dump_ui_tree.
    """
    elements, count, _bundle = _prune_layout_meta(raw, max_elements, include_disabled)
    return elements, count


def dump_ui_tree(
    transport,
    display_id=0,
    bundle_name=None,
    window_id=None,
    merge_windows=True,
    max_elements=200,
    save_raw_path=None,
):
    """Capture, parse, prune, and return the accessibility UI tree."""
    remote = f"/data/local/tmp/hu_layout_{uuid.uuid4().hex}.json"
    argv = ["uitest", "dumpLayout", "-p", remote]
    if bundle_name:
        argv += ["-b", bundle_name]
    if window_id is not None:
        argv += ["-w", str(window_id)]
    argv += ["-d", str(display_id), "-m", "true" if merge_windows else "false"]
    local = None
    try:
        transport.shell(argv)
        fd, local = tempfile.mkstemp(prefix="hu_layout_", suffix=".json")
        os.close(fd)
        transport.recv_file(remote, local)
        with open(local, encoding="utf-8") as file:
            raw = json.load(file)
        if save_raw_path:
            with open(save_raw_path, "w", encoding="utf-8") as file:
                json.dump(raw, file, ensure_ascii=False, indent=2)
        elements, count, first_bundle = _prune_layout_meta(
            raw, max_elements=max_elements
        )
        return UITree(
            elements=elements,
            window_bundle=bundle_name or first_bundle,
            display_id=display_id,
            raw_node_count=count,
        )
    except json.JSONDecodeError as exc:
        raise CommandExecutionError(f"invalid uitest layout JSON: {exc}") from exc
    finally:
        transport.shell(["rm", "-f", remote], check=False)
        if local:
            try:
                os.unlink(local)
            except OSError:
                pass
