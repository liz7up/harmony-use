"""Unit tests for deadline propagation across CLI and Server transports."""

import socket
import struct
import threading
import time
import unittest
from unittest import mock

from harmony_use.errors import CommandExecutionError
from harmony_use.perception.a11y import dump_query_tree
from harmony_use.transport.base import CommandResult
from harmony_use.transport.hdc import HdcCliTransport
from harmony_use.transport.hdc_server import HDC_BANNER_PREFIX, HdcServerTransport


def _frame(payload: bytes) -> bytes:
    return struct.pack(">I", len(payload)) + payload


class DeadlineTransportTests(unittest.TestCase):
    def test_server_transport_slow_drip_respects_total_deadline(self):
        server_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        server_sock.bind(("127.0.0.1", 0))
        server_sock.listen(1)
        port = server_sock.getsockname()[1]
        stop = threading.Event()

        def serve():
            while not stop.is_set():
                try:
                    server_sock.settimeout(0.2)
                    conn, _ = server_sock.accept()
                except socket.timeout:
                    continue
                except OSError:
                    break
                with conn:
                    conn.sendall(_frame(HDC_BANNER_PREFIX + b"0000"))
                    try:
                        hdr = conn.recv(4)
                        if len(hdr) == 4:
                            ln = struct.unpack(">I", hdr)[0]
                            conn.recv(ln)
                        # Read command frame
                        hdr2 = conn.recv(4)
                        if len(hdr2) == 4:
                            ln2 = struct.unpack(">I", hdr2)[0]
                            conn.recv(ln2)
                            # Drip small frames slower than total deadline
                            for _ in range(10):
                                if stop.is_set():
                                    break
                                conn.sendall(_frame(b"chunk"))
                                time.sleep(0.05)
                    except OSError:
                        pass

        t = threading.Thread(target=serve, daemon=True)
        t.start()
        try:
            transport = HdcServerTransport(target="127.0.0.1:5555", port=port, connect_timeout=0.5)
            started = time.monotonic()
            with self.assertRaises(CommandExecutionError) as ctx:
                transport.shell_raw("echo slow", timeout=0.18)
            elapsed = time.monotonic() - started
            self.assertLess(elapsed, 0.45)
            self.assertIn("timed out", str(ctx.exception))
        finally:
            stop.set()
            server_sock.close()
            t.join(timeout=1.0)

    def test_cli_transport_reconnect_shares_single_deadline(self):
        with mock.patch("harmony_use.transport.hdc.discover_hdc", return_value="/usr/bin/hdc"):
            transport = HdcCliTransport(target="192.0.2.10:5555")

        timeouts = []

        def fake_run_local(argv, timeout=30.0):
            timeouts.append(timeout)
            if "tconn" in argv:
                time.sleep(0.06)
                return CommandResult(0, "ok", "")
            return CommandResult(1, "[Fail]Connect failed", "")

        with mock.patch.object(transport, "_run_local", side_effect=fake_run_local):
            transport.shell_raw("echo hi", timeout=0.2, check=False, retry_on_disconnect=True)

        self.assertEqual(len(timeouts), 3)
        self.assertAlmostEqual(timeouts[0], 0.2, delta=0.05)
        self.assertLessEqual(timeouts[1], 0.2)
        self.assertLess(timeouts[2], timeouts[0])
        self.assertGreaterEqual(timeouts[2], 0.001)

    def test_dump_query_tree_cleanup_error_does_not_mask_primary_error(self):
        transport = mock.Mock()
        transport.shell.side_effect = [
            CommandExecutionError("dump failed", "uitest dumpLayout", 1),
            CommandExecutionError("rm failed", "rm -f", 1),
        ]
        with self.assertRaisesRegex(CommandExecutionError, "dump failed"):
            dump_query_tree(transport, timeout=2.0)

    def test_remote_layout_reaper_on_timeout_targets_only_current_file_and_never_masks(self):
        # 1. Timeout on dumpLayout triggers bounded reaper targeting only this session's remote path
        transport = mock.MagicMock()
        dump_paths = []

        def shell_se(argv, **kwargs):
            if "dumpLayout" in argv:
                dump_paths.append(argv[argv.index("-p") + 1])
                raise CommandExecutionError("timed out", "uitest dumpLayout", None, timed_out=True)
            return CommandResult(0, "", "")

        transport.shell.side_effect = shell_se
        with self.assertRaises(CommandExecutionError) as ctx:
            dump_query_tree(transport, timeout=1.0)
        self.assertTrue(ctx.exception.timed_out)
        self.assertEqual(len(dump_paths), 1)
        reaper_calls = [
            call.args[0]
            for call in transport.shell.call_args_list
            if call.args[0][:2] == ["sh", "-c"]
        ]
        self.assertEqual(len(reaper_calls), 1)
        self.assertEqual(reaper_calls[0][-1], dump_paths[0])
        # Never runs wildcard rm over other sessions
        self.assertNotIn("*", " ".join(reaper_calls[0]))

        # 2. Reaper failure never masks the primary timeout/disconnect error
        transport2 = mock.MagicMock()
        transport2.shell.side_effect = [
            CommandExecutionError("timed out", "uitest dumpLayout", None, timed_out=True),
            CommandExecutionError("reaper disconnect", "sh", 1),
        ]
        with self.assertRaisesRegex(CommandExecutionError, "timed out"):
            dump_query_tree(transport2, timeout=1.0)

    def test_timeout_remote_cleanup_separate_one_second_bound(self):
        from tests.mock_transport import MockTransport

        t = MockTransport()
        shell = t.shell
        budgets = []

        def fail_dump(argv, **kw):
            if "dumpLayout" in argv:
                raise CommandExecutionError("timed out", timed_out=True)
            if argv[0] in {"sh", "rm"}:
                budgets.append(kw["timeout"])
            return shell(argv, **kw)

        with mock.patch.object(t, "shell", side_effect=fail_dump):
            with self.assertRaises(CommandExecutionError) as err:
                dump_query_tree(t, timeout=0.35)
        self.assertTrue(err.exception.timed_out)
        self.assertTrue(budgets and all(0 < b <= 1.0 for b in budgets), budgets)
