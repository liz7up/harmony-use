"""OpenAI computer-use-preview reference loop for harmony-use.

Run offline with:

    PYTHONPATH=src python3 examples/openai_cua.py --dry-run
"""

from __future__ import annotations

import argparse
import json

from _example_transport import ExampleTransport

from harmony_use import HarmonyDevice, OpenAICUAAdapter, connect
from harmony_use.models import SafetyConfig


def build_adapter(args):
    if args.dry_run:
        device = HarmonyDevice(ExampleTransport(), SafetyConfig(dry_run=True))
    else:
        device = connect(args.target, args.hdc, SafetyConfig(dry_run=False))
    return OpenAICUAAdapter(device, display_id=args.display, max_width=args.max_width)


def print_result_summary(result):
    if result.get("type") == "computer_screenshot":
        print(f"image_url: {len(result['image_url'])} chars")
    else:
        print(json.dumps(result, indent=2))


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
    print("OpenAI computer-use tool definition:")
    print(json.dumps(adapter.tool_definition(), indent=2))

    print("\n1. Capture the initial screenshot:")
    print_result_summary(adapter.execute({"type": "screenshot"}))

    print("\n2. Preview click:" if args.dry_run else "\n2. Send a real click:")
    print_result_summary(
        adapter.execute({"type": "click", "x": 100, "y": 100, "button": "left"})
    )

    print(
        "\nOfficial SDK integration shape:\n"
        "  response = openai_client.responses.create(..., tools=[adapter.tool_definition()])\n"
        "  for item in response.output:\n"
        "      if item.type == 'computer_call':\n"
        "          result = adapter.execute(item.action)\n"
        "          # submit result as computer_call_output in the next Responses API call\n"
        "The OpenAI SDK is intentionally optional; this script runs without it."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
