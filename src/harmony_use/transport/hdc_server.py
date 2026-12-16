"""Pure-Python stdlib transport speaking directly to the local HDC server."""

from __future__ import annotations

import os
import re
import shlex
import socket
import struct
import subprocess
import time
from typing import Optional, Sequence

from harmony_use.errors import (
    CommandExecutionError,
    DeviceNotFoundError,
    TransportError,
    ValidationError,
)

from .base import (
    CommandResult,
    has_hdc_fail,
    is_disconnect_failure,
    is_global_host_command,
    normalize_text,
    parse_shell_result,
    resolve_target_from_list,
    validate_remote_path,
    build_batch_script,
    parse_batch_result,
    validate_target,
    wrap_shell_cmd_with_sentinel,
)
from .trace import emit_trace

HDC_BANNER_PREFIX = b"OHOS HDC"
DEFAULT_HDC_HOST = "127.0.0.1"
DEFAULT_HDC_PORT = 8710
PORT_OFFSET_DELTA = 10000
MAX_FRAME_SIZE = 64 * 1024 * 1024

# Verified HDC client<->server file transfer command opcodes (little-endian uint16)
CMD_KERNEL_CHANNEL_CLOSE = 0x0002
CMD_KERNEL_WAKEUP_SLAVETASK = 0x000C
CMD_FILE_INIT = 0x0BB8
CMD_FILE_CHECK = 0x0BB9
CMD_FILE_BEGIN = 0x0BBA
CMD_FILE_DATA = 0x0BBB
CMD_FILE_FINISH = 0x0BBC

FILE_PAYLOAD_HEADER_SIZE = 64
FILE_SEND_CHUNK_SIZE = 256 * 1024

_SERVER_ADDR_RE = re.compile(
    r"-s\s+(?:\[?[^\s\]]+\]?:)?(\d{1,5})(?:\s|$)"
)


# ---------------------------------------------------------------------------
# Minimal pure-stdlib protobuf varint/length-delimited helpers for file frames
# ---------------------------------------------------------------------------


def _encode_varint(value: int) -> bytes:
    if value < 0:
        value &= (1 << 64) - 1
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        if value:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            break
    return bytes(out)


def _decode_varint(data: bytes, pos: int) -> tuple[int, int]:
    result = 0
    shift = 0
    while pos < len(data):
        byte = data[pos]
        pos += 1
        result |= (byte & 0x7F) << shift
        if not (byte & 0x80):
            return result, pos
        shift += 7
        if shift > 70:
            raise TransportError("malformed protobuf varint in hdc file frame")
    raise TransportError("truncated protobuf varint in hdc file frame")


def _pb_varint(field_num: int, value: int) -> bytes:
    return _encode_varint((field_num << 3) | 0) + _encode_varint(value)


def _pb_bytes(field_num: int, raw: bytes) -> bytes:
    return _encode_varint((field_num << 3) | 2) + _encode_varint(len(raw)) + raw


def _decode_pb_fields(data: bytes) -> dict[int, list[int | bytes]]:
    fields: dict[int, list[int | bytes]] = {}
    pos = 0
    n = len(data)
    while pos < n:
        if data[pos] == 0:
            # Zero-padded fixed header tail
            break
        tag, pos = _decode_varint(data, pos)
        field_num = tag >> 3
        wire_type = tag & 0x07
        if wire_type == 0:
            val, pos = _decode_varint(data, pos)
            fields.setdefault(field_num, []).append(val)
        elif wire_type == 2:
            length, pos = _decode_varint(data, pos)
            end = pos + length
            if end > n:
                raise TransportError("truncated protobuf bytes field in hdc frame")
            fields.setdefault(field_num, []).append(data[pos:end])
            pos = end
        elif wire_type == 1:
            pos += 8
        elif wire_type == 5:
            pos += 4
        else:
            raise TransportError(f"unsupported protobuf wire type {wire_type}")
    return fields


def _encode_transfer_config(
    file_size: int, remote_path: str, optional_name: str, client_cwd: str
) -> bytes:
    return b"".join(
        [
            _pb_varint(1, file_size),
            _pb_varint(2, 0),  # atime
            _pb_varint(3, 0),  # mtime
            _pb_bytes(4, b""),  # options
            _pb_bytes(5, remote_path.encode("utf-8")),
            _pb_bytes(6, optional_name.encode("utf-8")),
            _pb_varint(7, 0),  # updateIfNew
            _pb_varint(8, 0),  # compressType (0 = uncompressed)
            _pb_varint(9, 0),  # holdTimestamp
            _pb_bytes(10, b""),  # functionName
            _pb_bytes(11, client_cwd.encode("utf-8")),
            _pb_bytes(12, b""),  # reserve1
            _pb_bytes(13, b""),  # reserve2
        ]
    )


def _decode_transfer_config(data: bytes) -> dict:
    fields = _decode_pb_fields(data)
    file_size = int(fields.get(1, [0])[-1])
    path_raw = fields.get(5, [b""])[-1]
    name_raw = fields.get(6, [b""])[-1]
    compress_type = int(fields.get(8, [0])[-1])
    return {
        "file_size": file_size,
        "path": path_raw.decode("utf-8", errors="replace")
        if isinstance(path_raw, bytes)
        else "",
        "optional_name": name_raw.decode("utf-8", errors="replace")
        if isinstance(name_raw, bytes)
        else "",
        "compress_type": compress_type,
    }


def _encode_transfer_payload_header(
    index: int, compress_size: int, uncompress_size: int, compress_type: int = 0
) -> bytes:
    encoded = b"".join(
        [
            _pb_varint(1, index),
            _pb_varint(2, compress_type),
            _pb_varint(3, compress_size),
            _pb_varint(4, uncompress_size),
        ]
    )
    if len(encoded) > FILE_PAYLOAD_HEADER_SIZE:
        raise TransportError("transfer payload header exceeded 64 bytes")
    return encoded.ljust(FILE_PAYLOAD_HEADER_SIZE, b"\x00")


def _decode_transfer_payload_header(header: bytes) -> tuple[int, int, int, int]:
    fields = _decode_pb_fields(header)
    index = int(fields.get(1, [0])[-1])
    compress_type = int(fields.get(2, [0])[-1])
    compress_size = int(fields.get(3, [0])[-1])
    uncompress_size = int(fields.get(4, [0])[-1])
    return index, compress_type, compress_size, uncompress_size


# ---------------------------------------------------------------------------
# Two-step port discovery + OHOS HDC banner verification
# ---------------------------------------------------------------------------


def _parse_port(value) -> Optional[int]:
    if value is None or isinstance(value, bool):
        return None
    try:
        port = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    if 1 <= port <= 65535:
        return port
    return None


def parse_hdc_server_ports(proc_lines: Sequence[str]) -> list[int]:
    """Extract listen ports from running hdc server command lines."""
    ports: list[int] = []
    for raw_line in proc_lines:
        line = raw_line.strip()
        if not line:
            continue
        tokens = line.split()
        if not tokens:
            continue
        exe = os.path.basename(tokens[0]).lower()
        if exe not in {"hdc", "hdc.exe"}:
            continue
        if "-m" not in tokens[1:]:
            continue
        match = _SERVER_ADDR_RE.search(line)
        if match:
            port = _parse_port(match.group(1))
            if port is not None and port not in ports:
                ports.append(port)
    return ports


def _scan_running_hdc_server_ports() -> list[int]:
    """Best-effort scan of running hdc server processes (POSIX verified)."""
    if os.name != "posix":
        return []
    try:
        proc = subprocess.run(
            ["ps", "-eo", "command"],
            shell=False,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=2.0,
        )
    except Exception:
        return []
    if proc.returncode != 0:
        return []
    return parse_hdc_server_ports((proc.stdout or "").splitlines())


def collect_candidate_ports(
    host: str = DEFAULT_HDC_HOST,
    explicit_port: Optional[int] = None,
    env: Optional[dict[str, str]] = None,
    proc_lines: Optional[Sequence[str]] = None,
) -> list[tuple[str, int]]:
    """Collect ordered, deduplicated candidate (host, port) pairs for HDC server."""
    env_map = os.environ if env is None else env
    seen: set[int] = set()
    candidates: list[tuple[str, int]] = []

    def add(port: Optional[int], *, include_offset: bool = False) -> None:
        if port is None or not (1 <= port <= 65535):
            return
        if port not in seen:
            seen.add(port)
            candidates.append((host, port))
        if include_offset:
            shifted = port + PORT_OFFSET_DELTA
            if 1 <= shifted <= 65535 and shifted not in seen:
                seen.add(shifted)
                candidates.append((host, shifted))

    if explicit_port is not None:
        parsed = _parse_port(explicit_port)
        if parsed is None:
            raise ValidationError(f"invalid hdc server port: {explicit_port!r}")
        add(parsed, include_offset=True)
        return candidates

    add(_parse_port(env_map.get("HARMONY_HDC_SERVER_PORT")), include_offset=True)
    add(_parse_port(env_map.get("OHOS_HDC_SERVER_PORT")), include_offset=True)

    if proc_lines is not None:
        scanned = parse_hdc_server_ports(proc_lines)
    else:
        scanned = _scan_running_hdc_server_ports()
    for port in scanned:
        add(port, include_offset=False)

    add(DEFAULT_HDC_PORT, include_offset=True)
    return candidates


def _remaining_timeout(deadline: Optional[float]) -> Optional[float]:
    if deadline is None:
        return None
    rem = deadline - time.monotonic()
    if rem < 0.001:
        raise socket.timeout("deadline expired")
    return rem


def _recv_exact(sock: socket.socket, n: int, deadline: Optional[float] = None) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        if deadline is not None:
            sock.settimeout(_remaining_timeout(deadline))
        chunk = sock.recv(n - len(buf))
        if not chunk:
            break
        buf.extend(chunk)
    return bytes(buf)


def _send_frame(sock: socket.socket, payload: bytes, deadline: Optional[float] = None) -> None:
    if deadline is not None:
        sock.settimeout(_remaining_timeout(deadline))
    sock.sendall(struct.pack(">I", len(payload)) + payload)


def _recv_frame(sock: socket.socket, deadline: Optional[float] = None) -> Optional[bytes]:
    header = _recv_exact(sock, 4, deadline=deadline)
    if not header:
        return None
    if len(header) < 4:
        raise TransportError("truncated hdc frame length header")
    length = struct.unpack(">I", header)[0]
    if length > MAX_FRAME_SIZE:
        raise TransportError(f"hdc frame length exceeds limit: {length}")
    if length == 0:
        return b""
    payload = _recv_exact(sock, length, deadline=deadline)
    if len(payload) < length:
        raise TransportError(
            f"truncated hdc frame payload (got {len(payload)}/{length} bytes)"
        )
    return payload


def probe_hdc_banner(host: str, port: int, timeout: float = 0.5) -> Optional[bytes]:
    """Connect to (host, port) and verify server sends an OHOS HDC handshake banner."""
    sock = None
    try:
        sock = socket.create_connection((host, port), timeout=timeout)
        sock.settimeout(timeout)
        payload = _recv_frame(sock)
        if payload and len(payload) >= 12 and payload.startswith(HDC_BANNER_PREFIX):
            return payload[:12]
        return None
    except (OSError, TransportError):
        return None
    finally:
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass


def discover_hdc_server(
    host: str = DEFAULT_HDC_HOST,
    explicit_port: Optional[int] = None,
    timeout: float = 0.5,
    env: Optional[dict[str, str]] = None,
    proc_lines: Optional[Sequence[str]] = None,
) -> tuple[str, int, bytes]:
    """Discover a running HDC server by probing candidate ports for OHOS HDC banner.

    Never starts or restarts the hdc server process.
    """
    candidates = collect_candidate_ports(
        host=host, explicit_port=explicit_port, env=env, proc_lines=proc_lines
    )
    for cand_host, cand_port in candidates:
        banner = probe_hdc_banner(cand_host, cand_port, timeout=timeout)
        if banner is not None:
            return cand_host, cand_port, banner
    tried = ", ".join(f"{h}:{p}" for h, p in candidates)
    if explicit_port is not None:
        raise TransportError(
            f"no running hdc server found (tried: {tried}); explicit --server-port "
            f"{explicit_port} failed and default ports (8710/18710) were not probed — "
            "check that you did not pass the device --target port, or omit --server-port to auto-discover"
        )
    raise TransportError(f"no running hdc server found (tried: {tried})")


def _quote_hdc_path(path: str) -> str:
    if any(ch.isspace() for ch in path) or '"' in path:
        escaped = path.replace('"', '\\"')
        return f'"{escaped}"'
    return path


def _format_host_command(argv: Sequence[str]) -> str:
    parts = []
    for part in argv:
        text = str(part)
        if not text or any(ch.isspace() for ch in text):
            parts.append(_quote_hdc_path(text))
        else:
            parts.append(text)
    return " ".join(parts)


# ---------------------------------------------------------------------------
# HdcServerTransport
# ---------------------------------------------------------------------------


class HdcServerTransport:
    """Pure-Python stdlib transport communicating with the local HDC server over TCP."""

    transport_kind = "server"

    def __init__(
        self,
        target: Optional[str] = None,
        host: Optional[str] = None,
        port: Optional[int] = None,
        connect_timeout: float = 1.0,
    ):
        self.connect_timeout = connect_timeout
        self.fallback_reason: Optional[str] = None
        self.requested_transport: str = "server"
        chosen_host = host or DEFAULT_HDC_HOST
        self.host, self.port, self._banner = discover_hdc_server(
            host=chosen_host, explicit_port=port, timeout=connect_timeout
        )
        self._target: Optional[str] = validate_target(target) if target else None

    @property
    def target(self) -> str:
        if self._target is None:
            self._target = validate_target(self._resolve_target(None))
        return self._target

    @target.setter
    def target(self, value: Optional[str]) -> None:
        self._target = validate_target(value) if value else None

    def _open_channel(
        self, connect_key: str = "", timeout: float = 30.0, deadline: Optional[float] = None
    ) -> socket.socket:
        effective_deadline = deadline if deadline is not None else (time.monotonic() + float(timeout))
        rem = _remaining_timeout(effective_deadline)
        conn_timeout = min(self.connect_timeout, rem)
        if conn_timeout < 0.001:
            raise socket.timeout("deadline expired")
        sock = socket.create_connection((self.host, self.port), timeout=conn_timeout)
        try:
            sock.settimeout(min(self.connect_timeout, _remaining_timeout(effective_deadline)))
            handshake = _recv_frame(sock, deadline=effective_deadline)
            if (
                not handshake
                or len(handshake) < 12
                or not handshake.startswith(HDC_BANNER_PREFIX)
            ):
                raise TransportError(
                    f"unexpected hdc server handshake from {self.host}:{self.port}"
                )
            # Echo the exact 12-byte server banner so we never trigger server restart.
            key_bytes = connect_key.encode("utf-8")
            if len(key_bytes) > 32:
                raise ValidationError(f"connectKey exceeds 32 bytes: {connect_key!r}")
            reply = handshake[:12] + key_bytes.ljust(32, b"\x00")
            _send_frame(sock, reply, deadline=effective_deadline)
            sock.settimeout(_remaining_timeout(effective_deadline))
            return sock
        except Exception:
            try:
                sock.close()
            except OSError:
                pass
            raise

    def _run_text_command(
        self,
        command_text: str,
        *,
        connect_key: str,
        timeout: float,
        deadline: Optional[float] = None,
    ) -> CommandResult:
        effective_deadline = deadline if deadline is not None else (time.monotonic() + float(timeout))
        sock = None
        try:
            sock = self._open_channel(
                connect_key=connect_key, timeout=timeout, deadline=effective_deadline
            )
            _send_frame(sock, command_text.encode("utf-8") + b"\x00", deadline=effective_deadline)
            chunks = bytearray()
            while True:
                frame = _recv_frame(sock, deadline=effective_deadline)
                if frame is None:
                    break
                chunks.extend(frame)
            text = normalize_text(bytes(chunks))
            return CommandResult(0, text, "")
        except socket.timeout as exc:
            err = CommandExecutionError(
                f"hdc server command timed out after {timeout}s",
                command_text,
                None,
                timed_out=True,
            )
            if err.sensitive:
                raise err from None
            raise err from exc
        except (OSError, TransportError) as exc:
            err = CommandExecutionError(
                f"hdc server communication failed: {exc}",
                command_text,
                1,
            )
            if err.sensitive:
                raise err from None
            raise err from exc
        finally:
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass

    def list_targets(self) -> list[str]:
        started = time.perf_counter()
        try:
            result = self._run_text_command(
                "list targets", connect_key="", timeout=10.0
            )
        except Exception as exc:
            emit_trace(
                self.transport_kind,
                "list_targets",
                (time.perf_counter() - started) * 1000.0,
                cmd="list targets",
                error=str(exc),
            )
            raise
        failed = has_hdc_fail(result)
        emit_trace(
            self.transport_kind,
            "list_targets",
            (time.perf_counter() - started) * 1000.0,
            rc=1 if failed else 0,
            cmd="list targets",
        )
        if failed:
            raise CommandExecutionError(
                "hdc list targets failed",
                "hdc list targets",
                1,
                result.stdout,
                result.stderr,
            )
        return [
            line.strip()
            for line in result.stdout.splitlines()
            if line.strip() and line.strip().lower() != "[empty]"
        ]

    def _resolve_target(self, target: Optional[str]) -> str:
        chosen = target or os.environ.get("HARMONY_TARGET")
        if chosen:
            return chosen
        return resolve_target_from_list(self.list_targets())

    def _reconnect_once(self, timeout: float = 15.0) -> None:
        if ":" in self.target and timeout >= 0.001:
            capped = min(15.0, timeout)
            try:
                self._run_text_command(
                    f"tconn {self.target}",
                    connect_key="",
                    timeout=capped,
                    deadline=time.monotonic() + capped,
                )
            except Exception:
                pass

    def _invoke_shell(
        self, remote_cmd: str, timeout: float, deadline: Optional[float] = None
    ) -> CommandResult:
        wrapped = wrap_shell_cmd_with_sentinel(remote_cmd)
        raw = self._run_text_command(
            f'shell "{wrapped}"', connect_key=self.target, timeout=timeout, deadline=deadline
        )
        return parse_shell_result(raw)

    def shell(
        self,
        argv: Sequence[str],
        timeout: float = 30.0,
        check: bool = True,
        retry_on_disconnect: bool = False,
    ) -> CommandResult:
        argv = [str(part) for part in argv]
        return self.shell_raw(
            shlex.join(argv),
            timeout=timeout,
            check=check,
            retry_on_disconnect=retry_on_disconnect,
        )

    def shell_batch(
        self,
        cmds: Sequence[str],
        timeout: float = 30.0,
        retry_on_disconnect: bool = False,
    ) -> list[CommandResult]:
        if not cmds:
            return []
        script = build_batch_script(cmds)
        result = self.shell_raw(
            script,
            timeout=timeout,
            check=False,
            retry_on_disconnect=retry_on_disconnect,
        )
        return parse_batch_result(result, len(cmds))

    def shell_raw(
        self,
        cmd: str,
        timeout: float = 30.0,
        check: bool = True,
        retry_on_disconnect: bool = False,
    ) -> CommandResult:
        started = time.perf_counter()
        deadline = time.monotonic() + float(timeout)
        reconnected = False
        try:
            result = self._invoke_shell(cmd, timeout, deadline=deadline)
            # Only retry pre-dispatch target-not-found disconnects on read-only ops;
            # mid-flight errors after dispatch never retry and never fall back to CLI.
            if (
                retry_on_disconnect
                and is_disconnect_failure(result, pre_dispatch_only=True)
                and ":" in self.target
            ):
                rem = deadline - time.monotonic()
                if rem >= 0.001:
                    self._reconnect_once(timeout=rem)
                    reconnected = True
                    rem = deadline - time.monotonic()
                    if rem < 0.001:
                        raise CommandExecutionError(
                            f"hdc server command timed out after {timeout}s",
                            cmd,
                            None,
                            timed_out=True,
                        )
                    result = self._invoke_shell(cmd, timeout, deadline=deadline)
        except Exception as exc:
            emit_trace(
                self.transport_kind,
                "shell",
                (time.perf_counter() - started) * 1000.0,
                target=self.target,
                cmd=cmd,
                error=str(exc),
            )
            raise
        emit_trace(
            self.transport_kind,
            "shell",
            (time.perf_counter() - started) * 1000.0,
            target=self.target,
            rc=result.returncode,
            cmd=cmd,
            extra={"reconnected": "1"} if reconnected else None,
        )
        if check and result.returncode != 0:
            raise CommandExecutionError(
                f"remote command failed ({result.returncode}): {cmd}",
                cmd,
                result.returncode,
                result.stdout,
                result.stderr,
            )
        return result

    def host_command(
        self,
        argv: Sequence[str],
        timeout: float = 30.0,
        check: bool = True,
        retry_on_disconnect: bool = False,
        use_target: Optional[bool] = None,
    ) -> CommandResult:
        parts = [str(part) for part in argv]
        if not parts:
            raise ValidationError("host_command argv must not be empty")
        targeted = (
            not is_global_host_command(parts) if use_target is None else bool(use_target)
        )
        cmd_str = _format_host_command(parts)
        connect_key = self.target if targeted else ""
        started = time.perf_counter()
        deadline = time.monotonic() + float(timeout)
        reconnected = False
        try:
            result = self._run_text_command(
                cmd_str, connect_key=connect_key, timeout=timeout, deadline=deadline
            )
            if (
                retry_on_disconnect
                and targeted
                and is_disconnect_failure(result, pre_dispatch_only=True)
                and ":" in self.target
            ):
                rem = deadline - time.monotonic()
                if rem >= 0.001:
                    self._reconnect_once(timeout=rem)
                    reconnected = True
                    rem = deadline - time.monotonic()
                    if rem < 0.001:
                        raise CommandExecutionError(
                            f"hdc server command timed out after {timeout}s", cmd_str, None
                        )
                    result = self._run_text_command(
                        cmd_str, connect_key=connect_key, timeout=timeout, deadline=deadline
                    )
        except Exception as exc:
            emit_trace(
                self.transport_kind,
                "host_command",
                (time.perf_counter() - started) * 1000.0,
                target=connect_key,
                cmd=cmd_str,
                error=str(exc),
            )
            raise
        if has_hdc_fail(result):
            result = CommandResult(1, result.stdout, result.stderr)
        emit_trace(
            self.transport_kind,
            "host_command",
            (time.perf_counter() - started) * 1000.0,
            target=connect_key,
            rc=result.returncode,
            cmd=cmd_str,
            extra={"reconnected": "1"} if reconnected else None,
        )
        if check and result.returncode != 0:
            raise CommandExecutionError(
                f"hdc host command failed ({result.returncode}): {cmd_str}",
                cmd_str,
                result.returncode,
                result.stdout,
                result.stderr,
            )
        return result

    def _recv_file_once(
        self,
        remote_path: str,
        local_path: str,
        timeout: float,
        deadline: Optional[float] = None,
    ) -> Optional[CommandResult]:
        effective_deadline = deadline if deadline is not None else (time.monotonic() + float(timeout))
        cwd = os.getcwd()
        if not cwd.endswith(os.sep):
            cwd += os.sep
        abs_local = os.path.abspath(local_path)
        cmd_str = (
            f'file recv remote -cwd "{cwd}" '
            f"{_quote_hdc_path(remote_path)} {_quote_hdc_path(abs_local)}"
        )
        sock = None
        try:
            sock = self._open_channel(
                connect_key=self.target, timeout=timeout, deadline=effective_deadline
            )
            _send_frame(sock, cmd_str.encode("utf-8") + b"\x00", deadline=effective_deadline)
            first = _recv_frame(sock, deadline=effective_deadline)
            if first is None:
                raise CommandExecutionError(
                    "hdc file recv closed unexpectedly", f"recv {remote_path} {local_path}", 1
                )
            if len(first) < 2 or struct.unpack("<H", first[:2])[0] != CMD_FILE_CHECK:
                text = normalize_text(first)
                return CommandResult(1, text, "")
            cfg = _decode_transfer_config(first[2:])
            expected_size = cfg["file_size"]

            _send_frame(
                sock,
                struct.pack("<H", CMD_FILE_BEGIN) + b"\x05\x00\x00\x00\x00\x00\x00\x00",
                deadline=effective_deadline,
            )

            received = 0
            saw_data_frame = False
            with open(abs_local, "wb") as out_file:
                while True:
                    frame = _recv_frame(sock, deadline=effective_deadline)
                    if frame is None:
                        break
                    if len(frame) < 2:
                        raise TransportError("malformed hdc file recv frame")
                    opcode = struct.unpack("<H", frame[:2])[0]
                    if opcode == CMD_FILE_DATA:
                        if len(frame) < 2 + FILE_PAYLOAD_HEADER_SIZE:
                            raise TransportError("truncated CMD_FILE_DATA header")
                        index, compress_type, compress_size, uncompress_size = (
                            _decode_transfer_payload_header(
                                frame[2 : 2 + FILE_PAYLOAD_HEADER_SIZE]
                            )
                        )
                        if compress_type != 0:
                            raise TransportError(
                                f"unsupported compressed hdc file transfer (type={compress_type})"
                            )
                        payload = frame[
                            2 + FILE_PAYLOAD_HEADER_SIZE : 2
                            + FILE_PAYLOAD_HEADER_SIZE
                            + compress_size
                        ]
                        if len(payload) != compress_size:
                            raise TransportError(
                                f"truncated file data chunk ({len(payload)}/{compress_size})"
                            )
                        if index != out_file.tell():
                            out_file.seek(index)
                        out_file.write(payload)
                        received = max(received, index + len(payload))
                        saw_data_frame = True
                        if expected_size == 0 or received >= expected_size:
                            break
                    elif opcode == CMD_FILE_FINISH:
                        break
                    else:
                        text = normalize_text(frame)
                        if "[fail]" in text.lower():
                            return CommandResult(1, text, "")
                        raise TransportError(
                            f"unexpected hdc file recv opcode: 0x{opcode:04x}"
                        )

            if not saw_data_frame and expected_size > 0:
                raise CommandExecutionError(
                    "hdc file recv received no file data",
                    f"recv {remote_path} {local_path}",
                    1,
                )
            if received < expected_size:
                raise CommandExecutionError(
                    f"hdc file recv incomplete ({received}/{expected_size} bytes)",
                    f"recv {remote_path} {local_path}",
                    1,
                )

            _send_frame(
                sock, struct.pack("<H", CMD_FILE_FINISH) + b"\x01", deadline=effective_deadline
            )
            _recv_frame(sock, deadline=effective_deadline)  # peer CMD_FILE_FINISH ack
            _send_frame(
                sock,
                struct.pack("<H", CMD_KERNEL_CHANNEL_CLOSE) + b"\x01",
                deadline=effective_deadline,
            )
            return None
        except socket.timeout as exc:
            raise CommandExecutionError(
                f"hdc file recv timed out after {timeout}s",
                f"recv {remote_path} {local_path}",
                None,
            ) from exc
        except (OSError, TransportError) as exc:
            raise CommandExecutionError(
                f"hdc file recv failed: {exc}",
                f"recv {remote_path} {local_path}",
                1,
            ) from exc
        finally:
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass

    def recv_file(
        self,
        remote_path: str,
        local_path: str,
        timeout: float = 30.0,
        retry_on_disconnect: bool = True,
    ) -> None:
        validate_remote_path(remote_path)
        started = time.perf_counter()
        deadline = time.monotonic() + float(timeout)
        reconnected = False
        try:
            err = self._recv_file_once(remote_path, local_path, timeout, deadline=deadline)
            if (
                err is not None
                and retry_on_disconnect
                and is_disconnect_failure(err, pre_dispatch_only=True)
                and ":" in self.target
            ):
                rem = deadline - time.monotonic()
                if rem >= 0.001:
                    self._reconnect_once(timeout=rem)
                    reconnected = True
                    rem = deadline - time.monotonic()
                    if rem < 0.001:
                        raise CommandExecutionError(
                            f"hdc file recv timed out after {timeout}s",
                            f"recv {remote_path} {local_path}",
                            None,
                        )
                    err = self._recv_file_once(
                        remote_path, local_path, timeout, deadline=deadline
                    )
        except Exception as exc:
            emit_trace(
                self.transport_kind,
                "file_recv",
                (time.perf_counter() - started) * 1000.0,
                target=self.target,
                cmd=f"{remote_path} -> {local_path}",
                error=str(exc),
            )
            raise
        emit_trace(
            self.transport_kind,
            "file_recv",
            (time.perf_counter() - started) * 1000.0,
            target=self.target,
            rc=1 if err is not None else 0,
            cmd=f"{remote_path} -> {local_path}",
            extra={"reconnected": "1"} if reconnected else None,
        )
        if err is not None:
            raise CommandExecutionError(
                "hdc file recv failed",
                f"recv {remote_path} {local_path}",
                1,
                err.stdout,
                err.stderr,
            )

    def _send_file_once(
        self,
        local_path: str,
        remote_path: str,
        timeout: float,
        deadline: Optional[float] = None,
    ) -> Optional[CommandResult]:
        effective_deadline = deadline if deadline is not None else (time.monotonic() + float(timeout))
        abs_local = os.path.abspath(local_path)
        if not os.path.isfile(abs_local):
            return CommandResult(
                1, f"[Fail]Error opening file: no such file, path:{local_path}", ""
            )
        file_size = os.path.getsize(abs_local)
        cwd = os.getcwd()
        if not cwd.endswith(os.sep):
            cwd += os.sep
        cmd_str = (
            f'file send remote -cwd "{cwd}" '
            f"{_quote_hdc_path(abs_local)} {_quote_hdc_path(remote_path)}"
        )
        sock = None
        try:
            sock = self._open_channel(
                connect_key=self.target, timeout=timeout, deadline=effective_deadline
            )
            _send_frame(sock, cmd_str.encode("utf-8") + b"\x00", deadline=effective_deadline)
            first = _recv_frame(sock, deadline=effective_deadline)
            if first is None:
                raise CommandExecutionError(
                    "hdc file send closed unexpectedly",
                    f"send {local_path} {remote_path}",
                    1,
                )
            if len(first) < 2 or struct.unpack("<H", first[:2])[0] != CMD_FILE_INIT:
                return CommandResult(1, normalize_text(first), "")

            _send_frame(
                sock, struct.pack("<H", CMD_KERNEL_WAKEUP_SLAVETASK), deadline=effective_deadline
            )
            cfg_bytes = _encode_transfer_config(
                file_size=file_size,
                remote_path=remote_path,
                optional_name=os.path.basename(abs_local),
                client_cwd=cwd,
            )
            _send_frame(
                sock,
                struct.pack("<H", CMD_FILE_CHECK) + cfg_bytes,
                deadline=effective_deadline,
            )

            begin = _recv_frame(sock, deadline=effective_deadline)
            if begin is None:
                raise CommandExecutionError(
                    "hdc file send closed before CMD_FILE_BEGIN",
                    f"send {local_path} {remote_path}",
                    1,
                )
            if len(begin) < 2 or struct.unpack("<H", begin[:2])[0] != CMD_FILE_BEGIN:
                return CommandResult(1, normalize_text(begin), "")

            with open(abs_local, "rb") as in_file:
                if file_size == 0:
                    header = _encode_transfer_payload_header(0, 0, 0, 0)
                    _send_frame(
                        sock,
                        struct.pack("<H", CMD_FILE_DATA) + header,
                        deadline=effective_deadline,
                    )
                else:
                    offset = 0
                    while offset < file_size:
                        chunk = in_file.read(FILE_SEND_CHUNK_SIZE)
                        if not chunk:
                            break
                        header = _encode_transfer_payload_header(
                            offset, len(chunk), len(chunk), 0
                        )
                        _send_frame(
                            sock,
                            struct.pack("<H", CMD_FILE_DATA) + header + chunk,
                            deadline=effective_deadline,
                        )
                        offset += len(chunk)

            finish = _recv_frame(sock, deadline=effective_deadline)
            if finish is None:
                raise CommandExecutionError(
                    "hdc file send closed before CMD_FILE_FINISH",
                    f"send {local_path} {remote_path}",
                    1,
                )
            if len(finish) < 2 or struct.unpack("<H", finish[:2])[0] != CMD_FILE_FINISH:
                return CommandResult(1, normalize_text(finish), "")

            _send_frame(
                sock, struct.pack("<H", CMD_FILE_FINISH) + b"\x00", deadline=effective_deadline
            )
            tail_chunks = bytearray()
            while True:
                frame = _recv_frame(sock, deadline=effective_deadline)
                if frame is None:
                    break
                tail_chunks.extend(frame)
            if tail_chunks:
                tail_text = normalize_text(bytes(tail_chunks))
                if has_hdc_fail(CommandResult(0, tail_text, "")):
                    return CommandResult(1, tail_text, "")
            return None
        except socket.timeout as exc:
            raise CommandExecutionError(
                f"hdc file send timed out after {timeout}s",
                f"send {local_path} {remote_path}",
                None,
            ) from exc
        except (OSError, TransportError) as exc:
            raise CommandExecutionError(
                f"hdc file send failed: {exc}",
                f"send {local_path} {remote_path}",
                1,
            ) from exc
        finally:
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass

    def send_file(
        self,
        local_path: str,
        remote_path: str,
        timeout: float = 30.0,
        retry_on_disconnect: bool = False,
    ) -> None:
        validate_remote_path(remote_path)
        started = time.perf_counter()
        deadline = time.monotonic() + float(timeout)
        reconnected = False
        try:
            err = self._send_file_once(local_path, remote_path, timeout, deadline=deadline)
            if (
                err is not None
                and retry_on_disconnect
                and is_disconnect_failure(err, pre_dispatch_only=True)
                and ":" in self.target
            ):
                rem = deadline - time.monotonic()
                if rem >= 0.001:
                    self._reconnect_once(timeout=rem)
                    reconnected = True
                    rem = deadline - time.monotonic()
                    if rem < 0.001:
                        raise CommandExecutionError(
                            f"hdc file send timed out after {timeout}s",
                            f"send {local_path} {remote_path}",
                            None,
                        )
                    err = self._send_file_once(
                        local_path, remote_path, timeout, deadline=deadline
                    )
        except Exception as exc:
            emit_trace(
                self.transport_kind,
                "file_send",
                (time.perf_counter() - started) * 1000.0,
                target=self.target,
                cmd=f"{local_path} -> {remote_path}",
                error=str(exc),
            )
            raise
        emit_trace(
            self.transport_kind,
            "file_send",
            (time.perf_counter() - started) * 1000.0,
            target=self.target,
            rc=1 if err is not None else 0,
            cmd=f"{local_path} -> {remote_path}",
            extra={"reconnected": "1"} if reconnected else None,
        )
        if err is not None:
            raise CommandExecutionError(
                "hdc file send failed",
                f"send {local_path} {remote_path}",
                1,
                err.stdout,
                err.stderr,
            )


def _exchange_server_global_command(
    cmd_str: str,
    *,
    op_name: str,
    host: Optional[str] = None,
    port: Optional[int] = None,
    connect_timeout: float = 1.0,
    timeout: float = 30.0,
) -> tuple[CommandResult, float]:
    """Open a one-shot server channel, send a global command, and preserve pre/post-dispatch semantics."""
    chosen_host = host or DEFAULT_HDC_HOST
    srv_host, srv_port, _ = discover_hdc_server(
        host=chosen_host, explicit_port=port, timeout=connect_timeout
    )
    started = time.perf_counter()
    handshake_timeout = min(connect_timeout, timeout)
    sock = socket.create_connection((srv_host, srv_port), timeout=handshake_timeout)
    dispatched = False
    try:
        sock.settimeout(handshake_timeout)
        hs = _recv_frame(sock)
        if not hs or len(hs) < 12 or not hs.startswith(HDC_BANNER_PREFIX):
            raise TransportError("unexpected hdc server handshake")
        _send_frame(sock, hs[:12] + (b"\x00" * 32))
        sock.settimeout(timeout)
        dispatched = True
        _send_frame(sock, cmd_str.encode("utf-8") + b"\x00")
        chunks = bytearray()
        while True:
            frame = _recv_frame(sock)
            if frame is None:
                break
            chunks.extend(frame)
        return CommandResult(0, normalize_text(bytes(chunks)), ""), started
    except socket.timeout as exc:
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        if not dispatched:
            emit_trace(
                "server",
                op_name,
                elapsed_ms,
                cmd=cmd_str,
                error=f"handshake timed out after {handshake_timeout}s",
            )
            raise TransportError(
                f"hdc server handshake timed out after {handshake_timeout}s"
            ) from exc
        emit_trace(
            "server",
            op_name,
            elapsed_ms,
            cmd=cmd_str,
            error=f"timed out after {timeout}s",
        )
        raise CommandExecutionError(
            f"hdc server command timed out after {timeout}s",
            cmd_str,
            None,
        ) from exc
    except (OSError, TransportError) as exc:
        emit_trace(
            "server",
            op_name,
            (time.perf_counter() - started) * 1000.0,
            cmd=cmd_str,
            error=str(exc),
        )
        if not dispatched:
            raise
        raise CommandExecutionError(
            f"hdc server communication failed: {exc}",
            cmd_str,
            1,
        ) from exc
    finally:
        try:
            sock.close()
        except OSError:
            pass


def list_server_targets(
    host: Optional[str] = None,
    port: Optional[int] = None,
    connect_timeout: float = 1.0,
) -> list[str]:
    """List HDC targets directly from a running local HDC server."""
    result, started = _exchange_server_global_command(
        "list targets",
        op_name="list_targets",
        host=host,
        port=port,
        connect_timeout=connect_timeout,
        timeout=10.0,
    )
    failed = has_hdc_fail(result)
    emit_trace(
        "server",
        "list_targets",
        (time.perf_counter() - started) * 1000.0,
        rc=1 if failed else 0,
        cmd="list targets",
    )
    if failed:
        raise CommandExecutionError(
            "hdc list targets failed",
            "hdc list targets",
            1,
            result.stdout,
            result.stderr,
        )
    return [
        line.strip()
        for line in result.stdout.splitlines()
        if line.strip() and line.strip().lower() != "[empty]"
    ]


def run_server_global_command(
    argv: Sequence[str],
    host: Optional[str] = None,
    port: Optional[int] = None,
    connect_timeout: float = 1.0,
    timeout: float = 30.0,
    check: bool = True,
) -> CommandResult:
    """Run a targetless global HDC command directly against a running local HDC server."""
    parts = [str(part) for part in argv]
    if not parts:
        raise ValidationError("host_command argv must not be empty")
    cmd_str = _format_host_command(parts)
    result, started = _exchange_server_global_command(
        cmd_str,
        op_name="host_command",
        host=host,
        port=port,
        connect_timeout=connect_timeout,
        timeout=timeout,
    )
    if has_hdc_fail(result):
        result = CommandResult(1, result.stdout, result.stderr)
    emit_trace(
        "server",
        "host_command",
        (time.perf_counter() - started) * 1000.0,
        rc=result.returncode,
        cmd=cmd_str,
    )
    if check and result.returncode != 0:
        raise CommandExecutionError(
            f"hdc host command failed ({result.returncode}): {cmd_str}",
            cmd_str,
            result.returncode,
            result.stdout,
            result.stderr,
        )
    return result
