"""Offline differential and fallback tests comparing HdcCliTransport vs HdcServerTransport."""

from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import os
import re
import socket
import stat
import sys
import tempfile
import unittest
from unittest import mock

from harmony_use.device import HarmonyDevice, connect
from harmony_use.errors import CommandExecutionError, TransportError, ValidationError
from harmony_use.mcp.server import MCPServer
from harmony_use.probe.runner import format_table, run_probes
from harmony_use.transport import (
    HdcCliTransport,
    HdcServerTransport,
    create_transport,
    list_targets,
)
from harmony_use.transport.base import BATCH_RC, BATCH_SEP, RC_SENTINEL
from tests.fixtures import BM_A, DMS, JPEG, LAYOUT, MMI_C, PARAMS, WMS
from tests.test_transport_server import FakeHdcServer

# Zero-package-import stdlib shim so each subprocess starts in ~20-30ms.
_FAKE_HDC_SCRIPT = r'''#!{python}
import os
import socket
import struct
import sys

PORT = {port}
CMD_KERNEL_CHANNEL_CLOSE = 0x0002
CMD_KERNEL_WAKEUP_SLAVETASK = 0x000C
CMD_FILE_INIT = 0x0BB8
CMD_FILE_CHECK = 0x0BB9
CMD_FILE_BEGIN = 0x0BBA
CMD_FILE_DATA = 0x0BBB
CMD_FILE_FINISH = 0x0BBC
HDR_SIZE = 64
CHUNK_SIZE = 256 * 1024


def recv_exact(sock, n):
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            break
        buf.extend(chunk)
    return bytes(buf)


def recv_frame(sock):
    hdr = recv_exact(sock, 4)
    if len(hdr) < 4:
        return None
    length = struct.unpack(">I", hdr)[0]
    return recv_exact(sock, length) if length else b""


def send_frame(sock, payload):
    sock.sendall(struct.pack(">I", len(payload)) + payload)


def enc_varint(v):
    out = bytearray()
    while True:
        b = v & 0x7F
        v >>= 7
        if v:
            out.append(b | 0x80)
        else:
            out.append(b)
            break
    return bytes(out)


def dec_varint(data, pos):
    res = shift = 0
    while pos < len(data):
        b = data[pos]
        pos += 1
        res |= (b & 0x7F) << shift
        if not (b & 0x80):
            return res, pos
        shift += 7
    raise ValueError("truncated varint")


def pb_varint(fn, v):
    return enc_varint((fn << 3) | 0) + enc_varint(v)


def pb_bytes(fn, raw):
    return enc_varint((fn << 3) | 2) + enc_varint(len(raw)) + raw


def dec_pb(data):
    fields = {{}}
    pos = 0
    while pos < len(data) and data[pos] != 0:
        tag, pos = dec_varint(data, pos)
        fn, wt = tag >> 3, tag & 7
        if wt == 0:
            val, pos = dec_varint(data, pos)
            fields.setdefault(fn, []).append(val)
        elif wt == 2:
            ln, pos = dec_varint(data, pos)
            fields.setdefault(fn, []).append(data[pos : pos + ln])
            pos += ln
    return fields


def enc_hdr(idx, csize, usize):
    raw = pb_varint(1, idx) + pb_varint(2, 0) + pb_varint(3, csize) + pb_varint(4, usize)
    return raw.ljust(HDR_SIZE, b"\x00")


def open_channel(connect_key):
    sock = socket.create_connection(("127.0.0.1", PORT), timeout=5.0)
    hs = recv_frame(sock)
    assert hs and hs.startswith(b"OHOS HDC")
    send_frame(sock, hs[:12] + connect_key.encode("utf-8").ljust(32, b"\x00"))
    return sock


def run_text(connect_key, cmd_text):
    sock = open_channel(connect_key)
    try:
        send_frame(sock, cmd_text.encode("utf-8") + b"\x00")
        while True:
            frame = recv_frame(sock)
            if frame is None:
                break
            sys.stdout.buffer.write(frame)
        sys.stdout.buffer.flush()
        return 0
    finally:
        sock.close()


def run_file_recv(connect_key, remote_path, local_path):
    abs_local = os.path.abspath(local_path)
    sock = open_channel(connect_key)
    try:
        cmd = f'file recv remote -cwd "/tmp/" {{remote_path}} {{abs_local}}'
        send_frame(sock, cmd.encode("utf-8") + b"\x00")
        first = recv_frame(sock)
        if not first or len(first) < 2 or struct.unpack("<H", first[:2])[0] != CMD_FILE_CHECK:
            if first:
                sys.stdout.buffer.write(first)
                sys.stdout.buffer.flush()
            return 0
        expected = int(dec_pb(first[2:]).get(1, [0])[-1])
        send_frame(sock, struct.pack("<H", CMD_FILE_BEGIN) + b"\x05" + b"\x00" * 7)
        received = 0
        with open(abs_local, "wb") as fh:
            while True:
                frame = recv_frame(sock)
                if frame is None:
                    break
                op = struct.unpack("<H", frame[:2])[0]
                if op == CMD_FILE_DATA:
                    fields = dec_pb(frame[2 : 2 + HDR_SIZE])
                    idx = int(fields.get(1, [0])[-1])
                    csize = int(fields.get(3, [0])[-1])
                    chunk = frame[2 + HDR_SIZE : 2 + HDR_SIZE + csize]
                    if idx != fh.tell():
                        fh.seek(idx)
                    fh.write(chunk)
                    received = max(received, idx + len(chunk))
                    if expected == 0 or received >= expected:
                        break
                elif op == CMD_FILE_FINISH:
                    break
        send_frame(sock, struct.pack("<H", CMD_FILE_FINISH) + b"\x01")
        recv_frame(sock)
        send_frame(sock, struct.pack("<H", CMD_KERNEL_CHANNEL_CLOSE) + b"\x01")
        sys.stdout.buffer.write(f"FileTransfer finish, Size:{{expected}}\r\n".encode("utf-8"))
        sys.stdout.buffer.flush()
        return 0
    finally:
        sock.close()


def run_file_send(connect_key, local_path, remote_path):
    abs_local = os.path.abspath(local_path)
    if not os.path.isfile(abs_local):
        sys.stdout.buffer.write(
            f"[Fail]Error opening file: no such file, path:{{local_path}}\r\n".encode("utf-8")
        )
        sys.stdout.buffer.flush()
        return 0
    size = os.path.getsize(abs_local)
    sock = open_channel(connect_key)
    try:
        cmd = f'file send remote -cwd "/tmp/" {{abs_local}} {{remote_path}}'
        send_frame(sock, cmd.encode("utf-8") + b"\x00")
        first = recv_frame(sock)
        if not first or len(first) < 2 or struct.unpack("<H", first[:2])[0] != CMD_FILE_INIT:
            if first:
                sys.stdout.buffer.write(first)
                sys.stdout.buffer.flush()
            return 0
        send_frame(sock, struct.pack("<H", CMD_KERNEL_WAKEUP_SLAVETASK))
        cfg = (
            pb_varint(1, size)
            + pb_bytes(5, remote_path.encode("utf-8"))
            + pb_bytes(6, os.path.basename(abs_local).encode("utf-8"))
            + pb_varint(8, 0)
            + pb_bytes(11, b"/tmp/")
        )
        send_frame(sock, struct.pack("<H", CMD_FILE_CHECK) + cfg)
        begin = recv_frame(sock)
        if not begin or struct.unpack("<H", begin[:2])[0] != CMD_FILE_BEGIN:
            if begin:
                sys.stdout.buffer.write(begin)
                sys.stdout.buffer.flush()
            return 0
        with open(abs_local, "rb") as fh:
            if size == 0:
                send_frame(sock, struct.pack("<H", CMD_FILE_DATA) + enc_hdr(0, 0, 0))
            else:
                offset = 0
                while offset < size:
                    chunk = fh.read(CHUNK_SIZE)
                    if not chunk:
                        break
                    send_frame(sock, struct.pack("<H", CMD_FILE_DATA) + enc_hdr(offset, len(chunk), len(chunk)) + chunk)
                    offset += len(chunk)
        recv_frame(sock)
        send_frame(sock, struct.pack("<H", CMD_FILE_FINISH) + b"\x00")
        while True:
            frame = recv_frame(sock)
            if frame is None:
                break
            sys.stdout.buffer.write(frame)
        sys.stdout.buffer.flush()
        return 0
    finally:
        sock.close()


def main(argv):
    connect_key = ""
    if len(argv) >= 2 and argv[0] == "-t":
        connect_key = argv[1]
        argv = argv[2:]
    if not argv:
        return 1
    if argv[0] == "shell":
        body = " ".join(argv[1:])
        return run_text(connect_key, f'shell "{{body}}"')
    if len(argv) >= 4 and argv[0] == "file" and argv[1] == "recv":
        return run_file_recv(connect_key, argv[2], argv[3])
    if len(argv) >= 4 and argv[0] == "file" and argv[1] == "send":
        return run_file_send(connect_key, argv[2], argv[3])
    return run_text(connect_key, " ".join(argv))


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
'''


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _unused_port() -> int:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def _make_deterministic_shell_handler(server: FakeHdcServer):
    """Simulate device-side shell responses with CRLF wire endings for both transports."""

    def eval_single(cmd: str) -> tuple[int, str]:
        c = cmd.strip()
        if c == "true":
            return 0, ""
        if "const.product.devicetype" in c:
            return 0, PARAMS
        if "DisplayManagerService" in c:
            return 0, DMS
        if "WindowManagerService" in c:
            return 0, WMS
        if "bm dump -a" in c:
            return 0, BM_A
        if "MultimodalInput" in c and "-c" in c:
            return 0, MMI_C
        if "MultimodalInput" in c and "-L" in c:
            return 0, "  Display 0, lastInputTime:4200(us), [hour:1]\n"
        if "PasteboardService" in c:
            return (
                0,
                "Owner: com.example.app\nTimestamp: 2026-01-01 00:00:00\n"
                "Mime types: text/plain\nRecord Count: 1\nsource device: local\n",
            )
        if c.startswith("snapshot_display"):
            match = re.search(r"-f\s+(\S+)", c)
            if match:
                server.files[match.group(1).strip("'")] = JPEG
            return 0, "success\n"
        if c.startswith("uitest dumpLayout"):
            match = re.search(r"-p\s+(\S+)", c)
            if match:
                server.files[match.group(1).strip("'")] = json.dumps(LAYOUT).encode("utf-8")
            return 0, "DumpLayout saved\n"
        if c.startswith("rm -f"):
            for tok in c.split()[2:]:
                server.files.pop(tok.strip("'"), None)
            return 0, ""
        if "UTF8_CASE" in c:
            return 0, "你好鸿蒙 🚀 \"quoted\"\nline2\n"
        if "CRLF_CASE" in c:
            return 0, "alpha\r\nbeta\rgamma\r\n"
        if "NONZERO_42" in c:
            return 42, "partial output before failure\n"
        if "MISSING_CMD" in c:
            return 127, "/bin/sh: no_such_tool: inaccessible or not found\n"
        if "LITERAL_FAIL_OK" in c:
            return 0, "[Fail]benign log line from app\n"
        if "BATCH_ONE" in c:
            return 0, "第一条\n"
        if "BATCH_TWO" in c:
            return 7, "second failed\n"
        if "BATCH_THREE" in c:
            return 0, "third\r\nline\n"
        return 0, f"echo:{c}\n"

    def handler(connect_key: str, cmd_text: str) -> bytes:
        assert cmd_text.startswith('shell "') and cmd_text.endswith('"')
        inner = cmd_text[len('shell "') : -1]
        if "TRANSPORT_HDC_FAIL" in inner:
            return b"[Fail]Not match target founded, check connect-key please\r\n"
        sentinel_suffix = f"; printf '\\n{RC_SENTINEL}%d\\n' $?"
        if inner.endswith(sentinel_suffix):
            body = inner[: -len(sentinel_suffix)]
        else:
            body = inner

        if BATCH_SEP in body:
            out_parts: list[str] = []
            lines = body.splitlines()
            idx = 0
            for line in lines:
                if BATCH_SEP in line:
                    m = re.search(r"\s(\d+)$", line)
                    idx = int(m.group(1)) if m else idx
                    out_parts.append(f"\r\n{BATCH_SEP}{idx}\r\n")
                elif BATCH_RC in line:
                    sub = line.split(f"; printf '\\n{BATCH_RC}", 1)[0]
                    rc, text = eval_single(sub)
                    out_parts.append(text.replace("\n", "\r\n"))
                    out_parts.append(f"\r\n{BATCH_RC}{rc}\r\n")
            out_parts.append(f"\r\n{RC_SENTINEL}0\r\n")
            return "".join(out_parts).encode("utf-8")

        rc, text = eval_single(body)
        wire = text.replace("\n", "\r\n") + f"\r\n{RC_SENTINEL}{rc}\r\n"
        return wire.encode("utf-8")

    return handler


class TransportDifferentialTests(unittest.TestCase):
    """Verify HdcCliTransport and HdcServerTransport produce identical results."""

    def setUp(self):
        self.server = FakeHdcServer(targets=("127.0.0.1:39609",))
        self.server.shell_handler = _make_deterministic_shell_handler(self.server)
        self.addCleanup(self.server.close)
        self.fake_hdc = self._make_fake_hdc(self.server.port)
        self.cli = HdcCliTransport(target="127.0.0.1:39609", hdc_path=self.fake_hdc)
        self.srv = HdcServerTransport(target="127.0.0.1:39609", port=self.server.port)

    def _make_fake_hdc(self, port: int) -> str:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = os.path.join(directory.name, "hdc")
        script = _FAKE_HDC_SCRIPT.format(python=sys.executable, port=port)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(script)
        os.chmod(path, stat.S_IRWXU)
        return path

    def test_diff_list_targets_normal_empty_and_fail(self):
        self.assertEqual(self.cli.list_targets(), self.srv.list_targets())
        self.assertEqual(self.cli.list_targets(), ["127.0.0.1:39609"])

        self.server.targets = []
        self.assertEqual(self.cli.list_targets(), self.srv.list_targets())
        self.assertEqual(self.cli.list_targets(), [])

        self.server.targets = ["127.0.0.1:39609", "192.0.2.42:5555"]
        self.assertEqual(self.cli.list_targets(), self.srv.list_targets())

        # [Fail] on list targets raises CommandExecutionError on both CLI and Server
        self.server.targets = ["[Fail]server overloaded"]
        with self.assertRaises(CommandExecutionError):
            self.cli.list_targets()
        with self.assertRaises(CommandExecutionError):
            self.srv.list_targets()

    def test_diff_shell_utf8_newlines_exit_codes_and_fail(self):
        for argv in (
            ["echo", "UTF8_CASE"],
            ["echo", "CRLF_CASE"],
            ["echo", "LITERAL_FAIL_OK"],
            ["true"],
        ):
            r_cli = self.cli.shell(argv)
            r_srv = self.srv.shell(argv)
            self.assertEqual(r_cli.returncode, r_srv.returncode, argv)
            self.assertEqual(r_cli.stdout, r_srv.stdout, argv)
            self.assertNotIn("\r", r_cli.stdout)
            self.assertNotIn("\r", r_srv.stdout)

        for argv, expected_rc in (
            (["sh", "-c", "NONZERO_42"], 42),
            (["MISSING_CMD"], 127),
        ):
            r_cli = self.cli.shell(argv, check=False)
            r_srv = self.srv.shell(argv, check=False)
            self.assertEqual(r_cli.returncode, expected_rc)
            self.assertEqual(r_srv.returncode, expected_rc)
            self.assertEqual(r_cli.stdout, r_srv.stdout)

            with self.assertRaises(CommandExecutionError) as e_cli:
                self.cli.shell(argv, check=True)
            with self.assertRaises(CommandExecutionError) as e_srv:
                self.srv.shell(argv, check=True)
            self.assertEqual(e_cli.exception.returncode, e_srv.exception.returncode)
            self.assertEqual(e_cli.exception.stdout, e_srv.exception.stdout)

        with self.assertRaises(CommandExecutionError) as f_cli:
            self.cli.shell(["TRANSPORT_HDC_FAIL"], check=True)
        with self.assertRaises(CommandExecutionError) as f_srv:
            self.srv.shell(["TRANSPORT_HDC_FAIL"], check=True)
        self.assertEqual(f_cli.exception.returncode, 1)
        self.assertEqual(f_srv.exception.returncode, 1)
        self.assertEqual(f_cli.exception.stdout, f_srv.exception.stdout)

    def test_diff_host_command(self):
        r_cli = self.cli.host_command(["fport", "ls"])
        r_srv = self.srv.host_command(["fport", "ls"])
        self.assertEqual(r_cli.returncode, r_srv.returncode)
        self.assertEqual(r_cli.stdout, r_srv.stdout)
        self.assertEqual(r_cli.stdout, "[Empty]\n")

    def test_diff_file_send_and_recv_empty_binary_and_large_jpeg(self):
        large_jpeg = b"\xff\xd8\xff\xe0" + os.urandom(410 * 1024) + b"\xff\xd9"
        cases = [
            ("empty.bin", b""),
            ("binary.bin", bytes(range(256)) * 64),
            ("large.jpg", large_jpeg),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            for name, payload in cases:
                src = os.path.join(tmp, f"src_{name}")
                with open(src, "wb") as fh:
                    fh.write(payload)
                expected_hash = _sha256(payload)

                remote_cli = f"/data/local/tmp/cli_{name}"
                remote_srv = f"/data/local/tmp/srv_{name}"
                self.cli.send_file(src, remote_cli)
                self.srv.send_file(src, remote_srv)
                self.assertEqual(_sha256(self.server.files[remote_cli]), expected_hash)
                self.assertEqual(_sha256(self.server.files[remote_srv]), expected_hash)

                out_cli = os.path.join(tmp, f"out_cli_{name}")
                out_srv = os.path.join(tmp, f"out_srv_{name}")
                self.cli.recv_file(remote_cli, out_cli)
                self.srv.recv_file(remote_srv, out_srv)
                with open(out_cli, "rb") as fh:
                    cli_bytes = fh.read()
                with open(out_srv, "rb") as fh:
                    srv_bytes = fh.read()
                self.assertEqual(_sha256(cli_bytes), expected_hash)
                self.assertEqual(_sha256(srv_bytes), expected_hash)
                self.assertEqual(cli_bytes, srv_bytes)

            for transport in (self.cli, self.srv):
                with self.assertRaises(CommandExecutionError):
                    transport.recv_file(
                        "/data/local/tmp/does_not_exist.bin",
                        os.path.join(tmp, "missing.out"),
                    )
                with self.assertRaises(ValidationError):
                    transport.recv_file("-bad", os.path.join(tmp, "x"))
                with self.assertRaises(ValidationError):
                    transport.send_file(os.path.join(tmp, "src_empty.bin"), "-bad")

    def test_diff_shell_batch(self):
        self.assertEqual(self.cli.shell_batch([]), [])
        self.assertEqual(self.srv.shell_batch([]), [])

        cmds = ["BATCH_ONE", "BATCH_TWO", "BATCH_THREE"]
        self.server.requests.clear()
        res_cli = self.cli.shell_batch(cmds)
        cli_reqs = len(self.server.requests)
        self.server.requests.clear()
        res_srv = self.srv.shell_batch(cmds)
        srv_reqs = len(self.server.requests)

        self.assertEqual(cli_reqs, 1)
        self.assertEqual(srv_reqs, 1)
        self.assertEqual(len(res_cli), 3)
        self.assertEqual(len(res_srv), 3)
        for a, b in zip(res_cli, res_srv):
            self.assertEqual(a.returncode, b.returncode)
            self.assertEqual(a.stdout, b.stdout)
            self.assertNotIn("\r", a.stdout)
            self.assertNotIn("\r", b.stdout)
        self.assertEqual([r.returncode for r in res_srv], [0, 7, 0])
        self.assertEqual(res_srv[0].stdout, "第一条\n")

    def test_diff_selftest_and_banner_echo(self):
        dev_cli = HarmonyDevice(self.cli)
        dev_srv = HarmonyDevice(self.srv)
        st_cli = dev_cli.selftest()
        st_srv = dev_srv.selftest()

        self.assertTrue(st_cli["ok"], st_cli)
        self.assertTrue(st_srv["ok"], st_srv)
        self.assertEqual(st_cli["transport"], "cli")
        self.assertEqual(st_srv["transport"], "server")
        self.assertEqual(st_cli["target"], st_srv["target"])
        self.assertEqual(st_cli["device_type"], st_srv["device_type"])
        self.assertEqual(
            [(c["name"], c["ok"]) for c in st_cli["checks"]],
            [(c["name"], c["ok"]) for c in st_srv["checks"]],
        )
        self.assertTrue(self.server.echoed_banners)
        self.assertTrue(
            all(b == self.server.banner for b in self.server.echoed_banners)
        )


class TransportFallbackAndObservabilityTests(unittest.TestCase):
    """Verify auto fallback on closed/stopped server, selftest/probe reporting, and MCP trace isolation."""

    def _make_fake_hdc_binary(self, port: int) -> str:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = os.path.join(directory.name, "hdc")
        script = _FAKE_HDC_SCRIPT.format(python=sys.executable, port=port)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(script)
        os.chmod(path, stat.S_IRWXU)
        return path

    def test_closed_port_auto_fallback_in_selftest_and_probe(self):
        srv = FakeHdcServer(targets=("127.0.0.1:39609",))
        srv.shell_handler = _make_deterministic_shell_handler(srv)
        self.addCleanup(srv.close)
        fake_hdc = self._make_fake_hdc_binary(srv.port)
        closed_port = _unused_port()

        device = connect(
            hdc_path=fake_hdc, transport="auto", server_port=closed_port
        )
        self.assertIsInstance(device.transport, HdcCliTransport)
        self.assertIn(str(closed_port), device.transport.fallback_reason or "")

        selftest = device.selftest()
        self.assertTrue(selftest["ok"], selftest)
        self.assertEqual(selftest["transport"], "cli")
        self.assertIn(str(closed_port), selftest.get("fallback_reason", ""))

        report = run_probes(device, max_level="L0")
        self.assertEqual(report.fingerprint.get("transport"), "cli")
        self.assertIn(str(closed_port), report.fingerprint.get("fallback_reason", ""))
        table = format_table(report)
        self.assertIn("transport: cli (fallback:", table)

        with self.assertRaises(TransportError):
            connect(hdc_path=fake_hdc, transport="server", server_port=closed_port)

    def test_stopped_server_auto_fallback_and_list_targets(self):
        # Keep both listeners bound until their ports are allocated. Otherwise
        # the CLI backend can reuse the just-closed port and answer the probe.
        cli_backend = FakeHdcServer(targets=("127.0.0.1:39609",))
        self.addCleanup(cli_backend.close)
        fake_hdc = self._make_fake_hdc_binary(cli_backend.port)
        ephemeral_srv = FakeHdcServer(targets=("127.0.0.1:39609",))
        try:
            stopped_port = ephemeral_srv.port
            tr_up = create_transport(transport="auto", server_port=stopped_port)
            self.assertIsInstance(tr_up, HdcServerTransport)
            self.assertIsNone(tr_up.fallback_reason)
        finally:
            ephemeral_srv.close()

        tr_fb = create_transport(
            hdc_path=fake_hdc, transport="auto", server_port=stopped_port
        )
        self.assertIsInstance(tr_fb, HdcCliTransport)
        self.assertIsNotNone(tr_fb.fallback_reason)
        self.assertIn(str(stopped_port), tr_fb.fallback_reason)

        targets = list_targets(
            hdc_path=fake_hdc, transport="auto", server_port=stopped_port
        )
        self.assertEqual(targets, ["127.0.0.1:39609"])

        with self.assertRaises(TransportError):
            list_targets(
                hdc_path=fake_hdc, transport="server", server_port=stopped_port
            )

    def test_mcp_stdio_never_polluted_by_harmony_trace(self):
        srv = FakeHdcServer(targets=("127.0.0.1:39609",))
        srv.shell_handler = _make_deterministic_shell_handler(srv)
        self.addCleanup(srv.close)
        device = connect(transport="server", server_port=srv.port)

        mcp = MCPServer(device)
        stdin = io.StringIO(
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}) + "\n"
            + json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "get_device_info", "arguments": {}}}) + "\n"
        )
        stdout = io.StringIO()
        stderr = io.StringIO()
        with (
            mock.patch.dict(os.environ, {"HARMONY_TRACE": "1"}, clear=False),
            mock.patch("sys.stderr", stderr),
        ):
            mcp.serve(stdin=stdin, stdout=stdout)

        out_lines = [line for line in stdout.getvalue().splitlines() if line.strip()]
        self.assertEqual(len(out_lines), 2)
        for line in out_lines:
            parsed = json.loads(line)
            self.assertEqual(parsed["jsonrpc"], "2.0")
        self.assertNotIn("[harmony-use trace]", stdout.getvalue())
        self.assertIn("[harmony-use trace]", stderr.getvalue())
        self.assertIn("transport=server", stderr.getvalue())

    def test_diff_script_parse_hdc_server_pids(self):
        script_path = os.path.abspath(
            os.path.join(os.path.dirname(__file__), "..", "scripts", "diff_test_transport.py")
        )
        spec = importlib.util.spec_from_file_location("diff_test_transport", script_path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        pids = mod.parse_hdc_server_pids(
            [
                "  PID COMMAND",
                " 8246 hdc -m -s ::ffff:127.0.0.1:8710",
                " 9100 /opt/tools/hdc -m -s ::ffff:127.0.0.1:18710",
                " 9101 hdc list targets",
                " 9102 /usr/bin/python3 helper.py -m -s 127.0.0.1:8710",
            ]
        )
        self.assertEqual(pids, [8246, 9100])


if __name__ == "__main__":
    unittest.main()
