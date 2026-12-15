"""Demonstrate container-scoped Locator.scroll_into_view with multi-step offline script."""

import argparse
import json

from _example_transport import ExampleTransport

from harmony_use import HarmonyDevice, SafetyConfig, connect


class _ScriptedScrollTransport(ExampleTransport):
    """In-memory scripted transport advancing a virtual list by one page per scroll."""

    def __init__(self):
        super().__init__()
        self.offset = 0

    def shell(self, argv, timeout=30.0, check=True, retry_on_disconnect=False):
        argv = [str(part) for part in argv]
        if argv[0] == "uinput" and "-s" in argv:
            self.offset += 3
        elif argv[:3] == ["uitest", "uiInput", "swipe"]:
            self.offset += 3
        return super().shell(argv, timeout=timeout, check=check)

    def recv_file(self, remote_path, local_path, timeout=30.0, retry_on_disconnect=True):
        if "hu_layout" in remote_path:
            items = []
            for idx in range(self.offset, self.offset + 5):
                y1 = 120 + (idx - self.offset) * 100
                items.append(
                    {
                        "attributes": {
                            "type": "ListItem",
                            "bounds": f"[100,{y1}][500,{y1 + 80}]",
                            "visible": "true",
                            "enabled": "true",
                            "clickable": "true",
                            "accessibilityId": f"item_{idx}",
                        },
                        "children": [
                            {
                                "attributes": {
                                    "type": "Text",
                                    "text": f"Item {idx:02d}",
                                    "bounds": f"[120,{y1 + 10}][460,{y1 + 70}]",
                                    "visible": "true",
                                    "enabled": "true",
                                },
                                "children": [],
                            }
                        ],
                    }
                )
            list_node = {
                "attributes": {
                    "type": "List",
                    "id": "rows",
                    "bounds": "[80,100][520,650]",
                    "visible": "true",
                    "enabled": "true",
                    "scrollable": "true",
                    "clip": "true",
                    "accessibilityId": "list_1",
                },
                "children": items,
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
                "children": [list_node],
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
    mode.add_argument("--dry-run", action="store_true", help="run scripted offline scroll demo")
    mode.add_argument("--target", help="plan scroll against a live HDC device (dry_run=True)")
    args = parser.parse_args()

    if args.dry_run:
        device = HarmonyDevice(_ScriptedScrollTransport(), SafetyConfig(dry_run=False))
        scope = dict(display_id=0, bundle_name="com.example.demo", window_id=12)
        rows = device.locator(resource_id="rows", scrollable=True, **scope)
        target = device.locator(text="Item 07", exact=True, **scope)
        res = target.scroll_into_view(container=rows, method="wheel", max_steps=5, timeout_s=15.0)
        print("Offline scroll found:", res.found, "steps=", res.steps, "method=", res.method)
        return

    device = connect(args.target, safety=SafetyConfig(dry_run=True))
    rows = device.locator(element_type="List", scrollable=True)
    target = device.locator(text="Item 07", exact=True)
    plan = target.scroll_into_view(container=rows)
    print("Live dry-run plan:", plan.to_dict())


if __name__ == "__main__":
    main()
