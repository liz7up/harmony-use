"""Anthropic computer-use reference loop for harmony-use.

Run offline with:

    PYTHONPATH=src python3 examples/anthropic_computer_use.py --dry-run
"""

from __future__ import annotations

import argparse
import json

from _example_transport import ExampleTransport

from harmony_use import AnthropicComputerAdapter, HarmonyDevice, connect
from harmony_use.models import SafetyConfig


def build_adapter(args):
    if args.dry_run:
        device = HarmonyDevice(ExampleTransport(), SafetyConfig(dry_run=True))
    else:
        device = connect(args.target, args.hdc, SafetyConfig(dry_run=False))
    return AnthropicComputerAdapter(
        device, display_id=args.display, max_width=args.max_width
    )


def print_block_summary(blocks):
    for block in blocks:
        if block.get("type") == "image":
            source = block["source"]
            print(f"image: {source['media_type']}, {len(source['data'])} base64 chars")
        else:
            print(f"text: {block.get('text', '')}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        "--dry-run", action="store_true", help="use an offline in-memory device"
    )
    mode.add_argument("--target", help="live HDC target, sends a real click")
    parser.add_argument("--hdc", help="hdc executable for live use")
    parser.add_argument("--display", type=int, default=0)
    parser.add_argument("--max-width", type=int, default=1280)
    args = parser.parse_args()

    adapter = build_adapter(args)
    definition = adapter.tool_definition()
    print("Anthropic tool definition:")
    print(json.dumps(definition, indent=2))

    print("\n1. Capture the initial screenshot:")
    print_block_summary(adapter.execute({"action": "screenshot"}))

    print("\n2. Preview click:" if args.dry_run else "\n2. Send a real click:")
    print_block_summary(
        adapter.execute({"action": "left_click", "coordinate": [100, 100]})
    )

    print(
        "\nOfficial SDK integration shape:\n"
        "  tools = [adapter.tool_definition()]\n"
        "  response = anthropic_client.messages.create(..., tools=tools)\n"
        "  for block in response.content:\n"
        "      if block.type == 'tool_use' and block.name == 'computer':\n"
        "          result_blocks = adapter.execute(block.input)\n"
        "          # return result_blocks as the tool_result content in the next Messages call\n"
        "The Anthropic SDK is intentionally optional; this script runs without it."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
