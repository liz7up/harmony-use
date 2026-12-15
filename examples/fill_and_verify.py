"""Demonstrate Locator.fill whole-value echo verification and non-retry failure handling."""

import argparse
import json

from _example_transport import ExampleTransport

from harmony_use import HarmonyDevice, SafetyConfig, connect
from harmony_use.errors import ActionError


class _ScriptedFillTransport(ExampleTransport):
    """In-memory scripted transport that updates field state on uitest input."""

    def __init__(self):
        super().__init__()
        self.field_text = ""

    def shell(self, argv, timeout=30.0, check=True, retry_on_disconnect=False):
        argv = [str(part) for part in argv]
        if argv[:3] == ["uitest", "uiInput", "text"]:
            self.field_text = argv[3]
        return super().shell(argv, timeout=timeout, check=check)

    def recv_file(self, remote_path, local_path, timeout=30.0, retry_on_disconnect=True):
        if "hu_layout" in remote_path:
            field = {
                "attributes": {
                    "type": "TextInput",
                    "text": self.field_text,
                    "hint": "Search",
                    "id": "search",
                    "bounds": "[100,220][500,290]",
                    "clickable": "true",
                    "scrollable": "true",
                    "enabled": "true",
                    "visible": "true",
                    "focused": "true",
                    "opacity": "1.000000",
                    "accessibilityId": "11",
                    "hashcode": "12:11",
                    "hierarchy": "0/0/1",
                },
                "children": [],
            }
            root = {
                "attributes": {
                    "type": "root",
                    "bundleName": "com.example.demo",
                    "hostWindowId": "12",
                    "displayId": "0",
                    "bounds": "[0,0][3120,2080]",
                    "visible": "true",
                    "enabled": "true",
                },
                "children": [field],
            }
            with open(local_path, "w", encoding="utf-8") as file:
                json.dump(
                    {
                        "attributes": {
                            "type": "",
                            "bounds": "[0,0][0,0]",
                            "opacity": "",
                            "hostWindowId": "",
                            "displayId": "",
                        },
                        "children": [root],
                    },
                    file,
                )
            return
        super().recv_file(remote_path, local_path, timeout=timeout)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true", help="run scripted offline echo demo")
    mode.add_argument("--target", help="preview against a live HDC device (dry_run=True)")
    args = parser.parse_args()

    if args.dry_run:
        # Scripted in-memory instance only: safe to set dry_run=False offline.
        device = HarmonyDevice(_ScriptedFillTransport(), SafetyConfig(dry_run=False))
        loc = device.locator(
            element_type="TextInput",
            hint="Search",
            bundle_name="com.example.demo",
            window_id=12,
        )
        res = loc.fill("方案A12", mode="uitest", timeout_s=5.0)
        print("Offline fill verified:", res.ok, res.verified, res.dispatch)
        again = loc.fill("方案A12", mode="uitest", timeout_s=5.0)
        print("Idempotent re-fill:", again.reason, "changed=", again.changed)
        return

    # Live target always stays dry_run=True in this example.
    device = connect(args.target, safety=SafetyConfig(dry_run=True))
    loc = device.locator(element_type="TextInput")
    try:
        res = loc.fill("方案A12", mode="auto", timeout_s=5.0)
        print("Live preview:", res.to_dict())
    except ActionError as exc:
        print("Live preview stopped:", exc.result.to_dict())


if __name__ == "__main__":
    main()
