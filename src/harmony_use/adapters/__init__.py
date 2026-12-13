"""Adapters for standard computer-use tool protocols."""

from .anthropic import AnthropicComputerAdapter
from .keys import normalize_external_combo, normalize_external_key
from .openai_cua import OpenAICUAAdapter

__all__ = [
    "AnthropicComputerAdapter",
    "OpenAICUAAdapter",
    "normalize_external_key",
    "normalize_external_combo",
]
