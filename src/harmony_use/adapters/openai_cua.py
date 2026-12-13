"""OpenAI computer-use-preview adapter."""

from __future__ import annotations

from harmony_use.errors import ValidationError
from harmony_use.models import CoordinateMapper

from .keys import normalize_external_combo


class OpenAICUAAdapter:
    """Execute OpenAI CUA actions against a HarmonyDevice."""

    def __init__(
        self,
        device,
        display_id: int = 0,
        max_width: int = 1280,
        environment: str = "linux",
    ):
        self.device = device
        self.display_id = display_id
        self.max_width = max_width
        self.environment = environment

    def _display(self):
        display = next(
            (d for d in self.device.displays() if d.display_id == self.display_id),
            None,
        )
        if display is None:
            raise ValidationError(f"display not found: {self.display_id}")
        return display

    def display_size(self):
        display = self._display()
        scale = min(1.0, self.max_width / display.width)
        return int(display.width * scale), int(display.height * scale)

    def _ensure_mapper(self):
        if self.display_id not in self.device._last_mappers:
            display = self._display()
            logical_w, logical_h = self.display_size()
            self.device._last_mappers[self.display_id] = CoordinateMapper(
                display.width, display.height, logical_w, logical_h
            )

    def tool_definition(self) -> dict:
        width, height = self.display_size()
        return {
            "type": "computer_use_preview",
            "display_width": width,
            "display_height": height,
            "environment": self.environment,
        }

    def _response(self, shot):
        return {
            "type": "computer_screenshot",
            "image_url": f"data:{shot.media_type};base64,{shot.base64_data}",
        }

    def execute(self, action: dict, include_screenshot: bool = True) -> dict:
        kind = action.get("type") or action.get("action")
        x = int(action.get("x", 0))
        y = int(action.get("y", 0))
        if kind == "screenshot":
            return self._response(
                self.device.screenshot(self.display_id, self.max_width)
            )
        if kind in {"click", "double_click", "move", "drag", "scroll"}:
            self._ensure_mapper()
        if kind == "click":
            button = action.get("button", "left")
            if button == "wheel":
                button = "middle"
            self.device.click(
                x,
                y,
                button=button,
                display_id=self.display_id,
                coord_space="screenshot",
            )
        elif kind == "double_click":
            self.device.click(
                x, y, clicks=2, display_id=self.display_id, coord_space="screenshot"
            )
        elif kind == "move":
            self.device.hover(
                x, y, display_id=self.display_id, coord_space="screenshot"
            )
        elif kind == "drag":
            path = action.get("path") or []
            if len(path) >= 2:
                start, end = path[0], path[-1]
                sx = start["x"] if isinstance(start, dict) else start[0]
                sy = start["y"] if isinstance(start, dict) else start[1]
                ex = end["x"] if isinstance(end, dict) else end[0]
                ey = end["y"] if isinstance(end, dict) else end[1]
                self.device.drag(
                    sx, sy, ex, ey, display_id=self.display_id, coord_space="screenshot"
                )
        elif kind == "scroll":
            scroll_y = int(action.get("scroll_y", 0))
            scroll_x = int(action.get("scroll_x", 0))
            if scroll_y:
                self.device.scroll(
                    x,
                    y,
                    direction="down" if scroll_y > 0 else "up",
                    amount=max(1, abs(scroll_y) // 100 or 1),
                    display_id=self.display_id,
                    coord_space="screenshot",
                )
            if scroll_x:
                self.device.scroll(
                    x,
                    y,
                    direction="right" if scroll_x > 0 else "left",
                    amount=max(1, abs(scroll_x) // 100 or 1),
                    display_id=self.display_id,
                    coord_space="screenshot",
                )
        elif kind == "type":
            self.device.type_text(action.get("text", ""), display_id=self.display_id)
        elif kind == "keypress":
            self.device.press_key(
                normalize_external_combo(action.get("keys", [])),
                display_id=self.display_id,
            )
        elif kind == "wait":
            self.device.wait(
                float(action.get("ms", action.get("seconds", 1)))
                / (1000 if "ms" in action else 1)
            )
        else:
            raise ValueError(f"unsupported CUA action: {kind}")
        if include_screenshot:
            return self._response(
                self.device.screenshot(self.display_id, self.max_width)
            )
        return {"ok": True, "action": kind}
