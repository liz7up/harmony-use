"""Shared data models for harmony-use."""

from __future__ import annotations

import base64
from dataclasses import dataclass, field
from enum import Enum
from typing import Optional


class DeviceType(str, Enum):
    PC = "pc"
    TABLET = "tablet"
    PHONE = "phone"
    OTHER = "other"


@dataclass
class Rect:
    x: int
    y: int
    width: int
    height: int

    @property
    def x2(self) -> int:
        return self.x + self.width

    @property
    def y2(self) -> int:
        return self.y + self.height

    @property
    def center(self) -> tuple[int, int]:
        return (self.x + self.width // 2, self.y + self.height // 2)

    @property
    def area(self) -> int:
        return max(0, self.width) * max(0, self.height)

    @property
    def is_valid(self) -> bool:
        return self.width > 0 and self.height > 0

    def key(self) -> tuple[int, int, int, int]:
        return (self.x, self.y, self.width, self.height)

    def to_dict(self) -> dict:
        return {
            "x": self.x,
            "y": self.y,
            "width": self.width,
            "height": self.height,
        }


@dataclass
class DisplayInfo:
    display_id: int
    width: int
    height: int
    density: float = 1.0
    rotation: int = 0
    name: str = ""


@dataclass
class DeviceInfo:
    target: str
    device_type: DeviceType
    model: str
    api_version: str
    os_name: str
    displays: list[DisplayInfo] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "target": self.target,
            "device_type": self.device_type.value,
            "model": self.model,
            "api_version": self.api_version,
            "os_name": self.os_name,
            "displays": [d.__dict__ for d in self.displays],
        }


@dataclass
class WindowInfo:
    name: str
    display_id: int
    pid: int
    window_id: int
    window_type: int
    mode: int
    z_order: int
    rect: Rect
    visible: bool
    focused: bool = False
    highlighted: bool = False

    def to_dict(self) -> dict:
        data = self.__dict__.copy()
        data["rect"] = self.rect.to_dict()
        return data


@dataclass
class CursorInfo:
    x: int
    y: int
    window_id: int
    pid: int
    visible: bool = True
    has_pointer: bool = True


@dataclass
class UIElement:
    ref: int
    element_type: str
    text: str
    description: str
    hint: str
    resource_id: str
    bounds: Rect
    clickable: bool
    long_clickable: bool
    scrollable: bool
    checkable: bool
    checked: bool
    enabled: bool
    focused: bool
    selected: bool
    bundle_name: str = ""
    window_id: int = 0

    def to_dict(self) -> dict:
        data = self.__dict__.copy()
        data["bounds"] = self.bounds.to_dict()
        return data


@dataclass
class UITree:
    elements: list[UIElement]
    window_bundle: str = ""
    display_id: int = 0
    raw_node_count: int = 0
    total_elements: Optional[int] = None

    @property
    def truncated(self) -> bool:
        return bool(
            self.total_elements is not None and self.total_elements > len(self.elements)
        )

    def get(self, ref: int) -> UIElement:
        for element in self.elements:
            if element.ref == ref:
                return element
        raise KeyError(f"element ref not found: {ref}")

    def find(
        self,
        text=None,
        element_type=None,
        resource_id=None,
        clickable=None,
        exact=False,
    ) -> list[UIElement]:
        result = []
        for element in self.elements:
            if text is not None:
                values = (element.text, element.description, element.hint)
                if exact:
                    matched = text in values
                else:
                    matched = any(text in value for value in values)
                if not matched:
                    continue
            if element_type is not None and element.element_type != element_type:
                continue
            if resource_id is not None and element.resource_id != resource_id:
                continue
            if clickable is not None and element.clickable != clickable:
                continue
            result.append(element)
        return result

    def to_compact_text(self, max_elements: Optional[int] = 150) -> str:
        bundle = self.window_bundle or "unknown"
        shown = self.elements if max_elements is None else self.elements[:max_elements]
        total_compact = max(self.total_elements or 0, len(self.elements))
        is_truncated = self.truncated or len(shown) < total_compact
        trunc_tag = ", truncated" if is_truncated else ""
        lines = [
            f"Window: {bundle} (display {self.display_id}, "
            f"{len(shown)}/{total_compact} compact, {self.raw_node_count} raw nodes{trunc_tag})"
        ]
        distinct_scopes = {
            (element.window_id, element.bundle_name)
            for element in shown
            if element.window_id or element.bundle_name
        }
        multi_window = len(distinct_scopes) > 1
        current_scope = None
        for element in shown:
            if multi_window:
                scope = (element.window_id, element.bundle_name)
                if scope != current_scope:
                    current_scope = scope
                    scope_bundle = element.bundle_name or "unknown"
                    lines.append(f"--- Window {element.window_id}: {scope_bundle} ---")
            parts = []
            if element.text:
                parts.append(f"text={element.text!r}")
            if element.description:
                parts.append(f"desc={element.description!r}")
            if element.hint:
                parts.append(f"hint={element.hint!r}")
            if element.resource_id:
                parts.append(f"id={element.resource_id!r}")
            for flag, active in (
                ("clickable", element.clickable),
                ("scrollable", element.scrollable),
                ("focused", element.focused),
                ("checked", element.checked),
                ("selected", element.selected),
                ("disabled", not element.enabled),
            ):
                if active:
                    parts.append(flag)
            rect = element.bounds
            lines.append(
                f"[{element.ref}] {element.element_type} "
                f"({rect.x},{rect.y},{rect.width}x{rect.height}) {' '.join(parts)}".rstrip()
            )
        if is_truncated:
            lines.append(
                f"... truncated at {len(shown)} of {total_compact} compact elements "
                f"({self.raw_node_count} raw); raise --max-elements (or use 0 for unlimited)"
            )
        return "\n".join(lines)

    def to_dict(self) -> dict:
        return {
            "elements": [element.to_dict() for element in self.elements],
            "window_bundle": self.window_bundle,
            "display_id": self.display_id,
            "raw_node_count": self.raw_node_count,
            "total_elements": max(self.total_elements or 0, len(self.elements)),
            "truncated": self.truncated,
        }


@dataclass
class CoordinateMapper:
    physical_width: int
    physical_height: int
    logical_width: int
    logical_height: int
    offset_x: int = 0
    offset_y: int = 0

    @property
    def scale_x(self) -> float:
        if not self.logical_width:
            return 1.0
        return self.physical_width / self.logical_width

    @property
    def scale_y(self) -> float:
        if not self.logical_height:
            return 1.0
        return self.physical_height / self.logical_height

    def to_physical(self, x, y) -> tuple[int, int]:
        px = self.offset_x + int(round(x * self.scale_x))
        py = self.offset_y + int(round(y * self.scale_y))
        return (
            max(self.offset_x, min(self.offset_x + self.physical_width - 1, px)),
            max(self.offset_y, min(self.offset_y + self.physical_height - 1, py)),
        )

    def to_logical(self, x, y) -> tuple[int, int]:
        lx = int(round((x - self.offset_x) / self.scale_x))
        ly = int(round((y - self.offset_y) / self.scale_y))
        return (
            max(0, min(self.logical_width - 1, lx)),
            max(0, min(self.logical_height - 1, ly)),
        )

    def to_dict(self) -> dict:
        return self.__dict__.copy()


@dataclass
class Screenshot:
    data: bytes
    media_type: str
    width: int
    height: int
    physical_width: int
    physical_height: int
    display_id: int
    mapper: CoordinateMapper
    path: Optional[str] = None

    @property
    def base64_data(self) -> str:
        return base64.b64encode(self.data).decode("ascii")

    def save(self, path):
        with open(path, "wb") as file:
            file.write(self.data)
        self.path = path
        return path


@dataclass
class SafetyConfig:
    blocked_keycodes: frozenset = frozenset({2076, 2077, 18, 2600})
    allow_blocked_keys: bool = False
    hitl_guard: bool = False
    dry_run: bool = False
    allow_device_admin: bool = False


@dataclass
class ActionResult:
    ok: bool
    action: str
    detail: dict

    def to_dict(self) -> dict:
        return {"ok": self.ok, "action": self.action, "detail": self.detail}


@dataclass
class AnnotatedScreenshot:
    screenshot: Screenshot
    ui_tree: UITree
    drawn_refs: list[int]

    @property
    def legend_text(self) -> str:
        refs = set(self.drawn_refs)
        filtered = [e for e in self.ui_tree.elements if e.ref in refs]
        bundle = self.ui_tree.window_bundle or "unknown"
        lines = [
            f"Window: {bundle} (display {self.ui_tree.display_id}, "
            f"{len(self.ui_tree.elements)}/{self.ui_tree.raw_node_count} nodes)"
        ]
        for element in filtered:
            parts = []
            if element.text:
                parts.append(f"text={element.text!r}")
            if element.description:
                parts.append(f"desc={element.description!r}")
            if element.hint:
                parts.append(f"hint={element.hint!r}")
            if element.resource_id:
                parts.append(f"id={element.resource_id!r}")
            for flag, active in (
                ("clickable", element.clickable),
                ("scrollable", element.scrollable),
                ("focused", element.focused),
                ("checked", element.checked),
                ("selected", element.selected),
                ("disabled", not element.enabled),
            ):
                if active:
                    parts.append(flag)
            rect = element.bounds
            lines.append(
                f"[{element.ref}] {element.element_type} "
                f"({rect.x},{rect.y},{rect.width}x{rect.height}) {' '.join(parts)}".rstrip()
            )
        return "\n".join(lines)

    def to_dict(self) -> dict:
        shot = self.screenshot
        return {
            "width": shot.width,
            "height": shot.height,
            "physical_width": shot.physical_width,
            "physical_height": shot.physical_height,
            "display_id": shot.display_id,
            "media_type": shot.media_type,
            "bytes": len(shot.data),
            "mapper": shot.mapper.to_dict(),
            "drawn_refs": list(self.drawn_refs),
            "element_count": len(self.ui_tree.elements),
        }


@dataclass
class ChangeResult:
    changed: bool
    diff_ratio: float
    elapsed_s: float
    polls: int
    screenshot: Optional[Screenshot] = None

    def to_dict(self) -> dict:
        result = {
            "changed": self.changed,
            "diff_ratio": self.diff_ratio,
            "elapsed_s": self.elapsed_s,
            "polls": self.polls,
        }
        if self.screenshot is not None:
            result["screenshot"] = {
                "width": self.screenshot.width,
                "height": self.screenshot.height,
                "physical_width": self.screenshot.physical_width,
                "physical_height": self.screenshot.physical_height,
                "display_id": self.screenshot.display_id,
            }
        return result


@dataclass
class ClipboardInfo:
    owner: str
    timestamp: str
    mime_types: list[str]
    record_count: int
    source_device: str = ""

    def to_dict(self) -> dict:
        return self.__dict__.copy()
