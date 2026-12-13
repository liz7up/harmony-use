"""Anthropic computer-use tool adapter."""

from __future__ import annotations

from harmony_use.errors import ValidationError
from harmony_use.models import CoordinateMapper

from .keys import normalize_external_combo


class AnthropicComputerAdapter:
    """Execute Anthropic computer-use tool inputs against a HarmonyDevice."""

    def __init__(
        self,
        device,
        display_id: int = 0,
        max_width: int = 1280,
        tool_version: str = "computer_20251124",
    ):
        self.device = device
        self.display_id = display_id
        self.max_width = max_width
        self.tool_version = tool_version

    def _display(self):
        display = next(
            (d for d in self.device.displays() if d.display_id == self.display_id),
            None,
        )
        if display is None:
            raise ValidationError(f"display not found: {self.display_id}")
        return display

    def display_size(self) -> tuple[int, int]:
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
            "type": self.tool_version,
            "name": "computer",
            "display_width_px": width,
            "display_height_px": height,
            "display_number": self.display_id,
        }

    def _image(self, shot):
        return {
            "type": "image",
            "source": {
                "type": "base64",
                "media_type": shot.media_type,
                "data": shot.base64_data,
            },
        }

    def execute(self, tool_input: dict) -> list[dict]:
        action = tool_input.get("action")
        coord = tool_input.get("coordinate") or [0, 0]
        x, y = coord[0], coord[1]
        space = "screenshot"
        if action == "screenshot":
            shot = self.device.screenshot(self.display_id, self.max_width)
            return [self._image(shot)]
        if action in {
            "left_click",
            "right_click",
            "middle_click",
            "double_click",
            "triple_click",
            "mouse_move",
            "left_click_drag",
            "left_mouse_down",
            "left_mouse_up",
            "scroll",
            "zoom",
        }:
            self._ensure_mapper()
        if action in {
            "left_click",
            "right_click",
            "middle_click",
            "double_click",
            "triple_click",
        }:
            button = {
                "left_click": "left",
                "right_click": "right",
                "middle_click": "middle",
            }.get(action, "left")
            clicks = {"double_click": 2, "triple_click": 3}.get(action, 1)
            self.device.click(
                x,
                y,
                button=button,
                clicks=clicks,
                display_id=self.display_id,
                coord_space=space,
            )
        elif action == "mouse_move":
            self.device.hover(x, y, display_id=self.display_id, coord_space=space)
        elif action == "left_click_drag":
            start = tool_input.get("start_coordinate") or coord
            end = tool_input.get("end_coordinate") or coord
            self.device.drag(
                start[0],
                start[1],
                end[0],
                end[1],
                display_id=self.display_id,
                coord_space=space,
            )
        elif action == "left_mouse_down":
            self.device.mouse_down(x, y, display_id=self.display_id, coord_space=space)
        elif action == "left_mouse_up":
            self.device.mouse_up(x, y, display_id=self.display_id, coord_space=space)
        elif action == "scroll":
            direction = tool_input.get("scroll_direction") or tool_input.get(
                "direction", "down"
            )
            amount = int(tool_input.get("scroll_amount", tool_input.get("amount", 3)))
            self.device.scroll(
                x,
                y,
                direction=direction,
                amount=amount,
                display_id=self.display_id,
                coord_space=space,
            )
        elif action == "type":
            self.device.type_text(
                tool_input.get("text", ""), display_id=self.display_id
            )
        elif action == "key":
            self.device.press_key(
                normalize_external_combo(
                    tool_input.get("text") or tool_input.get("keys") or ""
                ),
                display_id=self.display_id,
            )
        elif action == "hold_key":
            if "duration" in tool_input:
                duration_ms = int(round(float(tool_input["duration"]) * 1000))
            else:
                duration_ms = int(tool_input.get("duration_ms", 500))
            self.device.hold_key(
                normalize_external_combo(
                    tool_input.get("text") or tool_input.get("keys") or ""
                ),
                duration_ms=duration_ms,
                display_id=self.display_id,
            )
        elif action == "wait":
            self.device.wait(
                float(tool_input.get("duration", tool_input.get("seconds", 1)))
            )
        elif action == "cursor_position":
            cursor = self.device.cursor()
            if cursor is None:
                return [{"type": "text", "text": "cursor unavailable"}]
            logical_x, logical_y = cursor.x, cursor.y
            mapper = self.device._last_mappers.get(self.display_id)
            if mapper is not None:
                logical_x, logical_y = mapper.to_logical(cursor.x, cursor.y)
            else:
                try:
                    display = next(
                        item
                        for item in self.device.displays()
                        if item.display_id == self.display_id
                    )
                    logical_w, logical_h = self.display_size()
                    logical_x = int(round(cursor.x * logical_w / display.width))
                    logical_y = int(round(cursor.y * logical_h / display.height))
                except Exception:
                    pass
            return [{"type": "text", "text": f"({logical_x}, {logical_y})"}]
        elif action == "zoom":
            region = tool_input.get("region") or [x, y, x + 100, y + 100]
            prev_mapper = self.device._last_mappers.get(self.display_id)
            try:
                shot = self.device.zoom_screenshot(
                    region[0],
                    region[1],
                    region[2] - region[0],
                    region[3] - region[1],
                    display_id=self.display_id,
                    coord_space="screenshot",
                    max_width=self.max_width,
                )
            finally:
                if prev_mapper is not None:
                    self.device._last_mappers[self.display_id] = prev_mapper
            return [self._image(shot)]
        else:
            raise ValueError(f"unsupported computer action: {action}")
        shot = self.device.screenshot(self.display_id, self.max_width)
        return [self._image(shot)]
