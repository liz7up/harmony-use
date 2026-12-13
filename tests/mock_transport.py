"""Programmable in-memory transport for offline tests."""

import json

from harmony_use.transport.base import CommandResult

from .fixtures import BM_A, BM_N, DMS, JPEG, LAYOUT, MMI_C, PARAMS, WMS


class MockTransport:
    transport_kind = "mock"
    fallback_reason = None

    def __init__(self, target="127.0.0.1:5555"):
        self.target = target
        self.calls = []
        self.last_input = 1000

    def list_targets(self):
        return [self.target]

    def host_command(self, argv, timeout=30.0, check=True, retry_on_disconnect=False, use_target=None):
        argv = [str(part) for part in argv]
        self.calls.append(["host", *argv])
        return CommandResult(0, "", "")

    def shell(self, argv, timeout=30.0, check=True, retry_on_disconnect=False):
        argv = [str(part) for part in argv]
        self.calls.append(argv)
        out = ""
        if argv[0] == "echo" and len(argv) > 1:
            out = " ".join(argv[1:]) + "\n"
        elif argv[:2] == ["sh", "-c"] and "const.product.devicetype" in argv[2]:
            out = PARAMS
        elif argv[:2] == ["hidumper", "-s"] and "DisplayManagerService" in argv:
            out = DMS
        elif argv[:2] == ["hidumper", "-s"] and "WindowManagerService" in argv:
            out = WMS
        elif (
            argv[:2] == ["hidumper", "-s"]
            and "MultimodalInput" in argv
            and "-c" in argv
        ):
            out = MMI_C
        elif (
            argv[:2] == ["hidumper", "-s"]
            and "MultimodalInput" in argv
            and "-L" in argv
        ):
            out = f"  Display 0, lastInputTime:{self.last_input}(us), [hour:1]\n"
        elif argv[:2] == ["hidumper", "-s"] and "PasteboardService" in argv:
            out = "Owner: com.example.app\nTimestamp: 2026-01-01 00:00:00\nMime types: text/plain\nRecord Count: 1\nsource device: local\n"
        elif argv[:3] == ["bm", "dump", "-a"]:
            out = BM_A
        elif argv[:3] == ["bm", "dump", "-n"]:
            out = BM_N
        return CommandResult(0, out, "")

    def shell_batch(self, cmds, timeout=30.0, retry_on_disconnect=False):
        import shlex

        results = []
        for cmd in cmds:
            if "const.product.devicetype" in cmd:
                argv = ["sh", "-c", cmd]
            else:
                argv = shlex.split(cmd)
            results.append(self.shell(argv, timeout=timeout, check=False))
        return results

    def shell_raw(self, cmd, timeout=30.0, check=True, retry_on_disconnect=False):
        import shlex

        return self.shell(shlex.split(cmd), timeout, check)

    def recv_file(self, remote_path, local_path, timeout=30.0, retry_on_disconnect=True):
        self.calls.append(["file", "recv", remote_path, local_path])
        if "hu_shot" in remote_path:
            with open(local_path, "wb") as file:
                file.write(JPEG)
        elif "hu_layout" in remote_path:
            with open(local_path, "w", encoding="utf-8") as file:
                json.dump(LAYOUT, file)

    def send_file(self, local_path, remote_path, timeout=30.0, retry_on_disconnect=False):
        self.calls.append(["file", "send", local_path, remote_path])
