"""Computer-use toolkit for HarmonyOS PC, tablet, and phone."""

__version__ = "0.4.0"

from .adapters import AnthropicComputerAdapter, OpenAICUAAdapter
from .device import HarmonyDevice, connect
from .semantic import FailureCapture, Locator, LocatorSpec, SemanticReason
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
    "FailureCapture",
    "HarmonyDevice",
    "Locator",
    "LocatorSpec",
    "SemanticReason",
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
