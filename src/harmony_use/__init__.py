"""Computer-use toolkit for HarmonyOS PC, tablet, and phone."""

__version__ = "0.3.0"

from .adapters import AnthropicComputerAdapter, OpenAICUAAdapter
from .device import HarmonyDevice, connect
from .models import (
    DeviceType,
    Rect,
    DisplayInfo,
    DeviceInfo,
    WindowInfo,
    CursorInfo,
    UIElement,
    UITree,
    CoordinateMapper,
    Screenshot,
    SafetyConfig,
    ActionResult,
    AnnotatedScreenshot,
    ChangeResult,
    ClipboardInfo,
)

__all__ = [
    "AnthropicComputerAdapter",
    "OpenAICUAAdapter",
    "HarmonyDevice",
    "connect",
    "DeviceType",
    "Rect",
    "DisplayInfo",
    "DeviceInfo",
    "WindowInfo",
    "CursorInfo",
    "UIElement",
    "UITree",
    "CoordinateMapper",
    "Screenshot",
    "SafetyConfig",
    "ActionResult",
    "AnnotatedScreenshot",
    "ChangeResult",
    "ClipboardInfo",
    "__version__",
]
