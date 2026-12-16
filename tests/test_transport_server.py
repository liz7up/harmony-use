"""Offline tests for HdcServerTransport, port discovery, and transport factory."""

from __future__ import annotations

import os
import socket
import stat
import struct
import tempfile
import threading
import unittest
from unittest import mock

from harmony_use.errors import (
    CommandExecutionError,
    DeviceNotFoundError,
    TransportError,
    ValidationError,
)
from harmony_use.transport import (
    HdcCliTransport,
    HdcServerTransport,
    collect_candidate_ports,
    create_transport,
    discover_hdc_server,
    probe_hdc_banner,
    resolve_transport_mode,
)
from harmony_use.transport.hdc_server import (
    CMD_FILE_BEGIN,
    CMD_FILE_CHECK,
    CMD_FILE_DATA,
    CMD_FILE_FINISH,
    CMD_FILE_INIT,
    CMD_KERNEL_CHANNEL_CLOSE,
    CMD_KERNEL_WAKEUP_SLAVETASK,
    FILE_PAYLOAD_HEADER_SIZE,
    _decode_transfer_config,
    _decode_transfer_payload_header,
    _encode_transfer_config,
    _encode_transfer_payload_header,
    parse_hdc_server_ports,
)


def _recv_exact(sock: socket.socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            break
        buf.extend(chunk)
    return bytes(buf)


def _recv_frame(sock: socket.socket):
    hdr = _recv_exact(sock, 4)
    if len(hdr) < 4:
        return None
    length = struct.unpack(">I", hdr)[0]
    return _recv_exact(sock, length)


def _send_frame(sock: socket.socket, payload: bytes):
    sock.sendall(struct.pack(">I", len(payload)) + payload)


class FakeHdcServer:
    """In-process TCP mock speaking the verified HDC client<->server wire protocol."""

    def __init__(self, banner=b"OHOS HDC\x00\x00\x00X", targets=("127.0.0.1:5555",)):
        self.banner = banner
        self.targets = list(targets)
        self.files: dict[str, bytes] = {}
        self.requests: list[tuple[str, str]] = []
        self.echoed_banners: list[bytes] = []
        self.shell_handler = None
        self.drop_after_cmd = False
        self.handshake_hook = None
        self.global_cmd_handler = None
        self._conn_count = 0
        self._conn_lock = threading.Lock()
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind(("127.0.0.1", 0))
        self.port = self._sock.getsockname()[1]
        self._sock.listen(16)
        self._stop = False
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def close(self):
        self._stop = True
        try:
            self._sock.close()
        except OSError:
            pass
        self._thread.join(timeout=1.0)

    def _serve(self):
        self._sock.settimeout(0.1)
        while not self._stop:
            try:
                cli, _ = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            threading.Thread(target=self._handle, args=(cli,), daemon=True).start()

    def _handle(self, cli: socket.socket):
        try:
            cli.settimeout(2.0)
            with self._conn_lock:
                conn_idx = self._conn_count
                self._conn_count += 1
            if self.handshake_hook is not None and self.handshake_hook(cli, conn_idx):
                return
            hs_out = self.banner + b"\x11\x22\x33\x44" + b"\x00" * 28
            _send_frame(cli, hs_out)
            hs_in = _recv_frame(cli)
            if not hs_in or len(hs_in) < 44:
                return
            self.echoed_banners.append(hs_in[:12])
            connect_key = hs_in[12:44].split(b"\x00", 1)[0].decode("utf-8", errors="replace")
            cmd_frame = _recv_frame(cli)
            if cmd_frame is None:
                return
            cmd_text = cmd_frame.rstrip(b"\x00").decode("utf-8", errors="replace")
            self.requests.append((connect_key, cmd_text))

            if self.drop_after_cmd and cmd_text.startswith("shell "):
                # Simulate abrupt mid-flight disconnect via truncated frame
                cli.sendall(struct.pack(">I", 100) + b"partial")
                return

            if self.global_cmd_handler is not None and not cmd_text.startswith(("shell ", "file ")):
                if self.global_cmd_handler(cmd_text, cli):
                    return

            if cmd_text == "list targets":
                body = "\r\n".join(self.targets) + "\r\n" if self.targets else "[Empty]\r\n"
                _send_frame(cli, body.encode("utf-8"))
            elif cmd_text.startswith("tconn "):
                _send_frame(cli, b"Connect OK\r\n")
            elif cmd_text == "fport ls":
                _send_frame(cli, b"[Empty]\r\n")
            elif cmd_text.startswith("shell "):
                if self.shell_handler is not None:
                    resp = self.shell_handler(connect_key, cmd_text)
                    if isinstance(resp, bytes):
                        _send_frame(cli, resp)
                    elif isinstance(resp, list):
                        for item in resp:
                            _send_frame(cli, item)
                else:
                    _send_frame(cli, b"ok\r\n\r\n__HARMONY_USE_RC__:0\r\n")
            elif cmd_text.startswith("file recv "):
                self._handle_file_recv(cli, cmd_text)
            elif cmd_text.startswith("file send "):
                self._handle_file_send(cli, cmd_text)
            else:
                _send_frame(cli, f"handled:{cmd_text}\r\n".encode("utf-8"))
        except OSError:
            pass
        finally:
            try:
                cli.close()
            except OSError:
                pass

    def _handle_file_recv(self, cli: socket.socket, cmd_text: str):
        # Extract remote path (second-to-last token)
        tokens = cmd_text.split()
        remote_path = tokens[-2]
        local_path = tokens[-1]
        if remote_path not in self.files:
            _send_frame(
                cli,
                f"[Fail]Error opening file: no such file, path:{remote_path}\r\n".encode("utf-8"),
            )
            return
        data = self.files[remote_path]
        cfg = _encode_transfer_config(
            len(data), local_path, os.path.basename(remote_path), "/tmp/"
        )
        _send_frame(cli, struct.pack("<H", CMD_FILE_CHECK) + cfg)
        begin = _recv_frame(cli)
        if not begin or struct.unpack("<H", begin[:2])[0] != CMD_FILE_BEGIN:
            return
        if not data:
            hdr = _encode_transfer_payload_header(0, 0, 0, 0)
            _send_frame(cli, struct.pack("<H", CMD_FILE_DATA) + hdr)
        else:
            chunk_size = 64 * 1024
            for offset in range(0, len(data), chunk_size):
                chunk = data[offset : offset + chunk_size]
                hdr = _encode_transfer_payload_header(offset, len(chunk), len(chunk), 0)
                _send_frame(cli, struct.pack("<H", CMD_FILE_DATA) + hdr + chunk)
        fin = _recv_frame(cli)
        if fin and struct.unpack("<H", fin[:2])[0] == CMD_FILE_FINISH:
            _send_frame(cli, struct.pack("<H", CMD_FILE_FINISH) + b"\x00")
            _recv_frame(cli)  # CMD_KERNEL_CHANNEL_CLOSE

    def _handle_file_send(self, cli: socket.socket, cmd_text: str):
        init_tail = cmd_text[len("file send ") :].strip()
        if init_tail.startswith("remote "):
            init_tail = init_tail[len("remote ") :]
        _send_frame(cli, struct.pack("<H", CMD_FILE_INIT) + init_tail.encode("utf-8"))
        wakeup = _recv_frame(cli)
        if not wakeup or struct.unpack("<H", wakeup[:2])[0] != CMD_KERNEL_WAKEUP_SLAVETASK:
            return
        chk = _recv_frame(cli)
        if not chk or struct.unpack("<H", chk[:2])[0] != CMD_FILE_CHECK:
            return
        cfg = _decode_transfer_config(chk[2:])
        expected = cfg["file_size"]
        remote_path = cfg["path"]
        _send_frame(cli, struct.pack("<H", CMD_FILE_BEGIN) + b"\x05" + b"\x00" * 7)
        buf = bytearray(expected)
        received = 0
        while True:
            frame = _recv_frame(cli)
            if not frame or struct.unpack("<H", frame[:2])[0] != CMD_FILE_DATA:
                return
            idx, ctype, csize, _ = _decode_transfer_payload_header(
                frame[2 : 2 + FILE_PAYLOAD_HEADER_SIZE]
            )
            assert ctype == 0
            chunk = frame[2 + FILE_PAYLOAD_HEADER_SIZE : 2 + FILE_PAYLOAD_HEADER_SIZE + csize]
            buf[idx : idx + len(chunk)] = chunk
            received = max(received, idx + len(chunk))
            if expected == 0 or received >= expected:
                break
        self.files[remote_path] = bytes(buf)
        _send_frame(cli, struct.pack("<H", CMD_FILE_FINISH) + b"\x01")
        _recv_frame(cli)  # client CMD_FILE_FINISH
        _send_frame(cli, f"FileTransfer finish, Size:{expected}\r\n".encode("utf-8"))


class HdcServerTransportTests(unittest.TestCase):
    def setUp(self):
        self.server = FakeHdcServer()
        self.addCleanup(self.server.close)

    def make_fake_hdc_binary(self):
        directory = tempfile.TemporaryDirectory()
        path = os.path.join(directory.name, "hdc")
        with open(path, "w", encoding="utf-8") as f:
            f.write("#!/bin/sh\n")
        os.chmod(path, stat.S_IRWXU)
        self.addCleanup(directory.cleanup)
        return path

    def test_port_parsing_and_candidate_collection(self):
        ports = parse_hdc_server_ports(
            [
                "/usr/bin/python3 foo.py -m -s 127.0.0.1:9999",
                "hdc -m -s ::ffff:127.0.0.1:18710",
                "/opt/tools/hdc -m -s [::1]:8711",
                "hdc list targets",
            ]
        )
        self.assertEqual(ports, [18710, 8711])

        cands = collect_candidate_ports(
            env={"OHOS_HDC_SERVER_PORT": "8710"},
            proc_lines=["hdc -m -s ::ffff:127.0.0.1:18710"],
        )
        self.assertEqual([p for _, p in cands], [8710, 18710])

        explicit = collect_candidate_ports(explicit_port=12345)
        self.assertEqual([p for _, p in explicit], [12345, 22345])

        with self.assertRaises(ValidationError):
            collect_candidate_ports(explicit_port=70000)

    def test_banner_probe_skips_non_hdc_service_and_hits_real_server(self):
        # Start a rogue non-HDC TCP server sending HTTP banner
        rogue = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        rogue.bind(("127.0.0.1", 0))
        rogue_port = rogue.getsockname()[1]
        rogue.listen(4)
        self.addCleanup(rogue.close)

        def rogue_serve():
            try:
                cli, _ = rogue.accept()
                cli.sendall(b"HTTP/1.1 200 OK\r\n\r\n")
                cli.close()
            except OSError:
                pass

        threading.Thread(target=rogue_serve, daemon=True).start()
        self.assertIsNone(probe_hdc_banner("127.0.0.1", rogue_port, timeout=0.5))
        self.assertEqual(
            probe_hdc_banner("127.0.0.1", self.server.port, timeout=0.5),
            b"OHOS HDC\x00\x00\x00X",
        )

        host, port, banner = discover_hdc_server(
            env={},
            proc_lines=[
                f"hdc -m -s 127.0.0.1:{rogue_port}",
                f"hdc -m -s ::ffff:127.0.0.1:{self.server.port}",
            ],
        )
        self.assertEqual((host, port, banner), ("127.0.0.1", self.server.port, b"OHOS HDC\x00\x00\x00X"))

    def test_handshake_echoes_server_banner_and_normalizes_crlf(self):
        tr = HdcServerTransport(port=self.server.port)
        self.assertEqual(tr.target, "127.0.0.1:5555")
        self.assertEqual(self.server.echoed_banners[-1], b"OHOS HDC\x00\x00\x00X")

        self.server.shell_handler = lambda key, cmd: b"line1\r\nline2\r\n\r\n__HARMONY_USE_RC__:0\r\n"
        res = tr.shell(["echo", "hi"])
        self.assertEqual(res.returncode, 0)
        self.assertEqual(res.stdout, "line1\nline2\n")

        hres = tr.host_command(["fport", "ls"])
        self.assertEqual(hres.stdout, "[Empty]\n")
        # Global host_command must send empty connectKey
        self.assertEqual(self.server.requests[-1], ("", "fport ls"))

    def test_post_dispatch_drop_never_retries_or_falls_back(self):
        tr = HdcServerTransport(port=self.server.port)
        self.server.drop_after_cmd = True
        shell_count_before = len([r for r in self.server.requests if r[1].startswith("shell ")])
        with self.assertRaises(CommandExecutionError):
            tr.shell(["uinput", "-M"], retry_on_disconnect=True)
        shell_count_after = len([r for r in self.server.requests if r[1].startswith("shell ")])
        # Must have executed exactly once (no retry after mid-flight drop)
        self.assertEqual(shell_count_after - shell_count_before, 1)

    def test_pre_dispatch_disconnect_retry_only_when_opted_in(self):
        tr = HdcServerTransport(port=self.server.port)
        attempts = {"n": 0}

        def handler(key, cmd):
            attempts["n"] += 1
            if attempts["n"] == 1:
                return b"[Fail]Not match target founded, check connect-key please\r\n"
            return b"recovered\r\n\r\n__HARMONY_USE_RC__:0\r\n"

        self.server.shell_handler = handler
        # Default retry_on_disconnect=False must NOT call tconn or retry
        with self.assertRaises(CommandExecutionError):
            tr.shell(["uinput", "-M"])
        self.assertEqual(attempts["n"], 1)
        self.assertFalse(any(cmd.startswith("tconn ") for _, cmd in self.server.requests))

        # Read-only retry_on_disconnect=True SHOULD reconnect & retry
        attempts["n"] = 0
        res = tr.shell(["param", "get", "x"], retry_on_disconnect=True)
        self.assertEqual(res.stdout, "recovered\n")
        self.assertEqual(attempts["n"], 2)
        self.assertTrue(any(cmd == "tconn 127.0.0.1:5555" for _, cmd in self.server.requests))

    def test_file_send_and_recv_empty_and_multichunk(self):
        tr = HdcServerTransport(port=self.server.port)
        with tempfile.TemporaryDirectory() as tmp:
            for name, payload in [("empty", b""), ("big", os.urandom(300 * 1024))]:
                src = os.path.join(tmp, f"{name}.in")
                dst = os.path.join(tmp, f"{name}.out")
                remote = f"/data/local/tmp/{name}.bin"
                with open(src, "wb") as f:
                    f.write(payload)
                tr.send_file(src, remote)
                self.assertEqual(self.server.files[remote], payload)
                tr.recv_file(remote, dst)
                with open(dst, "rb") as f:
                    self.assertEqual(f.read(), payload)

            with self.assertRaises(CommandExecutionError):
                tr.recv_file("/data/local/tmp/missing.bin", os.path.join(tmp, "m.out"))
            with self.assertRaises(ValidationError):
                tr.recv_file("-bad", os.path.join(tmp, "x"))
            with self.assertRaises(ValidationError):
                tr.send_file(os.path.join(tmp, "empty.in"), "-bad")

    def test_create_transport_default_auto_and_fallback(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("HARMONY_TRANSPORT", None)
            self.assertEqual(resolve_transport_mode(), "auto")
            self.assertEqual(resolve_transport_mode("cli"), "cli")
        with self.assertRaises(ValidationError):
            resolve_transport_mode("bogus")

        # Auto mode selects server when reachable
        tr = create_transport(transport="auto", server_port=self.server.port)
        self.assertIsInstance(tr, HdcServerTransport)
        self.assertEqual(tr.transport_kind, "server")

        # Auto mode falls back to CLI with fallback_reason when server port is closed
        closed_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        closed_sock.bind(("127.0.0.1", 0))
        closed_port = closed_sock.getsockname()[1]
        closed_sock.close()

        hdc = self.make_fake_hdc_binary()
        with mock.patch.object(
            HdcCliTransport, "list_targets", return_value=["127.0.0.1:5555"]
        ):
            fb = create_transport(
                hdc_path=hdc, transport="auto", server_port=closed_port
            )
        self.assertIsInstance(fb, HdcCliTransport)
        self.assertEqual(fb.transport_kind, "cli")
        self.assertIn(str(closed_port), fb.fallback_reason or "")

        # Strict server mode raises without falling back
        with self.assertRaises(TransportError):
            create_transport(hdc_path=hdc, transport="server", server_port=closed_port)


    def test_global_command_errors_after_dispatch_do_not_fallback(self):
        from harmony_use.transport import run_global_host_command
        from harmony_use.transport.base import CommandResult

        # Dispatch succeeded on server (command failed): auto must not replay via CLI
        def server_fail(argv, **kwargs):
            raise CommandExecutionError(
                "hdc host command failed (1): tconn bad",
                "tconn bad",
                1,
                "[Fail]Connect failed",
                "",
            )

        with (
            mock.patch("harmony_use.transport.run_server_global_command", side_effect=server_fail) as srv,
            mock.patch("harmony_use.transport.run_hdc_global_command", side_effect=AssertionError("cli replay")) as cli,
        ):
            with self.assertRaises(CommandExecutionError):
                run_global_host_command(["tconn", "bad"], transport="auto")
        self.assertEqual(srv.call_count, 1)
        cli.assert_not_called()

        with (
            mock.patch("harmony_use.transport.run_server_global_command", side_effect=TransportError("no server")),
            mock.patch(
                "harmony_use.transport.run_hdc_global_command",
                return_value=CommandResult(0, "ok", ""),
            ) as cli,
        ):
            result = run_global_host_command(["list", "targets"], transport="auto")
        self.assertEqual(result.stdout, "ok")
        cli.assert_called_once()

        # list_targets only falls back pre-dispatch
        with (
            mock.patch("harmony_use.transport.list_server_targets", side_effect=CommandExecutionError("x", "list targets", 1, "[Fail]bad", "")),
            mock.patch("harmony_use.transport.hdc.list_hdc_targets", side_effect=AssertionError("cli replay")),
        ):
            with self.assertRaises(CommandExecutionError):
                from harmony_use.transport import list_targets

                list_targets(transport="auto")

    def test_global_commands_real_socket_pre_vs_post_dispatch_fallback(self):
        import time as _time
        from harmony_use.transport import (
            list_targets,
            run_global_host_command,
            run_server_global_command,
        )
        from harmony_use.transport.base import CommandResult

        # 1. Pre-dispatch bad handshake on conn #1 -> auto falls back to CLI
        srv = FakeHdcServer()
        try:
            def bad_handshake(cli, idx):
                if idx == 1:
                    _send_frame(cli, b"NOT_HDC_XXXX")
                    return True
                return False

            srv.handshake_hook = bad_handshake
            with mock.patch(
                "harmony_use.transport.run_hdc_global_command",
                return_value=CommandResult(0, "cli-fallback", ""),
            ) as cli_mock:
                res = run_global_host_command(
                    ["tconn", "192.0.2.9:5555"], transport="auto", server_port=srv.port
                )
            self.assertEqual(res.stdout, "cli-fallback")
            cli_mock.assert_called_once()
        finally:
            srv.close()

        # 2. Pre-dispatch handshake timeout reports min(connect_timeout, timeout) and falls back in auto
        srv = FakeHdcServer()
        try:
            def hang_handshake(cli, idx):
                if idx >= 1:
                    _time.sleep(0.4)
                    return True
                return False

            srv.handshake_hook = hang_handshake
            with self.assertRaisesRegex(TransportError, r"0\.15s"):
                run_server_global_command(
                    ["tconn", "192.0.2.9:5555"], port=srv.port, timeout=0.15
                )

            srv._conn_count = 0
            with mock.patch(
                "harmony_use.transport.run_hdc_global_command",
                return_value=CommandResult(0, "cli-timeout-fb", ""),
            ) as cli_mock:
                res = run_global_host_command(
                    ["tconn", "192.0.2.9:5555"],
                    transport="auto",
                    server_port=srv.port,
                    timeout=0.15,
                )
            self.assertEqual(res.stdout, "cli-timeout-fb")
            cli_mock.assert_called_once()
        finally:
            srv.close()

        # 3 & 4. Post-dispatch truncated disconnect and [Fail] response on tconn never replay CLI
        srv = FakeHdcServer()
        try:
            srv.global_cmd_handler = lambda cmd, cli: (
                cli.sendall(struct.pack(">I", 100) + b"partial") or True
            )
            with mock.patch(
                "harmony_use.transport.run_hdc_global_command",
                side_effect=AssertionError("cli replay"),
            ):
                with self.assertRaises(CommandExecutionError):
                    run_global_host_command(
                        ["tconn", "192.0.2.9:5555"], transport="auto", server_port=srv.port
                    )

            srv.global_cmd_handler = lambda cmd, cli: (
                _send_frame(cli, b"[Fail]Connect failed\r\n") or True
            )
            with mock.patch(
                "harmony_use.transport.run_hdc_global_command",
                side_effect=AssertionError("cli replay"),
            ):
                with self.assertRaises(CommandExecutionError):
                    run_global_host_command(
                        ["tconn", "192.0.2.9:5555"], transport="auto", server_port=srv.port
                    )

            # 5 & 6. Post-dispatch [Fail] and truncated disconnect on list_targets never replay CLI
            srv.global_cmd_handler = lambda cmd, cli: (
                _send_frame(cli, b"[Fail]Server busy\r\n") or True
            )
            with mock.patch(
                "harmony_use.transport.hdc.list_hdc_targets",
                side_effect=AssertionError("cli replay"),
            ):
                with self.assertRaises(CommandExecutionError):
                    list_targets(transport="auto", server_port=srv.port)

            srv.global_cmd_handler = lambda cmd, cli: (
                cli.sendall(struct.pack(">I", 100) + b"partial") or True
            )
            with mock.patch(
                "harmony_use.transport.hdc.list_hdc_targets",
                side_effect=AssertionError("cli replay"),
            ):
                with self.assertRaises(CommandExecutionError):
                    list_targets(transport="auto", server_port=srv.port)
        finally:
            srv.close()

    def test_shell_batch_executes_in_single_server_roundtrip(self):
        tr = HdcServerTransport(port=self.server.port)
        shell_cmds = []

        def handler(key, cmd):
            shell_cmds.append((key, cmd))
            return (
                b"\r\n__HARMONY_BATCH_SEP__:0\r\n"
                b"first\r\n"
                b"\r\n__HARMONY_BATCH_RC__:0\r\n"
                b"\r\n__HARMONY_BATCH_SEP__:1\r\n"
                b"second_err\r\n"
                b"\r\n__HARMONY_BATCH_RC__:3\r\n"
                b"\r\n__HARMONY_USE_RC__:0\r\n"
            )

        self.server.shell_handler = handler
        results = tr.shell_batch(["echo first", "exit 3"])
        self.assertEqual(len(shell_cmds), 1)
        self.assertEqual(shell_cmds[0][0], "127.0.0.1:5555")
        self.assertEqual((results[0].returncode, results[0].stdout), (0, "first\n"))
        self.assertEqual((results[1].returncode, results[1].stdout), (3, "second_err\n"))

    def test_lazy_target_resolution_and_explicit_server_port_error(self):
        empty_srv = FakeHdcServer(targets=())
        self.addCleanup(empty_srv.close)

        tr = HdcServerTransport(port=empty_srv.port)
        self.assertEqual(tr.list_targets(), [])
        hres = tr.host_command(["tconn", "192.0.2.9:5555"])
        self.assertEqual(hres.returncode, 0)
        self.assertEqual(empty_srv.requests[-1], ("", "tconn 192.0.2.9:5555"))

        with self.assertRaises(DeviceNotFoundError):
            _ = tr.target
        with self.assertRaises(DeviceNotFoundError):
            tr.shell(["echo", "hi"])

        empty_srv.targets = ["192.0.2.9:5555"]
        self.assertEqual(tr.target, "192.0.2.9:5555")

        closed = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        closed.bind(("127.0.0.1", 0))
        closed_port = closed.getsockname()[1]
        closed.close()
        with self.assertRaises(TransportError) as ctx:
            discover_hdc_server(explicit_port=closed_port, timeout=0.1)
        msg = str(ctx.exception)
        self.assertIn("--server-port", msg)
        self.assertIn("--target", msg)


if __name__ == "__main__":
    unittest.main()
