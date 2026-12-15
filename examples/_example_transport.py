"""Small offline transport shared by the adapter examples."""

import argparse
import base64
import json

from harmony_use import HarmonyDevice, SafetyConfig, connect
from harmony_use.transport.base import CommandResult

# A minimal valid 1x1 JPEG, sufficient for demonstrating adapter image plumbing.
PIXEL_JPEG = base64.b64decode(
    b"/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAP//////////////////////////////////////////////////////////////////////////////////////"
    b"////////////////////////////////////////////2wBDAf//////////////////////////////////////////////////////////////"
    b"////////////////////////////////////wAARCAABAAEDASIAAhEBAxEB/8QAFQABAQAAAAAAAAAAAAAAAAAAAAX/xAAUEAEAAAAAAAAA"
    b"AAAAAAAAAAAA/9oADAMBAAIQAxAAAAH/xAAUEAEAAAAAAAAAAAAAAAAAAAAA/9oACAEBAAEFAqf/xAAUEQEAAAAAAAAAAAAAAAAAAAAA"
    b"/9oACAEDAQE/ASP/xAAUEQEAAAAAAAAAAAAAAAAAAAAA/9oACAECAQE/ASP/xAAUEAEAAAAAAAAAAAAAAAAAAAAA/9oACAEBAAY/Al//"
    b"xAAUEAEAAAAAAAAAAAAAAAAAAAAA/9oACAEBAAE/IV//2gAMAwEAAgADAAAAEP/EABQRAQAAAAAAAAAAAAAAAAAAABD/2gAIAQMBAT8QH//E"
    b"ABQRAQAAAAAAAAAAAAAAAAAAABD/2gAIAQIBAT8QH//EABQQAQAAAAAAAAAAAAAAAAAAABD/2gAIAQEAAT8QH//Z"
)


class ExampleTransport:
    """In-memory transport used only when examples run with --dry-run."""

    target = "example-dry-run"
    transport_kind = "offline"

    def __init__(self):
        self.calls = []

    def list_targets(self):
        return [self.target]

    def shell(self, argv, timeout=30.0, check=True, retry_on_disconnect=False):
        argv = [str(part) for part in argv]
        self.calls.append(argv)
        if argv[0] == "echo":
            out = " ".join(argv[1:])
        elif "WindowManagerService" in argv:
            out = "Demo 0 10 12 1 1 0 2 0 [0 0 3120 2080]\nFocus window: 12\n"
        elif "PasteboardService" in argv:
            out = "Record Count: 0\n"
        elif argv[:2] == ["sh", "-c"] and "const.product.devicetype" in argv[2]:
            out = (
                "const.product.devicetype=2in1\n"
                "const.product.model=ExampleMateBook\n"
                "const.ohos.apiversion=26\n"
                "const.ohos.fullname=OpenHarmony-example\n"
            )
        elif "DisplayManagerService" in " ".join(argv):
            out = (
                "---------------- Screen ID: 0 ----------------\n"
                "Width: 3120\nHeight: 2080\nDensity: 1.9\nRotation: 0\n"
            )
        elif "MultimodalInput" in argv and "-L" in argv:
            out = "  Display 0, lastInputTime:1000(us)\n"
        elif "MultimodalInput" in argv and "-c" in argv:
            out = (
                "Cursor Info\n| hasDisplay | hasPointerDevice | lastPhysicalX | lastPhysicalY | pid | windowId |\n"
                "| 1 | 1 | 1560 | 1040 | 1 | 1 |\n"
            )
        else:
            out = ""
        return CommandResult(0, out, "")

    def recv_file(self, remote_path, local_path, timeout=30.0, retry_on_disconnect=True):
        if "hu_layout" in remote_path:
            button = {
                "attributes": {
                    "type": "Button",
                    "text": "Continue",
                    "id": "continue",
                    "bounds": "[100,100][300,180]",
                    "clickable": "true",
                    "enabled": "true",
                    "visible": "true",
                    "opacity": "1.000000",
                    "accessibilityId": "10",
                    "hashcode": "12:10",
                    "hierarchy": "0/0/0",
                },
                "children": [],
            }
            field = {
                "attributes": {
                    "type": "TextInput",
                    "text": "",
                    "hint": "Search",
                    "id": "search",
                    "bounds": "[100,220][500,290]",
                    "clickable": "true",
                    "scrollable": "true",
                    "enabled": "true",
                    "visible": "true",
                    "focused": "false",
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
                "children": [button, field],
            }
            shell = {
                "attributes": {
                    "type": "",
                    "bounds": "[0,0][0,0]",
                    "opacity": "",
                    "hostWindowId": "",
                    "displayId": "",
                },
                "children": [root],
            }
            with open(local_path, "w", encoding="utf-8") as file:
                json.dump(shell, file)
            return
        with open(local_path, "wb") as file:
            file.write(PIXEL_JPEG)

    def send_file(self, local_path, remote_path, timeout=30.0, retry_on_disconnect=False):
        self.calls.append(["file", "send", local_path, remote_path])


def example_device(description, *, text=False):
    """Require an explicit target and suppress input even during live reads."""
    parser = argparse.ArgumentParser(description=description)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        "--dry-run", action="store_true", help="use synthetic data offline"
    )
    mode.add_argument("--target", help="read from this HDC device")
    if text:
        parser.add_argument("--text", help="exact label to look for")
    args = parser.parse_args()
    if text and not args.text:
        if not args.dry_run:
            parser.error("provide --text for a live target")
        args.text = "Continue"
    safety = SafetyConfig(dry_run=True)
    if args.dry_run:
        return HarmonyDevice(ExampleTransport(), safety), args
    return connect(args.target, safety=safety), args
